# Blackbox

A local-first personal data system. It continuously records what your devices already know about your life, organizes it into a readable timeline, and answers questions about it in a dashboard or in plain language.

Runs 100% on your PC. No cloud.

## Data sources

| Source | Read via | What it captures |
|---|---|---|
| ActivityWatch | host REST API (`host.docker.internal:5600`) | Active PC window time, clipped to not-AFK intervals |
| Git | `git log` over configured repos | Commits |
| Claude Code | transcript files on disk | Sessions, summarized by a local LLM |
| Antigravity | transcript files on disk | Sessions, summarized by a local LLM |
| iPhone | local iOS backup | Sleep stages, hourly steps, resting HR, HRV, workouts, calls, and texts |

Each source is an adapter that returns events for a time window. Adding a source means writing one adapter.

## Data model

Timestamps are stored in UTC. Views expose local time and a `logical_day` (04:00 to 04:00 in your timezone), so neither the UI nor the LLM does timezone math.

- **Events** — the raw archive: `(start, end, source, kind, identifier, metadata)`. Point events have `end = start`. `identifier` is what the source reported (process name, repo path, phone number). `metadata` keeps every other field the source provided (window titles, commit messages, sleep stage), so nothing you might want later is discarded at ingest. Never edited.
- **Entities** — lookup tables, not a pipeline stage: `entities(id, name, type, category)` and `aliases(identifier -> entity)`. The LLM proposes an entity once for each unseen identifier, and you can correct it. Events are joined to entities at query time, so one correction fixes all past data.
- **Segments** — derived, stored, and rebuildable from events. Each is a stretch of time with a primary entity, secondary entities with their durations, and a short label. Rules decide boundaries: brief interruptions don't break a segment, long AFK gaps and sleep do, and the primary is the entity with the most focused time. The LLM only writes the label. A segment's source events are the events inside its time range.
- **Coverage** — `(source, start, end)` intervals during which a source was actually observed, in a table of its own and written in the same transaction as the events it covers. What counts as covered depends on the source: ActivityWatch while its watchers were running, the phone up to its last backup, git up to the last scan. It stays out of `events` so it can never be summed as activity. It is also the ingestion watermark: the next pull starts where coverage ends.
- **Views** — what the UI and the Ask layer query: `v_events` (events joined to entities, with local time and logical day), `v_segments`, `v_coverage`, and `v_days` (per day: sleep, active time, totals by category, commits, steps, resting HR, HRV, and each source's covered hours). A source's metrics are NULL, not zero, on days it did not cover, and a partly covered day reports its covered hours so totals read as lower bounds. The dashboard timeline shows uncovered time as "no data". The views are flat, consistently named, and documented, so a question never needs a join.

## How it works

**Ingestion.** A scheduler inside the app pulls each source incrementally from where its coverage ends: every few minutes for PC sources, and whenever a new iPhone backup appears. Re-ingesting a window replaces that window's events and coverage in one transaction, so every run is idempotent and events never disagree with coverage. After ingestion, background jobs resolve new identifiers, rebuild affected segments, label them, and write the day's diary entry (`diary/YYYY-MM-DD.md`).

**Ask.** The LLM answers a question by writing read-only SQL against the views, by calling `correlate(series_a, series_b, lag)` where each series is a SQL query returning `(day, value)`, or by running full-text search over summaries and diary entries. Results are charted automatically from their shape and shown with the SQL and the row count. The model never writes chart or analysis code and never reads raw event dumps. A failed query goes back to the model with its error for a retry.

## UI

- **Dashboard** — one view driven by a date range selector (day, week, month, or custom) and optional entity and category filters. It shows the segment timeline for the range, totals by entity and category, and sleep.
- **Ask** — free-form questions.

## Stack

| Piece | Choice | Why |
|---|---|---|
| Runtime | One Docker container, one process | Nothing is installed on the host. Repos, transcripts, and the iPhone backup are mounted read-only, so a bug cannot modify them. `restart: unless-stopped` keeps it running |
| Storage | SQLite (WAL mode) on a Docker named volume | Single user and at most millions of rows. FTS5 gives incremental full-text search, reads stay concurrent with ingestion, and LLMs write its dialect well. The file lives on a named volume because WAL mode is unreliable on a Windows bind mount. DuckDB can attach the same file for ad hoc analysis |
| API | FastAPI | Typed, async, and streams LLM output |
| Frontend | TypeScript SPA with Observable Plot | The timeline needs real interaction: zoom, hover, filter |
| LLM runtime | Ollama, in its own container with GPU passthrough | JSON-schema structured output for classification and labeling. The model is set per task: a small one for batch labeling, the strongest that fits your GPU for Ask |

## Security

The database is the most sensitive data you own.

- The container's port is published on the host's `127.0.0.1` only. The app rejects requests with unexpected `Host` headers (blocks DNS rebinding from web pages) and sends no CORS headers.
- Source directories are mounted read-only.
- LLM-written SQL runs on a read-only connection.
- Use full-disk encryption (BitLocker).

## Running

```
docker compose up -d                                         # app, scheduler, and web UI at http://localhost:8080
docker compose exec app blackbox ingest --date YYYY-MM-DD    # re-ingest a logical day
docker compose exec app blackbox rebuild --date YYYY-MM-DD   # rebuild segments and labels for a day
```

Docker Desktop starts at login, and the restart policy brings the app back up.

## Configuration

`config.toml` holds timezone, day boundary, repo paths, transcript directories, iPhone backup directory, and the model for each task. Paths are container paths. The host folders behind them are mounted read-only in `docker-compose.yml`.

Secrets live in an untracked `.env`:

- `IPHONE_BACKUP_PASSWORD` — password for encrypted iPhone local backup (optional if unencrypted)
- `SELF_PHONE` — your 10-digit phone number (distinguishes you from contacts in message threads)

## Tests

```
docker compose run --rm app pytest
```