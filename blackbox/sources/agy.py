from datetime import datetime, timedelta
import json
import logging
from pathlib import Path
import re
import sqlite3
from typing import Callable

from ..tz import UTC, parse_iso_ts
from .base import IngestResult, fmt_duration, trim_user_text

log = logging.getLogger(__name__)

_USER_REQUEST_RE = re.compile(r"<USER_REQUEST>(.*?)</USER_REQUEST>", re.DOTALL)
_MAX_ASSISTANT_CHARS = 600


def _clean_user_text(content: str) -> str:
    if not content:
        return ""
    m = _USER_REQUEST_RE.search(content)
    text = m.group(1).strip() if m else content.strip()
    if text.startswith("/") or text.startswith("[Request interrupted"):
        return ""
    return trim_user_text(text)


def _project_name_from_uri(uri: str) -> str:
    if not uri:
        return "Workspace"
    clean = uri.replace("\\", "/").removeprefix("file:///").rstrip("/")
    return clean.rsplit("/", 1)[-1] or "Workspace"


def _project_name_from_records(records: list[dict]) -> str | None:
    for r in records:
        for tc in r.get("tool_calls", []):
            args = tc.get("args", {})
            for val in args.values():
                if isinstance(val, str):
                    m = re.search(
                        r"[A-Za-z]:[/\\](?:Users|home)[/\\][^/\\]+[/\\](?:Code|Projects|repos)[/\\]([^/\\]+)",
                        val,
                    )
                    if m:
                        return m.group(1)
    return None


def _transcript_path(conv_dir: Path) -> Path | None:
    logs = conv_dir / ".system_generated" / "logs"
    full = logs / "transcript_full.jsonl"
    if full.is_file():
        return full
    compact = logs / "transcript.jsonl"
    if compact.is_file():
        return compact
    return None


def _load_metadata(agy_root: Path) -> dict[str, dict]:
    meta: dict[str, dict] = {}
    db_path = agy_root / "conversation_summaries.db"
    if db_path.is_file():
        try:
            uri = f"file:{db_path.resolve().as_posix()}?immutable=1"
            con = sqlite3.connect(uri, uri=True)
            for cid, uris_raw, depth, parent in con.execute(
                "SELECT conversation_id, workspace_uris, nesting_depth, parent_conversation_id FROM conversation_summaries"
            ):
                is_sub = (depth and depth > 0) or bool(parent)
                proj = "Workspace"
                try:
                    uris = json.loads(uris_raw)
                    if isinstance(uris, list) and uris:
                        proj = _project_name_from_uri(uris[0])
                except Exception:
                    pass
                meta[cid] = {"project": proj, "is_subagent": is_sub}
            con.close()
        except Exception as exc:
            log.warning("agy failed reading conversation_summaries.db: %s", exc)

    history_path = agy_root / "history.jsonl"
    if history_path.is_file():
        try:
            with history_path.open(encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        r = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    cid = r.get("conversationId")
                    ws = r.get("workspace")
                    if cid and ws:
                        proj = _project_name_from_uri(ws)
                        meta.setdefault(cid, {})
                        if not meta[cid].get("project") or meta[cid]["project"] == "Workspace":
                            meta[cid]["project"] = proj
                        meta[cid].setdefault("is_subagent", False)
        except Exception as exc:
            log.warning("agy failed reading history.jsonl: %s", exc)

    return meta


def _extract_messages(records: list[dict], start: datetime, end: datetime) -> list[str]:
    lines: list[str] = []
    for r in records:
        raw = r.get("created_at")
        if not raw:
            continue
        ts = parse_iso_ts(raw)
        if not ts or not (start <= ts.astimezone(UTC) < end):
            continue
        rtype = r.get("type")
        source = r.get("source")
        if rtype == "USER_INPUT" and source == "USER_EXPLICIT":
            content = r.get("content", "")
            if isinstance(content, str):
                text = _clean_user_text(content)
                if text:
                    lines.append(f"User: {text}")
        elif rtype == "PLANNER_RESPONSE" and source == "MODEL":
            content = r.get("content", "")
            if isinstance(content, str):
                text = content.strip()
                if text:
                    lines.append(f"Assistant: {text[:_MAX_ASSISTANT_CHARS]}")
    return lines


class AgySource:
    name = "agy"

    def __init__(self, agy_root: str, summarizer: Callable[[str], str] | None = None):
        self._root = Path(agy_root) if agy_root else None
        self._summarizer = summarizer

    def ingest(self, start: datetime, end: datetime) -> IngestResult:
        if not self._root:
            return IngestResult(events=[], coverage=[], error=False)
        brain_dir = self._root / "brain"
        if not brain_dir.is_dir():
            return IngestResult(events=[], coverage=[], error=False)

        meta = _load_metadata(self._root)
        events: list[dict] = []

        for conv_dir in sorted(brain_dir.iterdir()):
            if not conv_dir.is_dir():
                continue
            cid = conv_dir.name
            conv_meta = meta.get(cid, {})
            if conv_meta.get("is_subagent"):
                continue
            transcript_file = _transcript_path(conv_dir)
            if not transcript_file:
                continue
            try:
                window_ts = self._window_timestamps(transcript_file, start, end)
                if not window_ts:
                    continue
                session_start, session_end = min(window_ts), max(window_ts)
                project = conv_meta.get("project", "Workspace")
                ev = self._process_session(transcript_file, cid, project, start, end, session_start, session_end)
                if ev:
                    events.append(ev)
            except Exception as exc:
                log.error("agy error processing %s: %s", cid, exc)

        coverage = [(start, end)] if end > start else []
        return IngestResult(events=events, coverage=coverage, error=False)

    def rebuild_event(self, session_uuid: str, start: datetime, end: datetime) -> dict | None:
        if not self._root:
            return None
        transcript_file = _transcript_path(self._root / "brain" / session_uuid)
        if not transcript_file:
            return None
        project = _load_metadata(self._root).get(session_uuid, {}).get("project", "Workspace")
        return self._process_session(transcript_file, session_uuid, project, start, end + timedelta(seconds=1), start, end)

    def _window_timestamps(self, path: Path, start: datetime, end: datetime) -> list[datetime]:
        result: list[datetime] = []
        with path.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                raw = r.get("created_at")
                if not raw:
                    continue
                ts = parse_iso_ts(raw)
                if ts and start <= ts.astimezone(UTC) < end:
                    result.append(ts.astimezone(UTC))
        return result

    def _process_session(
        self,
        path: Path,
        cid: str,
        project_name: str,
        start: datetime,
        end: datetime,
        session_start: datetime,
        session_end: datetime,
    ) -> dict | None:
        records: list[dict] = []
        with path.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        if not records:
            return None

        if project_name == "Workspace":
            found = _project_name_from_records(records)
            if found:
                project_name = found

        lines = _extract_messages(records, start, end)
        if not lines:
            return None

        duration_secs = (session_end - session_start).total_seconds()
        summary = f"Antigravity session in {project_name} ({fmt_duration(duration_secs)}, {len(lines)} messages)."
        if self._summarizer:
            try:
                generated = self._summarizer("\n\n".join(lines)).strip()
                if generated:
                    summary = generated
            except Exception as exc:
                log.warning("agy summary fallback for %s: %s", cid, exc)

        return {
            "start": session_start,
            "end": session_end,
            "kind": "ai_session",
            "identifier": project_name,
            "metadata": {
                "session_uuid": cid,
                "project": project_name,
                "summary": summary,
                "message_count": len(lines),
            },
            "fts_text": f"Antigravity {project_name}: {summary}",
        }
