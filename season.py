#!/usr/bin/env python3
"""
Season plan storage and rule checks (no LLM in here; see season_planner.py).

A season is built backward from the athlete's important dates:

  season_events  -- races (A/B/C priority), trips and other dates the athlete
                    enters on the Long-term screen.
  season_plan    -- one row (id=1): draft or active, the coach's summary, and
                    a fingerprint of the events it was drafted from so the UI
                    can tell when dates changed since.
  season_phases  -- macro-phases (Base, Build...) with their rules: weekly TSS
                    range, allowed workout types, weekly pattern.
  season_weeks   -- one row per Monday: target TSS, kind (normal/easy/taper/
                    race/away), focus, and when its workouts were generated.

Specific workouts still live in the `workouts` table. Only the current week
plus GRID_WEEKS_AHEAD are ever generated; a new week is added as each one ends.
"""
import hashlib
import json
import re
from datetime import date as dt_date, datetime, timedelta

from workout_profile import parse_workout_segments

GRID_WEEKS_AHEAD = 3          # plus the current week = 4 weeks of workouts
EVENT_KINDS = ('race', 'away', 'other')
RACE_PRIORITIES = ('A', 'B', 'C')
WEEK_KINDS = ('normal', 'easy', 'taper', 'race', 'away')

# Workout vocabulary shared by phase rules, the validators and the UI colors.
WORKOUT_TYPES = ('z2', 'recovery', 'tempo', 'sweet_spot', 'threshold', 'over_under',
                 'vo2max', 'anaerobic', 'race_sim', 'openers', 'ftp_test', 'race', 'run')
HIGH_INTENSITY = {'threshold', 'over_under', 'vo2max', 'anaerobic', 'race_sim', 'ftp_test', 'race'}
QUALITY = HIGH_INTENSITY | {'sweet_spot', 'tempo'}
ALWAYS_ALLOWED = {'rest', 'z2', 'recovery'}
# A generated week may land within ±5% of its target: tighter than one week's
# ramp step (~7%), so planned load can't flatten the season's progression.
WEEK_TSS_TOLERANCE = 0.05


def init_season_db(c):
    c.execute('''CREATE TABLE IF NOT EXISTS season_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL,
        name TEXT NOT NULL,
        start_date TEXT NOT NULL,
        end_date TEXT,
        priority TEXT,
        notes TEXT DEFAULT ""
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS season_plan (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        status TEXT NOT NULL,
        summary TEXT DEFAULT "",
        events_hash TEXT,
        created_at TEXT NOT NULL,
        activated_at TEXT
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS season_phases (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        start_date TEXT NOT NULL,
        end_date TEXT NOT NULL,
        purpose TEXT DEFAULT "",
        weekly_tss_min REAL,
        weekly_tss_max REAL,
        allowed_workouts TEXT DEFAULT "[]",
        weekly_pattern TEXT DEFAULT "[]",
        notes TEXT DEFAULT ""
    )''')
    # Date-conflict flags: the coach's review of the dates (cached per events
    # fingerprint, so it only reruns when the dates change) and the flags the
    # athlete chose to keep as is.
    c.execute('''CREATE TABLE IF NOT EXISTS season_review (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        events_hash TEXT NOT NULL,
        flags TEXT NOT NULL DEFAULT "[]",
        reviewed_at TEXT NOT NULL
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS season_flags_kept (
        key TEXT PRIMARY KEY,
        kept_at TEXT NOT NULL
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS season_weeks (
        week_start TEXT PRIMARY KEY,
        phase TEXT NOT NULL,
        target_tss REAL NOT NULL,
        kind TEXT NOT NULL DEFAULT "normal",
        focus TEXT DEFAULT "",
        generated_at TEXT,
        generation_note TEXT DEFAULT ""
    )''')


def monday(d):
    d = d if isinstance(d, dt_date) else dt_date.fromisoformat(d)
    return d - timedelta(days=d.weekday())


def load_events(c):
    return [dict(r) for r in c.execute(
        'SELECT id, kind, name, start_date, end_date, priority, notes FROM season_events ORDER BY start_date')]


def events_hash(events):
    key = json.dumps([[e['kind'], e['name'], e['start_date'], e['end_date'], e['priority']] for e in events])
    return hashlib.sha1(key.encode()).hexdigest()[:12]


def a_race(events, today=None):
    today = (today or dt_date.today()).isoformat()
    races = [e for e in events if e['kind'] == 'race' and e['priority'] == 'A' and e['start_date'] >= today]
    return min(races, key=lambda e: e['start_date']) if races else None


