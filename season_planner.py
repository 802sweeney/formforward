#!/usr/bin/env python3
"""
LLM side of the season plan (storage and rule checks are in season.py).

Two jobs, both run in a background thread because each takes a minute or
more and server.py is single-threaded:

  draft   -- the coach works backward from the A race and proposes phases plus
             a target for every week (propose_season_plan). Saved as a draft;
             the athlete activates it from the Long-term screen.
  weeks   -- for each week in the 4-week grid that has no workouts yet, the
             coach writes 7 days (propose_week). Weeks that pass
             season.check_week go straight onto the calendar, no approval.

Like the day-to-day coach, rejected proposals go back to the model as an
is_error tool_result so it fixes them itself before anything is saved.
"""
import json
import threading
import time
import urllib.error
import urllib.request
from datetime import date as dt_date, datetime, timedelta

import coach_engine as ce
import season
from workout_profile import parse_workout_segments

MAX_ATTEMPTS = 3
DEFAULT_MODEL = 'claude-opus-5-5'
# Planned TSS is computed from each workout's structure rather than trusting
# the model's estimate. The plain IF^2 model read 8% low against the athlete's
# last 10 structured indoor sessions (2026-12-16), so it's scaled up to match.
TSS_CALIBRATION = 1.08
# Don't auto-retry a failed generation on every page load.
AUTO_RETRY_AFTER_SECS = 30 * 60

_lock = threading.Lock()
_job = {'kind': None, 'running': False, 'message': '', 'error': None, 'finished_at': None}


def job_status():
    return dict(_job)


def _start(kind, fn, *args):
    with _lock:
        if _job['running']:
            return False
        _job.update(kind=kind, running=True, message='Starting…', error=None, finished_at=None)

    def run():
        try:
            fn(*args)
        except Exception as e:  # surfaced in the UI, never crashes the server
            _job['error'] = str(e)
        finally:
            _job.update(running=False, finished_at=time.time())
    threading.Thread(target=run, daemon=True).start()
    return True


def start_draft(feedback=''):
    return _start('draft', draft_season, feedback)


def start_generation(auto=False):
    """Generate any missing grid weeks. auto=True is the page-load trigger."""
    if auto and _job['error'] and _job['finished_at'] and time.time() - _job['finished_at'] < AUTO_RETRY_AFTER_SECS:
        return False
    if not _weeks_needed():
        return False
    return _start('weeks', generate_weeks)


def _weeks_needed():
    with ce.db_conn() as c:
        season.init_season_db(c)
        planned = {r['date'] for r in c.execute(
            "SELECT date FROM workouts WHERE date >= ? AND (duration_minutes > 0 OR name != '')", (dt_date.today().isoformat(),))}
        return season.weeks_to_generate(season.load_season(c), planned_dates=planned)


# ── Shared helpers ────────────────────────────────────────────────────────────

def estimate_tss(notes, duration, ftp):
    if not duration:
        return 0
    segs = parse_workout_segments(notes or '', duration, ftp)
    return round(TSS_CALIBRATION * sum(s['duration_sec'] / 3600 * s['power_pct'] ** 2 * 100 for s in segs))


def _settings(c):
    out = {}
    for r in c.execute('SELECT key, value FROM settings'):
        try:
            out[r['key']] = json.loads(r['value'])
        except Exception:
            out[r['key']] = r['value']
    return out


def _daily_tss(c, start, end, ftp, lthr):
    overrides = {r['date']: r['tss'] for r in c.execute('SELECT date, tss FROM tss_overrides')}
    day = {}
    for r in c.execute('SELECT * FROM strava_activities WHERE start_date_local_date BETWEEN ? AND ?',
                       (start.isoformat(), end.isoformat())):
        d = r['start_date_local_date']
        day[d] = day.get(d, 0) + ce.calc_activity_tss(r, ftp, lthr)
    day.update({d: t for d, t in overrides.items() if start.isoformat() <= d <= end.isoformat()})
    return day


def _fitness(c, today, ftp, lthr):
    """Current CTL/ATL (42/7-day EWMA) and recent weekly totals, from Strava."""
    start = today - timedelta(days=180)
    day = _daily_tss(c, start, today, ftp, lthr)
    ctl = atl = 0.0
    d = start
    while d <= today:
        t = day.get(d.isoformat(), 0)
        ctl += (t - ctl) / 42
        atl += (t - atl) / 7
        d += timedelta(days=1)
    weeks = []
    w = season.monday(today) - timedelta(days=7 * 8)
    while w < season.monday(today):
        weeks.append({'week_start': w.isoformat(),
                      'tss': round(sum(day.get((w + timedelta(days=i)).isoformat(), 0) for i in range(7)))})
        w += timedelta(days=7)
    return {'ctl': round(ctl, 1), 'atl': round(atl, 1), 'form': round(ctl - atl, 1), 'last_8_weeks': weeks}


