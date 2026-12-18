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
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .ask import stream_ask
from .config import AppConfig, load_config
from .db import connect_ro, connect_rw, init_db
from .entities import list_entities, reassign_alias, update_entity
from .llm import OllamaGateway
from .scheduler import PipelineRunner, scheduler_loop
from .segments import get_segment_detail
from .tz import UTC, logical_day_for_dt

log = logging.getLogger(__name__)

_ALLOWED_HOSTNAMES = frozenset({"localhost", "127.0.0.1", "testserver"})


class AskRequest(BaseModel):
    question: str


class SegmentPatch(BaseModel):
    label: str


class EntityUpdate(BaseModel):
    name: str | None = None
    type: str | None = None
    category: str | None = None


class AliasUpdate(BaseModel):
    entity_id: int | None = None
    name: str | None = None
    type: str | None = None
    category: str | None = None


class IngestRequest(BaseModel):
    date: str


def _valid_date(raw: str) -> str:
    try:
        return date.fromisoformat(raw).isoformat()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid date: {raw}") from exc


def create_app(cfg: AppConfig | None = None, runner: PipelineRunner | None = None) -> FastAPI:
    config = cfg or load_config()
    llm = OllamaGateway(config)
    pipe = runner or PipelineRunner(config, llm=llm)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        conn = connect_rw(config.db_path)
        try:
            init_db(conn, config.tz, config.day_boundary_hour)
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
        return await call_next(request)

    @app.get("/api/health")
    def health():
        conn = connect_ro(config.db_path)
        try:
            ev_count = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            seg_count = conn.execute("SELECT COUNT(*) FROM segments").fetchone()[0]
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
            "segments": seg_count,
            "watermarks": watermarks,
            "scheduler": pipe.status,
        }

    @app.get("/api/dashboard")
    def dashboard(
        start: str | None = Query(default=None),
        end: str | None = Query(default=None),
        category: str | None = Query(default=None),
        entity_id: int | None = Query(default=None),
    ):
        today = logical_day_for_dt(datetime.now(UTC), config.tz, config.day_boundary_hour)
        start_day = _valid_date(start) if start else (date.fromisoformat(today) - timedelta(days=6)).isoformat()
        end_day = _valid_date(end) if end else today
        if start_day > end_day:
            start_day, end_day = end_day, start_day

        conn = connect_ro(config.db_path)
        try:
            days = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM v_days WHERE logical_day >= ? AND logical_day <= ? ORDER BY logical_day ASC",
                    (start_day, end_day),
                ).fetchall()
            ]

            seg_clauses = ["logical_day >= ?", "logical_day <= ?"]
            seg_params: list = [start_day, end_day]
            if category:
                seg_clauses.append("primary_category = ?")
                seg_params.append(category)
            if entity_id is not None:
                seg_clauses.append("primary_entity_id = ?")
                seg_params.append(entity_id)

            segments = [
                dict(r)
                for r in conn.execute(
                    f"SELECT * FROM v_segments WHERE {' AND '.join(seg_clauses)} ORDER BY start ASC",
                    seg_params,
                ).fetchall()
            ]

            coverage = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM v_coverage WHERE logical_day >= ? AND logical_day <= ? ORDER BY start ASC",
                    (start_day, end_day),
                ).fetchall()
            ]

            ev_clauses = ["logical_day >= ?", "logical_day <= ?", "(source = 'activitywatch' OR kind = 'workout')"]
            ev_params: list = [start_day, end_day]
            if category:
                ev_clauses.append("category = ?")
                ev_params.append(category)
            if entity_id is not None:
                ev_clauses.append("entity_id = ?")
                ev_params.append(entity_id)

            entity_totals = [
                dict(r)
                for r in conn.execute(
                    f"""
                    SELECT entity_id, entity_name, entity_type, category,
                           ROUND(SUM(duration_secs), 1) AS total_secs,
                           COUNT(*) AS event_count
                    FROM v_events
                    WHERE {' AND '.join(ev_clauses)}
                    GROUP BY entity_id, entity_name, entity_type, category
                    ORDER BY total_secs DESC
                    LIMIT 25
                    """,
                    ev_params,
                ).fetchall()
            ]

            cat_clauses = ["logical_day >= ?", "logical_day <= ?", "(source = 'activitywatch' OR kind = 'workout')"]
            cat_params: list = [start_day, end_day]
            if entity_id is not None:
                cat_clauses.append("entity_id = ?")
                cat_params.append(entity_id)

            category_totals = [
                dict(r)
                for r in conn.execute(
                    f"""
                    SELECT category, ROUND(SUM(duration_secs), 1) AS total_secs
                    FROM v_events
                    WHERE {' AND '.join(cat_clauses)}
                    GROUP BY category
                    ORDER BY total_secs DESC
                    """,
                    cat_params,
                ).fetchall()
            ]

            filter_entities = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT DISTINCT entity_id, entity_name, category
                    FROM v_events
                    WHERE logical_day >= ? AND logical_day <= ? AND entity_id IS NOT NULL
                    ORDER BY entity_name ASC
                    """,
                    (start_day, end_day),
                ).fetchall()
            ]

            diaries = [
                dict(r)
                for r in conn.execute(
                    "SELECT logical_day, content, updated_at FROM diaries WHERE logical_day >= ? AND logical_day <= ? ORDER BY logical_day DESC",
                    (start_day, end_day),
                ).fetchall()
            ]
        finally:
            conn.close()

        return {
            "start": start_day,
            "end": end_day,
            "days": days,
            "segments": segments,
            "coverage": coverage,
            "entity_totals": entity_totals,
            "category_totals": category_totals,
            "filter_entities": filter_entities,
            "diaries": diaries,
        }

    @app.get("/api/segments/{segment_id}")
    def segment_detail(segment_id: int):
        conn = connect_ro(config.db_path)
        try:
            detail = get_segment_detail(conn, segment_id)
        finally:
            conn.close()
        if not detail:
            raise HTTPException(status_code=404, detail="Segment not found")
        return detail

    @app.patch("/api/segments/{segment_id}")
    def patch_segment(segment_id: int, body: SegmentPatch):
        label = body.label.strip()
        if not label:
            raise HTTPException(status_code=400, detail="Label cannot be empty")
        conn = connect_rw(config.db_path)
        try:
            row = conn.execute("SELECT id, logical_day, primary_fallback_name FROM segments WHERE id = ?", (segment_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Segment not found")
            with conn:
                conn.execute(
                    "UPDATE segments SET label = ?, label_source = 'user' WHERE id = ?",
                    (label, segment_id),
                )
                conn.execute(
                    "DELETE FROM fts_search WHERE doc_type = 'segment' AND doc_id = ?",
                    (str(segment_id),),
                )
                conn.execute(
                    "INSERT INTO fts_search (doc_type, doc_id, logical_day, source, title, body) VALUES (?, ?, ?, ?, ?, ?)",
                    ("segment", str(segment_id), row["logical_day"], "segments", row["primary_fallback_name"], label),
                )
            updated = conn.execute("SELECT * FROM v_segments WHERE id = ?", (segment_id,)).fetchone()
            return dict(updated)
        finally:
            conn.close()

    @app.get("/api/entities")
    def get_entities():
        conn = connect_ro(config.db_path)
        try:
            return {"entities": list_entities(conn)}
        finally:
            conn.close()

    @app.put("/api/entities/{entity_id}")
    def put_entity(entity_id: int, body: EntityUpdate):
        conn = connect_rw(config.db_path)
        try:
            updated = update_entity(conn, entity_id, name=body.name, etype=body.type, category=body.category)
        finally:
            conn.close()
        if not updated:
            raise HTTPException(status_code=404, detail="Entity not found")
        return updated

    @app.put("/api/aliases/{identifier:path}")
    def put_alias(identifier: str, body: AliasUpdate):
        conn = connect_rw(config.db_path)
        try:
            result = reassign_alias(
                conn,
                identifier,
                entity_id=body.entity_id,
                name=body.name,
                etype=body.type,
                category=body.category,
            )
            return result
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            conn.close()

    @app.get("/api/diary/{day_str}")
    def get_diary(day_str: str):
        day = _valid_date(day_str)
        conn = connect_ro(config.db_path)
        try:
            row = conn.execute("SELECT logical_day, content, updated_at FROM diaries WHERE logical_day = ?", (day,)).fetchone()
            if row:
                return dict(row)
        finally:
            conn.close()
        path = config.diary_dir / f"{day}.md"
        if path.is_file():
            return {"logical_day": day, "content": path.read_text(encoding="utf-8"), "updated_at": ""}
        raise HTTPException(status_code=404, detail="Diary not found")

    @app.post("/api/ingest")
    async def trigger_ingest(body: IngestRequest):
        day = _valid_date(body.date)
        touched = await asyncio.to_thread(pipe.ingest_day, day)
        return {"ingested": day, "touched_days": touched}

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
                    for item in stream_ask(config, llm.client, question):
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