# ── Date conflicts ────────────────────────────────────────────────────────────
B_RACE_TAPER_DAYS = 14     # a B race this close before an A race eats its taper
A_RACE_FINAL_DAYS = 21     # trips this close before an A race cost race-specific work
A_RACES_MIN_GAP_DAYS = 56  # two A races closer than this can't both get a build + peak


def _days(a, b):
    return (dt_date.fromisoformat(b) - dt_date.fromisoformat(a)).days


def _span(days):
    if days < 14:
        return f"{days} day{'s' if days != 1 else ''}"
    return f"{days // 7} weeks"


def _flag_key(rule, involved):
    raw = json.dumps([rule] + [[e['id'], e['start_date'], e['end_date'], e['priority']] for e in involved])
    return f"{rule}:{hashlib.sha1(raw.encode()).hexdigest()[:10]}"


def rule_flags(events, today=None):
    """
    Clear-cut date conflicts, checked instantly as dates are entered. Each flag:
    {key, source, message, event_ids, fixes: [{label, action, event_id, priority?}]}.
    The key covers the events' dates and priorities, so editing them retires
    any earlier "keep as is".
    """
    today = (today or dt_date.today()).isoformat()
    future = [e for e in events if (e['end_date'] or e['start_date']) >= today]
    races = [e for e in future if e['kind'] == 'race']
    a_races = sorted((e for e in races if e['priority'] == 'A'), key=lambda e: e['start_date'])
    flags = []

    def add(rule, involved, message, fixes=()):
        flags.append({'key': _flag_key(rule, involved), 'source': 'rules', 'message': message,
                      'event_ids': [e['id'] for e in involved], 'fixes': list(fixes)})

    for a in a_races:
        for b in races:
            gap = _days(b['start_date'], a['start_date'])
            if b['priority'] == 'B' and 0 < gap <= B_RACE_TAPER_DAYS:
                add('b_before_a', [b, a],
                    f"{b['name']} (B) is {gap} days before {a['name']}, your A race. Tapering for both doesn't fit, "
                    f"so it would cut into {a['name']}'s taper.",
                    [{'label': f"Make {b['name']} a C race", 'action': 'set_priority', 'event_id': b['id'], 'priority': 'C'},
                     {'label': f"Remove {b['name']}", 'action': 'delete', 'event_id': b['id']}])
        window_start = (dt_date.fromisoformat(a['start_date']) - timedelta(days=A_RACE_FINAL_DAYS)).isoformat()
        for t in (e for e in future if e['kind'] == 'away'):
            if t['start_date'] < a['start_date'] and (t['end_date'] or t['start_date']) >= window_start:
                add('away_before_a', [t, a],
                    f"{t['name']} falls in the last 3 weeks before {a['name']}, when the plan sharpens and tapers. "
                    "The coach can plan around it, but you'll lose race-specific work.")
    for x, y in zip(a_races, a_races[1:]):
        gap = _days(x['start_date'], y['start_date'])
        if gap < A_RACES_MIN_GAP_DAYS:
            add('a_races_close', [x, y],
                f"Your A races {x['name']} and {y['name']} are {_span(gap)} apart, too close to build and peak "
                "for both. Pick one as the A race.",
                [{'label': f"Make {x['name']} a B race", 'action': 'set_priority', 'event_id': x['id'], 'priority': 'B'},
                 {'label': f"Make {y['name']} a B race", 'action': 'set_priority', 'event_id': y['id'], 'priority': 'B'}])
    for r in races:
        for t in (e for e in future if e['kind'] == 'away'):
            if t['start_date'] <= r['start_date'] <= (t['end_date'] or t['start_date']):
                add('race_while_away', [r, t], f"{r['name']} is during {t['name']}, when you're away. Is one of the dates wrong?")
    return flags


def load_flags(c, events, today=None):
    """Rule flags plus the coach's review (if it was done on these exact dates), each marked kept or not."""
    flags = rule_flags(events, today)
    review = c.execute('SELECT events_hash, flags FROM season_review WHERE id=1').fetchone()
    if review and review['events_hash'] == events_hash(events):
        flags += json.loads(review['flags'])
    kept = {r['key'] for r in c.execute('SELECT key FROM season_flags_kept')}
    for f in flags:
        f['kept'] = f['key'] in kept
    return flags


def coach_review_current(c, events):
    review = c.execute('SELECT events_hash FROM season_review WHERE id=1').fetchone()
    return bool(review and review['events_hash'] == events_hash(events))


