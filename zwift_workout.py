#!/usr/bin/env python3
"""
Generate and manage Zwift custom workouts (.zwo XML files).
Saves to ~/Documents/Zwift/Workouts/<athlete_id>/
Cleans up previous workouts into ~/Documents/Zwift/Workouts_Archive/
"""
import os
import re
import shutil
import xml.etree.ElementTree as ET
from datetime import datetime
from xml.dom import minidom

ZWIFT_BASE = os.path.expanduser("~/Documents/Zwift/Workouts")
ARCHIVE_BASE = os.path.expanduser("~/Documents/Zwift/Workouts_Archive")


def get_athlete_dir():
    if not os.path.exists(ZWIFT_BASE):
        os.makedirs(ZWIFT_BASE, exist_ok=True)
    try:
        entries = os.listdir(ZWIFT_BASE)
        numeric_dirs = [e for e in entries if e.isdigit() and os.path.isdir(os.path.join(ZWIFT_BASE, e))]
        if numeric_dirs:
            return os.path.join(ZWIFT_BASE, numeric_dirs[0])
    except Exception:
        pass
    # Default to 172152
    d = os.path.join(ZWIFT_BASE, "172152")
    os.makedirs(d, exist_ok=True)
    return d


def format_workout_title(target_date_str, title):
    try:
        dt = datetime.strptime(target_date_str, "%Y-%m-%d")
        clean_title = (title or "Workout").strip()
        return f"{dt.strftime('%A, %b')} {dt.day}: {clean_title}"
    except Exception:
        return title or "Workout"


def zwo_filename(target_date, workout_name):
    """e.g. Thursday_Oct_15_Race_Sharpeners.zwo"""
    base_name = re.sub(r'[^A-Za-z0-9]+', '_', format_workout_title(target_date, workout_name)).strip('_')
    return f"{base_name}.zwo"


def zwift_pushed_file(target_date, workout_name):
    """Path of this workout's .zwo if it's currently in Zwift's folder, else None."""
    path = os.path.join(get_athlete_dir(), zwo_filename(target_date, workout_name))
    return path if os.path.isfile(path) else None


def cleanup_zwift_workouts(athlete_dir):
    """
    Moves all existing .zwo files in the athlete's workout folder to Workouts_Archive
    and marks them deleted in workouts.files so that only the current workout displays in Zwift.
    """
    os.makedirs(ARCHIVE_BASE, exist_ok=True)
    moved = []
    if os.path.exists(athlete_dir):
        for fname in os.listdir(athlete_dir):
            if fname.endswith(".zwo"):
                src = os.path.join(athlete_dir, fname)
                dest = os.path.join(ARCHIVE_BASE, fname)
                try:
                    shutil.move(src, dest)
                    moved.append(fname)
                except Exception as e:
                    print(f"Warning: could not move {fname} to archive: {e}")

        # Sync deletion to Zwift's workouts.files index
        wf_path = os.path.join(athlete_dir, "workouts.files")
        if os.path.exists(wf_path) and moved:
            try:
                tree = ET.parse(wf_path)
                root = tree.getroot()
                changed = False
                for cf in root.findall('custom_file'):
                    name_el = cf.find('name')
                    del_el = cf.find('deleted')
                    if name_el is not None and name_el.text in moved:
                        if del_el is not None:
                            del_el.text = 'true'
                        else:
                            ET.SubElement(cf, 'deleted').text = 'true'
                        changed = True
                if changed:
                    tree.write(wf_path, encoding='utf-8', xml_declaration=True)
            except Exception as e:
                print(f"Warning: could not update workouts.files: {e}")
    return moved