def _last_season_weeks(c, today, ftp, lthr):
    """Weekly TSS for the same stretch last year (actual rides, not plans)."""
    start = season.monday(today - timedelta(days=365))
    end = start + timedelta(days=7 * 26)
    day = _daily_tss(c, start, end, ftp, lthr)
    out, w = [], start
    while w < end:
        out.append({'week_start': w.isoformat(),
                    'tss': round(sum(day.get((w + timedelta(days=i)).isoformat(), 0) for i in range(7)))})
        w += timedelta(days=7)
    return out


def _model(settings):
    m = settings.get('coach_model') or DEFAULT_MODEL
    return m if m in ce.CLAUDE_MODELS else DEFAULT_MODEL


def _call_claude(model, system_text, messages, tool, effort='high'):
    key = ce.get_claude_api_key()
    if not key:
        raise RuntimeError('Claude API key is not configured. Add it in Settings.')
    payload = {
        'model': model, 'max_tokens': 32000,
        'system': [{'type': 'text', 'text': system_text}],
        'tools': [tool], 'messages': messages,
    }
    headers = {'Content-Type': 'application/json', 'x-api-key': key, 'anthropic-version': '2023-06-01'}
    if model in ce.CLAUDE_ADAPTIVE_MODELS:
        payload.update(tool_choice={'type': 'auto'}, output_config={'effort': effort}, fallbacks='default')
        headers['anthropic-beta'] = 'server-side-fallback-2026-07-01'
    else:
        payload['tool_choice'] = {'type': 'tool', 'name': tool['name']}
    req = urllib.request.Request('https://api.anthropic.com/v1/messages', data=json.dumps(payload).encode(),
                                 headers=headers, method='POST')
    try:
        with urllib.request.urlopen(req, timeout=600) as resp:
            res = json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        try:
            body = json.loads(body).get('error', {}).get('message', body)
        except Exception:
            pass
        raise RuntimeError(f'Claude API error: {body}')
    if res.get('stop_reason') == 'refusal':
        raise RuntimeError('The coach declined this request.')
    return res


def _tool_loop(model, system_text, user_text, tool, check, effort='high'):
    """
    Ask for one tool call; send check()'s complaints back until it passes.
    check(input) -> list of problems. Returns (input, problems_left).
    """
    messages = [{'role': 'user', 'content': user_text}]
    last_input, problems = None, ['No proposal was made.']
    for _ in range(MAX_ATTEMPTS):
        res = _call_claude(model, system_text, messages, tool, effort)
        block = next((b for b in res.get('content', []) if b.get('type') == 'tool_use' and b.get('name') == tool['name']), None)
        if block is None:
            messages += [{'role': 'assistant', 'content': res['content']},
                         {'role': 'user', 'content': f"Call {tool['name']} with the full proposal."}]
            continue
        last_input = block['input']
        problems = check(last_input)
        if not problems:
            return last_input, []
        messages += [{'role': 'assistant', 'content': res['content']},
                     {'role': 'user', 'content': [{
                         'type': 'tool_result', 'tool_use_id': block['id'], 'is_error': True,
                         'content': 'The app rejected this proposal; nothing was saved. Fix these problems and call '
                                    f"{tool['name']} again with the complete corrected proposal:\n- " + '\n- '.join(problems)}]}]
    return last_input, problems


PLANNER_SYSTEM = """You are Coach, the cycling coach inside the Form Forward training app, now doing season planning. The athlete wants to do what their coach tells them and trust it: you make the coaching decisions, following your Coaching Method, and treat the Athlete Profile as binding facts.

Workout types (use exactly these names): {types}. High intensity: {hi}. Rest days are always allowed, and so are z2 and recovery.

{workout_format}

---

{coaching_method}

---

{athlete_profile}
"""

def _system(docs):
    return PLANNER_SYSTEM.format(
        types=', '.join(season.WORKOUT_TYPES), hi=', '.join(sorted(season.HIGH_INTENSITY)),
        workout_format=ce.WORKOUT_FORMAT.format(hr_zones=ce.hr_zones_text()),
        coaching_method=docs['coaching_method']['content'].strip(),
        athlete_profile=docs['athlete_profile']['content'].strip())


