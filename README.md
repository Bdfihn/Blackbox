# Blackbox

Your devices already record most of your life: what's on screen, what you commit, how you sleep, who you talk to. Blackbox collects that record, turns it into something you can read, and lets you check your memory against it.

Memory is vivid but lossy and biased. The record is complete but meaningless on its own. Blackbox is useful where the two disagree: the week that felt productive but was mostly context switching, the "early night" that started at 1:40.

Runs 100% on your PC. No cloud.

## What it's for

Four kinds of question, in the order people ask them:

1. **Recall** — what happened? Reconstruct any stretch of time, at whatever resolution fits it: a week as days, a day as activities.
2. **Accounting** — how much? Time spent on any game, project, category, or person, over any range, and how that changes.
3. **Relationships** — does one thing go with another? Late-night screen time against sleep, a project against hours worked, exercise against resting heart rate.
4. **Noticing** — what changed that I didn't ask about? People don't know what to look for, so the app compares each range to your own baseline and surfaces the biggest differences.

The data will sometimes be wrong: a video left playing, a launcher counted as a game. Fixing it has to be cheap and has to fix the past too.

## Principles

- **Code computes every number.** The LLM classifies, names, turns questions into queries, and writes prose around figures it is given. It never adds, averages, or estimates. A small local model is bad at arithmetic, and you can't check a number you can't trace.
- **Only raw events and your corrections are permanent.** Everything derived from them can be thrown away and rebuilt, so a better rule or a correction changes all of history, not just new data.
- **Missing is not zero.** Every source records when it was actually watching. A day with no phone backup has unknown sleep, not zero sleep, and the UI shows the difference.
- **Summaries are generated, not stored.** There are no diary files. A summary of any range is written on request from current data, so it reflects every correction and works for a day, a week, or a quarter equally.
- **Every answer shows its work.** Charts and figures come with the query and the rows behind them.

## Data sources

| Source | Read via | What it captures |
|---|---|---|
| ActivityWatch | host REST API (`host.docker.internal:5600`) | Focused window and browser tab, clipped to not-AFK intervals |
| Git | `git log` over configured repos | Commits |
| Claude Code | transcript files on disk | Sessions, summarized by a local LLM |
| Antigravity | transcript files on disk | Sessions, summarized by a local LLM |
| iPhone | local iOS backup | Sleep stages, hourly steps, resting HR, HRV, workouts, calls, and texts |
| iPhone Photos | local iOS backup | Photos you took with the camera: when, Apple's place name, and a thumbnail. They explain time away from the PC and never add time |

Each source is an adapter that returns events and coverage for a time window. Adding a source means writing one adapter.

### What it can't see

Knowing the blind spots matters as much as the data, because they limit what any answer can claim.

- ActivityWatch sees only the focused window. Audio or video playing in the background while you do something else is undercounted.
- iOS backups don't include per-app phone usage (Screen Time), so phone scrolling is invisible. Only PC browsing can show it.
- Phone data is only as fresh as the last backup.

## Data model

Four layers, from raw to readable. Timestamps are stored in UTC. Views expose local time and a `logical_day` that starts at `day_boundary_hour` (07:00) in your timezone, so a late night stays on the day it started, and neither the UI nor the LLM does timezone math.

- **Events** — the permanent archive: `(start, end, source, kind, identifier, metadata)`. `identifier` is whatever the source reported (process name, site, repo, phone number). `metadata` keeps every other field (window title, commit message, sleep stage). Never edited.
- **Subjects** — what time is spent on: a game, a repo, a site, a person, sleep. Many identifiers map to one subject (`LeagueClient.exe` and `League of Legends.exe` are one game), and each subject has a type and a category. Known identifiers are matched by rule; the LLM proposes a subject once for each new one. Your edits (rename, merge, recategorize) override both and apply to all past events.
- **Activities** — how a day divides up: continuous stretches of time with a main subject and side subjects, such as an afternoon of coding with chat and docs alongside. Rules set the boundaries: short interruptions don't break an activity, and long idle gaps and sleep do. The main subject is the one with the most focused time. The LLM only writes the activity's short title. Activities are rebuilt whenever their events or subjects change, except for titles you've edited.
- **Days** — one row per logical day of computed measures: the sleep you woke up from that day (the night before, as Apple Health counts it), focused time by category, commits, steps, resting HR, HRV, messages, and each source's covered hours. This is the unit for relationships. A measure is NULL on days its source didn't cover.

Coverage — `(source, start, end)` intervals a source was observing — lives in its own table, so it can never be summed as activity. It doubles as the ingestion watermark.

The UI and Ask read only flat, documented views over these layers (`v_events`, `v_activities`, `v_days`, `v_coverage`), so no question needs a join.