def save_review(c, events, coach_flags):
    ids = {e['id'] for e in events}
    clean = []
    for f in coach_flags:
        fixes = []
        for fx in f.get('fixes') or []:
            if fx.get('event_id') in ids and (fx.get('action') == 'delete' or
                                             (fx.get('action') == 'set_priority' and fx.get('priority') in RACE_PRIORITIES)):
                fixes.append({k: fx[k] for k in ('label', 'action', 'event_id', 'priority') if k in fx})
        msg = (f.get('message') or '').strip()
        if msg:
            clean.append({'key': 'coach:' + hashlib.sha1((msg + events_hash(events)).encode()).hexdigest()[:10],
                          'source': 'coach', 'message': msg,
                          'event_ids': [i for i in f.get('event_ids') or [] if i in ids], 'fixes': fixes})
    c.execute('INSERT OR REPLACE INTO season_review (id, events_hash, flags, reviewed_at) VALUES (1, ?, ?, ?)',
              (events_hash(events), json.dumps(clean), datetime.now().isoformat(timespec='seconds')))
    return clean


def apply_fix(c, fix):
    if fix['action'] == 'set_priority':
        c.execute('UPDATE season_events SET priority=? WHERE id=? AND kind="race"', (fix['priority'], fix['event_id']))
    elif fix['action'] == 'delete':
        c.execute('DELETE FROM season_events WHERE id=?', (fix['event_id'],))


def load_season(c):
    """Everything the Long-term screen and the planners need."""
    events = load_events(c)
    plan = c.execute('SELECT status, summary, events_hash, created_at, activated_at FROM season_plan WHERE id=1').fetchone()
    phases = []
    for r in c.execute('SELECT * FROM season_phases ORDER BY start_date'):
        p = dict(r)
        p['allowed_workouts'] = json.loads(p['allowed_workouts'] or '[]')
        p['weekly_pattern'] = json.loads(p['weekly_pattern'] or '[]')
        phases.append(p)
    weeks = [dict(r) for r in c.execute('SELECT * FROM season_weeks ORDER BY week_start')]
    plan = dict(plan) if plan else None
    if plan:
        plan['dates_changed'] = plan['events_hash'] != events_hash(events)
    return {'plan': plan, 'events': events, 'phases': phases, 'weeks': weeks,
            'flags': load_flags(c, events), 'review_current': coach_review_current(c, events)}


def phase_for(date_iso, phases):
    return next((p for p in phases if p['start_date'] <= date_iso <= p['end_date']), None)


def away_dates(events):
    """Every date covered by an 'away' event (no riding)."""
    out = set()
    for e in events:
        if e['kind'] != 'away':
            continue
        d, end = dt_date.fromisoformat(e['start_date']), dt_date.fromisoformat(e['end_date'] or e['start_date'])
        while d <= end:
            out.add(d.isoformat())
            d += timedelta(days=1)
    return out


def workout_type(name, notes=''):
    """Classify a workout into the WORKOUT_TYPES vocabulary, or 'rest'."""
    n = (name or '').lower()
    main = next((p for p in (notes or '').lower().split('|') if '[main' in p), '')
    for text in (n, main):
        if re.search(r'\b(rest|off)\b', text) and text is n:
            return 'rest'
        if '🏁' in text or re.search(r'\brace\b(?! sim)', text):
            return 'race'
        if 'race sim' in text:
            return 'race_sim'
        if 'ftp test' in text or 'ramp test' in text:
            return 'ftp_test'
        if 'vo2' in text:
            return 'vo2max'
        if re.search(r'over[- /]?unders?', text):
            return 'over_under'
        if 'threshold' in text:
            return 'threshold'
        if 'sweet spot' in text or 'sweetspot' in text:
            return 'sweet_spot'
        if 'tempo' in text:
            return 'tempo'
        if 'opener' in text:
            return 'openers'
        if 'sprint' in text or 'anaerobic' in text:
            return 'anaerobic'
        # Zone shorthand in names like "2x15 Z4"
        zone = re.search(r'\bz([3-7])\b', text)
        if zone:
            return {'3': 'tempo', '4': 'threshold'}.get(zone.group(1), 'vo2max')
        if re.search(r'\brun\b', text):
            return 'run'
        if 'recovery' in text or 'flush' in text:
            return 'recovery'
    return 'z2'


def built_minutes(notes, duration):
    segs = parse_workout_segments(notes or '', duration or 60, 278)
    return round(sum(s['duration_sec'] for s in segs) / 60, 1)


