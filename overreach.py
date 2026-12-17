#!/usr/bin/env python3
"""
Spot the athlete undercutting their own plan: a ride well over plan, then a
missed or cut-short workout within the next few days.

Going over plan is allowed (the athlete likes to beat the workout), so this
only fires when there's a consequence. The note is shown at the top of the
post-workout feedback card for the ride that suffered. That's the one moment
the athlete reliably looks at a past ride, so the note has to be ready
instantly and is built from the numbers rather than written by the LLM. The
same events go into the coach's context.

All functions take load_all()-shaped data: {'planned', 'completed', ...}.
"""
from datetime import date as dt_date, timedelta

import season

LOOKBACK_DAYS = 3          # how far before a ride to look for the big day
OVER_RATIO = 1.25          # 25%+ over planned TSS...
OVER_MIN_TSS = 20          # ...and at least this many TSS over, so tiny plans don't trip it
REST_DAY_RIDE_TSS = 40     # riding this much on a rest/unplanned day counts as going over
OVER_INTENSITY_PCT = 110   # or intervals ridden this far above target
UNDER_COMPLETION_PCT = 90  # consequence: less than this share of the planned work done
UNDER_INTENSITY_PCT = 95   # consequence: intervals this far under target
PATTERN_DAYS = 28          # repeats inside this window escalate the note


def _iso(d):
    return d.isoformat()


def _planned_tss(data, d):
    p = data['planned'].get(d)
    return float(p.get('tss') or 0) if p else 0.0


def _weekday(d):
    return dt_date.fromisoformat(d).strftime('%A')


def _overshoot(data, d):
    """How day d went over plan, or None. Returns (excess_tss, description)."""
    c = data['completed'].get(d)
    if not c:
        return None
    done, plan = float(c.get('tss') or 0), _planned_tss(data, d)
    if plan > 0 and done >= plan * OVER_RATIO and done - plan >= OVER_MIN_TSS:
        return done - plan, (f"{_weekday(d)} you rode {done:.0f} TSS against {plan:.0f} planned "
                             f"(+{(done / plan - 1) * 100:.0f}%)")
    if plan == 0 and done >= REST_DAY_RIDE_TSS:
        p = data['planned'].get(d)
        what = 'a planned rest day' if p else 'a day with nothing planned'
        return done, f"{_weekday(d)} you rode {done:.0f} TSS on {what}"
    comp = c.get('compliance') or {}
    if (comp.get('score_pct') or 0) >= OVER_INTENSITY_PCT:
        return 0.0, f"{_weekday(d)} you rode the intervals at {comp['score_pct']}% of the prescribed intensity"
    return None


def _is_key(data, d):
    """Only quality sessions count: skipping an easy ride after a big day can be the smart call."""
    p = data['planned'].get(d)
    return bool(p) and _planned_tss(data, d) > 0 and season.workout_type(p.get('name'), p.get('notes')) in season.QUALITY


def _consequences(data, big_day, d):
    """
    What went wrong with key sessions since big_day, as of ride date d. A
    missed day belongs to the first ride after it, so the same miss isn't
    reported on every card that follows.
    """
    out = []
    end = dt_date.fromisoformat(d)
    day = end - timedelta(days=1)
    while day > dt_date.fromisoformat(big_day) and _iso(day) not in data['completed']:
        day -= timedelta(days=1)
    day += timedelta(days=1)
    while day < end:
        iso = _iso(day)
        if _is_key(data, iso) and iso not in data['completed']:
            out.append(f"you skipped {_weekday(iso)}'s {data['planned'][iso].get('name') or 'workout'}")
        day += timedelta(days=1)
    comp = (data['completed'].get(d) or {}).get('compliance') or {}
    if _is_key(data, d) and comp:
        if comp.get('completion_pct') is not None and comp['completion_pct'] < UNDER_COMPLETION_PCT:
            out.append(f"this ride got through only {comp['completion_pct']}% of the planned work")
        elif (comp.get('score_pct') or 100) < UNDER_INTENSITY_PCT:
            out.append(f"this ride came in at {comp['score_pct']}% of the target intensity")
    return out


def event_for(data, d):
    """The overreach event that ends at ride date d, or None."""
    if d not in data['completed']:
        return None
    start = dt_date.fromisoformat(d)
    candidates = []
    for k in range(1, LOOKBACK_DAYS + 1):
        big = _iso(start - timedelta(days=k))
        o = _overshoot(data, big)
        if o:
            candidates.append((o[0], big, o[1]))
    for _, big, how in sorted(candidates, reverse=True):
        cons = _consequences(data, big, d)
        if cons:
            return {'date': d, 'big_day': big, 'how': how, 'consequences': cons}
    return None


def recent_events(data, through, days=PATTERN_DAYS):
    """Events up to `through`, one per big day, oldest first."""
    end = dt_date.fromisoformat(through)
    out, seen = [], set()
    for k in range(days, -1, -1):
        e = event_for(data, _iso(end - timedelta(days=k)))
        if e and e['big_day'] not in seen:
            seen.add(e['big_day'])
            out.append(e)
    return out


def note_for(data, d):
    """The coach's note for the feedback card of ride date d, or None."""
    e = event_for(data, d)
    if not e:
        return None
    cons = e['consequences']
    joined = cons[0] if len(cons) == 1 else ', '.join(cons[:-1]) + ', and ' + cons[-1]
    text = (f"{e['how']}. Since then, {joined}. Going well over the plan right before key sessions is "
            "costing you the key sessions.")
    prior = [x for x in recent_events(data, _iso(dt_date.fromisoformat(d) - timedelta(days=1)))
             if x['big_day'] != e['big_day']]
    if prior:
        n = len(prior) + 1
        text += (f" This is the {n}{'nd' if n == 2 else 'rd' if n == 3 else 'th'} time in the last 4 weeks, so "
                 "it's turning into a pattern that undercuts your plan. Save the extra for Z2 days, and ride the "
                 "day before a quality session as planned.")
    return text
