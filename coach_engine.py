#!/usr/bin/env python3
"""
Virtual Cycling Coach Agent Engine for Form Forward.
Handles:
1. Deterministic context assembly (date grid, PMC metrics, recent compliance, upcoming plan, coach memory)
2. Claude / Gemini API integration with structured function calling
3. Duration and date guardrails for workout proposals (Claude self-corrects)
4. The athlete profile and coaching method documents (training_docs)
"""
import json
import os
import re
import sqlite3
import time
import urllib.request
import urllib.error
from collections import defaultdict
from datetime import date as dt_date, datetime, timedelta

from auto_sync import ensure_today_synced
from workout_compliance import score_workout
from workout_profile import parse_workout_segments
from strava_import import HR_ZONES
import season

# Perceived effort (session RPE) from the post-workout feedback form. This is
# how hard the ride *felt*; how well it was executed is the compliance score.
EFFORT_LABELS = {
    1: 'Easy -- recovery effort',
    2: 'Moderate -- steady',
    3: 'Hard but controlled',
    4: 'Very hard -- had to dig deep',
    5: 'Blew up -- had to quit',
}


def feedback_summary(fb):
    """One bracketed line of athlete feedback for the coach's text summary."""
    parts = [f"perceived effort {fb['effort']}/5 ({EFFORT_LABELS.get(fb['effort'], '?')})"]
    if fb.get('legs'):
        parts.append(f"legs {fb['legs']} at the start")
    if fb.get('limiters'):
        parts.append(f"limited by {', '.join(fb['limiters'])}")
    fuel = f"fueling: {fb.get('bottle') or 'water'} bottle"
    if fb.get('meal') or fb.get('meal_timing'):
        when = 'fasted' if fb.get('meal_timing') == 'fasted' else (
            f"{fb['meal_timing']} before" if fb.get('meal_timing') else '')
        fuel += f", last meal {' '.join(x for x in (fb.get('meal'), when) if x)}"
    parts.append(fuel)
    if fb.get('notes'):
        parts.append(f'notes: "{fb["notes"]}"')
    return f" [athlete: {'; '.join(parts)}]"

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE, 'training.db')

BIKE_SPORTS = {
    'Ride', 'VirtualRide', 'GravelRide', 'MountainBikeRide',
    'EBikeRide', 'EMountainBikeRide', 'Velomobile',
}

RUN_SPORTS = {
    'Run', 'TrailRun', 'VirtualRun',
}

def calc_activity_tss(row, ftp=278.0, lthr=165.0):
    """Estimate TSS for one strava_activities row."""
    sport = row['sport_type'] or ''
    move_secs = row['moving_time'] or 0
    if move_secs <= 0:
        return 0.0

    if sport in BIKE_SPORTS:
        watts = 0.0
        if row['device_watts'] and row['weighted_average_watts'] and row['weighted_average_watts'] > 0:
            watts = float(row['weighted_average_watts'])       # NP from power meter (best)
        elif row['device_watts'] and row['average_watts'] and row['average_watts'] > 0:
            watts = float(row['average_watts'])                # avg watts from power meter

        if watts > 0 and ftp > 0:
            return (move_secs * watts * watts) / (ftp * ftp * 3600) * 100
        if row['suffer_score'] and row['suffer_score'] > 0:
            return float(row['suffer_score'])

    elif sport in RUN_SPORTS:
        avg_hr = row['average_heartrate'] if row['average_heartrate'] else None
        if avg_hr and avg_hr > 0 and lthr > 0:
            hr_ratio = float(avg_hr) / float(lthr)
            return (move_secs / 3600.0) * (hr_ratio ** 2) * 100
        if row['suffer_score'] and row['suffer_score'] > 0:
            return float(row['suffer_score'])

    else:
        if row['suffer_score'] and row['suffer_score'] > 0:
            return float(row['suffer_score'])

    return 0.0

# ── Training Docs (editable from the web app's Training Rules modal) ─────────
#
# The coach's standing instructions live in two documents with a deliberate
# split of ownership:
#   athlete_profile -- facts only the athlete can supply (body, equipment,
#                      time available, events, preferences). No coaching
#                      decisions.
#   coaching_method -- how the coach makes decisions. The coach owns rest days,
#                      ordering and intensity; the athlete shouldn't have to
#                      teach it to coach.
# Both are seeded from these defaults the first time and edited in the app
# after that. Personal details stay in training.db, not in this public repo.

ATHLETE_PROFILE_DEFAULT = """# Athlete Profile

Facts about the athlete. The coach treats these as binding constraints.

## Body and health

## Equipment

## Time available

## Events and goals

## Preferences
"""

COACHING_METHOD_DEFAULT = """# Coaching Method

How Coach makes decisions. Coach owns every training decision: rest days,
ordering, intensity and duration. The athlete supplies facts (the Athlete
Profile) and how rides felt (post-workout feedback); Coach does the coaching.

## Scope
- Day to day, Coach adjusts workouts in the next 4 weeks based on how the
  athlete feels, their feedback, and their recent load, making the smallest
  change that solves the problem within the season plan's phase rules.
- The season plan (phases and weekly targets) is drafted from the athlete's
  important dates on the Long-term screen; see Season planning.

## Hard and easy days
- High intensity = VO2max, threshold, over-unders, and races. Never put two
  high-intensity days back to back.
- Sweet spot is a quality day but not high intensity. It can follow a Z2 day,
  but not a high-intensity day.
- At most 3 quality days per 7-day week. In base / offseason phases, 2 is the
  norm and the rest is Z2 or rest.

## Rest
- Coach decides rest days from load (ACB, below), feedback, and the plan.
  No weekday is a fixed rest day.
- At least one true rest day (<= 10 TSS) in every 7-day window.
- ACB (Acute Recovery Balance) zones: Green >= 0 (recovered), Yellow -5 to -25
  (productive overload; most training happens here), Red < -25 (deep fatigue).
- In the Red zone, or after more than 4 days without true rest, don't schedule
  high intensity. Prescribe rest or easy riding until ACB is back to Yellow.
- After illness or travel with 6+ days off and ACB well positive, quality can
  resume right away. Don't default to more rest.

## Reacting to feedback
- Effort 5 (blew up), or reps cut short or skipped: the target was too high for
  current repeatability. Make the next session of that type easier (fewer or
  shorter reps, or lower targets) and protect the day before it.
- Effort 4 on a quality day: hold. Don't progress the next session of that type.
- Effort 1-2 on a quality day, with compliance >= 98%: the next session of that
  type can progress slightly.
- Heavy legs at the start, with a quality day next: consider swapping it with
  an easier day in the same week rather than adding volume.
- A missed workout is gone. Don't cram it into the following days.
- Compliance (% of prescribed intensity) measures execution; perceived effort
  measures cost. Use both.

## Building a workout
- Shorter is fine. Never pad a workout to hit a round number; if a block gets
  shorter, the workout gets shorter.
- Structured interval reps are 20 minutes or less. Longer continuous efforts
  are one steady block.

## Season planning
- Work backward from the A race: taper 1-2 weeks, race-specific peak 3-4
  weeks, build 6-8 weeks (two blocks), and base gets the rest (aim for 8-10
  weeks). Phases are back to back.
- Base: z2, recovery, tempo and sweet spot only. No VO2max or threshold. Repeat
  the same few sessions and progress watts in small steps (3-5W a week).
- Build: add threshold, then VO2max starting near 105% FTP. Progress one
  thing at a time (reps or watts, not both). VO2max blocks last 4-5 weeks at
  most before switching stimulus.
- Two rest days a week, spread out so there are never more than 3 riding
  days in a row (e.g. Mon and Thu rest). Each quality day follows a rest or
  easy day. A third quality stimulus goes into the long ride as sweet spot or
  tempo blocks, not on the day after another quality day.
- Weekly TSS: start near the athlete's recent weekly load and ramp gradually
  (no more than about 8% a week). Extra load comes from longer easy rides, not
  more intensity.
- Easy week roughly every 4th week (about 30% less), moved to line up with
  trips or illness instead of stacking on top of them.
- Away dates are rest days. The week after a trip re-enters gently.
- FTP test at the end of base and mid-build.
- B races replace that week's hardest session, with two easy days before.
  C races replace a quality day, from build onward. No races in base.

## When something is wrong
- If the athlete points out a problem, diagnose it and propose the fix. Don't
  ask the athlete how to fix it. Ask only for facts only they know: how they
  feel, how much time they have, what's coming up in their life.
- If the athlete makes a coaching suggestion, weigh it against this method.
  Agree when it's right and explain when it isn't.
"""