## Pipeline

One scheduler inside the app runs three steps, continuously rather than as a nightly batch:

1. **Ingest** — each source adapter pulls from where its coverage ends: every few minutes for PC sources, and whenever a new iPhone backup appears. Re-ingesting a window replaces its events and coverage in one transaction, so every run is idempotent.
2. **Resolve** — map new identifiers to subjects.
3. **Build** — rebuild the activities of every day the new events touched, and title them.

## UI

A date range control (day, week, month, custom, with previous and next) drives every page.

- **Overview** — a short summary of the range, written on request from its activities and day measures. Beside it, what changed against your trailing four-week baseline, and the top subjects by time.
- **Timeline** — one row per day with hours across, activities as colored blocks, sleep as a band, and unobserved time hatched. Hover shows an activity's side subjects; click opens its events.
- **Subject** — one page per subject, reachable by clicking it anywhere: time over the range, the activities it appears in, when in the day it happens, and when you started and last did it.
- **Sleep and body** — bedtime and wake time with their consistency, duration and stages, resting HR and HRV trends.
- **Ask** — questions the pages don't answer.

Corrections happen where you notice the problem. Rename, merge, or recategorize a subject, or retitle an activity, from whatever page shows it.

## Ask

The LLM answers a question by calling tools, never by reading raw events or writing analysis code:

- `query(sql)` — read-only SQL against the views.
- `compare(condition, outcome, lag)` — splits days by a condition (such as more than an hour of gaming after 22:00) and compares an outcome (such as that night's sleep) between the two groups. It reports each group's size and the difference, and flags results from too few days to trust. A split like "6.1 h on those nights, 7.3 h otherwise, 9 vs 21 nights" is easier to read and harder to over-trust than a correlation coefficient.
- `search(text)` — full-text search over window titles, commit messages, and AI session summaries.

Results are charted from their shape and shown with the query and the rows. A failed query goes back to the model with its error for a retry. When the data can't answer a question, for example because the source wasn't covering those days, the answer says so.

## Stack

| Piece | Choice | Why |
|---|---|---|
| Runtime | One Docker container, one process | Nothing is installed on the host. Sources are mounted read-only, so a bug cannot modify them. `restart: unless-stopped` keeps it running |
| Storage | SQLite (WAL mode) on a Docker named volume | Single user and at most millions of rows. FTS5 covers text search, reads stay concurrent with ingestion, and LLMs write its dialect well. WAL mode is unreliable on a Windows bind mount, hence the named volume |
| No vector store | — | Most questions here are about quantities and time, which need SQL, not retrieval. Full-text search covers lookups by name |
| API | FastAPI | Typed, async, and streams LLM output |
| Frontend | TypeScript SPA with Observable Plot | The timeline needs real interaction: zoom, hover, click-through |
| LLM runtime | Ollama, in its own container with GPU passthrough | JSON-schema structured output for classification and titles. The model is set per task: a small one for batch work, the strongest that fits your GPU for Ask |

## Security

The database is the most sensitive data you own.

- The container's port is published on the host's `127.0.0.1` only. The app rejects requests with unexpected `Host` headers (blocks DNS rebinding from web pages) and sends no CORS headers.
- Source directories are mounted read-only. The only writable host folder is the one for database backups.
- LLM-written SQL runs on a read-only connection.
- Use full-disk encryption (BitLocker).

## Running

```
docker compose up -d                                         # app, scheduler, and web UI at http://localhost:8080
docker compose exec app blackbox ingest --date YYYY-MM-DD    # re-ingest a logical day
docker compose exec app blackbox rebuild --date YYYY-MM-DD   # rebuild activities for a day
```

Docker Desktop starts at login, and the restart policy brings the app back up.

The app copies its database to `Documents\Blackbox Backups` once a day and keeps the last seven copies. To restore one, stop the app and replace the live database with it:

```
docker compose stop app
docker compose run --rm --no-deps app sh -c "rm -f /data/blackbox.db-wal /data/blackbox.db-shm && cp /app/db_backups/blackbox-YYYY-MM-DD.db /data/blackbox.db"
docker compose start app
```

## Configuration

`config.toml` holds timezone, day boundary, source paths, and the model for each task. Paths are container paths. The host folders behind them are mounted read-only in `docker-compose.yml`.

Secrets live in an untracked `.env`:

- `IPHONE_BACKUP_PASSWORD` — password for an encrypted iPhone local backup (optional if unencrypted)
- `SELF_PHONE` — your 10-digit phone number (distinguishes you from contacts in message threads)

## Tests

```
docker compose run --rm app pytest
```