# ── Season draft ──────────────────────────────────────────────────────────────

SEASON_TOOL = {
    'name': 'propose_season_plan',
    'description': 'Propose the season: back-to-back macro-phases from the start date through the A race, and a target for every week.',
    'input_schema': {
        'type': 'object',
        'properties': {
            'summary': {'type': 'string', 'description': 'A short explanation for the athlete: the shape of the season and the reasoning, in a few sentences.'},
            'phases': {'type': 'array', 'items': {'type': 'object', 'properties': {
                'name': {'type': 'string', 'description': 'e.g. Base, Build 1, Build 2, Peak, Taper'},
                'start_date': {'type': 'string'}, 'end_date': {'type': 'string'},
                'purpose': {'type': 'string'},
                'weekly_tss_min': {'type': 'number'}, 'weekly_tss_max': {'type': 'number'},
                'allowed_workouts': {'type': 'array', 'items': {'type': 'string', 'enum': list(season.WORKOUT_TYPES)}},
                'weekly_pattern': {'type': 'array', 'items': {'type': 'string'}, 'description': '7 entries, Monday first, e.g. "rest", "sweet spot", "z2 75 min", "long ride"'},
                'notes': {'type': 'string', 'description': 'Progression and anything else that guides week generation'},
            }, 'required': ['name', 'start_date', 'end_date', 'purpose', 'weekly_tss_min', 'weekly_tss_max', 'allowed_workouts', 'weekly_pattern']}},
            'weeks': {'type': 'array', 'items': {'type': 'object', 'properties': {
                'week_start': {'type': 'string', 'description': 'A Monday, YYYY-MM-DD'},
                'phase': {'type': 'string'},
                'target_tss': {'type': 'number'},
                'kind': {'type': 'string', 'enum': list(season.WEEK_KINDS)},
                'focus': {'type': 'string', 'description': 'One line: the key sessions and progression for this week'},
            }, 'required': ['week_start', 'phase', 'target_tss', 'kind', 'focus']}},
        },
        'required': ['summary', 'phases', 'weeks'],
    },
}


REVIEW_TOOL = {
    'name': 'review_dates',
    'description': "Flag conflicts in the athlete's important dates before the season is drafted.",
    'input_schema': {
        'type': 'object',
        'properties': {
            'flags': {'type': 'array', 'items': {'type': 'object', 'properties': {
                'message': {'type': 'string', 'description': 'The conflict and why it matters, in a sentence or two, naming the events.'},
                'event_ids': {'type': 'array', 'items': {'type': 'integer'}},
                'fixes': {'type': 'array', 'description': 'Suggested one-click fixes, if any. Only these actions exist.', 'items': {'type': 'object', 'properties': {
                    'label': {'type': 'string', 'description': 'Button text, e.g. "Make Spring Gravel a C race"'},
                    'action': {'type': 'string', 'enum': ['set_priority', 'delete']},
                    'event_id': {'type': 'integer'},
                    'priority': {'type': 'string', 'enum': list(season.RACE_PRIORITIES)},
                }, 'required': ['label', 'action', 'event_id']}},
            }, 'required': ['message', 'event_ids']}},
        },
        'required': ['flags'],
    },
}


def review_dates(model, docs, events, rule_flags):
    """The coach's judgment pass over the dates; returns its flags (possibly none)."""
    user = ("Before drafting the season, review the athlete's important dates as a whole. Flag only conflicts that "
            "would hurt the A race or meaningfully undercut the season, such as B races crowding the taper or "
            "build, too many races in one block, or trips at the worst time. Suggest a fix where one of the "
            "available actions solves it. Don't repeat the app's rule-based flags. If nothing needs the "
            "athlete's attention, return an empty list.\n\n"
            f"TODAY: {dt_date.today().isoformat()}\n"
            f"IMPORTANT DATES:\n{json.dumps(events, indent=2)}\n\n"
            f"ALREADY FLAGGED BY THE APP'S RULES:\n{json.dumps([f['message'] for f in rule_flags], indent=2)}")
    out, _ = _tool_loop(model, _system(docs), user, REVIEW_TOOL, lambda inp: [], effort='medium')
    return (out or {}).get('flags') or []