def extract_power_ratio(text, default=0.65, ftp=278):
    if not text:
        return default
    text_lower = text.lower()

    # 1. Match % FTP, e.g. 106-110% FTP or 95% FTP
    m_pct = re.search(r'(\d+)(?:\s*-\s*(\d+))?%\s*ftp', text_lower)
    if m_pct:
        p1 = float(m_pct.group(1))
        p2 = float(m_pct.group(2)) if m_pct.group(2) else p1
        return round(((p1 + p2) / 2.0) / 100.0, 2)

    # 2. Match watts range, e.g. 295-305W or 300W
    m_w = re.search(r'(\d+)(?:\s*-\s*(\d+))?\s*w\b', text_lower)
    if m_w:
        w1 = float(m_w.group(1))
        w2 = float(m_w.group(2)) if m_w.group(2) else w1
        avg_w = (w1 + w2) / 2.0
        if ftp > 0:
            return round(avg_w / ftp, 2)

    # 3. Match zone
    m_z = re.search(r'\bz([1-7])\b', text_lower)
    if m_z:
        z = int(m_z.group(1))
        z_map = {1: 0.50, 2: 0.65, 3: 0.82, 4: 0.96, 5: 1.10, 6: 1.25, 7: 1.50}
        return z_map.get(z, default)

    if 'vo2' in text_lower: return 1.10
    if 'threshold' in text_lower: return 0.96
    if 'tempo' in text_lower or 'sweetspot' in text_lower: return 0.82
    if 'endurance' in text_lower: return 0.65
    if 'recovery' in text_lower or 'easy' in text_lower or 'flush' in text_lower: return 0.50
    return default


_DUR = r'(\d+)\s*(min|m|s|sec)\b'


def _dur_secs(val, unit):
    return int(val) * 60 if 'm' in unit.lower() else int(val)


def parse_repeat_group(text):
    """
    Parse a repeat-group step like "5x2 min @ 295W / 3 min recovery" or
    "3x10 min over-unders (2 min @ 240W / 1 min @ 285W, repeating) with
    4 min Z1 recoveries + 8 min Z2 bridge". Shared by the Zwift, Garmin and
    preview-chart parsers so the three can't disagree about structure.

    Returns None if text isn't a repeat group, else a dict of
    (duration_secs, description) pairs; each consumer turns descriptions into
    its own intensity (power ratio, HR/power zone):
      reps: int
      work: one rep's work blocks -- a single block normally, or the
            alternating over/under blocks filling the rep's duration
      rest: the recovery after each rep
      final_rest: whether the last rep is also followed by a recovery
      tail: blocks following the repeats ("+ 8 min Z2 bridge")

    The work/recovery separator ("/" or "with") is only looked for outside
    parentheses, so a parenthesised "(2 min @ 240W / 1 min @ 285W)" isn't
    mistaken for "1 min recovery".
    """
    m = re.search(r'(\d+)\s*[xX]\s*' + _DUR, text, re.IGNORECASE)
    if not m:
        return None
    reps = int(m.group(1))
    work_secs = _dur_secs(m.group(2), m.group(3))
    rest = text[m.end():]

    # Same-length copy with parenthesised content blanked, so match offsets
    # are valid in the original text.
    masked = re.sub(r'\([^()]*\)', lambda p: '(' + '#' * (len(p.group()) - 2) + ')', rest)
    sep = re.search(r'(?:/|\bwith\b)\s*' + _DUR, masked, re.IGNORECASE)
    if not sep:
        return None
    work_desc = rest[:sep.start()]
    after, after_masked = rest[sep.end():], masked[sep.end():]

    tail = []
    tail_starts = [t for t in re.finditer(r'\+\s*' + _DUR, after_masked, re.IGNORECASE)]
    for i, t in enumerate(tail_starts):
        end = tail_starts[i + 1].start() if i + 1 < len(tail_starts) else len(after)
        tail.append((_dur_secs(t.group(1), t.group(2)), after[t.end():end]))
    rest_desc = after[:tail_starts[0].start()] if tail_starts else after

    work = [(work_secs, work_desc)]
    alt = re.search(r'\(\s*' + _DUR + r'([^/()]*)/\s*' + _DUR + r'([^()]*)\)', work_desc, re.IGNORECASE)
    if alt:
        a = (_dur_secs(alt.group(1), alt.group(2)), alt.group(3))
        b = (_dur_secs(alt.group(4), alt.group(5)), alt.group(6))
        if a[0] > 0 and b[0] > 0 and a[0] + b[0] <= work_secs:
            work, left, i = [], work_secs, 0
            while left > 0:
                secs, desc = (a, b)[i % 2]
                work.append((min(secs, left), desc))
                left -= secs
                i += 1

    # Notes aren't consistent about whether the last rep is followed by a
    # recovery: "3x10 min with 4 min recoveries (42 min)" has three, while
    # "3x12 min with 4 min recoveries (44 min)" has two. Use the stated block
    # total -- "50 min:" on the main set minus the tail, or else "(44 min)" --
    # to decide, and keep a final recovery whenever there's nothing to go on.
    # The main-set header wins when both are present: it's what the planned
    # duration is built from, and the parenthesised figure has been seen to
    # contradict it ("53 min: 3x15 min ... 4 min recoveries (57 min total)").
    rest_secs = _dur_secs(sep.group(1), sep.group(2))
    stated = None
    m_head = re.match(r'\s*(?:\[[^\]]*\]\s*)?(\d+)\s*min\s*:', text, re.IGNORECASE)
    m_tot = re.search(r'\(\s*(\d+)\s*min(?:\s+total)?\s*\)', rest_desc, re.IGNORECASE)
    if m_head:
        stated = int(m_head.group(1)) * 60 - sum(secs for secs, _ in tail)
    elif m_tot:
        stated = int(m_tot.group(1)) * 60
    final_rest = stated != reps * (work_secs + rest_secs) - rest_secs

    return {
        'reps': reps,
        'work': work,
        'rest': (rest_secs, rest_desc),
        'final_rest': final_rest,
        'tail': tail,
    }


