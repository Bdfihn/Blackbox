from datetime import datetime, timedelta
import json
import re
import sqlite3
from zoneinfo import ZoneInfo

from .db import replace_window
from .subjects import ensure_subject, upsert_alias
from .tz import format_utc, logical_day_for_dt, parse_utc

GAP_MIN_SECS = 3600.0
GAP_LOOKBACK = timedelta(hours=48)
GUESS_ROUND_SECS = 300
ANSWER_KINDS = ("note", "note_skipped")
_CLOCK_RE = re.compile(r"(\d{1,2})(?::(\d{2}))?\s*(?:([ap])\.?m?\.?(?![a-z]))?", re.IGNORECASE)


def _local(dt: datetime, tz: ZoneInfo) -> str:
    return dt.astimezone(tz).strftime("%Y-%m-%dT%H:%M:%S")


def open_gaps(conn: sqlite3.Connection, tz: ZoneInfo, boundary_hour: int, now: datetime) -> list[dict]:
    since = now - GAP_LOOKBACK
    rows = conn.execute(
        "SELECT start, end FROM activities WHERE end > ? ORDER BY start",
        (format_utc(since - timedelta(days=7)),),
    ).fetchall()
    notes = conn.execute(
        "SELECT start, end, kind, metadata FROM v_events WHERE source = 'note' AND end > ?",
        (format_utc(since - timedelta(days=1)),),
    ).fetchall()
    answered = [(parse_utc(r["start"]), parse_utc(r["end"])) for r in notes if r["kind"] in ANSWER_KINDS]
    drafts = [r for r in notes if r["kind"] == "note_draft"]
    gaps: list[dict] = []
    prev_end: datetime | None = None
    for r in rows:
        start, end = parse_utc(r["start"]), parse_utc(r["end"])
        if (
            prev_end is not None
            and start >= since
            and (start - prev_end).total_seconds() >= GAP_MIN_SECS
            and logical_day_for_dt(prev_end, tz, boundary_hour) == logical_day_for_dt(start, tz, boundary_hour)
            and not any(s < start and e > prev_end for s, e in answered)
        ):
            draft = next(
                (d for d in drafts if parse_utc(d["start"]) < start and parse_utc(d["end"]) > prev_end),
                None,
            )
            gaps.append({
                "start": format_utc(prev_end),
                "end": format_utc(start),
                "start_local": _local(prev_end, tz),
                "end_local": _local(start, tz),
                "text": _meta(draft).get("text", "") if draft else "",
            })
        prev_end = end if prev_end is None else max(prev_end, end)
    return gaps


def _meta(row) -> dict:
    try:
        return json.loads(row["metadata"] or "{}")
    except json.JSONDecodeError:
        return {}


def resolve_clock(raw: str, start: datetime, end: datetime, tz: ZoneInfo, twenty_four: bool = False) -> datetime | None:
    match = _CLOCK_RE.search(raw or "")
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2) or 0)
    meridiem = (match.group(3) or "").lower()
    if hour > 23 or minute > 59:
        return None
    if twenty_four:
        hours = [hour]
    elif meridiem and hour <= 12:
        hours = [hour % 12 + (12 if meridiem == "p" else 0)]
    elif hour <= 12:
        hours = [hour % 12, hour % 12 + 12]
    else:
        hours = [hour]
    local_start = start.astimezone(tz)
    for day_offset in (0, 1):
        day = local_start.date() + timedelta(days=day_offset)
        for h in hours:
            candidate = datetime(day.year, day.month, day.day, h, minute, tzinfo=tz).astimezone(start.tzinfo)
            if start <= candidate <= end:
                return candidate
    return None


def place_segments(segments: list[dict], start: datetime, end: datetime, tz: ZoneInfo) -> list[dict]:
    if not segments:
        return []
    pins: list[datetime | None] = [start] + [None] * (len(segments) - 1) + [end]
    last = start
    for i, seg in enumerate(segments[1:], start=1):
        pinned = resolve_clock(seg.get("time", ""), start, end, tz)
        if pinned and last < pinned < end:
            pins[i] = pinned
            last = pinned
    i = 0
    while i < len(pins) - 1:
        j = i + 1
        while pins[j] is None:
            j += 1
        step = (pins[j] - pins[i]) / (j - i)
        for k in range(i + 1, j):
            guess = pins[i] + step * (k - i)
            rounded = round(guess.timestamp() / GUESS_ROUND_SECS) * GUESS_ROUND_SECS
            pins[k] = min(max(datetime.fromtimestamp(rounded, tz=start.tzinfo), pins[k - 1]), pins[j])
        i = j
    return [
        {**seg, "start": format_utc(pins[i]), "end": format_utc(pins[i + 1]), "time": pins[i].astimezone(tz).strftime("%H:%M")}
        for i, seg in enumerate(segments)
    ]


def save_answer(
    conn: sqlite3.Connection,
    start: datetime,
    end: datetime,
    text: str,
    segments: list[dict],
    tz: ZoneInfo,
    boundary_hour: int,
) -> None:
    events = []
    if not segments:
        events.append({"start": start, "end": end, "kind": "note_skipped", "identifier": "", "metadata": {}})
    with conn:
        for seg in segments:
            if conn.execute("SELECT 1 FROM aliases WHERE identifier = ?", (seg["subject"],)).fetchone():
                continue
            subject_id = ensure_subject(conn, seg["subject"], "activity", seg["category"])
            upsert_alias(conn, seg["subject"], subject_id, proposed_by="llm")
    for seg in segments:
        events.append({
            "start": parse_utc(seg["start"]),
            "end": parse_utc(seg["end"]),
            "kind": "note",
            "identifier": seg["subject"],
            "metadata": {"title": seg["title"], "text": text},
            "fts_text": f"{seg['subject']} {seg['title']} {text}",
        })
    replace_window(conn, "note", start, end, [e for e in events if e["end"] > e["start"]], [], tz, boundary_hour)


def reviewed_segments(segments: list[dict], start: datetime, end: datetime, tz: ZoneInfo) -> list[dict]:
    bounds = [start]
    for seg in segments[1:]:
        at = resolve_clock(seg["time"], start, end, tz, twenty_four=True)
        if at is None or at <= bounds[-1] or at >= end:
            raise ValueError(f"{seg['time']} is out of order or outside the gap")
        bounds.append(at)
    bounds.append(end)
    return [{**seg, "start": format_utc(bounds[i]), "end": format_utc(bounds[i + 1])} for i, seg in enumerate(segments)]


def activity_subjects(conn: sqlite3.Connection) -> list[dict]:
    return [
        {"name": r["name"], "category": r["category"]}
        for r in conn.execute("SELECT name, category FROM subjects WHERE type = 'activity' ORDER BY name")
    ]