def draft_season(feedback=''):
    today = dt_date.today()
    with ce.db_conn() as c:
        season.init_season_db(c)
        events = season.load_events(c)
        current = season.load_season(c)
        settings = _settings(c)
        ftp, lthr = float(settings.get('ftp', 278)), float(settings.get('lthr', 165))
        race = season.a_race(events, today)
        if not race:
            raise RuntimeError('Add an A race under Important Dates before drafting the season.')
        review_needed = not season.coach_review_current(c, events)
        _job['message'] = 'Reading your training history…'
        fitness = _fitness(c, today, ftp, lthr)
        last_year = _last_season_weeks(c, today, ftp, lthr)
    docs = ce.load_training_docs()
    start = today.isoformat()

    # Step 1: the coach reviews the dates. Its flags are cached per set of
    # dates, so after the athlete keeps or fixes them, drafting goes ahead.
    if review_needed:
        _job['message'] = 'Coach is reviewing your dates…'
        coach_flags = review_dates(_model(settings), docs, events, season.rule_flags(events, today))
        with ce.db_conn() as c:
            season.save_review(c, events, coach_flags)
            c.commit()
    with ce.db_conn() as c:
        flags = season.load_flags(c, events, today)
    open_flags = [f for f in flags if not f['kept']]
    if open_flags:
        _job['message'] = (f"Coach flagged {len(open_flags)} date issue{'s' if len(open_flags) > 1 else ''}. "
                           "Fix or keep them under Important dates, then draft again.")
        return

    context = {
        'today': f"{start} ({today.strftime('%A')})",
        'season_start': start,
        'first_week_monday': season.monday(today).isoformat(),
        'a_race': race,
        'important_dates': events,
        'ftp': ftp,
        'current_fitness': fitness,
        'same_weeks_last_season_actual_tss': last_year,
        'date_conflicts_the_athlete_chose_to_keep': [f['message'] for f in flags if f['kept']],
    }
    user = ("Draft the season plan. Work backward from the A race, and plan around any date conflicts the athlete "
            "chose to keep. Phases run back to back from the season start through the A race day. Give one week per Monday from first_week_monday through the A race week, each "
            "with a target TSS, a kind, and a one-line focus.\n\n"
            f"CONTEXT:\n{json.dumps(context, indent=2)}")
    if current['plan'] and feedback:
        prev = {'summary': current['plan']['summary'], 'phases': current['phases'],
                'weeks': [{k: w[k] for k in ('week_start', 'phase', 'target_tss', 'kind', 'focus')} for w in current['weeks']]}
        user += (f"\n\nYOUR PREVIOUS DRAFT:\n{json.dumps(prev, indent=2)}\n\n"
                 f"THE ATHLETE'S FEEDBACK ON IT (revise the draft to address it):\n{feedback}")
    elif feedback:
        user += f"\n\nNOTES FROM THE ATHLETE:\n{feedback}"

    _job['message'] = 'Coach is drafting your season…'
    draft, problems = _tool_loop(_model(settings), _system(docs), user, SEASON_TOOL,
                                 lambda d: season.check_season(d, events, start))
    if problems:
        raise RuntimeError('The coach couldn\'t produce a valid season: ' + '; '.join(problems[:3]))
    with ce.db_conn() as c:
        season.save_draft(c, draft, events)
        c.commit()
    _job['message'] = 'Draft ready.'


# ── Week generation ───────────────────────────────────────────────────────────

WEEK_TOOL = {
    'name': 'propose_week',
    'description': 'Write the workouts for one week of the season plan: one per day, for the days asked.',
    'input_schema': {
        'type': 'object',
        'properties': {
            'summary': {'type': 'string', 'description': 'One or two sentences on the week, for the athlete.'},
            'days': {'type': 'array', 'items': {'type': 'object', 'properties': {
                'date': {'type': 'string'}, 'name': {'type': 'string'},
                'duration_minutes': {'type': 'integer'},
                'notes': {'type': 'string'},
            }, 'required': ['date', 'name', 'duration_minutes', 'notes']}},
        },
        'required': ['summary', 'days'],
    },
}


def _planned(c, start, end):
    return [dict(r) for r in c.execute(
        'SELECT date, name, tss, duration_minutes, notes FROM workouts WHERE date BETWEEN ? AND ? ORDER BY date',
        (start, end))]


def generate_weeks():
    for week_start in _weeks_needed():
        _job['message'] = f'Coach is writing the week of {_fmt(week_start)}…'
        _generate_week(week_start)
    _job['message'] = 'Workouts are up to date.'


def _load():
    with ce.db_conn() as c:
        season.init_season_db(c)
        return season.load_season(c)


def _fmt(iso):
    d = dt_date.fromisoformat(iso)
    return f"{d.strftime('%b')} {d.day}"


