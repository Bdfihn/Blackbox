from datetime import datetime
import json
from pathlib import Path
import sqlite3

from .sources.base import fmt_duration
from .tz import UTC, format_utc


def build_day_timeline_text(conn: sqlite3.Connection, day_str: str) -> tuple[str, set[str]]:
    lines: list[str] = []
    kinds: set[str] = set()

    day_row = conn.execute("SELECT * FROM v_days WHERE logical_day = ?", (day_str,)).fetchone()
    if day_row:
        d = dict(day_row)
        if d.get("sleep_secs"):
            kinds.add("sleep")
            parts = [f"Total {fmt_duration(d['sleep_secs'])}"]
            if d.get("sleep_deep_secs"):
                parts.append(f"Deep {fmt_duration(d['sleep_deep_secs'])}")
            if d.get("sleep_rem_secs"):
                parts.append(f"REM {fmt_duration(d['sleep_rem_secs'])}")
            if d.get("sleep_core_secs"):
                parts.append(f"Core {fmt_duration(d['sleep_core_secs'])}")
            lines.append(f"Sleep ({d.get('sleep_start_local', '')[11:16]} to {d.get('sleep_end_local', '')[11:16]}): {', '.join(parts)}")
        vitals = []
        if d.get("resting_hr"):
            vitals.append(f"resting HR {round(d['resting_hr'])}bpm")
        if d.get("hrv_ms"):
            vitals.append(f"HRV {round(d['hrv_ms'])}ms")
        if d.get("steps"):
            vitals.append(f"{int(d['steps'])} steps")
        if vitals:
            kinds.add("vitals")
            lines.append(f"Vitals: {', '.join(vitals)}")

    segs = conn.execute(
        """
        SELECT start_local, end_local, primary_entity, primary_category, label, focused_secs
        FROM v_segments
        WHERE logical_day = ? AND primary_category != 'sleep'
        ORDER BY start ASC
        """,
        (day_str,),
    ).fetchall()
    for s in segs:
        if s["primary_category"] == "health":
            kinds.add("workout")
        lines.append(
            f"[{s['start_local'][11:16]}-{s['end_local'][11:16]}] {s['primary_entity']} ({s['primary_category']}, {fmt_duration(s['focused_secs'])}): {s['label']}"
        )

    commits = conn.execute(
        "SELECT start_local, entity_name, metadata FROM v_events WHERE logical_day = ? AND kind = 'commit' ORDER BY start",
        (day_str,),
    ).fetchall()
    for c in commits:
        meta = json.loads(c["metadata"] or "{}")
        lines.append(f"[{c['start_local'][11:16]}] Commit in {c['entity_name']}: {meta.get('message', '')}")

    ai_rows = conn.execute(
        "SELECT start_local, source, entity_name, metadata FROM v_events WHERE logical_day = ? AND kind = 'ai_session' ORDER BY start",
        (day_str,),
    ).fetchall()
    for a in ai_rows:
        meta = json.loads(a["metadata"] or "{}")
        lines.append(f"[{a['start_local'][11:16]}] {a['source']} in {a['entity_name']}: {meta.get('summary', '')}")

    social = conn.execute(
        """
        SELECT entity_name, COUNT(*) AS cnt
        FROM v_events
        WHERE logical_day = ? AND kind = 'interaction'
        GROUP BY entity_name
        ORDER BY cnt DESC
        LIMIT 8
        """,
        (day_str,),
    ).fetchall()
    if social:
        summary = ", ".join(f"{r['entity_name']} ({r['cnt']})" for r in social)
        lines.append(f"Social contacts: {summary}")

    return "\n".join(lines), kinds


def write_day_diary(
    conn: sqlite3.Connection,
    day_str: str,
    diary_dir: Path,
    llm=None,
) -> str | None:
    timeline_text, kinds = build_day_timeline_text(conn, day_str)
    if not timeline_text.strip():
        return None

    if llm is None:
        return None

    content = llm.generate_diary(day_str, timeline_text, kinds)
    diary_dir.mkdir(parents=True, exist_ok=True)
    path = diary_dir / f"{day_str}.md"
    path.write_text(content, encoding="utf-8")

    now = format_utc(datetime.now(UTC))
    with conn:
        conn.execute(
            """
            INSERT INTO diaries (logical_day, content, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(logical_day) DO UPDATE SET content = excluded.content, updated_at = excluded.updated_at
            """,
            (day_str, content, now),
        )
        conn.execute("DELETE FROM fts_search WHERE doc_type = 'diary' AND doc_id = ?", (day_str,))
        conn.execute(
            "INSERT INTO fts_search (doc_type, doc_id, logical_day, source, title, body) VALUES (?, ?, ?, ?, ?, ?)",
            ("diary", day_str, day_str, "diary", f"Diary {day_str}", content),
        )
    return content