def build_zwo_xml(formatted_name, description, notes, duration_min=60, ftp=278):
    root = ET.Element('workout_file')
    ET.SubElement(root, 'author').text = 'Form Forward Virtual Coach'
    ET.SubElement(root, 'name').text = formatted_name
    ET.SubElement(root, 'description').text = description or notes or formatted_name
    ET.SubElement(root, 'sportType').text = 'bike'
    tags = ET.SubElement(root, 'tags')
    ET.SubElement(tags, 'tag', {'name': 'FormForward'})

    workout = ET.SubElement(root, 'workout')

    parts = [p.strip() for p in (notes or '').split('|') if p.strip()]
    has_elements = False
    has_cooldown = False

    for p in parts:
        p_lower = p.lower()
        if any(p_lower.startswith(prefix) for prefix in ['[context]', '[note', '[tip', '[coach', '[meta', 'context:', 'note:']) or '[context]' in p_lower:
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
            ET.SubElement(workout, 'Warmup', {
                'Duration': str(secs),
                'PowerLow': '0.45',
                'PowerHigh': '0.75',
                'pace': '0'
            })
            has_elements = True
            continue

        # Cooldown
        if 'cooldown' in p_lower:
            m_time = re.search(r'(\d+)\s*min', p_lower)
            secs = int(m_time.group(1)) * 60 if m_time else 600
            ET.SubElement(workout, 'Cooldown', {
                'Duration': str(secs),
                'PowerLow': '0.55',
                'PowerHigh': '0.40',
                'pace': '0'
            })
            has_elements = True
            has_cooldown = True
            continue

        # Repeat group check: e.g. 5x2 min @ 295W / 3 min recovery or 3x15 min with 4 min recovery
        rep = parse_repeat_group(p)
        if rep:
            rest_secs, rest_desc = rep['rest']
            rest_ratio = extract_power_ratio(rest_desc, default=0.50, ftp=ftp)
            work = [(secs, extract_power_ratio(desc, default=1.10, ftp=ftp)) for secs, desc in rep['work']]
            reps = rep['reps']
            if len(work) == 1:
                # IntervalsT always ends with an off period, so when the last
                # rep has no recovery, it's ridden as a separate SteadyState.
                grouped = reps if rep['final_rest'] else reps - 1
                if grouped:
                    ET.SubElement(workout, 'IntervalsT', {
                        'Repeat': str(grouped),
                        'OnDuration': str(work[0][0]),
                        'OffDuration': str(rest_secs),
                        'OnPower': f'{work[0][1]:.2f}',
                        'OffPower': f'{rest_ratio:.2f}',
                        'pace': '0'
                    })
                if grouped < reps:
                    ET.SubElement(workout, 'SteadyState', {
                        'Duration': str(work[0][0]),
                        'Power': f'{work[0][1]:.2f}',
                        'pace': '0'
                    })
            else:
                # Over/unders: IntervalsT only holds one on/off pair, so unroll
                # each rep into its alternating blocks plus the recovery.
                for i in range(reps):
                    blocks = list(work)
                    if rep['final_rest'] or i < reps - 1:
                        blocks.append((rest_secs, rest_ratio))
                    for secs, ratio in blocks:
                        ET.SubElement(workout, 'SteadyState', {
                            'Duration': str(secs),
                            'Power': f'{ratio:.2f}',
                            'pace': '0'
                        })
            for secs, desc in rep['tail']:
                ET.SubElement(workout, 'SteadyState', {
                    'Duration': str(secs),
                    'Power': f"{extract_power_ratio(desc, default=0.65, ftp=ftp):.2f}",
                    'pace': '0'
                })
            has_elements = True
            continue

        # Steady / Flush check
        m_time = re.search(r'(\d+)\s*min\b', p_lower)
        if m_time:
            secs = int(m_time.group(1)) * 60
            if 'flush' in p_lower or 'recovery' in p_lower:
                ratio = extract_power_ratio(p, default=0.50, ftp=ftp)
            else:
                ratio = extract_power_ratio(p, default=0.65, ftp=ftp)
            ET.SubElement(workout, 'SteadyState', {
                'Duration': str(secs),
                'Power': f'{ratio:.2f}',
                'pace': '0'
            })
            has_elements = True
            continue

    # Fallback
    if not has_elements:
        total_secs = (duration_min or 60) * 60
        wu_secs = min(900, int(total_secs * 0.2))
        cd_secs = min(600, int(total_secs * 0.15))
        main_secs = max(300, total_secs - wu_secs - cd_secs)
        main_ratio = extract_power_ratio(formatted_name, default=0.65, ftp=ftp)
        ET.SubElement(workout, 'Warmup', {
            'Duration': str(wu_secs),
            'PowerLow': '0.45',
            'PowerHigh': '0.75',
            'pace': '0'
        })
        ET.SubElement(workout, 'SteadyState', {
            'Duration': str(main_secs),
            'Power': f'{main_ratio:.2f}',
            'pace': '0'
        })
        ET.SubElement(workout, 'Cooldown', {
            'Duration': str(cd_secs),
            'PowerLow': '0.55',
            'PowerHigh': '0.40',
            'pace': '0'
        })

    rough = ET.tostring(root, 'utf-8')
    return minidom.parseString(rough).toprettyxml(indent='    ')


def push_zwift_workout(workout_name, target_date, notes=None, duration_minutes=None, ftp=278):
    try:
        formatted_name = format_workout_title(target_date, workout_name)
        athlete_dir = get_athlete_dir()

        # 1. Clean up previous workouts so only this one displays in Zwift
        cleaned = cleanup_zwift_workouts(athlete_dir)

        # 2. Generate XML
        desc = (notes or workout_name or '')[:300]
        xml_content = build_zwo_xml(formatted_name, desc, notes, duration_min=duration_minutes, ftp=ftp)

        # 3. Create safe filename
        filename = zwo_filename(target_date, workout_name)
        dest_path = os.path.join(athlete_dir, filename)

        with open(dest_path, 'w', encoding='utf-8') as f:
            f.write(xml_content)

        return {
            "ok": True,
            "name": formatted_name,
            "filename": filename,
            "path": dest_path,
            "cleaned_count": len(cleaned),
            "date": target_date
        }
    except Exception as e:
        return {
            "ok": False,
            "error": str(e),
            "name": workout_name,
            "date": target_date
        }