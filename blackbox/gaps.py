from datetime import datetime, timedelta
import sqlite3
from zoneinfo import ZoneInfo

from .db import replace_window
from .tz import format_utc, logical_day_for_dt, parse_utc

GAP_MIN_SECS = 3600.0
GAP_LOOKBACK = timedelta(hours=48)


def _local(dt: datetime, tz: ZoneInfo) -> str:
    return dt.astimezone(tz).strftime("%Y-%m-%dT%H:%M:%S")


def open_gaps(conn: sqlite3.Connection, tz: ZoneInfo, boundary_hour: int, now: datetime) -> list[dict]:
    since = now - GAP_LOOKBACK
    rows = conn.execute(
        "SELECT start, end FROM activities WHERE end > ? ORDER BY start",
        (format_utc(since - timedelta(days=7)),),
    ).fetchall()
    answered = [
        (parse_utc(r["start"]), parse_utc(r["end"]))
        for r in conn.execute(
            "SELECT start, end FROM events WHERE source = 'note' AND end > ?",
            (format_utc(since - timedelta(days=1)),),
        )
    ]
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
            gaps.append({
                "start": format_utc(prev_end),
                "end": format_utc(start),
                "start_local": _local(prev_end, tz),
                "end_local": _local(start, tz),
            })
        prev_end = end if prev_end is None else max(prev_end, end)
    return gaps


def save_note(
    conn: sqlite3.Connection,
    start: datetime,
    end: datetime,
    text: str,
    title: str,
    category: str,
    tz: ZoneInfo,
    boundary_hour: int,
) -> None:
    if text:
        event = {
            "start": start,
            "end": end,
            "kind": "note",
            "identifier": title,
            "metadata": {"text": text, "title": title, "category": category},
            "fts_text": f"{title} {text}",
        }
    else:
        event = {"start": start, "end": end, "kind": "note_skipped", "identifier": "", "metadata": {}}
    replace_window(conn, "note", start, end, [event], [], tz, boundary_hour)
