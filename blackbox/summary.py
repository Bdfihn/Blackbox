from datetime import date, timedelta
import sqlite3
import statistics
from typing import Iterator

from .config import AppConfig
from .days import baseline_changes, format_value
from .db import connect_ro
from .sources.base import fmt_duration

DETAILED_MAX_DAYS = 7
MIN_ACTIVITY_SECS = 20 * 60
TOP_SUBJECTS = 8


def _weekday(day: str) -> str:
    return date.fromisoformat(day).strftime("%a %b %d")


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _spread(values: list[float]) -> str:
    return f"{fmt_duration(statistics.stdev(values) * 3600)} (standard deviation)" if len(values) >= 2 else "no data"


def _activity_line(a: sqlite3.Row) -> str:
    label = a["main_subject"] if a["title_source"] == "pending" else f"{a['main_subject']}: {a['title']}"
    return f"  {a['start_local'][11:16]}-{a['end_local'][11:16]} {label} ({fmt_duration(a['duration_secs'])})"


def _day_line(day: str, row: sqlite3.Row | None, activities: list[sqlite3.Row]) -> str:
    parts = [_weekday(day)]
    if row is None or row["active_secs"] is None:
        parts.append("PC not tracked")
    else:
        parts.append(f"{fmt_duration(row['active_secs'])} on the PC")
    if row is not None and row["sleep_secs"]:
        slept = f"slept {fmt_duration(row['sleep_secs'])}"
        if row["bedtime_hour"] is not None:
            slept += f" from {format_value('clock', row['bedtime_hour'])} to {format_value('clock', row['wake_hour'])}"
        parts.append(slept)
    elif row is None or row["sleep_secs"] is None:
        parts.append("sleep not tracked")
    line = "; ".join(parts)
    shown = [a for a in activities if a["category"] != "sleep" and a["duration_secs"] >= MIN_ACTIVITY_SECS]
    if shown:
        line += "\n" + "\n".join(_activity_line(a) for a in shown)
    return line


def range_facts(conn: sqlite3.Connection, start: str, end: str) -> dict:
    days = conn.execute(
        "SELECT * FROM v_days WHERE logical_day >= ? AND logical_day <= ? ORDER BY logical_day",
        (start, end),
    ).fetchall()
    pc_days = [d for d in days if d["active_secs"] is not None]
    sleep_days = [d for d in days if d["sleep_secs"]]

    categories = conn.execute(
        """
        SELECT category, SUM(duration_secs) AS secs FROM v_events
        WHERE source = 'activitywatch' AND logical_day >= ? AND logical_day <= ?
        GROUP BY category ORDER BY secs DESC
        """,
        (start, end),
    ).fetchall()
    subjects = conn.execute(
        """
        SELECT subject, SUM(duration_secs) AS secs FROM v_events
        WHERE source = 'activitywatch' AND logical_day >= ? AND logical_day <= ?
        GROUP BY subject_id, subject ORDER BY secs DESC LIMIT ?
        """,
        (start, end, TOP_SUBJECTS),
    ).fetchall()

    span = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
    all_days = [(date.fromisoformat(start) + timedelta(days=i)).isoformat() for i in range(span)]
    rows = {d["logical_day"]: d for d in days}
    by_day: dict[str, list] = {}
    if span <= DETAILED_MAX_DAYS:
        for a in conn.execute(
            "SELECT * FROM v_activities WHERE logical_day >= ? AND logical_day <= ? ORDER BY start",
            (start, end),
        ):
            by_day.setdefault(a["logical_day"], []).append(a)
    lines = [_day_line(day, rows.get(day), by_day.get(day, [])) for day in all_days]
    git_days = [d for d in days if d["commits"] is not None]

    totals = {
        "Days in range": str(span),
        "Days with PC data": str(len(pc_days)),
        "Days with sleep data": str(len(sleep_days)),
        "PC time per tracked day": format_value("duration", _mean([d["active_secs"] for d in pc_days])),
        "Sleep per night": format_value("duration", _mean([d["sleep_secs"] for d in sleep_days])),
        "Typical bedtime": format_value("clock", _mean([d["bedtime_hour"] for d in sleep_days if d["bedtime_hour"] is not None])),
        "Typical wake time": format_value("clock", _mean([d["wake_hour"] for d in sleep_days if d["wake_hour"] is not None])),
        "Bedtime spread night to night": _spread([d["bedtime_hour"] for d in sleep_days if d["bedtime_hour"] is not None]),
        "Commits": str(sum(d["commits"] for d in git_days)) if git_days else "not tracked",
    }
    changes = baseline_changes(conn, start, end)
    return {
        "start": start,
        "end": end,
        "totals": totals,
        "categories": [f"{c['category']}: {fmt_duration(c['secs'])}" for c in categories if c["secs"] >= 60],
        "subjects": [f"{s['subject']}: {fmt_duration(s['secs'])}" for s in subjects if s["secs"] >= 60],
        "days": lines,
        "changes": [
            f"{c['label']}: {c['range_text']} vs usual {c['baseline_text']} ({c['diff_text']})" for c in changes["changes"]
        ],
        "enough_history": changes["enough_history"],
        "has_data": bool(pc_days or sleep_days),
    }


def facts_text(facts: dict) -> str:
    sections = [
        f"Period: {_weekday(facts['start'])} to {_weekday(facts['end'])}",
        "Totals:\n" + "\n".join(f"- {k}: {v}" for k, v in facts["totals"].items()),
        "PC time by category:\n" + "\n".join(f"- {c}" for c in facts["categories"]),
        "Top subjects:\n" + "\n".join(f"- {s}" for s in facts["subjects"]),
        "Day by day:\n" + "\n".join(facts["days"]),
    ]
    if facts["changes"]:
        sections.append("Compared with the previous four weeks:\n" + "\n".join(f"- {c}" for c in facts["changes"]))
    elif not facts["enough_history"]:
        sections.append("Compared with the previous four weeks: not enough history to compare.")
    return "\n\n".join(sections)


def _prompt(facts: dict) -> str:
    return (
        "Write a short summary of this stretch of the user's life, in the second person, 4 to 7 sentences of plain prose.\n"
        "Lead with what took the most time, then sleep, then anything that differs from usual.\n"
        "Use only the facts below. Copy every number and time exactly as written; never add, average, round, or estimate. "
        "If a day or source is not tracked, say it is unknown rather than treating it as nothing. "
        "Don't call anything consistent, regular, healthy, or unusual unless a figure below shows it.\n\n"
        + facts_text(facts)
    )


def stream_summary(cfg: AppConfig, client, start: str, end: str) -> Iterator[dict]:
    conn = connect_ro(cfg.db_path)
    try:
        facts = range_facts(conn, start, end)
    finally:
        conn.close()
    yield {"type": "facts", "facts": facts, "text": facts_text(facts)}
    if not facts["has_data"]:
        yield {"type": "token", "text": "Nothing was recorded in this range."}
        yield {"type": "done"}
        return
    stream = client.chat(
        model=cfg.models.summarize,
        messages=[{"role": "user", "content": _prompt(facts)}],
        stream=True,
        options={"num_ctx": cfg.ollama_num_ctx, "temperature": 0.3},
    )
    for chunk in stream:
        token = (chunk.get("message") or {}).get("content") or ""
        if token:
            yield {"type": "token", "text": token}
    yield {"type": "done"}
