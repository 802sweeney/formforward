# Development notes

Architecture and design-decision notes for anyone working on this codebase. For a feature overview, see [README.md](README.md).

## Database schema

| Table | Purpose |
|---|---|
| `workouts` | Planned future workouts (editable targets): `date` (PK), `name`, `tss`, `duration_minutes`, `notes` |
| `strava_activities` | Raw Strava API data. Single source of truth for *completed* workouts, populated only by `strava_import.py`, never edited directly. |
| `activity_streams` | Per-activity HR-zone time breakdown and lap/quality annotations, backfilled separately from the main sync (`strava_import.py --streams` / `--laps`). |
| `settings` | Key/value store: `ftp`, `lthr`, `ctlDecay`, `atlDecay`, `startCTL`, `startATL`, `startDate`, API keys. |
| `tss_overrides` | Manual TSS correction for a given date, takes priority over the computed value without touching the underlying Strava row. |
| `phases` / `workout_menu` | Training phase date ranges and a reusable library of interval structures, used by the AI coach's context. |
| `coach_memory` | The AI coach's persistent memory: `category` (`rule` / `goal` / `observation`), `content`, `active` flag. Seeded with a small set of defaults on first run, extended by the coach itself (subject to human approval) over time. |
| `coach_messages` | Chat history with the AI coach, including any `proposed_json` workout edits and whether they were applied. |

There is deliberately no `completed_workouts` table. An earlier version had one, but it was a lossy derived copy of `strava_activities` that could drift out of sync. Completed-workout data is always computed live from `strava_activities` in `load_all()`.

## Data flow

- `load_all()` in `server.py` aggregates `strava_activities` into a per-day completed-workout dict on every `/api/data` request. This is the only place completed data is read from.
- `POST /api/sync-strava` runs `strava_import.py --forward` as a subprocess and reports how many new activities were added.
- `POST /api/import` replaces `workouts` + `settings` only. It never touches `strava_activities`, so re-importing a plan can't corrupt ride history.
- A JSON export (`training-plan-import.json`) only ever contains `{planned, settings}` for the same reason.
- `training_snapshot.json` is written after every sync (manual or scheduled) as a lightweight, read-only summary of the last 90 days: settings, phases, races, and per-activity detail including HR-zone breakdowns. It exists so that a downstream consumer (e.g. an AI assistant reading the repo) can get current state without needing direct DB access or query logic of its own.
- `auto_sync.ensure_today_synced()` is called at the top of both `load_all()` and `coach_engine.assemble_coach_context()`, so neither the app UI nor the AI coach ever reasons about "today" using data that's stale just because the Sync Strava button wasn't clicked. It checks whether `strava_activities` has a row for today; if not, it triggers a forward sync before the caller proceeds. A 5-minute in-memory cooldown prevents repeated requests from hammering Strava's rate limit when today's ride genuinely hasn't happened yet. The manual "Sync Strava" button still calls `strava_sync()` directly for its richer success/error reporting; `ensure_today_synced()` is a silent, best-effort variant for the automatic case.

## Prescribed-workout compliance (`workout_compliance.py`)

Deciding whether a completed ride actually matches its planned workout used to be done by substring-matching the Strava activity's title against the planned workout's name. Titles are unreliable (renamed, auto-generated, or just whatever the athlete typed), so this was replaced with a check against what was actually recorded.

Zwift and Garmin both insert a lap split at every step boundary of a pushed structured workout (warmup / each interval / each recovery / cooldown). `score_workout()` zips the ride's laps against `workout_profile.parse_workout_segments()`'s planned segment list, in order, and checks each pair's duration for a plausible match (within +/-40%). If fewer than half of the planned work segments (interval/steady kind — warmup/recovery/cooldown aren't scored) have a duration-plausible lap, it concludes the ride wasn't the prescribed workout at all and returns `None`, rather than a misleading number. A free ride, race, or group ride naturally fails this check (its laps, if any, don't correspond to the plan's segment durations); a ride actually executed from the pushed file passes it almost exactly.

For matched work segments, it returns an intensity score: `100 * sum(actual_watts * planned_duration) / sum(target_watts * planned_duration)` across all matched segments — 100% means executed exactly at the prescribed average power, 110% means 10% harder, 90% means 10% easier. This is deliberately an intensity score, not a completion score: a shortened-but-equally-hard interval doesn't get marked down for the shortfall here. `completion_pct` (planned work duration actually covered by matched laps) is reported separately, so "nailed the intensity on 2 of 3 reps before bailing" reads as `102%, 67% completion`, not a single number that hides which one is which.

`server.py` attaches the result to `completed[date]['compliance']` for the day's highest-TSS activity; `coach_engine.py` does the same per day in its 14-day context (`prescribed_workout_compliance`) and folds it into the text summary the LLM reads. The frontend's Past tab shows a color-coded score badge when a match was found, or falls back to the old "Planned: X" note when it wasn't (still useful to see what was skipped, just without pretending to score it). Only laps with `device_watts=1` are used — there's no HR-based fallback; a day with no power-meter data simply gets no score.

## TSS calculation

