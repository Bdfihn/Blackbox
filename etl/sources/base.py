from dataclasses import dataclass, field
from datetime import datetime, timedelta
import re
from typing import Protocol

_DAY_START_HOUR = 4  # Day starts/ends at 4 AM

_BUILD_OUTPUT_START_RE = re.compile(r"^(#\d+[\s\[]|PS [A-Z]:\\|> |\$ )")
_BUILD_OUTPUT_INLINE_RE = re.compile(r"\n(?:#\d+[\s\[]|PS [A-Z]:\\)")

_MAX_USER_CHARS = 400
_MAX_ASSISTANT_CHARS = 600
_MAX_SESSION_TRANSCRIPT_CHARS = 60_000

SESSION_SUMMARY_PROMPT = (
    "You are summarizing a coding session for a personal diary. "
    "The input is a transcript of a conversation between a developer and an AI assistant. "
    "Write exactly 2-3 sentences in first person describing what was worked on. "
    "Focus on what was built, fixed, or decided — not the back-and-forth dialogue. "
    "Name specific files, features, bugs, and decisions. "
    "No filler phrases, no markdown, no bullet points, no advice. "
    "Start directly with the work, e.g. \"Debugged the rate-limiting bug in api.py...\" "
    "or \"Built the auth flow and wired it to the database.\""
)


def parse_iso_ts(raw: str) -> datetime | None:
    """Parse an ISO-8601 timestamp string (handling trailing 'Z'), or return None."""
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except (ValueError, AttributeError, TypeError):
        return None


def _compact_transcript(content: str, max_chars: int = _MAX_SESSION_TRANSCRIPT_CHARS) -> str:
    """Keep head and tail of overly long transcripts so Ollama never silently drops the start."""
    if len(content) <= max_chars:
        return content
    half = (max_chars - 40) // 2
    return f"{content[:half]}\n\n[... middle truncated ...]\n\n{content[-half:]}"


def summarize_session(ollama_client, model: str, num_ctx: int, content: str) -> str:
    """Summarize a coding session transcript using the shared prompt."""
    response = ollama_client.chat(
        model=model,
        messages=[
            {"role": "system", "content": SESSION_SUMMARY_PROMPT},
            {"role": "user", "content": _compact_transcript(content)},
        ],
        options={"num_ctx": num_ctx},
    )
    return response["message"]["content"].strip()


def _trim_user_text(text: str) -> str:
    """Strip pasted terminal/build output and truncate to a reasonable length."""
    if _BUILD_OUTPUT_START_RE.match(text):
        return ""
    m = _BUILD_OUTPUT_INLINE_RE.search(text)
    if m:
        text = text[: m.start()].strip()
    return text[:_MAX_USER_CHARS]


def day_bounds(date: datetime) -> tuple[datetime, datetime]:
    """Return (start, end) for a logical day: date @ 04:00 → next day @ 04:00."""
    start = date.replace(hour=_DAY_START_HOUR, minute=0, second=0, microsecond=0)
    return start, start + timedelta(days=1)


def floor_dt(ts: datetime, minutes: int) -> datetime:
    """Floor a datetime down to a multiple of `minutes` past the hour.

    `minutes` must divide 60 — the floor is within the current hour only.
    """
    return ts.replace(minute=(ts.minute // minutes) * minutes, second=0, microsecond=0)


def fmt_duration(secs: float) -> str:
    """Format seconds as a compact duration, e.g. "1h 30m", "2h", "45m"."""
    h, m = divmod(int(secs) // 60, 60)
    if h and m:
        return f"{h}h {m}m"
    if h:
        return f"{h}h"
    return f"{m}m"


@dataclass
class Chunk:
    window_start: str  # ISO datetime string (LOCAL_TZ-aware)
    text: str
    source: str
    apps: list[str] = field(default_factory=list)
    total_secs: float = 0.0
    metadata: dict = field(default_factory=dict)


class DataSource(Protocol):
    def get_chunks(self, start: datetime, end: datetime) -> list[Chunk]:
        ...