def check_week(days, week, phase, events, prev_day=None, first_date=None, target=None):
    """
    Rule check for one generated week (Mon-Sun, or first_date-Sun when the
    week is already under way). Returns a list of problems; empty means the
    week can go straight onto the calendar. `prev_day` is the workout the day
    before, for the back-to-back check; `target` overrides the week's TSS
    target (the remainder, for a partial week).
    """
    errors = []
    start = dt_date.fromisoformat(first_date or week['week_start'])
    sunday = dt_date.fromisoformat(week['week_start']) + timedelta(days=6)
    expected = [(start + timedelta(days=i)).isoformat() for i in range((sunday - start).days + 1)]
    got = [d.get('date') for d in days]
    if got != expected:
        return [f"Give exactly {len(expected)} days in order, {expected[0]} through {expected[-1]}."]

    allowed = set(phase['allowed_workouts']) | ALWAYS_ALLOWED if phase else set(WORKOUT_TYPES) | {'rest'}
    away = away_dates(events)
    races = {e['start_date']: e for e in events if e['kind'] == 'race'}
    prev_type = workout_type(prev_day['name'], prev_day.get('notes')) if prev_day else None
    quality = 0
    total = 0.0
    for d in days:
        t = workout_type(d.get('name'), d.get('notes'))
        dur = int(d.get('duration_minutes') or 0)
        total += float(d.get('tss') or 0)
        if d['date'] in away and t != 'rest':
            errors.append(f"{d['date']}: the athlete is away (no riding); make it a rest day.")
        if t == 'race' and d['date'] not in races:
            errors.append(f"{d['date']}: '{d.get('name')}' looks like a race, but no race is on that date.")
        if t not in allowed and not (t == 'race' and d['date'] in races):
            errors.append(f"{d['date']}: {t.replace('_', ' ')} isn't allowed in the {phase['name']} phase "
                          f"(allowed: {', '.join(sorted(allowed - {'rest'}))}).")
        if t in QUALITY:
            quality += 1
        if t in HIGH_INTENSITY and prev_type in HIGH_INTENSITY:
            errors.append(f"{d['date']}: two high-intensity days back to back.")
        if t != 'rest' and dur > 0 and abs(built_minutes(d.get('notes'), dur) - dur) >= 1:
            errors.append(f"{d['date']}: duration_minutes is {dur}, but the notes build to "
                          f"{built_minutes(d.get('notes'), dur):g} min in Zwift/Garmin.")
        prev_type = t
    if quality > 3:
        errors.append(f"{quality} quality days this week; the most is 3.")
    target = float(week['target_tss'] if target is None else target)
    tol = max(10.0, target * WEEK_TSS_TOLERANCE)
    if abs(total - target) > tol:
        errors.append(f"The week totals {total:.0f} TSS; the target is {target:.0f} (±{tol:.0f}).")
    return errors


def check_season(draft, events, start_date):
    """Shape checks for a drafted season. Returns a list of problems."""
    errors = []
    race = a_race(events, dt_date.fromisoformat(start_date))
    phases = draft.get('phases') or []
    weeks = draft.get('weeks') or []
    if not phases:
        return ['No phases were given.']
    try:
        phases = sorted(phases, key=lambda p: p['start_date'])
        if phases[0]['start_date'] > start_date:
            errors.append(f"The first phase must start on or before {start_date}.")
        for a, b in zip(phases, phases[1:]):
            gap = (dt_date.fromisoformat(b['start_date']) - dt_date.fromisoformat(a['end_date'])).days
            if gap != 1:
                errors.append(f"'{a['name']}' ends {a['end_date']} but '{b['name']}' starts {b['start_date']}; "
                              "phases must be back to back with no gaps or overlaps.")
        if race and phases[-1]['end_date'] < race['start_date']:
            errors.append(f"The phases end {phases[-1]['end_date']}, before the A race on {race['start_date']}.")
        for p in phases:
            bad = [w for w in p.get('allowed_workouts', []) if w not in WORKOUT_TYPES]
            if bad:
                errors.append(f"'{p['name']}' lists unknown workout types {bad}; use only {list(WORKOUT_TYPES)}.")
            if len(p.get('weekly_pattern', [])) != 7:
                errors.append(f"'{p['name']}' needs a weekly_pattern of exactly 7 days, Monday first.")
            if not (0 < float(p.get('weekly_tss_min', 0)) <= float(p.get('weekly_tss_max', 0))):
                errors.append(f"'{p['name']}' needs 0 < weekly_tss_min <= weekly_tss_max.")
    except (KeyError, ValueError, TypeError) as e:
        return [f'A phase is missing a field or has a bad date ({e}).']

    end = race['start_date'] if race else phases[-1]['end_date']
    expected = []
    w = monday(start_date)
    while w.isoformat() <= end:
        expected.append(w.isoformat())
        w += timedelta(days=7)
    got = sorted(wk.get('week_start') for wk in weeks)
    if got != expected:
        missing = sorted(set(expected) - set(got))
        extra = sorted(set(got) - set(expected))
        errors.append("Give one week per Monday from "
                      f"{expected[0]} through {expected[-1]}." +
                      (f" Missing: {missing}." if missing else '') + (f" Not expected: {extra}." if extra else ''))
    names = {p['name'] for p in phases}
    for wk in weeks:
        if wk.get('phase') not in names:
            errors.append(f"Week {wk.get('week_start')}: phase '{wk.get('phase')}' isn't one of the phases.")
        if wk.get('kind') not in WEEK_KINDS:
            errors.append(f"Week {wk.get('week_start')}: kind must be one of {list(WEEK_KINDS)}.")
        if float(wk.get('target_tss') or 0) < 0:
            errors.append(f"Week {wk.get('week_start')}: target_tss can't be negative.")
    return errors