`calc_activity_tss()` is implemented in both `server.py` (for the live PMC aggregation) and `coach_engine.py` (for coach context), kept in sync manually since they're small and rarely change. Priority order:

1. **Cycling**: normalized power (`weighted_average_watts`) from a power meter if available, else average watts from a power meter, else `suffer_score` as a fallback. (Strava's kJ-based estimate is intentionally *not* used for non-power-meter rides; it under-represents effort badly enough to be worse than the fallback.)
2. **Running**: HR-based TSS (`hrTSS`) using average HR relative to LTHR, else `suffer_score`.
3. **Everything else**: `suffer_score` as a generic proxy.

### Calibration

Checked against a sample of real matched activities (Strava's own suffer-score/TSS vs. this model's output):

| Workout type | Accuracy |
|---|---|
| Sweet Spot | Excellent |
| VO2max | Excellent |
| Threshold | Good |
| Tempo | Good |
| Long outdoor rides | Underestimated: outdoor long rides run longer and hotter than their indoor/trainer equivalents |
| Zwift races | Underestimated: races run harder than a similarly-labeled structured workout |
| Recovery rides | Noisiest category: Strava's auto-matching to the wrong day/activity is the most common cause, not the TSS formula itself |

This is the kind of error pattern you'd expect from a duration-times-intensity model that has no way to know a ride was unusually hard relative to its average power. It's a known, accepted limitation rather than a bug.

## AI coach design

`coach_engine.py` separates **context assembly** (deterministic, pure Python, no LLM involved) from **plan proposal** (the LLM call). The context payload includes:

- Current settings (FTP, LTHR, load-model decay constants)
- 14-day detailed training history with per-activity TSS, intensity factor, and HR
- The upcoming 35-day planned calendar
- Active training phases and target races
- The coach's own persistent memory (active rules/goals/observations only)

Both the Gemini and Claude code paths send this same context and require the model to respond via a single structured tool/function call (`propose_plan_updates`) rather than free text. The schema requires `date`, `action` (`update`/`create`/`delete`), `name`, `tss`, `duration_minutes`, and a reason for every proposed change. Proposals are validated (e.g. dates must be real, required fields present) before being shown to the user, and nothing is written to `workouts` or `coach_memory` until the user explicitly applies the proposal via `/api/coach/apply`. This human-in-the-loop step is intentional: an LLM should be able to *suggest* a training plan change, but never silently mutate the plan.

Gemini additionally uses a model cascade: if the primary model returns a transient error (429/500/503, or an "overloaded" message), the request automatically retries against the next model in the list before giving up.

## UI notes (`training-plan.html`)

- **Past tab**: window ends at *today* (not yesterday), and days are reversed so the most recent appears first. Shows completed Strava data, read-only.
- **Upcoming tab**: filters out any day that already has a completed entry, so a ride that's already happened doesn't also show up as a future plan item.
- Completed rows are clickable and deep-link to the matching Strava activity (`strava_id` is the ID of whichever activity had the highest TSS that day, since some days have multiple activities).

## Workout description convention

Every workout's `notes` field is expected to account for 100% of its `duration_minutes`: warmup plus all intervals plus all recoveries plus cooldown should sum to the total. This isn't enforced in code, but both the planner UI and the AI coach's prompt follow the convention:

```
[warmup] | [main set: reps x duration @ target / recovery @ target] | [cooldown] | [context notes]
```

Example (60 min VO2max session): `15min warmup ramp 135-205W | 5x5min@285W / 3min@155W between sets | 8min cooldown` = 15 + (5x5 + 4x3) + 8 = 60 minutes. The Garmin and Zwift workout generators both parse this structure to build their respective step/interval formats.

## RoboPacer routing (`robopacer.py`)

A locked ERG-mode block longer than about 20 continuous minutes is mentally dead: the power trace doesn't move and there's nothing to react to, even if it's physically appropriate. `robopacer.py` parses a workout's `notes` the same way the Zwift/Garmin generators do and finds the longest *continuous* work bout: the per-rep duration for a `NxM min` repeat group (since recoveries already break those up), or the full duration for a single steady block.

- **Over 20 minutes** (long Z2/endurance/tempo rides): no ERG file is generated. The suggestion is a Zwift RoboPacer to ride with instead, picked by matching the workout's target wattage (converted to W/kg using the athlete's `weight_lbs` setting) against the current 14-pacer roster. RoboPacers are bot-led group rides in Watopia that hold a steady W/kg target on real, dynamically drafted terrain, so the effort stays on-target without an artificially flat power trace.
- **20 minutes or less** (sweet spot, threshold, over-unders, etc.): unchanged, continues to use the structured custom-workout push to Zwift (`zwift_workout.py`) or Garmin Connect (`push_garmin_workout.py`).

`server.py` computes this per planned day in `load_all()` and attaches it as `planned[date]['robopacer']`; the frontend swaps the Zwift/Garmin push buttons for a RoboPacer badge when it's present, and the `/api/zwift/push` and `/api/garmin/push` handlers refuse the push server-side as a defensive backstop. The roster (name -> W/kg) is a hardcoded snapshot and needs a manual update if Zwift changes the lineup again.
