import asyncio
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
import json
import logging
import os
from pathlib import Path
from typing import AsyncIterator
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.background import BackgroundTask
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .activities import get_activity_detail
from .ask import DailySuggestions, stream_ask
from .config import MODEL_ROLES, AppConfig, load_config, with_overrides
from .db import connect_ro, connect_rw, days_select, init_db, read_settings, regroup_days, write_settings
from .gaps import activity_subjects, open_gaps, photo_ref, photos_between, place_segments, reopen_answer, reviewed_segments, save_answer, seed_activity_subjects
from .llm import OllamaGateway
from .pipeline import Pipeline, scheduler_loop
from .sources.iphone_photos import valid_photo_id
from .subjects import list_subjects, reassign_alias, subject_detail, update_subject
from .tz import UTC, format_utc, logical_day_bounds, logical_day_for_dt, parse_utc

log = logging.getLogger(__name__)

_ALLOWED_HOSTNAMES = frozenset({"localhost", "127.0.0.1", "testserver"})


class AskTurn(BaseModel):
    question: str
    answer: str = ""
    queries: list[str] = []


class AskRequest(BaseModel):
    question: str
    history: list[AskTurn] = []


class ActivityPatch(BaseModel):
    title: str


class AnswerReopen(BaseModel):
    keep_text: bool


class SubjectUpdate(BaseModel):
    name: str | None = None
    type: str | None = None
    category: str | None = None


class AliasUpdate(BaseModel):
    subject_id: int | None = None
    name: str | None = None
    type: str | None = None
    category: str | None = None


class GapDraft(BaseModel):
    start: str
    end: str
    text: str


class GapSegment(BaseModel):
    time: str
    subject: str
    title: str


class GapAnswer(BaseModel):
    start: str
    end: str
    text: str = ""
    segments: list[GapSegment] = []


class SettingsUpdate(BaseModel):
    day_boundary_hour: int | None = None
    models: dict[str, str] | None = None


def _restart_process() -> None:
    os._exit(0)


class IngestRequest(BaseModel):
    date: str


def _valid_date(raw: str) -> str:
    try:
        return date.fromisoformat(raw).isoformat()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid date: {raw}") from exc


