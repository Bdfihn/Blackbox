from dataclasses import dataclass, field
from datetime import datetime
import re
from typing import Protocol

_BUILD_OUTPUT_START_RE = re.compile(r"^(#\d+[\s\[]|PS [A-Z]:\\|> |\$ )")
_BUILD_OUTPUT_INLINE_RE = re.compile(r"\n(?:#\d+[\s\[]|PS [A-Z]:\\)")

_MAX_USER_CHARS = 400
_MAX_ASSISTANT_CHARS = 600
_MAX_SESSION_TRANSCRIPT_CHARS = 60_000

SESSION_SUMMARY_PROMPT = (
    "You are summarizing a coding session for a personal activity log. "
    "The input is a transcript of a conversation between a developer and an AI assistant. "
    "Write exactly 2-3 sentences in first person describing what was worked on. "
    "Focus on what was built, fixed, or decided — not the back-and-forth dialogue. "
    "Name specific files, features, bugs, and decisions. "
    "No filler phrases, no markdown, no bullet points, no advice. "
    "Start directly with the work."
)


@dataclass
class IngestResult:
    events: list[dict] = field(default_factory=list)
    coverage: list[tuple[datetime, datetime]] = field(default_factory=list)
    error: bool = False


class DataSource(Protocol):
    name: str

    def ingest(self, start: datetime, end: datetime) -> IngestResult:
        ...


def merge_intervals(
    intervals: list[tuple[datetime, datetime]],
    max_gap_secs: float = 0.0,
) -> list[tuple[datetime, datetime]]:
    merged: list[tuple[datetime, datetime]] = []
    for start, end in sorted(intervals):
        if end <= start:
            continue
        if merged and (start - merged[-1][1]).total_seconds() <= max_gap_secs:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def compact_transcript(content: str, max_chars: int = _MAX_SESSION_TRANSCRIPT_CHARS) -> str:
    if len(content) <= max_chars:
        return content
    half = (max_chars - 40) // 2
    return f"{content[:half]}\n\n[... middle truncated ...]\n\n{content[-half:]}"


def trim_user_text(text: str) -> str:
    if _BUILD_OUTPUT_START_RE.match(text):
        return ""
    m = _BUILD_OUTPUT_INLINE_RE.search(text)
    if m:
        text = text[: m.start()].strip()
    return text[:_MAX_USER_CHARS]


def fmt_duration(secs: float) -> str:
    total_mins = max(0, int(secs) // 60)
    h, m = divmod(total_mins, 60)
    if h and m:
        return f"{h}h {m}m"
    if h:
        return f"{h}h"
    return f"{m}m"