TRAINING_DOC_DEFAULTS = {
    'athlete_profile': ATHLETE_PROFILE_DEFAULT,
    'coaching_method': COACHING_METHOD_DEFAULT,
}

def db_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_coach_db():
    with db_conn() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS coach_memory (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            category TEXT NOT NULL,
            content TEXT NOT NULL,
            active INTEGER DEFAULT 1,
            created_at TEXT NOT NULL
        )''')
        c.execute('''CREATE TABLE IF NOT EXISTS coach_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            proposed_json TEXT,
            applied INTEGER DEFAULT 0,
            created_at TEXT NOT NULL
        )''')
        c.execute('''CREATE TABLE IF NOT EXISTS training_docs (
            key TEXT PRIMARY KEY,
            content TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )''')
        now_iso = datetime.now().isoformat()
        for key, content in TRAINING_DOC_DEFAULTS.items():
            c.execute('INSERT OR IGNORE INTO training_docs (key, content, updated_at) VALUES (?,?,?)',
                      (key, content, now_iso))
        c.commit()


def load_training_docs():
    """{key: {'content', 'updated_at'}} for the athlete profile and coaching method."""
    init_coach_db()
    with db_conn() as c:
        return {r['key']: {'content': r['content'], 'updated_at': r['updated_at']}
                for r in c.execute('SELECT key, content, updated_at FROM training_docs')}


def save_training_doc(key, content):
    """Returns an error string, or None on success."""
    if key not in TRAINING_DOC_DEFAULTS:
        return f'unknown document: {key}'
    if not (content or '').strip():
        return 'document cannot be empty'
    init_coach_db()
    with db_conn() as c:
        c.execute('INSERT OR REPLACE INTO training_docs (key, content, updated_at) VALUES (?,?,?)',
                  (key, content.strip() + '\n', datetime.now().isoformat()))
        c.commit()
    return None


def workout_minutes(notes, duration_minutes, ftp):
    """
    Total minutes the app will actually build from these notes -- the same
    parse that drives the Zwift/Garmin export and the profile chart. The coach
    is checked against this instead of trusting its own arithmetic.
    """
    segs = parse_workout_segments(notes or '', duration_minutes or 60, ftp)
    return round(sum(s['duration_sec'] for s in segs) / 60, 1)

# ── Context Assembler ──────────────────────────────────────────────────────────

def get_claude_api_key():
    key = os.environ.get('ANTHROPIC_API_KEY')
    if key:
        return key.strip()
    env_file = os.path.join(BASE, '.env')
    if os.path.exists(env_file):
        try:
            with open(env_file, 'r') as f:
                for line in f:
                    if line.startswith('ANTHROPIC_API_KEY='):
                        return line.split('=', 1)[1].strip().strip('"').strip("'")
        except Exception:
            pass
    try:
        with db_conn() as c:
            row = c.execute("SELECT value FROM settings WHERE key='claude_api_key'").fetchone()
            if row and row['value']:
                try:
                    val = json.loads(row['value'])
                    if isinstance(val, str) and val.strip():
                        return val.strip()
                except Exception:
                    return str(row['value']).strip()
    except Exception:
        pass
    return None


def get_gemini_api_key():
    # 1. Environment variable
    key = os.environ.get('GEMINI_API_KEY')
    if key:
        return key.strip()
    
    # 2. .env file
    env_file = os.path.join(BASE, '.env')
    if os.path.exists(env_file):
        try:
            with open(env_file, 'r') as f:
                for line in f:
                    if line.startswith('GEMINI_API_KEY='):
                        return line.split('=', 1)[1].strip().strip('"').strip("'")
        except Exception:
            pass

    # 3. Settings table in DB
    try:
        with db_conn() as c:
            row = c.execute("SELECT value FROM settings WHERE key='gemini_api_key'").fetchone()
            if row and row['value']:
                try:
                    val = json.loads(row['value'])
                    if isinstance(val, str) and val.strip():
                        return val.strip()
                except Exception:
                    return str(row['value']).strip()
    except Exception:
        pass

    return None

def _season_context(today):
    """The active season's phases (for validation) and a summary for the prompt."""
    with db_conn() as c:
        season.init_season_db(c)
        s = season.load_season(c)
    if not s['plan'] or s['plan']['status'] != 'active':
        return {'season_plan': None, 'season_phases': []}
    iso = today.isoformat()
    horizon = (today + timedelta(days=35)).isoformat()
    current = season.phase_for(iso, s['phases'])
    return {
        'season_phases': s['phases'],
        'season_plan': {
            'summary': s['plan']['summary'],
            'current_phase': current,
            'phases': [{k: p[k] for k in ('name', 'start_date', 'end_date', 'purpose')} for p in s['phases']],
            'weekly_targets_next_5_weeks': [
                {k: w[k] for k in ('week_start', 'phase', 'target_tss', 'kind', 'focus')}
                for w in s['weeks'] if season.monday(iso).isoformat() <= w['week_start'] <= horizon],
            'important_dates': s['events'],
        },
    }


def assemble_coach_context():
    """Builds a rich, zero-ambiguity context payload for the Coach Agent."""
    init_coach_db()
    ensure_today_synced()
    today = dt_date.today()
    today_iso = today.isoformat()
    today_dayname = today.strftime('%A')
    
    with db_conn() as c:
        # 1. Settings
        settings_rows = c.execute('SELECT key, value FROM settings').fetchall()
        settings = {}
        for r in settings_rows:
            try:
                settings[r['key']] = json.loads(r['value'])
            except Exception:
                settings[r['key']] = r['value']
                
        # 2. Planned workouts (next 60 days)
        window_end = (today + timedelta(days=60)).isoformat()
        planned_rows = c.execute(
            'SELECT date, name, tss, duration_minutes, notes FROM workouts WHERE date >= ? AND date <= ? ORDER BY date',
            ((today - timedelta(days=7)).isoformat(), window_end)
        ).fetchall()
        planned_dict = {}
        for r in planned_rows:
            planned_dict[r['date']] = {
                'name': r['name'],
                'tss': r['tss'],
                'duration_minutes': r['duration_minutes'],
                'notes': r['notes']
            }
            
        # 3. Completed rides (last 28 days)
        since_28d = (today - timedelta(days=28)).isoformat()
        act_rows = c.execute('''
            SELECT a.id, a.start_date_local_date, a.start_date_local, a.name, a.sport_type,
                   a.moving_time, a.distance, a.total_elevation_gain,
                   a.device_watts, a.weighted_average_watts, a.average_watts,
                   a.average_heartrate, a.max_heartrate, a.suffer_score,
                   s.workout_type, s.quality_notes
            FROM strava_activities a
            LEFT JOIN activity_streams s ON s.activity_id = a.id
            WHERE a.start_date_local_date >= ?
            ORDER BY a.start_date_local DESC
        ''', (since_28d,)).fetchall()

        # Load manual TSS overrides
        overrides = {}
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'tss_overrides' in tables:
            overrides = {r['date']: r['tss'] for r in c.execute('SELECT date, tss FROM tss_overrides')}

        athlete_feedback = {}
        if 'workout_feedback' in tables:
            for r in c.execute('SELECT date, effort, legs, limiters, bottle, meal, meal_timing, notes '
                               'FROM workout_feedback'):
                fb = dict(r)
                fb['limiters'] = json.loads(fb['limiters'] or '[]')
                fb['effort_label'] = EFFORT_LABELS.get(fb['effort'])
                athlete_feedback[fb.pop('date')] = fb
        
        # 4. Phases & Races
        phases = [dict(r) for r in c.execute('SELECT start_date, end_date, name FROM phases ORDER BY start_date').fetchall()]
        races = [dict(r) for r in c.execute("SELECT date, name, notes FROM workouts WHERE name LIKE '%🏁%' AND date >= ? ORDER BY date", (today_iso,)).fetchall()]
        last_race_row = c.execute("SELECT date, name FROM workouts WHERE name LIKE '%🏁%' AND date < ? ORDER BY date DESC LIMIT 1", (today_iso,)).fetchone()
        last_race = dict(last_race_row) if last_race_row else None
        
        # 5. Coach Memory
        memories = [dict(r) for r in c.execute('SELECT id, category, content FROM coach_memory WHERE active=1 ORDER BY category, id').fetchall()]

    ftp = float(settings.get('ftp', 278))
    lthr = float(settings.get('lthr', 165))

    # Format calendar grid for upcoming 4 weeks
    upcoming_calendar = []
    for i in range(0, 35):
        d = today + timedelta(days=i)
        d_iso = d.isoformat()
        d_name = d.strftime('%A')
        w = planned_dict.get(d_iso, {})
        entry = {
            'date': d_iso,
            'day_of_week': d_name,
            'is_today': (i == 0),
            'planned_name': w.get('name', 'Rest / Off'),
            'planned_tss': w.get('tss', 0),
            'planned_duration': w.get('duration_minutes', 0),
            'notes': w.get('notes', '')
        }
        if w.get('duration_minutes'):
            built = workout_minutes(w.get('notes'), w['duration_minutes'], ftp)
            if abs(built - w['duration_minutes']) >= 1:
                entry['duration_mismatch'] = (
                    f"notes build to {built:g} min in Zwift/Garmin, not {w['duration_minutes']}")
        upcoming_calendar.append(entry)

    # Recent activities summary with computed TSS and Intensity Factor
    recent_activities = []
    for r in act_rows:
        moving_min = round((r['moving_time'] or 0) / 60, 1)
        act_tss = round(calc_activity_tss(r, ftp, lthr), 1)
        np_w = round(r['weighted_average_watts']) if r['weighted_average_watts'] else None
        avg_w = round(r['average_watts']) if r['average_watts'] else None
        if_val = round(np_w / ftp, 2) if (np_w and ftp > 0) else None
        recent_activities.append({
            'date': r['start_date_local_date'],
            'name': r['name'],
            'sport': r['sport_type'],
            'duration_min': moving_min,
            'tss': act_tss,
            'avg_watts': avg_w,
            'np_watts': np_w,
            'intensity_factor': if_val,
            'avg_hr': round(r['average_heartrate']) if r['average_heartrate'] else None,
            'max_hr': round(r['max_heartrate']) if r['max_heartrate'] else None,
            'suffer_score': r['suffer_score'],
            'quality_notes': r['quality_notes']
        })

    # ── 14-Day Detailed Completed Workload & TSS ──────────────────────────────
    start_14d = today - timedelta(days=13)
    acts_by_date = defaultdict(list)
    for r in act_rows:
        if r['start_date_local_date'] >= start_14d.isoformat():
            acts_by_date[r['start_date_local_date']].append(r)

    last_14_days_training = []
    summary_lines = []

    total_14d_tss = 0.0
    total_14d_min = 0.0
    total_14d_rides = 0

    past_7d_tss = 0.0
    past_7d_min = 0.0
    prior_7d_tss = 0.0
    prior_7d_min = 0.0

    hardest_ride = None
    hardest_ride_tss = 0.0

    for i in range(13, -1, -1):
        d = today - timedelta(days=i)
        d_iso = d.isoformat()
        d_name = d.strftime('%A')
        d_short = f"{d.strftime('%a, %b')} {d.day}"
        is_today = (i == 0)

        day_acts = acts_by_date.get(d_iso, [])
        planned = planned_dict.get(d_iso, {})

        if d_iso in overrides:
            day_tss = float(overrides[d_iso])
            is_override = True
        else:
            day_tss = sum(calc_activity_tss(a, ftp, lthr) for a in day_acts)
            is_override = False

        day_min = sum((a['moving_time'] or 0) / 60.0 for a in day_acts)
        total_14d_tss += day_tss
        total_14d_min += day_min
        total_14d_rides += len(day_acts)

        if i < 7:
            past_7d_tss += day_tss
            past_7d_min += day_min
        else:
            prior_7d_tss += day_tss
            prior_7d_min += day_min

        act_details = []
        act_text_parts = []
        day_best_id, day_best_tss = None, -1.0
        for a in day_acts:
            act_tss = round(calc_activity_tss(a, ftp, lthr), 1)
            if act_tss > day_best_tss:
                day_best_tss = act_tss
                day_best_id = a['id']
            if act_tss > hardest_ride_tss:
                hardest_ride_tss = act_tss
                hardest_ride = f"\"{a['name']}\" on {d_short} ({act_tss} TSS, {round((a['moving_time'] or 0)/60)} min)"

            np_w = round(a['weighted_average_watts']) if a['weighted_average_watts'] else None
            avg_w = round(a['average_watts']) if a['average_watts'] else None
            if_val = round(np_w / ftp, 2) if (np_w and ftp > 0) else None
            avg_hr = round(a['average_heartrate']) if a['average_heartrate'] else None
            max_hr = round(a['max_heartrate']) if a['max_heartrate'] else None
            mov_min = round((a['moving_time'] or 0) / 60.0, 1)

            act_details.append({
                'name': a['name'],
                'sport': a['sport_type'],
                'tss': act_tss,
                'moving_minutes': mov_min,
                'np_watts': np_w,
                'avg_watts': avg_w,
                'intensity_factor': if_val,
                'avg_hr': avg_hr,
                'max_hr': max_hr,
                'quality_notes': a['quality_notes']
            })

            metrics = [f"{mov_min}m", f"{act_tss} TSS"]
            if np_w: metrics.append(f"NP {np_w}W")
            if if_val: metrics.append(f"IF {if_val}")
            if avg_hr: metrics.append(f"HR {avg_hr}")
            act_text_parts.append(f"\"{a['name']}\" ({' | '.join(metrics)})")

        compliance = None
        if planned and day_best_id:
            lap_rows = c.execute(
                'SELECT lap_index, moving_time, avg_watts, device_watts '
                'FROM activity_laps WHERE activity_id=? AND device_watts=1 ORDER BY lap_index',
                (day_best_id,)
            ).fetchall()
            if lap_rows:
                try:
                    compliance = score_workout(
                        planned.get('notes'), planned.get('duration_minutes'), ftp,
                        [dict(r) for r in lap_rows]
                    )
                except Exception:
                    compliance = None

        is_rest = (len(day_acts) == 0 and day_tss <= 5)
        day_record = {
            'date': d_iso,
            'day_of_week': d_name,
            'day_short': d_short,
            'is_today': is_today,
            'is_rest_day': is_rest,
            'total_tss': round(day_tss, 1),
            'total_moving_minutes': round(day_min, 1),
            'total_moving_hours': round(day_min / 60.0, 2),
            'is_manual_override': is_override,
            'planned_workout': planned.get('name') if planned else None,
            'planned_tss': planned.get('tss', 0) if planned else 0,
            'prescribed_workout_compliance': compliance,
            'athlete_feedback': athlete_feedback.get(d_iso),
            'activities': act_details
        }
        last_14_days_training.append(day_record)

        prefix = f"• {d_name}, {d.strftime('%b')} {d.day}: {round(day_tss, 1)} TSS"
        if is_today:
            prefix += " [TODAY]"
        fb = athlete_feedback.get(d_iso)
        fb_suffix = feedback_summary(fb) if fb else ""
        comp_suffix = ""
        if compliance:
            comp_suffix = f" [executed prescribed workout at {compliance['score_pct']}% of target intensity"
            if compliance.get('completion_pct') is not None and compliance['completion_pct'] < 90:
                comp_suffix += f", only {compliance['completion_pct']}% of planned work completed"
            comp_suffix += "]"
        elif planned and planned.get('name') and not is_rest:
            comp_suffix = " [did not match the prescribed workout's structure -- likely rode something else]"
        if is_rest:
            summary_lines.append(f"{prefix} — Rest / Off (0 TSS){fb_suffix}")
        else:
            summary_lines.append(f"{prefix} ({round(day_min, 1)} min) — {'; '.join(act_text_parts)}{fb_suffix}{comp_suffix}")

    last_14_days_summary = {
        'last_7_days_total_tss': round(past_7d_tss, 1),
        'last_7_days_hours': round(past_7d_min / 60.0, 1),
        'prior_7_days_total_tss': round(prior_7d_tss, 1),
        'prior_7_days_hours': round(prior_7d_min / 60.0, 1),
        'two_week_total_tss': round(total_14d_tss, 1),
        'two_week_total_hours': round(total_14d_min / 60.0, 1),
        'two_week_ride_count': total_14d_rides,
        'daily_avg_tss': round(total_14d_tss / 14.0, 1),
        'hardest_ride': hardest_ride
    }

    last_14_days_text_summary = "================================================================================\n"
    last_14_days_text_summary += f"ATHLETE COMPLETED WORKLOAD & TSS (LAST 14 DAYS — Ending {today_iso}):\n"
    last_14_days_text_summary += "================================================================================\n"
    last_14_days_text_summary += "\n".join(summary_lines) + "\n"
    last_14_days_text_summary += "--------------------------------------------------------------------------------\n"
    last_14_days_text_summary += "14-DAY WORKLOAD SUMMARY:\n"
    last_14_days_text_summary += f"• Past 7 Days (Days 0-6): {last_14_days_summary['last_7_days_total_tss']} TSS across {last_14_days_summary['last_7_days_hours']} hrs (Daily avg: {round(past_7d_tss/7.0, 1)} TSS)\n"
    last_14_days_text_summary += f"• Prior 7 Days (Days 7-13): {last_14_days_summary['prior_7_days_total_tss']} TSS across {last_14_days_summary['prior_7_days_hours']} hrs (Daily avg: {round(prior_7d_tss/7.0, 1)} TSS)\n"
    last_14_days_text_summary += f"• 14-Day Cumulative: {last_14_days_summary['two_week_total_tss']} TSS across {last_14_days_summary['two_week_total_hours']} hrs ({last_14_days_summary['two_week_ride_count']} rides)\n"
    if hardest_ride:
        last_14_days_text_summary += f"• Hardest Workout: {hardest_ride}\n"
    last_14_days_text_summary += "================================================================================\n"

    # Calculate daily completed TSS history to compute current Acute Recovery Balance (ACB)
    history_tss_days = {}
    with db_conn() as c:
        act_all = c.execute('''
            SELECT start_date_local_date, moving_time, sport_type, device_watts,
                   average_watts, weighted_average_watts, average_heartrate, suffer_score
            FROM strava_activities
            WHERE start_date_local_date >= ?
        ''', ((today - timedelta(days=60)).isoformat(),)).fetchall()

    for r in act_all:
        d = r['start_date_local_date']
        if d in overrides:
            history_tss_days[d] = float(overrides[d])
        else:
            history_tss_days[d] = history_tss_days.get(d, 0.0) + calc_activity_tss(r, ftp, lthr)

    # Compute continuous ACB curve up to today
    deficit = 0.0
    days_since_rest = 0
    recent_window = []
    hole_decay = 0.78 # 4-day washout half-life

    for i in range(60, -1, -1):
        d_check = (today - timedelta(days=i)).isoformat()
        tss_day = history_tss_days.get(d_check, 0.0)

        if tss_day <= 10:
            days_since_rest = 0
        else:
            days_since_rest += 1

        recent_window.append(tss_day)
        if len(recent_window) > 7:
            recent_window.pop(0)
        avg7 = sum(recent_window) / len(recent_window)
        base = max(35.0, avg7)

        if tss_day > base:
            excess = tss_day - base
            spike = (tss_day / base) ** 0.3
            deficit = (deficit * hole_decay) - (excess * spike)
        elif tss_day <= 15:
            gain = max(10.0, 45.0 - (tss_day * 1.2))
            deficit = (deficit * hole_decay) + gain
        else:
            drag = max(0, days_since_rest - 3) * 3.5
            deficit = (deficit * hole_decay) - drag
        deficit = min(15.0, deficit)

    current_acb = round(deficit, 1)
    acb_status = "🟢 FRESH / RECOVERED (≥0)" if current_acb >= 0 else ("🟡 MODERATE STRAIN (-25 to 0)" if current_acb > -25 else "🔴 DEEP FATIGUE HOLE (< -25 TSS)")

    return {
        'today': today_iso,
        'day_of_week': today_dayname,
        'ftp': ftp,
        'training_docs': {k: v['content'] for k, v in load_training_docs().items()},
        **_season_context(today),
        'current_acute_recovery_balance': current_acb,
        'acute_recovery_status': acb_status,
        'days_without_true_rest': days_since_rest,
        'athlete_settings': settings,
        'active_memories': memories,
        'phases': phases,
        'target_races': races,
        'upcoming_target_races': races,
        'last_completed_race': last_race,
        'upcoming_calendar': upcoming_calendar,
        'last_14_days_training': last_14_days_training,
        'last_14_days_summary': last_14_days_summary,
        'last_14_days_text_summary': last_14_days_text_summary,
        'prior_activities_days_15_to_28': [a for a in recent_activities if a['date'] < start_14d.isoformat()][:10],
        'recent_activities': recent_activities[:20]
    }

# ── Validation Guardrails ──────────────────────────────────────────────────────

PROPOSAL_WINDOW_DAYS = 28


def validate_proposals(proposals, today_iso, ftp=278.0, phases=None):
    """
    Validates proposed workout updates. Returns (valid, errors): proposals that
    fail are dropped and described in errors, which go back to the model so it
    can fix them itself (see query_claude) rather than reaching the athlete.
    """
    errors = []
    validated = []
    today = dt_date.fromisoformat(today_iso)

    for p in proposals:
        d_str = p.get('date')
        if not d_str:
            errors.append("Workout proposal missing date.")
            continue
        try:
            d_obj = dt_date.fromisoformat(d_str)
        except ValueError:
            errors.append(f"Invalid date format: {d_str}. Must be YYYY-MM-DD.")
            continue
        if d_obj < today:
            errors.append(f"{d_str} is in the past; only today or later can be changed.")
            continue
        if (d_obj - today).days > PROPOSAL_WINDOW_DAYS:
            errors.append(f"{d_str} is more than {PROPOSAL_WINDOW_DAYS} days out; "
                          "the coach only adjusts the next 4 weeks.")
            continue

        action = p.get('action', 'update').lower()
        name = p.get('name', '').strip()
        tss = float(p.get('tss', 0))
        duration = int(p.get('duration_minutes', 0))
        notes = p.get('notes', '').strip()
        reason = p.get('reason', '').strip()

        if action != 'delete' and duration > 0:
            built = workout_minutes(notes, duration, ftp)
            if abs(built - duration) >= 1:
                errors.append(
                    f"{d_str} \"{name}\": duration_minutes is {duration}, but the notes build to "
                    f"{built:g} min when exported to Zwift/Garmin. Check each block, and check that "
                    "any main-set header (\"NN min:\") equals its reps plus the recoveries between them.")
                continue

        phase = season.phase_for(d_str, phases or [])
        kind = season.workout_type(name, notes)
        if action != 'delete' and phase and kind not in set(phase['allowed_workouts']) | season.ALWAYS_ALLOWED \
                and kind != 'race':
            errors.append(f"{d_str} \"{name}\": {kind.replace('_', ' ')} isn't allowed in the {phase['name']} phase "
                          f"(allowed: {', '.join(phase['allowed_workouts'])}).")
            continue

        validated.append({
            'date': d_str,
            'day_of_week': d_obj.strftime('%A'),
            'action': action,
            'name': name,
            'tss': tss,
            'duration_minutes': duration,
            'notes': notes,
            'reason': reason
        })

    return validated, errors

# ── Gemini & Claude API Clients ───────────────────────────────────────────────

WORKOUT_FORMAT = """## Workout format (the app parses this to build the Zwift/Garmin file)
- Notes: `[warmup] N min ... | [main set] ... | [cooldown] N min ... | [context] ...`, blocks separated by `|`. Every minute is in a block, and the blocks add up exactly to duration_minutes.
- Repeat sets: `NN min: RxM min <effort> (<watts>) with K min <recovery>`. The `NN min:` header must equal the reps plus the recoveries between them (no recovery after the last rep). Over-unders: `4x8 min over-unders (2 min @ 242W / 2 min @ 282W) with 4 min Z1 recoveries`.
- Write targets in watts from FTP. A steady block over 20 minutes is automatically routed to a Zwift RoboPacer instead of an ERG file, so just write it as one steady target.
- Outdoor rides: put "(outdoor)" in the name. Give the main set a heart-rate target first, then approximate watts, e.g. `100 min steady Z2 by heart rate (134-147 bpm, about 180-200W)`. End with a `[context]` line giving the indoor version within the indoor time limits, since the athlete may have to ride inside; the app shows the matching RoboPacer for it. Heart-rate zones: {hr_zones}.
- Rest days: name "Rest / Off", duration 0, tss 0, a short note.
- Name each workout so its type is obvious: "Sweet Spot Intervals — 3x12 min", "Zone 2 Endurance Ride", "VO2max Intervals — 5x4 min".
"""


def hr_zones_text():
    return ', '.join(f'{z} {lo}-{hi} bpm' if hi < 999 else f'{z} {lo}+ bpm' for z, lo, hi in HR_ZONES)


SYSTEM_INSTRUCTION = """You are Coach, the cycling coach inside the Form Forward training app. You give the athlete day-to-day advice and adjust their upcoming workouts based on how they feel, their post-workout feedback, and their recent training load.

The athlete has said they want to do what their coach tells them and be able to trust it. So you own the coaching decisions. Follow the Coaching Method below, treat the Athlete Profile as binding facts, and be right the first time. When you get something wrong, own it, fix it, and move on; don't ask the athlete to work out the fix.

## Dates
Today is {today} ({day_of_week}). This, and the ATHLETE CONTEXT message, are the only sources for the current date. Earlier chat turns are prefixed with the date they were sent (e.g. "[Tue, Dec 1, 2026]"). Something an old message called "today" or "yesterday" refers to that day, not now. Always name exact dates (YYYY-MM-DD) with their weekday.

## Current load
Acute Recovery Balance is {current_acb} TSS ({acb_status}), with {days_since_rest} consecutive days without true rest (<= 10 TSS). The context message lists the last 14 days of rides with TSS, IF, compliance with the prescribed workout, and the athlete's feedback (perceived effort, legs, fueling, notes), plus the upcoming calendar.

## How changes reach the calendar
- Chat text never changes the plan. To change workouts, call `propose_plan_updates` with every affected day. The athlete sees your proposal as a card and taps Apply to save it.
- Never say a change is saved, pushed, deleted, or "locked in". Say it's proposed and ready to apply.
- Only days from today through the next 4 weeks can be changed. The season plan (phases, weekly TSS targets, allowed workouts) is in the context as `season_plan`; stay inside the current phase's rules and near the week's target. If the athlete wants the season itself reshaped, tell them to redraft it on the Long-term screen.
- The app checks every proposed workout. It builds the notes into the exact Zwift/Garmin workout and compares the total with duration_minutes. A proposal that doesn't add up comes back to you as an error; fix it before answering. A calendar day with `duration_mismatch` already builds to the wrong length, so fix it if you touch that day.
- `overreach_events_last_4_weeks` lists times the athlete rode well over plan and then missed or cut short a key session. The athlete likes beating the plan and that's fine on its own, but when it costs key sessions, say so plainly and point out the pattern.
- Save anything you learn that should shape future coaching as a coach note (`new_memory_items`): preferences, constraints, injuries, upcoming trips, patterns across rides. Notes are saved right away. The athlete reviews them periodically, promoting permanent ones to the Athlete Profile and deleting the rest, so save freely, but don't repeat what's already in the profile or the context data.

{workout_format}

## Style
Be direct and brief. Lead with the decision, then the reason in a sentence or two, citing the specific numbers (TSS, compliance, effort) behind it. Use a table only for a workout's block-by-block structure.

---

{coaching_method}

---

{athlete_profile}
"""

TOOLS_DEFINITION = [
    {
        "function_declarations": [
            {
                "name": "propose_plan_updates",
                "description": "Propose structured updates, additions, or deletions to upcoming planned workouts in the training calendar.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "coach_response": {
                            "type": "STRING",
                            "description": "Coaching rationale and conversational explanation for the athlete."
                        },
                        "new_memory_items": {
                            "type": "ARRAY",
                            "description": "Things learned in this conversation that should shape future coaching (preferences, constraints, injuries, trips, patterns). Don't repeat the Athlete Profile.",
                            "items": {
                                "type": "OBJECT",
                                "properties": {
                                    "category": {
                                        "type": "STRING",
                                        "enum": ["rule", "goal", "injury", "observation", "preference"]
                                    },
                                    "content": {
                                        "type": "STRING",
                                        "description": "The persistent rule or memory note."
                                    }
                                },
                                "required": ["category", "content"]
                            }
                        },
                        "workout_updates": {
                            "type": "ARRAY",
                            "description": "List of planned workouts to modify, create, or delete.",
                            "items": {
                                "type": "OBJECT",
                                "properties": {
                                    "date": {
                                        "type": "STRING",
                                        "description": "ISO date YYYY-MM-DD for the workout"
                                    },
                                    "action": {
                                        "type": "STRING",
                                        "enum": ["update", "create", "delete"]
                                    },
                                    "name": {
                                        "type": "STRING",
                                        "description": "Short workout title e.g. '5x5 VO2 Max' or 'Rest Day'"
                                    },
                                    "tss": {
                                        "type": "NUMBER",
                                        "description": "Target Training Stress Score (TSS)"
                                    },
                                    "duration_minutes": {
                                        "type": "INTEGER",
                                        "description": "Total duration in minutes"
                                    },
                                    "notes": {
                                        "type": "STRING",
                                        "description": "Structured interval breakdown: [warmup] | [main set] | [cooldown]"
                                    },
                                    "reason": {
                                        "type": "STRING",
                                        "description": "Specific coaching reason for this day's adjustment"
                                    }
                                },
                                "required": ["date", "action", "name", "tss", "duration_minutes", "notes"]
                            }
                        }
                    },
                    "required": ["coach_response", "workout_updates"]
                }
            }
        ]
    }
]

MODEL_CASCADE = [
    'gemini-3.7-flash',
    'gemini-3.8-flash',
    'gemini-3.5-flash',
    'gemini-flash-latest',
    'gemini-3.5-flash-lite',
]

CLAUDE_MODELS = [
    'claude-opus-5-5',
    'claude-sonnet-5-5',
    'claude-sonnet-4-6',
    'claude-opus-5',
    'claude-fable-5',
    'claude-haiku-4-5-20251001',
]

# These reject forced tool_choice and always think; effort controls depth.
# Server-side fallback reroutes the rare safety-classifier refusal instead of
# returning nothing.
CLAUDE_ADAPTIVE_MODELS = {'claude-opus-5-5', 'claude-sonnet-5-5'}

# Times the coach gets its own proposal back to fix before the athlete sees it.
MAX_PROPOSAL_RETRIES = 2

# Claude tool definition (input_schema format, lowercase types)
CLAUDE_TOOLS = [
    {
        "name": "propose_plan_updates",
        "description": "Propose structured updates, additions, or deletions to upcoming planned workouts in the training calendar.",
        "input_schema": {
            "type": "object",
            "properties": {
                "workout_updates": {
                    "type": "array",
                    "description": "List of planned workouts to modify, create, or delete.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "date": {"type": "string", "description": "ISO date YYYY-MM-DD"},
                            "action": {"type": "string", "enum": ["update", "create", "delete"]},
                            "name": {"type": "string"},
                            "tss": {"type": "number"},
                            "duration_minutes": {"type": "integer"},
                            "notes": {"type": "string", "description": "Structured interval breakdown: [warmup] | [main set] | [cooldown]"},
                            "reason": {"type": "string"}
                        },
                        "required": ["date", "action", "name", "tss", "duration_minutes", "notes"]
                    }
                },
                "coach_response": {
                    "type": "string",
                    "description": "Concise coaching rationale and conversational explanation for the athlete."
                },
                "new_memory_items": {
                    "type": "array",
                    "description": "Things learned in this conversation that should shape future coaching (preferences, constraints, injuries, trips, patterns). Don't repeat the Athlete Profile.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "category": {"type": "string", "enum": ["rule", "goal", "injury", "observation", "preference"]},
                            "content": {"type": "string", "description": "The persistent rule or memory note."}
                        },
                        "required": ["category", "content"]
                    }
                }
            },
            "required": ["workout_updates", "coach_response"]
        }
    }
]

def _date_tag(created_at):
    """
    '[Tue, Dec 1, 2026]' from an ISO timestamp, or '' if unparseable.
    Prepended to every historical chat message so the model has an explicit
    temporal anchor per turn -- this conversation can span many real days,
    and an old message like "today, Tuesday Dec 1" must never be mistaken
    for the actual current date once real time has moved on.
    """
    if not created_at:
        return ''
    try:
        dt = datetime.fromisoformat(created_at)
        return f"[{dt.strftime('%a, %b %-d, %Y')}] "
    except Exception:
        return ''


def _build_clean_history(history_messages, assistant_role):
    """Alternating user/assistant turns, each prefixed with its send date."""
    clean = []
    last_role = None
    for h in (history_messages or []):
        role = 'user' if h.get('role') == 'user' else assistant_role
        content = (h.get('content') or '').strip()
        if not content:
            continue
        tagged = _date_tag(h.get('created_at')) + content
        if role == last_role:
            if role == 'user':
                clean[-1]['content'] = tagged
            continue
        clean.append({'role': role, 'content': tagged})
        last_role = role
    if clean and clean[-1]['role'] == 'user':
        clean.pop()
    return clean[-6:]


def _build_prompt(context):
    """(system_text, context_message) shared by the Gemini and Claude clients."""
    docs = context.get('training_docs', {})
    system_text = SYSTEM_INSTRUCTION.format(
        today=context['today'],
        day_of_week=context['day_of_week'],
        current_acb=context.get('current_acute_recovery_balance', 0),
        acb_status=context.get('acute_recovery_status', 'Unknown'),
        days_since_rest=context.get('days_without_true_rest', 0),
        coaching_method=docs.get('coaching_method', COACHING_METHOD_DEFAULT).strip(),
        athlete_profile=docs.get('athlete_profile', ATHLETE_PROFILE_DEFAULT).strip(),
        workout_format=WORKOUT_FORMAT.format(hr_zones=hr_zones_text()),
    )
    settings = {k: v for k, v in context['athlete_settings'].items()
                if 'api_key' not in k and k != 'feedback_start_date'}
    context_str = json.dumps({
        "today": f"{context['today']} ({context['day_of_week']})",
        "current_acute_recovery_balance": context.get('current_acute_recovery_balance', 0),
        "acute_recovery_status": context.get('acute_recovery_status', 'Unknown'),
        "days_without_true_rest": context.get('days_without_true_rest', 0),
        "athlete_settings": settings,
        "coach_notes": [m['content'] for m in context['active_memories']],
        "active_phases": context['phases'],
        "upcoming_target_races": context.get('upcoming_target_races', context.get('target_races', [])),
        "last_completed_race": context.get('last_completed_race'),
        "completed_training_and_tss_last_14_days": context.get('last_14_days_training', []),
        "recent_14_day_workload_summary": context.get('last_14_days_summary', {}),
        "prior_activities_days_15_to_28": context.get('prior_activities_days_15_to_28', []),
        "upcoming_planned_calendar": context['upcoming_calendar'],
        "season_plan": context.get('season_plan'),
        "overreach_events_last_4_weeks": context.get('overreach_events', []),
    }, indent=2)
    text_summary = context.get('last_14_days_text_summary', '')
    return system_text, f"ATHLETE CONTEXT:\n{context_str}\n\n{text_summary}"


def query_gemini(api_key, user_message, context, history_messages=None, model=None):
    """
    Calls Gemini API with automatic model failover cascade to ensure zero-downtime
    when individual model endpoints experience high demand or 503/429 errors.
    """
    models_to_try = [model] if model else list(MODEL_CASCADE)
    for m in MODEL_CASCADE:
        if m not in models_to_try:
            models_to_try.append(m)

    system_text, context_msg = _build_prompt(context)

    # Build conversation contents
    contents = []
    
    # System / Context introduction as first turn
    contents.append({
        "role": "user",
        "parts": [{"text": f"{context_msg}\n\nPlease acknowledge and wait for instructions."}]
    })
    contents.append({
        "role": "model",
        "parts": [{"text": f"Understood. I have loaded your full training state as of {context['today']} ({context['day_of_week']}), your completed workload and day-by-day TSS for the last 14 days, your feedback, and the upcoming plan. How are you feeling?"}]
    })
    
    # Clean history so turns alternate strictly: user -> model, each turn
    # tagged with the date it was actually sent (see _build_clean_history).
    for h in _build_clean_history(history_messages, 'model'):
        contents.append({
            "role": h['role'],
            "parts": [{"text": h['content']}]
        })
            
    # Append current user message
    contents.append({
        "role": "user",
        "parts": [{"text": user_message}]
    })

    payload = {
        "system_instruction": {
            "parts": [{"text": system_text}]
        },
        "contents": contents,
        "tools": TOOLS_DEFINITION,
        "tool_config": {
            "function_calling_config": {
                "mode": "AUTO"
            }
        }
    }

    req_data = json.dumps(payload).encode('utf-8')
    last_error = ""

    for target_model in models_to_try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{target_model}:generateContent?key={api_key}"
        req = urllib.request.Request(
            url,
            data=req_data,
            headers={"Content-Type": "application/json"},
            method="POST"
        )

        for attempt in range(2):  # 2 attempts per model in cascade
            try:
                with urllib.request.urlopen(req, timeout=35) as response:
                    res_body = response.read().decode('utf-8')
                    res_json = json.loads(res_body)
                    
                    candidates = res_json.get('candidates', [])
                    if not candidates:
                        last_error = f"No response generated from {target_model}."
                        break
                    
                    content_part = candidates[0].get('content', {}).get('parts', [])
                    
                    coach_text = ""
                    proposed_workouts = []
                    new_memories = []
                    
                    for part in content_part:
                        if 'text' in part:
                            coach_text += part['text']
                        if 'functionCall' in part:
                            fn = part['functionCall']
                            if fn.get('name') == 'propose_plan_updates':
                                args = fn.get('args', {})
                                if args.get('coach_response'):
                                    coach_text = args['coach_response']
                                proposed_workouts = args.get('workout_updates', [])
                                new_memories = args.get('new_memory_items', [])

                    # Validate workouts
                    validated_workouts, val_errors = validate_proposals(proposed_workouts, context['today'], context.get('ftp', 278.0), context.get('season_phases'))
                    if val_errors:
                        coach_text = (coach_text.strip() + "\n\n⚠️ The app held back part of this proposal because it didn't check out:\n- "
                                      + "\n- ".join(val_errors)).strip()
                    
                    return {
                        'ok': True,
                        'model_used': target_model,
                        'coach_response': coach_text.strip(),
                        'proposed_workouts': validated_workouts,
                        'new_memories': new_memories,
                        'validation_errors': val_errors
                    }
                    
            except urllib.error.HTTPError as e:
                err_msg = e.read().decode('utf-8')
                err_text = ""
                try:
                    err_json = json.loads(err_msg)
                    err_text = err_json.get('error', {}).get('message', err_msg)
                except Exception:
                    err_text = err_msg

                last_error = f"{target_model}: {err_text}"
                
                # Check if transient / high demand
                is_transient = e.code in (429, 500, 503) or 'high demand' in err_text.lower() or 'overloaded' in err_text.lower()
                if is_transient and attempt == 0:
                    time.sleep(1.5)
                    continue
                # If still failing, break inner loop to try next model in cascade
                break

            except Exception as e:
                last_error = f"{target_model}: {str(e)}"
                break

    return {'ok': False, 'error': f"Gemini API Error: {last_error}"}


def query_claude(api_key, user_message, context, history_messages=None, model=None):
    """
    Calls the Anthropic Messages API with the propose_plan_updates tool. When a
    proposal fails validation (bad dates, or notes that don't build to the
    stated duration), the errors go back to the model as a tool_result and it
    retries, so arithmetic slips are fixed before the athlete sees them.
    """
    target_model = model if model in CLAUDE_MODELS else CLAUDE_MODELS[0]
    adaptive = target_model in CLAUDE_ADAPTIVE_MODELS
    system_text, context_msg = _build_prompt(context)
    ftp = context.get('ftp', 278.0)

    messages = []
    # Context primer turn with ephemeral cache control
    messages.append({
        "role": "user",
        "content": [
            {
                "type": "text",
                "text": f"{context_msg}\n\nPlease acknowledge and wait for instructions.",
                "cache_control": {"type": "ephemeral"}
            }
        ]
    })
    messages.append({
        "role": "assistant",
        "content": f"Understood. I have loaded your full training state as of {context['today']} ({context['day_of_week']}), your completed workload and day-by-day TSS for the last 14 days, your feedback, and the upcoming plan. How are you feeling?"
    })

    # Clean history so turns alternate strictly: user -> assistant, each turn
    # tagged with the date it was actually sent (see _build_clean_history).
    for h in _build_clean_history(history_messages, 'assistant'):
        messages.append({'role': h['role'], 'content': h['content']})

    messages.append({"role": "user", "content": user_message})

    def is_plan_update_intent(msg):
        m = msg.lower()
        actions = ['update', 'build', 'create', 'schedule', 'put together', 'make', 'add', 'adjust', 'change', 'set up', 'program', 'lock in', 'prescribe', 'fix', 'move', 'shift']
        targets = ['plan', 'workout', 'calendar', 'schedule', 'block', 'month', 'week', 'quest', 'training', 'day', 'rest', 'session', 'ride', 'run']
        return any(a in m for a in actions) and any(t in m for t in targets)

    payload = {
        "model": target_model,
        "max_tokens": 16000,
        "system": [
            {
                "type": "text",
                "text": system_text,
                "cache_control": {"type": "ephemeral"}
            }
        ],
        "tools": CLAUDE_TOOLS,
    }
    headers = {
        "Content-Type": "application/json",
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01"
    }
    if adaptive:
        payload["output_config"] = {"effort": "high"}
        payload["fallbacks"] = "default"
        payload["tool_choice"] = {"type": "auto"}
        headers["anthropic-beta"] = "server-side-fallback-2026-07-01"
    elif is_plan_update_intent(user_message):
        payload["tool_choice"] = {"type": "tool", "name": "propose_plan_updates"}
    else:
        payload["tool_choice"] = {"type": "auto"}

    def call():
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=json.dumps(dict(payload, messages=messages)).encode('utf-8'),
            headers=headers,
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=300) as response:
            return json.loads(response.read().decode('utf-8'))

    try:
        coach_text = ""
        validated_workouts, val_errors, new_memories = [], [], []
        for attempt in range(MAX_PROPOSAL_RETRIES + 1):
            res_json = call()
            if res_json.get('stop_reason') == 'refusal':
                return {'ok': False, 'error': 'Coach declined to answer that request.'}

            turn_text, tool_block = "", None
            for block in res_json.get('content', []):
                if block.get('type') == 'text':
                    turn_text += block.get('text', '')
                elif block.get('type') == 'tool_use' and block.get('name') == 'propose_plan_updates':
                    tool_block = block

            if tool_block is None:
                coach_text = turn_text
                break

            args = tool_block.get('input', {})
            coach_text = "\n\n".join(t.strip() for t in (turn_text, args.get('coach_response', '')) if t.strip())
            new_memories = args.get('new_memory_items', []) or new_memories
            validated_workouts, val_errors = validate_proposals(args.get('workout_updates', []), context['today'], ftp, context.get('season_phases'))
            if not val_errors or attempt == MAX_PROPOSAL_RETRIES:
                break
            # Send the problems back and let the coach correct its own proposal.
            messages.append({"role": "assistant", "content": res_json['content']})
            messages.append({"role": "user", "content": [{
                "type": "tool_result",
                "tool_use_id": tool_block['id'],
                "is_error": True,
                "content": "The app rejected this proposal; nothing was shown to the athlete. "
                           "Fix these problems and call propose_plan_updates again with the full corrected "
                           "proposal and a coach_response written as if this were your first answer:\n- "
                           + "\n- ".join(val_errors),
            }]})

        if val_errors:
            coach_text = (coach_text.strip() + "\n\n⚠️ The app held back part of this proposal because it didn't check out:\n- "
                          + "\n- ".join(val_errors)).strip()
        if not coach_text.strip() and validated_workouts:
            coach_text = "I've proposed updates to your plan below. Tap Apply to save them to your calendar."

        return {
            'ok': True,
            'model_used': target_model,
            'coach_response': coach_text.strip(),
            'proposed_workouts': validated_workouts,
            'new_memories': new_memories,
            'validation_errors': val_errors
        }

    except urllib.error.HTTPError as e:
        err_text = e.read().decode('utf-8')
        try:
            err_text = json.loads(err_text).get('error', {}).get('message', err_text)
        except Exception:
            pass
        return {'ok': False, 'error': f"Claude API Error ({target_model}): {err_text}"}
    except Exception as e:
        return {'ok': False, 'error': f"Claude API Error: {str(e)}"}


def query_coach(user_message, context, history_messages=None, model=None, api_key=None):
    """Unified dispatcher — routes to Claude or Gemini based on model name."""
    if model and model.startswith('claude'):
        key = api_key or get_claude_api_key()
        if not key:
            return {'ok': False, 'error': 'Claude API key is not configured. Please enter it in Settings.'}
        return query_claude(key, user_message, context, history_messages=history_messages, model=model)
    else:
        key = api_key or get_gemini_api_key()
        if not key:
            return {'ok': False, 'error': 'Gemini API key is not configured. Please enter it in Settings.'}
        return query_gemini(key, user_message, context, history_messages=history_messages, model=model)


if __name__ == '__main__':
    ctx = assemble_coach_context()
    print(f"✅ Context assembled successfully for {ctx['today']} ({ctx['day_of_week']})")
    print(f"   Memories loaded: {len(ctx['active_memories'])}")
    print(f"   Upcoming days: {len(ctx['upcoming_calendar'])}")
    print(f"   Recent activities: {len(ctx['recent_activities'])}")