def create_app(cfg: AppConfig | None = None, runner: Pipeline | None = None, restart=_restart_process) -> FastAPI:
    base = cfg or load_config()
    config = with_overrides(base, read_settings(base.db_path))
    llm = OllamaGateway(config)
    pipe = runner or Pipeline(config, llm=llm)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        conn = connect_rw(config.db_path)
        try:
            init_db(conn, config.tz, config.day_boundary_hour)
            built = conn.execute("SELECT value FROM settings WHERE key = 'built_boundary'").fetchone()
            if built and int(built["value"]) != config.day_boundary_hour:
                regroup_days(conn, config.tz, config.day_boundary_hour)
            write_settings(conn, {"built_boundary": str(config.day_boundary_hour)})
            seed_activity_subjects(conn)
        finally:
            conn.close()

        stop_event = asyncio.Event()
        task = None
        if os.getenv("BLACKBOX_DISABLE_SCHEDULER") != "1":
            task = asyncio.create_task(scheduler_loop(pipe, config, stop_event))
        try:
            yield
        finally:
            stop_event.set()
            if task is not None:
                try:
                    await task
                except Exception:
                    pass

    app = FastAPI(title="Blackbox", lifespan=lifespan)
    app.state.config = config
    app.state.runner = pipe
    app.state.llm = llm

    @app.middleware("http")
    async def verify_host_header(request: Request, call_next):
        host_header = request.headers.get("host", "")
        hostname = (urlsplit(f"//{host_header}").hostname or "").lower()
        if hostname not in _ALLOWED_HOSTNAMES:
            return JSONResponse({"detail": "Invalid Host header"}, status_code=403)
        response = await call_next(request)
        if not request.url.path.startswith("/assets/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.get("/api/health")
    def health():
        conn = connect_ro(config.db_path)
        try:
            ev_count = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            activity_count = conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0]
            wm_rows = conn.execute(
                "SELECT source, MAX(end) AS watermark FROM coverage GROUP BY source ORDER BY source"
            ).fetchall()
            watermarks = {r["source"]: r["watermark"] for r in wm_rows}
        finally:
            conn.close()
        today = logical_day_for_dt(datetime.now(UTC), config.tz, config.day_boundary_hour)
        return {
            "status": "ok",
            "timezone": config.timezone,
            "day_boundary_hour": config.day_boundary_hour,
            "today": today,
            "events": ev_count,
            "activities": activity_count,
            "watermarks": watermarks,
            "data_version": pipe.data_version,
            "scheduler": pipe.status,
        }

    @app.get("/api/dashboard")
    def dashboard(
        start: str | None = Query(default=None),
        end: str | None = Query(default=None),
        category: str | None = Query(default=None),
        subject_category: str | None = Query(default=None),
    ):
        today = logical_day_for_dt(datetime.now(UTC), config.tz, config.day_boundary_hour)
        start_day = _valid_date(start) if start else (date.fromisoformat(today) - timedelta(days=6)).isoformat()
        end_day = _valid_date(end) if end else today
        if start_day > end_day:
            start_day, end_day = end_day, start_day

        window = {
            "start": start_day,
            "end": end_day,
            "lo": (date.fromisoformat(start_day) - timedelta(days=1)).isoformat(),
            "hi": (date.fromisoformat(end_day) + timedelta(days=2)).isoformat(),
        }
        conn = connect_ro(config.db_path)
        try:
            days = [
                dict(r)
                for r in conn.execute(
                    f"SELECT * FROM ({days_select(ranged=True)}) ORDER BY logical_day ASC",
                    window,
                ).fetchall()
            ]

            rows_start = logical_day_bounds(start_day, config.tz, config.day_boundary_hour)[0]
            rows_end = logical_day_bounds(end_day, config.tz, config.day_boundary_hour)[1]
            act_clauses = ["((logical_day >= ? AND logical_day <= ?) OR (end > ? AND start < ?))"]
            act_params: list = [start_day, end_day, format_utc(rows_start), format_utc(rows_end)]
            if category:
                act_clauses.append("category = ?")
                act_params.append(category)

            activities = [
                dict(r)
                for r in conn.execute(
                    f"SELECT * FROM v_activities WHERE {' AND '.join(act_clauses)} ORDER BY start ASC",
                    act_params,
                ).fetchall()
            ]

            coverage = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM v_coverage WHERE logical_day >= ? AND logical_day <= ? ORDER BY start ASC",
                    (start_day, end_day),
                ).fetchall()
            ]

            ev_clauses = [
                "start >= ?",
                "start < ?",
                "logical_day >= ?",
                "logical_day <= ?",
                "(source = 'activitywatch' OR kind = 'workout')",
            ]
            ev_params: list = [window["lo"], window["hi"], start_day, end_day]
            note_clauses = ["logical_day >= ?", "logical_day <= ?", "json_extract(details, '$.note') = 1"]
            note_params: list = [start_day, end_day]
            for cat in (category, subject_category):
                if cat:
                    ev_clauses.append("category = ?")
                    ev_params.append(cat)
                    note_clauses.append("category = ?")
                    note_params.append(cat)

            subject_totals = [
                dict(r)
                for r in conn.execute(
                    f"""
                    SELECT subject_id, subject, subject_type, category,
                           ROUND(SUM(secs), 1) AS total_secs,
                           COUNT(*) AS event_count
                    FROM (
                        SELECT subject_id, subject, subject_type, category, duration_secs AS secs
                        FROM v_events
                        WHERE {' AND '.join(ev_clauses)}
                        UNION ALL
                        SELECT main_subject_id, main_subject, main_subject_type, category, focused_secs
                        FROM v_activities
                        WHERE {' AND '.join(note_clauses)}
                    )
                    GROUP BY subject_id, subject, subject_type, category
                    ORDER BY total_secs DESC
                    LIMIT 25
                    """,
                    ev_params + note_params,
                ).fetchall()
            ]

            category_totals = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT category, ROUND(SUM(secs), 1) AS total_secs
                    FROM (
                        SELECT category, duration_secs AS secs
                        FROM v_events
                        WHERE start >= ? AND start < ? AND logical_day >= ? AND logical_day <= ?
                          AND (source = 'activitywatch' OR kind = 'workout')
                        UNION ALL
                        SELECT category, focused_secs
                        FROM v_activities
                        WHERE logical_day >= ? AND logical_day <= ? AND json_extract(details, '$.note') = 1
                    )
                    GROUP BY category
                    ORDER BY total_secs DESC
                    """,
                    (window["lo"], window["hi"], start_day, end_day, start_day, end_day),
                ).fetchall()
            ]

            sleep_stages = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT a.logical_day, e.start_local, e.end_local, e.duration_secs,
                           CASE WHEN e.kind = 'sleep_awake' THEN 'awake'
                                ELSE COALESCE(json_extract(e.metadata, '$.stage'), 'asleep') END AS stage
                    FROM v_activities a
                    JOIN v_events e
                      ON e.source = 'iphone_health'
                     AND e.kind IN ('sleep', 'sleep_awake')
                     AND e.start >= a.start AND e.start < a.end
                    WHERE a.category = 'sleep' AND a.logical_day >= ? AND a.logical_day <= ?
                    ORDER BY e.start ASC
                    """,
                    (start_day, end_day),
                ).fetchall()
            ]

            photos = [photo_ref(p) for p in photos_between(conn, rows_start, rows_end, config.tz)]
        finally:
            conn.close()

        return {
            "start": start_day,
            "end": end_day,
            "days": days,
            "activities": activities,
            "coverage": coverage,
            "subject_totals": subject_totals,
            "category_totals": category_totals,
            "sleep_stages": sleep_stages,
            "photos": photos,
        }

    @app.get("/api/activities/{activity_id}")
    def activity_detail(activity_id: int):
        conn = connect_ro(config.db_path)
        try:
            detail = get_activity_detail(conn, activity_id)
            if detail:
                found = photos_between(conn, parse_utc(detail["start"]), parse_utc(detail["end"]), config.tz)
                detail["photos"] = [photo_ref(p) for p in found]
        finally:
            conn.close()
        if not detail:
            raise HTTPException(status_code=404, detail="Activity not found")
        return detail

    @app.get("/api/photos/{photo_id}.jpg")
    def photo_thumbnail(photo_id: str):
        path = config.photos_dir / f"{photo_id}.jpg"
        if not valid_photo_id(photo_id) or not path.is_file():
            raise HTTPException(status_code=404, detail="Photo not found")
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})

    @app.patch("/api/activities/{activity_id}")
    def patch_activity(activity_id: int, body: ActivityPatch):
        title = body.title.strip()
        if not title:
            raise HTTPException(status_code=400, detail="Title cannot be empty")
        conn = connect_rw(config.db_path)
        try:
            row = conn.execute("SELECT id, logical_day, main_fallback_name FROM activities WHERE id = ?", (activity_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Activity not found")
            with conn:
                conn.execute(
                    "UPDATE activities SET title = ?, title_source = 'user' WHERE id = ?",
                    (title, activity_id),
                )
                conn.execute(
                    "DELETE FROM fts_search WHERE doc_type = 'activity' AND doc_id = ?",
                    (str(activity_id),),
                )
                conn.execute(
                    "INSERT INTO fts_search (doc_type, doc_id, logical_day, source, title, body) VALUES (?, ?, ?, ?, ?, ?)",
                    ("activity", str(activity_id), row["logical_day"], "activities", row["main_fallback_name"], title),
                )
            updated = conn.execute("SELECT * FROM v_activities WHERE id = ?", (activity_id,)).fetchone()
            return dict(updated)
        finally:
            conn.close()

    @app.post("/api/activities/{activity_id}/reopen")
    async def reopen_activity_answer(activity_id: int, body: AnswerReopen):
        conn = connect_rw(config.db_path)
        try:
            row = conn.execute(
                "SELECT start, end FROM activities WHERE id = ? AND json_extract(details, '$.note') = 1", (activity_id,)
            ).fetchone()
            reopened = row is not None and reopen_answer(
                conn, parse_utc(row["start"]), parse_utc(row["end"]), body.keep_text, config.tz, config.day_boundary_hour
            )
        finally:
            conn.close()
        if not reopened:
            raise HTTPException(status_code=404, detail="Not an away answer")
        await asyncio.to_thread(pipe.rebuild_stale_activities)
        return {"reopened": True}

    @app.get("/api/subjects")
    def get_subjects():
        conn = connect_ro(config.db_path)
        try:
            return {"subjects": list_subjects(conn)}
        finally:
            conn.close()

    @app.get("/api/subjects/{subject_id}")
    def get_subject(subject_id: int, start: str = Query(), end: str = Query()):
        conn = connect_ro(config.db_path)
        try:
            detail = subject_detail(conn, subject_id, _valid_date(start), _valid_date(end))
        finally:
            conn.close()
        if not detail:
            raise HTTPException(status_code=404, detail="Subject not found")
        return detail

    @app.put("/api/subjects/{subject_id}")
    def put_subject(subject_id: int, body: SubjectUpdate):
        conn = connect_rw(config.db_path)
        try:
            updated = update_subject(conn, subject_id, name=body.name, etype=body.type, category=body.category)
        finally:
            conn.close()
        if not updated:
            raise HTTPException(status_code=404, detail="Subject not found")
        return updated

    @app.put("/api/aliases/{identifier:path}")
    async def put_alias(identifier: str, body: AliasUpdate):
        conn = connect_rw(config.db_path)
        try:
            result = reassign_alias(
                conn,
                identifier,
                subject_id=body.subject_id,
                name=body.name,
                etype=body.type,
                category=body.category,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            conn.close()
        await asyncio.to_thread(pipe.rebuild_stale_activities)
        return result

    @app.post("/api/ingest")
    async def trigger_ingest(body: IngestRequest):
        day = _valid_date(body.date)
        touched = await asyncio.to_thread(pipe.ingest_day, day)
        return {"ingested": day, "touched_days": touched}

    @app.get("/api/gaps")
    def get_gaps():
        conn = connect_ro(config.db_path)
        try:
            return {"gaps": open_gaps(conn, config.tz, config.day_boundary_hour, datetime.now(UTC))}
        finally:
            conn.close()

    def _gap_bounds(raw_start: str, raw_end: str) -> tuple[datetime, datetime]:
        try:
            start, end = parse_utc(raw_start), parse_utc(raw_end)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid gap times") from exc
        if end <= start:
            raise HTTPException(status_code=400, detail="Gap must end after it starts")
        return start, end

    @app.post("/api/gaps/draft")
    async def draft_gap(body: GapDraft):
        start, end = _gap_bounds(body.start, body.end)
        text = body.text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="Say what you did")
        conn = connect_ro(config.db_path)
        try:
            activities = activity_subjects(conn, text)
        finally:
            conn.close()
        clock = "%a %I:%M %p"
        segments = await asyncio.to_thread(
            llm.extract_note, text, start.astimezone(config.tz).strftime(clock), end.astimezone(config.tz).strftime(clock), activities
        )
        if not segments:
            raise HTTPException(status_code=502, detail="Couldn't read that. Try saying it differently.")
        placed = place_segments(segments, start, end, config.tz)
        return {
            "segments": [{k: seg[k] for k in ("time", "subject", "title")} for seg in placed],
            "activities": [{"name": a["name"], "category": a["category"]} for a in activities],
        }

    @app.post("/api/gaps")
    async def answer_gap(body: GapAnswer):
        start, end = _gap_bounds(body.start, body.end)
        text = body.text.strip()
        segments = [s.model_dump() for s in body.segments]
        for seg in segments:
            seg["subject"], seg["title"] = seg["subject"].strip(), seg["title"].strip()
            if not seg["title"]:
                raise HTTPException(status_code=400, detail="Each entry needs a title")
        if segments and not text:
            raise HTTPException(status_code=400, detail="Say what you did")
        conn = connect_rw(config.db_path)
        try:
            names = {a["name"] for a in activity_subjects(conn, text)}
            unknown = [seg["subject"] for seg in segments if seg["subject"] not in names]
            if unknown:
                raise HTTPException(status_code=400, detail=f"{unknown[0]} is not one of the choices")
            try:
                placed = reviewed_segments(segments, start, end, config.tz)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            save_answer(conn, start, end, text, placed, config.tz, config.day_boundary_hour)
        finally:
            conn.close()
        await asyncio.to_thread(pipe.rebuild_stale_activities)
        return {"saved": len(placed)}

    suggestions = DailySuggestions()

    @app.get("/api/settings")
    def get_settings():
        try:
            available = sorted(m.model for m in llm.client.list().models)
            ollama_ok = True
        except Exception:
            available, ollama_ok = [], False
        conn = connect_ro(config.db_path)
        try:
            spans = {
                r["source"]: r
                for r in conn.execute(
                    "SELECT source, MIN(logical_day) AS first_day, MAX(logical_day) AS last_day, MAX(end) AS last_data FROM v_coverage GROUP BY source"
                )
            }
        finally:
            conn.close()
        sources = []
        for name in sorted(set(spans) | set(pipe.status)):
            span = spans.get(name)
            run = pipe.status.get(name, {})
            sources.append({
                "name": name,
                "ok": run.get("ok"),
                "error": run.get("error"),
                "last_run": run.get("last_run"),
                "first_day": span["first_day"] if span else None,
                "last_day": span["last_day"] if span else None,
                "last_data": span["last_data"] if span else None,
            })
        return {
            "day_boundary_hour": config.day_boundary_hour,
            "models": {role: getattr(config.models, role) for role in MODEL_ROLES},
            "ollama_ok": ollama_ok,
            "available_models": available,
            "sources": sources,
        }

    @app.put("/api/settings")
    def put_settings(body: SettingsUpdate):
        values: dict[str, str] = {}
        if body.day_boundary_hour is not None:
            if not 0 <= body.day_boundary_hour <= 23:
                raise HTTPException(status_code=400, detail="Hour must be 0-23")
            values["day_boundary_hour"] = str(body.day_boundary_hour)
        for role, model in (body.models or {}).items():
            if role not in MODEL_ROLES or not model.strip():
                raise HTTPException(status_code=400, detail=f"Invalid model setting: {role}")
            values[f"models.{role}"] = model.strip()
        conn = connect_rw(config.db_path)
        try:
            write_settings(conn, values)
        finally:
            conn.close()
        return JSONResponse({"restarting": True}, background=BackgroundTask(restart))

    @app.get("/api/suggestions")
    async def get_suggestions():
        today = logical_day_for_dt(datetime.now(UTC), config.tz, config.day_boundary_hour)
        return {"questions": await asyncio.to_thread(suggestions.get, config.db_path, llm, today)}

    @app.post("/api/ask")
    async def ask_endpoint(body: AskRequest):
        question = body.question.strip()
        if not question:
            raise HTTPException(status_code=400, detail="question is required")

        async def event_stream() -> AsyncIterator[bytes]:
            queue: asyncio.Queue = asyncio.Queue()
            loop = asyncio.get_running_loop()

            def _produce():
                try:
                    for item in stream_ask(config, llm.client, question, [t.model_dump() for t in body.history]):
                        loop.call_soon_threadsafe(queue.put_nowait, item)
                except Exception as exc:
                    loop.call_soon_threadsafe(queue.put_nowait, {"type": "error", "error": str(exc)})
                finally:
                    loop.call_soon_threadsafe(queue.put_nowait, None)

            threading_task = asyncio.create_task(asyncio.to_thread(_produce))
            while True:
                item = await queue.get()
                if item is None:
                    break
                payload = f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
                yield payload.encode("utf-8")
            await threading_task

        return StreamingResponse(event_stream(), media_type="text/event-stream")

    static_dir = Path(config.static_dir)
    assets_dir = static_dir / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

    @app.get("/{full_path:path}")
    def spa_fallback(full_path: str):
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not found")
        candidate = (static_dir / full_path).resolve()
        if full_path and candidate.is_file() and static_dir.resolve() in candidate.parents:
            return FileResponse(candidate)
        index = static_dir / "index.html"
        if index.is_file():
            return FileResponse(index)
        return JSONResponse({"detail": "Frontend build not found"}, status_code=404)

    return app


app = create_app()
