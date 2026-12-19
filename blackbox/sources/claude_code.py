from datetime import datetime, timedelta
import json
import logging
from pathlib import Path
import re
from typing import Callable

from ..tz import UTC, parse_iso_ts
from .base import IngestResult, fmt_duration, trim_user_text

log = logging.getLogger(__name__)

_CLAUDE_CODE_SYSTEM_TAGS = frozenset({
    "command-name",
    "local-command-stdout",
    "local-command-caveat",
    "task-notification",
    "system-reminder",
})

_SYSTEM_TAG_RE = re.compile(r"^<([a-zA-Z][a-zA-Z0-9_-]*)")
_MAX_ASSISTANT_CHARS = 600


def _is_system_message(text: str) -> bool:
    m = _SYSTEM_TAG_RE.match(text)
    return m is not None and m.group(1) in _CLAUDE_CODE_SYSTEM_TAGS


def _clean_user_text(text: str) -> str:
    text = text.strip()
    if not text or text.startswith("[Request interrupted") or _is_system_message(text):
        return ""
    return trim_user_text(text)


def _extract_messages(records: list[dict], start: datetime, end: datetime) -> list[str]:
    lines: list[str] = []
    for r in records:
        raw = r.get("timestamp")
        if raw:
            ts = parse_iso_ts(raw)
            if not ts or not (start <= ts.astimezone(UTC) < end):
                continue
        rtype = r.get("type")
        if rtype == "user":
            if r.get("isMeta"):
                continue
            content = r.get("message", {}).get("content", "")
            if isinstance(content, str):
                text = _clean_user_text(content)
                if text:
                    lines.append(f"User: {text}")
            elif isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "text":
                        text = _clean_user_text(block.get("text", ""))
                        if text:
                            lines.append(f"User: {text}")
        elif rtype == "assistant":
            for block in r.get("message", {}).get("content", []):
                if isinstance(block, dict) and block.get("type") == "text":
                    text = block.get("text", "").strip()
                    if text:
                        lines.append(f"Assistant: {text[:_MAX_ASSISTANT_CHARS]}")
    return lines


def _project_name(records: list[dict], path: Path) -> str:
    for r in records:
        cwd = r.get("cwd")
        if cwd:
            return cwd.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    return path.parent.name


class ClaudeCodeSource:
    name = "claude_code"

    def __init__(self, transcripts_root: str, summarizer: Callable[[str], str] | None = None):
        self._root = Path(transcripts_root) if transcripts_root else None
        self._summarizer = summarizer

    def ingest(self, start: datetime, end: datetime) -> IngestResult:
        if not self._root or not self._root.is_dir():
            return IngestResult(events=[], coverage=[], error=False)

        file_ranges: list[tuple[Path, datetime, datetime]] = []
        for jsonl_file in sorted(self._root.rglob("*.jsonl")):
            if jsonl_file.parent.name == "subagents":
                continue
            try:
                ts = self._window_timestamps(jsonl_file, start, end)
                if ts:
                    file_ranges.append((jsonl_file, min(ts), max(ts)))
            except Exception as exc:
                log.error("claude_code scan error in %s: %s", jsonl_file.name, exc)

        def is_contained(path: Path, s: datetime, e: datetime) -> bool:
            for other, other_s, other_e in file_ranges:
                if other.parent != path.parent or other == path:
                    continue
                if other_s <= s and other_e >= e and (other_s, other_e) != (s, e):
                    return True
            return False

        events: list[dict] = []
        for jsonl_file, s, e in file_ranges:
            if is_contained(jsonl_file, s, e):
                continue
            try:
                ev = self._process_session(jsonl_file, start, end, s, e)
                if ev:
                    events.append(ev)
            except Exception as exc:
                log.error("claude_code error in %s: %s", jsonl_file.name, exc)

        coverage = [(start, end)] if end > start else []
        return IngestResult(events=events, coverage=coverage, error=False)

    def rebuild_event(self, session_uuid: str, start: datetime, end: datetime) -> dict | None:
        if not self._root or not self._root.is_dir():
            return None
        path = next((p for p in self._root.rglob(f"{session_uuid}.jsonl") if p.parent.name != "subagents"), None)
        if not path:
            return None
        return self._process_session(path, start, end + timedelta(seconds=1), start, end)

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
                raw = r.get("timestamp")
                if not raw:
                    continue
                ts = parse_iso_ts(raw)
                if ts and start <= ts.astimezone(UTC) < end:
                    result.append(ts.astimezone(UTC))
        return result

    def _process_session(
        self,
        path: Path,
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

        lines = _extract_messages(records, start, end)
        if not lines:
            return None

        project_name = _project_name(records, path)
        duration_secs = (session_end - session_start).total_seconds()
        summary = f"Claude Code session in {project_name} ({fmt_duration(duration_secs)}, {len(lines)} messages)."
        if self._summarizer:
            try:
                generated = self._summarizer("\n\n".join(lines)).strip()
                if generated:
                    summary = generated
            except Exception as exc:
                log.warning("claude_code summary fallback for %s: %s", path.stem, exc)

        return {
            "start": session_start,
            "end": session_end,
            "kind": "ai_session",
            "identifier": project_name,
            "metadata": {
                "session_uuid": path.stem,
                "project": project_name,
                "summary": summary,
                "message_count": len(lines),
            },
            "fts_text": f"Claude Code {project_name}: {summary}",
        }
