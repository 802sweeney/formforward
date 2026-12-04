#!/usr/bin/env python3
"""
Automatic "did we sync today yet?" check, shared by server.py (the app) and
coach_engine.py (the coach). Previously, anything that looked at recent
training data -- the app's charts/tables, the AI coach's context, a direct
read of training_snapshot.json -- would silently use stale data until the
"Sync Strava" button was clicked by hand.

ensure_today_synced() is called before any of those consumers read data: if
there's no completed activity recorded for today, it triggers a forward sync
(new activities only, fast) before the caller proceeds. A cooldown prevents
repeated requests in a short window from hammering the Strava API (100
req/15min) -- e.g. if today's ride genuinely hasn't happened yet, this will
retry at most once per cooldown window, not on every page load.
"""
import os
import sqlite3
import subprocess
import time
from datetime import date as dt_date

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE, 'training.db')

AUTO_SYNC_COOLDOWN_SECS = 300  # 5 minutes

_last_attempt = 0.0


def _today_already_synced():
    conn = sqlite3.connect(DB_PATH)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'strava_activities' not in tables:
            return True  # nothing to sync against yet (fresh install)
        today = dt_date.today().isoformat()
        row = conn.execute(
            'SELECT 1 FROM strava_activities WHERE start_date_local_date=? LIMIT 1', (today,)
        ).fetchone()
        return row is not None
    finally:
        conn.close()


def ensure_today_synced():
    """
    Best-effort, silent forward sync if today has no recorded activity yet.
    Returns True if a sync was attempted, False if skipped (already synced,
    or still within the cooldown window).
    """
    global _last_attempt

    if _today_already_synced():
        return False

    now = time.time()
    if now - _last_attempt < AUTO_SYNC_COOLDOWN_SECS:
        return False
    _last_attempt = now

    script = os.path.join(BASE, 'strava_import.py')
    if not os.path.exists(script):
        return False
    try:
        subprocess.run(['python3', script, '--forward'], capture_output=True, text=True, timeout=60, cwd=BASE)
    except Exception:
        pass  # best-effort -- the manual Sync Strava button still works and reports errors
    return True
