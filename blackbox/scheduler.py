import asyncio
from datetime import datetime, timedelta
import logging
import threading

from .config import AppConfig
from .db import connect_rw, get_watermark, replace_window
from .diary import write_day_diary
from .entities import resolve_unseen_identifiers
from .llm import OllamaGateway
from .segments import label_pending_segments, rebuild_day_segments
from .sources import (
    ActivityWatchSource,
    AgySource,
    ClaudeCodeSource,
    GitSource,
    IPhoneHealthSource,
    IPhoneSocialSource,
    find_backup,
)
from .tz import UTC, logical_day_bounds, logical_day_for_dt

log = logging.getLogger(__name__)


class PipelineRunner:
    def __init__(self, cfg: AppConfig, llm: OllamaGateway | None = None):
        self._cfg = cfg
        self._llm = llm if llm is not None else OllamaGateway(cfg)
        self._write_lock = threading.Lock()
        self.status: dict[str, dict] = {}

    def _summarizer(self):
        def _fn(transcript: str) -> str:
            return self._llm.summarize_session(transcript)
        return _fn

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

        want_iphone = only is None or bool({"iphone_health", "iphone_social"} & only)
        if want_iphone:
            backup_info = find_backup(self._cfg.iphone.backup_paths)
            if backup_info:
                backuproot, udid, backup_ts = backup_info
                try:
                    from iOSbackup import iOSbackup as IOSBackup
                    backup = IOSBackup(
                        udid=udid,
                        cleartextpassword=self._cfg.iphone_backup_password,
                        backuproot=backuproot,
                    )
                    if only is None or "iphone_health" in only:
                        sources.append(IPhoneHealthSource(backup, backup_ts=backup_ts))
                    if only is None or "iphone_social" in only:
                        sources.append(IPhoneSocialSource(backup, self._cfg.self_phone, backup_ts=backup_ts))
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
            finally:
                conn.close()
        self.status[source.name] = {
            "last_run": datetime.now(UTC).isoformat(),
            "ok": not result.error,
            "events": len(result.events),
        }
        return touched_days

    def post_process_days(self, days: list[str], write_diaries: bool = True) -> None:
        if not days:
            return
        with self._write_lock:
            conn = connect_rw(self._cfg.db_path)
            try:
                resolve_unseen_identifiers(conn, self._llm)
                for day_str in sorted(set(days)):
                    rebuild_day_segments(conn, day_str, self._cfg.tz, self._cfg.day_boundary_hour)
                    label_pending_segments(conn, self._llm, day_str=day_str)
                    if write_diaries:
                        try:
                            write_day_diary(conn, day_str, self._cfg.diary_dir, self._llm)
                        except Exception as exc:
                            log.warning("Diary generation skipped for %s: %s", day_str, exc)
            finally:
                conn.close()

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
        self.post_process_days(sorted(touched), write_diaries=True)
        return sorted(touched)

    def rebuild_day(self, day_str: str, write_diaries: bool = False) -> list[int]:
        with self._write_lock:
            conn = connect_rw(self._cfg.db_path)
            try:
                resolve_unseen_identifiers(conn, self._llm)
                ids = rebuild_day_segments(conn, day_str, self._cfg.tz, self._cfg.day_boundary_hour)
                label_pending_segments(conn, self._llm, day_str=day_str)
                if write_diaries:
                    try:
                        write_day_diary(conn, day_str, self._cfg.diary_dir, self._llm)
                    except Exception as exc:
                        log.warning("Diary generation skipped for %s: %s", day_str, exc)
                return ids
            finally:
                conn.close()

    def run_incremental(self, only: set[str] | None = None) -> list[str]:
        now_utc = datetime.now(UTC)
        lookback_day = logical_day_for_dt(
            now_utc - timedelta(days=self._cfg.initial_lookback_days),
            self._cfg.tz,
            self._cfg.day_boundary_hour,
        )
        default_start, _ = logical_day_bounds(lookback_day, self._cfg.tz, self._cfg.day_boundary_hour)

        touched: set[str] = set()
        for src in self._build_sources(only=only):
            conn = connect_rw(self._cfg.db_path)
            try:
                wm = get_watermark(conn, src.name)
            finally:
                conn.close()
            win_start = wm if wm else default_start
            if now_utc - win_start < timedelta(seconds=10):
                continue
            for d in self.ingest_window(src, win_start, now_utc):
                touched.add(d)

        today_str = logical_day_for_dt(now_utc, self._cfg.tz, self._cfg.day_boundary_hour)
        completed_days = [d for d in sorted(touched) if d < today_str]
        if touched:
            self.post_process_days(sorted(touched), write_diaries=False)
            if completed_days:
                self.post_process_days(completed_days, write_diaries=True)
        return sorted(touched)


async def scheduler_loop(runner: PipelineRunner, cfg: AppConfig, stop_event: asyncio.Event) -> None:
    await asyncio.to_thread(runner.run_incremental)
    pc_sources = {"activitywatch", "git", "claude_code", "agy"}
    iphone_sources = {"iphone_health", "iphone_social"}
    last_pc = datetime.now(UTC)
    last_iphone = datetime.now(UTC)

    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=30.0)
            break
        except asyncio.TimeoutError:
            pass

        now = datetime.now(UTC)
        if (now - last_pc).total_seconds() >= cfg.activitywatch.poll_interval_seconds:
            try:
                await asyncio.to_thread(runner.run_incremental, pc_sources)
            except Exception as exc:
                log.error("PC incremental ingest error: %s", exc)
            last_pc = now

        if (now - last_iphone).total_seconds() >= cfg.iphone.poll_interval_seconds:
            try:
                await asyncio.to_thread(runner.run_incremental, iphone_sources)
            except Exception as exc:
                log.error("iPhone incremental ingest error: %s", exc)
            last_iphone = now
