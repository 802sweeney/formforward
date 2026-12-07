#!/usr/bin/env python3
"""
Score how closely a completed ride matches its prescribed workout, using the
actual recorded output (lap-by-lap average power) rather than matching on
activity names. Activity titles are unreliable: Strava titles get renamed,
auto-generated, or are just whatever the athlete felt like typing -- they say
nothing about whether the prescribed intervals actually happened.

How it works: Zwift and Garmin both insert a lap split at every step boundary
when a structured ERG workout is ridden (warmup / each interval / each
recovery / cooldown), so a ride that was actually executed from a pushed
workout file has laps whose order and durations line up with
workout_profile.parse_workout_segments()'s planned segment list almost
exactly. We zip the two lists together in order and check that enough of them
plausibly correspond (duration-wise) before trusting the match at all -- a
free ride, a race, or a group ride won't have this correspondence, and
correctly produces no score rather than a misleading one.

Score definition: 100% = executed the prescribed work segments at exactly the
target intensity; 110% = 10% harder than prescribed; 90% = 10% easier.
Computed only over "work" segments (interval/steady) -- warmup, recovery, and
cooldown aren't scored, since the question is "did you hit your work target,"
not "did you warm up correctly." It's an intensity score, not a completion
score: a shortened-but-equally-hard interval doesn't get marked down here
(see completion_pct for that instead).
"""
from workout_profile import parse_workout_segments

MIN_LAP_SECS = 20          # drop trailing/junk laps shorter than this
DURATION_TOLERANCE = 0.4   # a lap's duration must be within +/-40% of the
                            # planned segment's duration to count as a match
MIN_MATCH_FRACTION = 0.5   # at least half of the planned work segments must
                            # have a plausible matching lap, or we conclude
                            # this isn't the prescribed workout at all


def score_workout(notes, duration_min, ftp, laps):
    """
    notes, duration_min, ftp: the planned workout (see workout_profile).
    laps: list of dicts from activity_laps, in lap_index order, each with at
      least 'moving_time' and 'avg_watts' (device_watts rides only -- filter
      before calling if needed).

    Returns None if the ride doesn't look like it was the prescribed workout
    (no usable laps, or too few duration-plausible matches), otherwise a dict:
      score_pct          -- intensity score, see module docstring
      completion_pct      -- planned work duration actually covered by laps
      matched_segments    -- count of planned work segments with a lap match
      planned_work_segments -- total planned work segments
      actual_avg_watts / target_avg_watts
    """
    try:
        planned = parse_workout_segments(notes, duration_min, ftp)
    except Exception:
        return None
    if not planned or not laps:
        return None

    usable_laps = [l for l in laps if (l.get('moving_time') or 0) >= MIN_LAP_SECS
                   and l.get('avg_watts')]
    if not usable_laps:
        return None

    work_total = sum(1 for s in planned if s['kind'] in ('interval', 'steady'))
    if work_total == 0:
        return None

    matched_work_pairs = []       # (actual_watts, target_watts, planned_duration_sec)
    matched_work_count = 0
    covered_work_secs = 0
    planned_work_secs = 0

    for seg, lap in zip(planned, usable_laps):
        target_dur = seg['duration_sec']
        lap_dur = lap['moving_time']
        is_work = seg['kind'] in ('interval', 'steady')
        duration_ok = target_dur > 0 and (
            (1 - DURATION_TOLERANCE) * target_dur <= lap_dur <= (1 + DURATION_TOLERANCE) * target_dur
        )

        if is_work:
            planned_work_secs += target_dur
            if duration_ok:
                matched_work_count += 1
                covered_work_secs += min(lap_dur, target_dur)
                target_watts = seg['power_pct'] * ftp
                matched_work_pairs.append((lap['avg_watts'], target_watts, target_dur))

    if work_total == 0 or matched_work_count < max(1, round(work_total * MIN_MATCH_FRACTION)):
        return None  # doesn't look like the prescribed workout was ridden

    weighted_actual = sum(a * d for a, t, d in matched_work_pairs)
    weighted_target = sum(t * d for a, t, d in matched_work_pairs)
    if weighted_target <= 0:
        return None

    total_dur = sum(d for _, _, d in matched_work_pairs)
    return {
        'score_pct': round(weighted_actual / weighted_target * 100),
        'completion_pct': round(covered_work_secs / planned_work_secs * 100) if planned_work_secs else None,
        'matched_segments': matched_work_count,
        'planned_work_segments': work_total,
        'actual_avg_watts': round(weighted_actual / total_dur) if total_dur else None,
        'target_avg_watts': round(weighted_target / total_dur) if total_dur else None,
    }
