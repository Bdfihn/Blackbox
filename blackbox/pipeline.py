import asyncio
from datetime import datetime, timedelta
import json
import logging
import threading

from .activities import rebuild_day_activities, title_pending_activities
from .config import AppConfig
from .db import backup_daily, connect_rw, get_watermark, replace_window
from .llm import OllamaGateway
from .subjects import resolve_unseen_identifiers
from .sources import (
    ActivityWatchSource,
    AgySource,
    ClaudeCodeSource,
    GitSource,
    IPhoneHealthSource,
    IPhonePhotosSource,
    IPhoneSocialSource,
    find_backup,
    open_backup,
    prune_thumbnails,
)
from .tz import UTC, format_utc, logical_day_bounds, logical_day_for_dt, parse_utc

log = logging.getLogger(__name__)

PC_SOURCES = frozenset({"activitywatch", "git", "claude_code", "agy"})
IPHONE_SOURCES = frozenset({"iphone_health", "iphone_social", "iphone_photos"})
PHONE_BACKUP_SETTLE_SECS = 60


class Pipeline:
    def __init__(self, cfg: AppConfig, llm: OllamaGateway | None = None):
        self._cfg = cfg
        self._llm = llm if llm is not None else OllamaGateway(cfg)
        self._write_lock = threading.Lock()
        self.status: dict[str, dict] = {}
        self.background_llm = True
        self.data_version = datetime.now(UTC).isoformat()
        self._phone_attempt: tuple[datetime, datetime] | None = None

    def _background(self):
        return self._llm if self.background_llm else None

    def _summarizer(self):
        if not self.background_llm:
            return None

        def _fn(transcript: str) -> str:
            return self._llm.summarize_session(transcript)
        return _fn

    def startup_pass(self) -> None:
        self.background_llm = self._llm.wait_until_ready()
        try:
            self.resummarize_fallbacks()
            self.run_incremental()
            self.title_backlog(limit=1000)
        finally:
            self.background_llm = False

    def backup(self) -> None:
        if self._cfg.backup_dir:
            today = datetime.now(self._cfg.tz).date().isoformat()
            backup_daily(self._cfg.db_path, self._cfg.backup_dir, today)

    def resummarize_fallbacks(self, lookback_days: int = 7) -> int:
        sources = {s.name: s for s in self._build_sources({"claude_code", "agy"})}
        conn = connect_rw(self._cfg.db_path)
        try:
            rows = conn.execute(
                "SELECT id, source, start, end, metadata FROM events WHERE kind = 'ai_session' AND start >= ? "
                "AND json_extract(metadata, '$.summary') LIKE '% session in %messages).'",
                (format_utc(datetime.now(UTC) - timedelta(days=lookback_days)),),
            ).fetchall()
        finally:
            conn.close()

        updated = 0
        for row in rows:
            src = sources.get(row["source"])
            meta = json.loads(row["metadata"] or "{}")
            if not src or not meta.get("session_uuid"):
                continue
            try:
                ev = src.rebuild_event(meta["session_uuid"], parse_utc(row["start"]), parse_utc(row["end"]))
            except Exception as exc:
                log.warning("resummarize failed for event %s: %s", row["id"], exc)
                continue
            if not ev or ev["metadata"]["summary"] == meta.get("summary"):
                continue
            with self._write_lock:
                conn = connect_rw(self._cfg.db_path)
                try:
                    with conn:
                        conn.execute(
                            "UPDATE events SET metadata = ? WHERE id = ?",
                            (json.dumps(ev["metadata"], ensure_ascii=False), row["id"]),
                        )
                        conn.execute(
                            "UPDATE fts_search SET body = ? WHERE doc_type = 'event' AND doc_id = ?",
                            (ev["fts_text"], str(row["id"])),
                        )
                finally:
                    conn.close()
            updated += 1
        return updated

    def _build_sources(self, only: set[str] | None = None) -> list:
        sources = []
        if only is None or "activitywatch" in only:
            sources.append(ActivityWatchSource(self._cfg.activitywatch.url))
        if only is None or "git" in only:
            sources.append(GitSource(self._cfg.git.repos_root))
        if only is None or "claude_code" in only:
            sources.append(ClaudeCodeSource(self._cfg.claude_code.transcripts_root, self._summarizer()))
        if only is None or "agy" in only:
            sources.append(AgySource(self._cfg.agy.root, self._summarizer()))

        want_iphone = only is None or bool(IPHONE_SOURCES & only)
        if want_iphone:
            backup_info = find_backup(self._cfg.iphone.backup_paths)
            if backup_info:
                backuproot, udid, backup_ts = backup_info
                try:
                    backup = open_backup(udid, self._cfg.iphone_backup_password, backuproot)
                    if only is None or "iphone_health" in only:
                        sources.append(IPhoneHealthSource(backup, backup_ts=backup_ts))
                    if only is None or "iphone_social" in only:
                        sources.append(IPhoneSocialSource(backup, self._cfg.self_phone, backup_ts=backup_ts))
                    if only is None or "iphone_photos" in only:
                        sources.append(IPhonePhotosSource(backup, self._cfg.photos_dir, backup_ts=backup_ts))
                except Exception as exc:
                    log.warning("iPhone backup init failed: %s", exc)
        return sources

    def ingest_window(self, source, win_start: datetime, win_end: datetime) -> list[str]:
        if win_end <= win_start:
            return []
        result = source.ingest(win_start, win_end)
        if result.error and not result.events and not result.coverage:
            self.status[source.name] = {
                "last_run": datetime.now(UTC).isoformat(),
                "ok": False,
                "events": 0,
                "error": str(result.error),
            }
            return []
        with self._write_lock:
            conn = connect_rw(self._cfg.db_path)
            try:
                touched_days = replace_window(
                    conn,
                    source.name,
                    win_start,
                    win_end,
                    result.events,
                    result.coverage,
                    self._cfg.tz,
                    self._cfg.day_boundary_hour,
                )
                if source.name == IPhonePhotosSource.name:
                    keep = {r[0] for r in conn.execute(
                        "SELECT json_extract(metadata, '$.photo_id') FROM events WHERE source = ? AND kind = 'photo'",
                        (source.name,),
                    )}
                    prune_thumbnails(self._cfg.photos_dir, keep)
            finally:
                conn.close()
        self.status[source.name] = {
            "last_run": datetime.now(UTC).isoformat(),
            "ok": not result.error,
            "events": len(result.events),
            "error": str(result.error) if result.error else None,
        }
        return touched_days

    def build_days(self, days: list[str]) -> list[int]:
        if not days:
            return []
        ordered = sorted(set(days))
        with self._write_lock:
            conn = connect_rw(self._cfg.db_path)
            try:
                activity_ids = self._rebuild(conn, ordered)
                if resolve_unseen_identifiers(conn, self._background(), on_batch=lambda: self._rebuild(conn, ordered)):
                    activity_ids = self._rebuild(conn, ordered)
                for day_str in ordered:
                    title_pending_activities(conn, self._background(), day_str=day_str)
                with conn:
                    conn.executemany("DELETE FROM stale_days WHERE logical_day = ?", [(d,) for d in ordered])
            finally:
                conn.close()
        return activity_ids

    def _rebuild(self, conn, days: list[str]) -> list[int]:
        activity_ids: list[int] = []
        for day_str in days:
            activity_ids += rebuild_day_activities(conn, day_str, self._cfg.tz, self._cfg.day_boundary_hour)
        return activity_ids

    def ingest_day(self, day_str: str) -> list[str]:
        start_utc, end_utc = logical_day_bounds(day_str, self._cfg.tz, self._cfg.day_boundary_hour)
        now_utc = datetime.now(UTC)
        eff_end = min(end_utc, now_utc)
        if eff_end <= start_utc:
            return []
        touched: set[str] = set()
        for src in self._build_sources():
            for d in self.ingest_window(src, start_utc, eff_end):
                touched.add(d)
        if not touched:
            touched.add(day_str)
        self.build_days(sorted(touched))
        return sorted(touched)

    def run_incremental(self, only: set[str] | None = None) -> list[str]:
        now_utc = datetime.now(UTC)
        lookback_day = logical_day_for_dt(
            now_utc - timedelta(days=self._cfg.initial_lookback_days),
            self._cfg.tz,
            self._cfg.day_boundary_hour,
        )
        default_start, _ = logical_day_bounds(lookback_day, self._cfg.tz, self._cfg.day_boundary_hour)

        wanted = set(only) if only is not None else set(PC_SOURCES | IPHONE_SOURCES)
        wanted -= self._iphone_sources_already_read(wanted & IPHONE_SOURCES)

        touched: set[str] = set()
        for src in self._build_sources(only=wanted):
            conn = connect_rw(self._cfg.db_path)
            try:
                wm = get_watermark(conn, src.name)
                if getattr(src, "refresh_from_start", False):
                    first = conn.execute("SELECT MIN(start) FROM coverage WHERE source != ?", (src.name,)).fetchone()[0]
                    wm = parse_utc(first) if first else None
            finally:
                conn.close()
            win_start = wm if wm else default_start
            if now_utc - win_start < timedelta(seconds=10):
                continue
            for d in self.ingest_window(src, win_start, now_utc):
                touched.add(d)

        self.build_days(self._stale_days())
        self.title_backlog()
        if touched:
            self.data_version = datetime.now(UTC).isoformat()
        return sorted(touched)

    def poll_phone(self) -> None:
        backup_info = find_backup(self._cfg.iphone.backup_paths)
        if not backup_info:
            return
        backup_ts = backup_info[2]
        now = datetime.now(UTC)
        if (now - backup_ts).total_seconds() < PHONE_BACKUP_SETTLE_SECS:
            return
        if self._phone_attempt:
            tried_ts, tried_at = self._phone_attempt
            if tried_ts == backup_ts and (now - tried_at).total_seconds() < self._cfg.iphone.poll_interval_seconds:
                return
        self._phone_attempt = (backup_ts, now)
        self.run_incremental(IPHONE_SOURCES)

    def _iphone_sources_already_read(self, names: set[str]) -> set[str]:
        if not names:
            return set()
        backup_info = find_backup(self._cfg.iphone.backup_paths)
        if not backup_info:
            return set()
        backup_ts = backup_info[2].replace(microsecond=0)
        conn = connect_rw(self._cfg.db_path)
        try:
            return {n for n in names if (wm := get_watermark(conn, n)) and wm >= backup_ts}
        finally:
            conn.close()

    def title_backlog(self, limit: int = 30) -> int:
        with self._write_lock:
            conn = connect_rw(self._cfg.db_path)
            try:
                return title_pending_activities(conn, self._background(), limit=limit)
            finally:
                conn.close()

    def _stale_days(self) -> list[str]:
        conn = connect_rw(self._cfg.db_path)
        try:
            return [r["logical_day"] for r in conn.execute("SELECT logical_day FROM stale_days")]
        finally:
            conn.close()

    def rebuild_stale_activities(self) -> list[int]:
        days = self._stale_days()
        with self._write_lock:
            conn = connect_rw(self._cfg.db_path)
            try:
                return self._rebuild(conn, sorted(days))
            finally:
                conn.close()


async def scheduler_loop(runner: Pipeline, cfg: AppConfig, stop_event: asyncio.Event) -> None:
    try:
        await asyncio.to_thread(runner.startup_pass)
    except Exception as exc:
        log.error("Startup pass error: %s", exc)
    last_pc = datetime.now(UTC)

    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=30.0)
            break
        except asyncio.TimeoutError:
            pass

        now = datetime.now(UTC)
        if (now - last_pc).total_seconds() >= cfg.activitywatch.poll_interval_seconds:
            try:
                await asyncio.to_thread(runner.run_incremental, PC_SOURCES)
            except Exception as exc:
                log.error("PC incremental ingest error: %s", exc)
            try:
                await asyncio.to_thread(runner.backup)
            except Exception as exc:
                log.error("Database backup error: %s", exc)
            last_pc = now

        try:
            await asyncio.to_thread(runner.poll_phone)
        except Exception as exc:
            log.error("iPhone incremental ingest error: %s", exc)