def save_draft(c, draft, events):
    """Replace the season with a new draft (not yet active)."""
    c.execute('DELETE FROM season_phases')
    c.execute('DELETE FROM season_weeks')
    for p in sorted(draft['phases'], key=lambda p: p['start_date']):
        c.execute('INSERT INTO season_phases (name, start_date, end_date, purpose, weekly_tss_min, weekly_tss_max, '
                  'allowed_workouts, weekly_pattern, notes) VALUES (?,?,?,?,?,?,?,?,?)',
                  (p['name'], p['start_date'], p['end_date'], p.get('purpose', ''), float(p['weekly_tss_min']),
                   float(p['weekly_tss_max']), json.dumps(p.get('allowed_workouts', [])),
                   json.dumps(p.get('weekly_pattern', [])), p.get('notes', '')))
    for w in draft['weeks']:
        c.execute('INSERT INTO season_weeks (week_start, phase, target_tss, kind, focus) VALUES (?,?,?,?,?)',
                  (w['week_start'], w['phase'], float(w['target_tss']), w['kind'], w.get('focus', '')))
    c.execute('INSERT OR REPLACE INTO season_plan (id, status, summary, events_hash, created_at, activated_at) '
              'VALUES (1, "draft", ?, ?, ?, NULL)',
              (draft.get('summary', ''), events_hash(events), datetime.now().isoformat(timespec='seconds')))


def activate(c, today=None):
    """
    Make the draft the active season: clear planned workouts from next Monday
    on (they get generated week by week from here), and mirror the phases into
    the legacy `phases` table that the coach context and /today page read.
    Returns the first week start that will be generated.
    """
    today = today or dt_date.today()
    first = (monday(today) + timedelta(days=7)).isoformat()
    c.execute('DELETE FROM workouts WHERE date >= ?', (first,))
    c.execute('UPDATE season_weeks SET generated_at = NULL, generation_note = ""')
    c.execute('UPDATE season_plan SET status = "active", activated_at = ? WHERE id = 1',
              (datetime.now().isoformat(timespec='seconds'),))
    c.execute('DELETE FROM phases')
    for r in c.execute('SELECT name, start_date, end_date FROM season_phases').fetchall():
        c.execute('INSERT INTO phases (start_date, end_date, name) VALUES (?,?,?)',
                  (r['start_date'], r['end_date'], r['name']))
    return first


def weeks_to_generate(season, today=None, planned_dates=frozenset()):
    """
    Week starts in the grid window that still need workouts, oldest first:
    the next GRID_WEEKS_AHEAD weeks, plus the rest of the current week when
    none of its remaining days has a workout (e.g. right after activating).
    """
    if not season['plan'] or season['plan']['status'] != 'active':
        return []
    today = today or dt_date.today()
    this_week = monday(today)
    window = {(this_week + timedelta(days=7 * i)).isoformat() for i in range(1, GRID_WEEKS_AHEAD + 1)}
    rest_of_week = {(today + timedelta(days=i)).isoformat() for i in range(7 - today.weekday())}
    if not rest_of_week & set(planned_dates):
        window.add(this_week.isoformat())
    return [w['week_start'] for w in season['weeks'] if w['week_start'] in window and not w['generated_at']]