def _generate_week(week_start):
    s = _load()
    week = next(w for w in s['weeks'] if w['week_start'] == week_start)
    phase = next((p for p in s['phases'] if p['name'] == week['phase']), None)
    start = dt_date.fromisoformat(week_start)
    end = start + timedelta(days=6)
    next_week = next((w for w in s['weeks'] if w['week_start'] == (start + timedelta(days=7)).isoformat()), None)
    today = dt_date.today()
    with ce.db_conn() as c:
        settings = _settings(c)
        ftp, lthr = float(settings.get('ftp', 278)), float(settings.get('lthr', 165))
        # A week already under way: write today (or tomorrow, if today's ride
        # is done) through Sunday, aimed at what's left of the week's target.
        first, done_tss = start, 0.0
        if start <= today:
            ridden = c.execute('SELECT 1 FROM strava_activities WHERE start_date_local_date = ?', (today.isoformat(),)).fetchone()
            first = today + timedelta(days=1 if ridden else 0)
            done_tss = sum(_daily_tss(c, start, first - timedelta(days=1), ftp, lthr).values()) if first > start else 0.0
        prior = _planned(c, (first - timedelta(days=21)).isoformat(), (first - timedelta(days=1)).isoformat())
    if first > end:
        return
    target = max(0.0, float(week['target_tss']) - done_tss)
    prev_day = next((d for d in prior if d['date'] == (first - timedelta(days=1)).isoformat()), None)
    events = [e for e in s['events'] if e['start_date'] <= (end + timedelta(days=7)).isoformat()
              and (e['end_date'] or e['start_date']) >= start.isoformat()]
    ctx = ce.assemble_coach_context()
    import server, overreach  # lazy: server imports this module
    overreaches = overreach.recent_events(server.load_all(), dt_date.today().isoformat())

    context = {
        'week': {'dates': f"{week_start} (Mon) through {end.isoformat()} (Sun)", 'target_tss': week['target_tss'],
                 'kind': week['kind'], 'focus': week['focus']},
        'write_these_days': f"{first.isoformat()} through {end.isoformat()}",
        'already_ridden_this_week_tss': round(done_tss),
        'target_tss_for_these_days': round(target),
        'phase': phase,
        'next_week': next_week and {k: next_week[k] for k in ('week_start', 'phase', 'kind', 'focus', 'target_tss')},
        'important_dates_this_week_and_next': events,
        'ftp': ftp,
        'planned_workouts_previous_3_weeks': prior,
        'current_acute_recovery_balance': ctx.get('current_acute_recovery_balance'),
        'coach_notes': [m['content'] for m in ctx['active_memories']],
        'overreach_events_last_4_weeks': overreaches,
    }
    user = (f"Write the workouts for the week of {week_start}, one per day from {first.isoformat()} through "
            f"{end.isoformat()}. Follow the phase's allowed workouts and weekly pattern, the week's kind and focus, "
            "and progress from the previous weeks. The app computes each workout's TSS from its structure, and "
            "these days must total within ±5% of target_tss_for_these_days.\n\n"
            f"CONTEXT:\n{json.dumps(context, indent=2)}\n\n{ctx.get('last_14_days_text_summary', '')}")

    def priced(days):
        for d in days:
            d['tss'] = estimate_tss(d.get('notes'), int(d.get('duration_minutes') or 0), ftp)
        return days

    def check(inp):
        return season.check_week(priced(inp.get('days') or []), week, phase, s['events'], prev_day,
                                 first_date=first.isoformat(), target=target)

    proposal, problems = _tool_loop(_model(settings), _system(ce.load_training_docs()), user, WEEK_TOOL, check)
    with ce.db_conn() as c:
        if problems:
            c.execute('UPDATE season_weeks SET generation_note = ? WHERE week_start = ?',
                      ('Not generated: ' + '; '.join(problems[:3]), week_start))
            c.commit()
            raise RuntimeError(f"The week of {_fmt(week_start)} didn't pass the rules: " + '; '.join(problems[:3]))
        for d in priced(proposal['days']):
            c.execute('INSERT OR REPLACE INTO workouts (date, name, tss, duration_minutes, notes) VALUES (?,?,?,?,?)',
                      (d['date'], d['name'], d['tss'], int(d.get('duration_minutes') or 0), d.get('notes', '')))
        c.execute('UPDATE season_weeks SET generated_at = ?, generation_note = ? WHERE week_start = ?',
                  (datetime.now().isoformat(timespec='seconds'), proposal.get('summary', ''), week_start))
        c.commit()
