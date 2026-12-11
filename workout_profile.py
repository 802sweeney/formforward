#!/usr/bin/env python3
"""
Parse a planned workout's notes into a flat list of timed segments, for
rendering a Zwift-style power-over-time bar preview in the UI.

This intentionally mirrors zwift_workout.py's build_zwo_xml() parsing rules
(warmup/cooldown detection, context/option tag skipping, the has_cooldown
stop-guard) so the preview matches what actually gets pushed to Zwift.
Repeat groups (Nx M min, including over/unders) go through the shared
zwift_workout.parse_repeat_group(), which the Garmin push uses too. The rest
is a separate, read-only copy rather than a shared import so this purely
cosmetic feature can't affect the tested device-push path -- if the two ever
need to diverge (e.g. a new notes convention), update both.
"""
import re

from zwift_workout import extract_power_ratio, parse_repeat_group

SKIP_PREFIXES = (
    '[context]', '[note', '[tip', '[coach', '[meta', '[option',
    '[robopacer]', 'context:', 'note:',
)


def parse_workout_segments(notes, duration_min=60, ftp=278):
    """
    Returns a list of {'kind', 'duration_sec', 'power_pct'} dicts, where
    power_pct is a fraction of FTP. Repeat groups (e.g. 3x12 min) are
    expanded into individual interval/recovery segments so each rep renders
    as its own bar.
    """
    segments = []
    parts = [p.strip() for p in (notes or '').split('|') if p.strip()]
    has_elements = False
    has_cooldown = False

    for p in parts:
        p_lower = p.lower()
        if any(p_lower.startswith(prefix) for prefix in SKIP_PREFIXES):
            continue
        if any(marker in p_lower for marker in [
            'days to race', 'circumvictory is now', 'a race:',
            'monday recovery', 'friday buffer', 'complete rest',
            'final long aerobic', 'leave nothing out there', 'open the engine'
        ]):
            continue
        if has_cooldown:
            continue

        # Warmup
        if 'warmup' in p_lower or ('spin' in p_lower and not has_elements and 'cooldown' not in p_lower):
            m_time = re.search(r'(\d+)\s*min', p_lower)
            secs = int(m_time.group(1)) * 60 if m_time else 900
            segments.append({'kind': 'warmup', 'duration_sec': secs, 'power_pct': 0.60})
            has_elements = True
            continue

        # Cooldown
        if 'cooldown' in p_lower:
            m_time = re.search(r'(\d+)\s*min', p_lower)
            secs = int(m_time.group(1)) * 60 if m_time else 600
            segments.append({'kind': 'cooldown', 'duration_sec': secs, 'power_pct': 0.475})
            has_elements = True
            has_cooldown = True
            continue

        # Repeat group: e.g. 5x2 min @ 295W / 3 min recovery or 3x12 min with 4 min recovery
        rep = parse_repeat_group(p)
        if rep:
            work = [(secs, extract_power_ratio(desc, default=1.10, ftp=ftp)) for secs, desc in rep['work']]
            rest_secs, rest_desc = rep['rest']
            rest_ratio = extract_power_ratio(rest_desc, default=0.50, ftp=ftp)

            for i in range(rep['reps']):
                for secs, ratio in work:
                    segments.append({'kind': 'interval', 'duration_sec': secs, 'power_pct': ratio})
                if rep['final_rest'] or i < rep['reps'] - 1:
                    segments.append({'kind': 'recovery', 'duration_sec': rest_secs, 'power_pct': rest_ratio})
            # 'bridge', not 'steady': filler between the main set and the
            # cooldown, so workout_compliance doesn't score it as work.
            for secs, desc in rep['tail']:
                segments.append({'kind': 'bridge', 'duration_sec': secs, 'power_pct': extract_power_ratio(desc, default=0.65, ftp=ftp)})
            has_elements = True
            continue

        # Steady / flush block
        m_time = re.search(r'(\d+)\s*min\b', p_lower)
        if m_time:
            secs = int(m_time.group(1)) * 60
            if 'flush' in p_lower or 'recovery' in p_lower:
                segments.append({'kind': 'recovery', 'duration_sec': secs, 'power_pct': extract_power_ratio(p, default=0.50, ftp=ftp)})
            else:
                segments.append({'kind': 'steady', 'duration_sec': secs, 'power_pct': extract_power_ratio(p, default=0.65, ftp=ftp)})
            has_elements = True
            continue

    if not segments:
        total_secs = (duration_min or 60) * 60
        wu_secs = min(900, int(total_secs * 0.2))
        cd_secs = min(600, int(total_secs * 0.15))
        main_secs = max(300, total_secs - wu_secs - cd_secs)
        main_ratio = extract_power_ratio(notes or '', default=0.65, ftp=ftp)
        segments = [
            {'kind': 'warmup', 'duration_sec': wu_secs, 'power_pct': 0.60},
            {'kind': 'steady', 'duration_sec': main_secs, 'power_pct': main_ratio},
            {'kind': 'cooldown', 'duration_sec': cd_secs, 'power_pct': 0.475},
        ]
    return segments
