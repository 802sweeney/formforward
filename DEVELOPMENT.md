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
| `training_docs` | The coach's two standing documents, keyed `athlete_profile` and `coaching_method` (markdown `content`, `updated_at`). Seeded from defaults in `coach_engine.py`, edited in the web app under Training Rules. |
| `coach_memory` | Coach notes: observations the coach saves mid-conversation (`category`, `content`, `active` flag). Saved as soon as the coach makes them; the athlete can disable or delete them under Training Rules -> Coach Notes. |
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

## Repeat-group parsing (`zwift_workout.parse_repeat_group`)

Workout notes are parsed by three consumers -- the preview chart (`workout_profile.py`), the Zwift `.zwo` builder and the Garmin push -- and they once each carried their own copy of the "Nx M min / R min recovery" regex. `parse_repeat_group()` is now the one shared parser for that step; each consumer only converts its descriptions into its own intensity (FTP ratio or zone). It handles:

- **Separators outside parentheses only.** Over-unders are written as `3x10 min over-unders (2 min @ 240W / 1 min @ 285W, repeating) with 4 min Z1 recoveries`; the old regex took the `/` inside the parentheses as the work/recovery split, producing 10-min sweet-spot reps with 1-min threshold "recoveries" and no real recoveries -- in the chart *and* the pushed Zwift/Garmin files.
- **Over/under alternation.** A `(A min @ X / B min @ Y)` group inside the work description expands each rep into alternating A/B blocks filling the rep's duration (the last block truncated). Zwift gets these as unrolled `SteadyState`s, since `IntervalsT` only holds one on/off pair; Garmin gets them as steps inside the repeat group.
- **Tails.** `+ 8 min Z2 bridge` after the recoveries becomes its own block (`kind: 'bridge'` in the preview, which `workout_compliance` doesn't score as work). These were previously dropped.
- **Whether the last rep has a recovery.** Notes are inconsistent: `3x10 ... with 4 min recoveries (42 min)` means three recoveries, `3x12 ... with 4 min recoveries (44 min)` means two. The stated block total (or the main set's leading `50 min:` minus the tail) decides; with no total stated, every rep gets one, as before.

## Post-workout feedback (`workout_feedback`)

Feedback records how a ride *felt* and what went into it; how well it was *executed* already comes from `workout_compliance`. Keeping those separate is the point: 102% intensity at effort 2 ("Moderate") and 102% at effort 4 ("Very hard") are very different days, and that pairing is what's meant to drive decisions about workout ordering and fueling.

| Field | Values | Purpose |
|---|---|---|
| `effort` | 1 Easy · 2 Moderate · 3 Hard · 4 Very hard · 5 Blew up | Session RPE. Labels are anchored so the scale means the same thing over time. Required. |
| `legs` | fresh / normal / heavy | How legs felt *at the start*, to separate "the workout was hard" from "I started tired" |
| `limiters` | JSON list of legs / breathing / energy / motivation | Not currently collected (removed from both forms); the column and `save_feedback()` support are kept in case it comes back |
| `bottle` | water / mix | On-bike fueling |
| `meal`, `meal_timing` | free text; fasted / <1h / 1-2h / 2-3h / 3h+ | Last meal before the ride and how long before |
| `notes` | free text | |

The labels live in three places that must stay in sync: `coach_engine.EFFORT_LABELS`, `today.html`'s `EFFORT`, and `training-plan.html`'s `FB_EFFORT`. Allowed values are validated server-side in `save_feedback()`.

Both the main app's modal and `/today`'s bottom sheet prompt for any completed ride since `feedback_start_date` without feedback. The phone page asks every time it's opened (skipping only lasts until the app is closed and reopened); bottle and meal timing are pre-filled from the last answer, and past meals are offered as suggestions. The coach sees all fields in its 14-day summary via `feedback_summary()`.

The table replaced an earlier 1-5 `rating` meaning "how well it went". That meaning doesn't carry over to effort, so `init_db()` drops the old table and resets `feedback_start_date` rather than migrating it.

## Phone view (`/today`, `today.html`)

A single-screen, phone-first page for the most common use: "what am I riding today?" It shows today's workout (name, duration/TSS, power profile, the notes split into warmup / main set / cooldown steps), a one-card recap of yesterday (actual ride, compliance score, feedback, or a warning if a planned session has no recorded ride), a one-line preview of tomorrow, and a freshness strip.

`GET /api/today` returns just those three days from `load_all()` plus `last_sync` (when `strava_import.py --forward` last completed without hitting a rate limit, stored as `last_forward_sync` in `strava_sync`) and the newest stored activity. The freshness dot is green only when Strava was checked today *and* yesterday's planned session has a matching ride; anything else is amber, since today's plan may be assuming a ride the app never saw. Like `/api/data`, it calls `ensure_today_synced()` first.

The server binds to `127.0.0.1` only, so the phone reaches it through Tailscale (`tailscale serve --bg 5678`) rather than by opening the port on the LAN. That keeps the coach and write endpoints off the local network without adding auth to the app.

## Season plan (`season.py`, `season_planner.py`)

The Long-term screen builds the season backward from the athlete's important dates (`season_events`: races with A/B/C priority, plus away dates).

- **Draft:** the coach (`propose_season_plan`) lays out back-to-back phases (`season_phases`) through the A race. Each phase has a weekly TSS range, allowed workout types and a weekly pattern. It also sets a target, kind and focus for every Monday (`season_weeks`). `season.check_season` validates the shape. The athlete can redraft with comments, then "Use this plan" activates it (`season.activate`). Activation deletes planned workouts from next Monday on and mirrors the phases into the legacy `phases` table.
- **Rolling 4-week grid:** only the current week plus `GRID_WEEKS_AHEAD` (3) weeks have workouts. `season_planner.start_generation(auto=True)` runs on every `/api/data` and `/api/season` load. When a week ends, the next one enters the window and the coach writes it (`propose_week`) with no approval. TSS is computed from each workout's structure (`TSS_CALIBRATION`), not taken from the model. `season.check_week` checks the duration math, phase-allowed types, the weekly TSS target (±10%), back-to-back high intensity, at most 3 quality days, and rest on away dates. Failures go back to the model up to `MAX_ATTEMPTS` times; a week that still fails is left empty with a note.
- **Background jobs:** both jobs run in a thread, since `server.py` is single-threaded and each LLM call takes a minute or more. The UI polls `/api/season`. A failed auto-generation isn't retried on page load for 30 minutes.
- **Day-to-day coach:** sees the active season as `season_plan` in its context. Its edit window is 28 days, and `validate_proposals` rejects workout types the phase doesn't allow.
- **Workout types:** `season.workout_type` (`WORKOUT_TYPES`, `HIGH_INTENSITY`, `QUALITY`) is the single classifier for phase rules. Workout names must make the type obvious, and the shared `coach_engine.WORKOUT_FORMAT` tells both coaches so.

## Overreach notes (`overreach.py`)

The athlete likes to beat the planned workout, so going over plan is never flagged on its own. `overreach.event_for` fires only on cause and effect:
- **Cause:** a ride within the 3 days before was 25%+ (and 20+ TSS) over plan, or 40+ TSS on a rest or unplanned day, or intervals at 110%+ of target.
- **Effect:** since the last ride, a key session (`season.QUALITY`) was skipped, or this ride's key session finished under 90% of the planned work or under 95% intensity.

Missed sessions are attributed to the first ride after them, so they aren't repeated on every card. A second event within 28 days escalates the wording to "a pattern."

The note is shown at the top of the post-workout feedback card (`coach_note` in `/api/today`, `coachNotes` in `/api/data`) for the ride that suffered. That's the one place the athlete reliably looks at a past ride, so it's built from the numbers to be instant, not written by the LLM. The events also go to the day-to-day coach and to weekly generation as `overreach_events_last_4_weeks`.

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

The coach is for day-to-day advice and small adjustments to the next 14 days. It doesn't build long-term plans (yet).

**Who owns what.** This split is the point of the design. Earlier versions let the coach accumulate "rules" the athlete had to teach it, and those contradicted each other and the hardcoded prompt.

- **Athlete profile** (`training_docs.athlete_profile`): facts only the athlete knows, such as body, equipment, time available, events, and preferences. No coaching decisions.
- **Coaching method** (`training_docs.coaching_method`): how the coach decides rest days, ordering, intensity, reactions to feedback, and how workouts are built. Defaults to `COACHING_METHOD_DEFAULT`.
- **Arithmetic belongs to the app.** `validate_proposals()` builds each proposed workout with `parse_workout_segments`, the same parse behind the Zwift/Garmin export, and rejects any whose total doesn't match `duration_minutes`. On Claude, rejected proposals go back to the model as an `is_error` tool_result, and it retries up to `MAX_PROPOSAL_RETRIES` times before the athlete sees anything. The upcoming calendar in the context also flags existing days whose notes build to the wrong length (`duration_mismatch`).

Both documents go into the system prompt on every request. The context message also carries settings (minus API keys), 14 days of rides with compliance and feedback, active phases and races, coach notes, and the 35-day upcoming calendar.

**Proposals.** Changes go through the `propose_plan_updates` tool and are only written to `workouts` when the athlete taps Apply (`/api/coach/apply`). The prompt forbids describing a proposal as saved. Coach notes (`new_memory_items`) are saved immediately in `/api/coach/chat`. They used to wait for Apply, so anything said in a reply without a workout change was lost.

**Models.** The default is `claude-opus-5-5`. The Opus/Sonnet 5.5 models (`CLAUDE_ADAPTIVE_MODELS`) reject forced `tool_choice` and always think, so they run with `tool_choice: auto`, `effort: high`, and server-side refusal fallback. Older models keep the keyword-based forced tool call. Gemini uses a model cascade: if the primary model returns a transient error (429/500/503, or an "overloaded" message), the request retries against the next model in the list. Gemini has no self-correction loop; failed proposals are dropped, and the reason is appended to the reply.

## UI notes (`training-plan.html`)

- **Past tab**: window ends at *today* (not yesterday), and days are reversed so the most recent appears first. Shows completed Strava data, read-only.
- **Upcoming tab**: filters out any day that already has a completed entry, so a ride that's already happened doesn't also show up as a future plan item.
- Completed rows are clickable and deep-link to the matching Strava activity (`strava_id` is the ID of whichever activity had the highest TSS that day, since some days have multiple activities).

## Workout description convention

Every workout's `notes` field is expected to account for 100% of its `duration_minutes`: warmup plus all intervals plus all recoveries plus cooldown should sum to the total. The AI coach's proposals are checked against this in code (see AI coach design); hand edits in the planner aren't:

```
[warmup] | [main set: reps x duration @ target / recovery @ target] | [cooldown] | [context notes]
```

Example (60 min VO2max session): `15min warmup ramp 135-205W | 5x5min@285W / 3min@155W between sets | 8min cooldown` = 15 + (5x5 + 4x3) + 8 = 60 minutes. The Garmin and Zwift workout generators both parse this structure to build their respective step/interval formats.

## RoboPacer routing (`robopacer.py`)

A locked ERG-mode block longer than about 20 continuous minutes is mentally dead: the power trace doesn't move and there's nothing to react to, even if it's physically appropriate. `robopacer.py` parses a workout's `notes` the same way the Zwift/Garmin generators do and finds the longest *continuous* work bout: the per-rep duration for a `NxM min` repeat group (since recoveries already break those up), or the full duration for a single steady block.

- **Over 20 minutes** (long Z2/endurance/tempo rides): no ERG file is generated. The suggestion is a Zwift RoboPacer to ride with instead, picked by matching the workout's target wattage (converted to W/kg using the athlete's `weight_lbs` setting) against the current 14-pacer roster. RoboPacers are bot-led group rides in Watopia that hold a steady W/kg target on real, dynamically drafted terrain, so the effort stays on-target without an artificially flat power trace.
- **20 minutes or less** (sweet spot, threshold, over-unders, etc.): unchanged, continues to use the structured custom-workout push to Zwift (`zwift_workout.py`) or Garmin Connect (`push_garmin_workout.py`).

`server.py` computes this per planned day in `load_all()` and attaches it as `planned[date]['robopacer']`; the frontend swaps the Zwift/Garmin push buttons for a RoboPacer badge when it's present, and the `/api/zwift/push` and `/api/garmin/push` handlers refuse the push server-side as a defensive backstop. The roster (name -> W/kg) is a hardcoded snapshot and needs a manual update if Zwift changes the lineup again.
