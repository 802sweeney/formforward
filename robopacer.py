#!/usr/bin/env python3
"""
Zwift RoboPacer roster and matching logic.

RoboPacers are Zwift's bot-led group rides (Watopia only, flat routes) that hold
a steady watts-per-kilogram target while riding real, dynamically drafted
terrain alongside other humans. Unlike a locked ERG-mode custom workout, the
power trace isn't flat and there's a pack to draft, surge past, and get dropped
by -- something to actually react to.

We use RoboPacer guidance for any single continuous work interval longer than
ROBOPACER_THRESHOLD_MIN minutes, where the point of the session is steady
effort rather than discrete on/off intervals and a flat ERG block has nothing
to mentally engage with. Intervals at or under the threshold keep using
structured custom ERG workouts (zwift_workout.py / push_garmin_workout.py),
since the built-in recoveries already break up the monotony.

Roster current as of the September 2026 RoboPacer update (14 pacers,
Watopia-only, replacing the old 20-pacer two-world lineup).
"""
import re

ROBOPACER_THRESHOLD_MIN = 20

ROBOPACER_ROSTER = [
    ("Sofia", 0.8), ("Taylor", 1.0), ("Cruz", 1.2), ("Mochi", 1.4),
    ("Bernie", 1.6), ("Miguel", 1.8), ("Dani", 2.0), ("Maria", 2.2),
    ("Betty", 2.4), ("Coco", 2.6), ("Yumi", 2.9), ("Jacques", 3.2),
    ("Genie", 3.7), ("Constance", 4.2),
]

SKIP_PREFIXES = (
    '[warmup]', '[cooldown]', '[context]', '[note', '[tip',
    '[coach', '[meta', '[option', '[robopacer]', 'context:', 'note:',
)


def is_outdoor(name):
    """Outdoor rides are marked by '(outdoor)' in the workout name."""
    return '(outdoor)' in (name or '').lower()


def lbs_to_kg(lbs):
    return lbs * 0.45359237


def pick_pacer(target_watts, weight_kg):
    """Return (name, w_per_kg) for the roster entry closest to target_watts/weight_kg."""
    if not target_watts or not weight_kg:
        return None
    target_wkg = target_watts / weight_kg
    return min(ROBOPACER_ROSTER, key=lambda p: abs(p[1] - target_wkg))


def _extract_target_watts(segment):
    """Pull a representative wattage from a notes segment, e.g. '180-200W' -> 190."""
    m = re.search(r'(\d+)\s*-\s*(\d+)\s*w\b', segment, re.IGNORECASE)
    if m:
        return (int(m.group(1)) + int(m.group(2))) / 2.0
    m = re.search(r'(\d+)\s*w\b', segment, re.IGNORECASE)
    if m:
        return float(m.group(1))
    return None


def _max_work_minutes(segment):
    """
    Duration (minutes) of the longest continuous work bout in a notes segment:
    the per-rep duration for a repeat group (e.g. '3x12 min' -> 12, since the
    recoveries already break it up), or the full duration for a single steady
    block (e.g. '55 min steady Z2' -> 55).
    """
    m_rep = re.search(r'(\d+)\s*[xX]\s*(\d+)\s*min\b', segment, re.IGNORECASE)
    if m_rep:
        return float(m_rep.group(2))
    m_steady = re.search(r'(\d+)\s*min\b', segment, re.IGNORECASE)
    if m_steady:
        return float(m_steady.group(1))
    return 0.0


def robopacer_suggestion(notes, ftp=None, weight_lbs=None, name=None):
    """
    Inspect a workout's notes and decide whether it qualifies for RoboPacer
    guidance (longest continuous work bout exceeds ROBOPACER_THRESHOLD_MIN
    minutes). Returns None if it doesn't qualify or there's nothing to parse,
    otherwise a dict describing the suggested pacer. For an outdoor ride
    (see is_outdoor) the pacer is the fallback for riding inside instead,
    flagged with 'outdoor' so the UI can say so.
    """
    if not notes:
        return None

    best_minutes = 0.0
    best_watts = None
    for part in notes.split('|'):
        p = part.strip()
        if not p:
            continue
        p_lower = p.lower()
        if any(p_lower.startswith(prefix) for prefix in SKIP_PREFIXES):
            continue
        minutes = _max_work_minutes(p)
        if minutes > best_minutes:
            best_minutes = minutes
            best_watts = _extract_target_watts(p)

    if best_minutes <= ROBOPACER_THRESHOLD_MIN:
        return None

    target_watts = best_watts or (ftp * 0.70 if ftp else None)
    weight_kg = lbs_to_kg(weight_lbs) if weight_lbs else None
    pacer = pick_pacer(target_watts, weight_kg) if target_watts and weight_kg else None

    return {
        'qualifies': True,
        'duration_min': best_minutes,
        'target_watts': round(target_watts) if target_watts else None,
        'pacer_name': pacer[0] if pacer else None,
        'pacer_wkg': pacer[1] if pacer else None,
        'outdoor': is_outdoor(name),
    }
