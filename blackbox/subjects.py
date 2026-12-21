from datetime import datetime
import json
import sqlite3

from .tz import UTC, format_utc, parse_utc
from .sources.activitywatch import BROWSERS

BUILTIN_IDENTIFIERS: dict[str, tuple[str, str, str]] = {
    "apple_health_sleep": ("Sleep", "sleep", "sleep"),
    "iphone_steps": ("Steps", "health", "health"),
    "apple_watch_hr": ("Heart Rate", "health", "health"),
    "apple_watch_effort": ("Physical Effort", "health", "health"),
    "apple_health_resting_hr": ("Resting HR", "health", "health"),
    "apple_health_hrv": ("HRV", "health", "health"),
    "apple_health_walking_hr": ("Walking HR", "health", "health"),
    "apple_health_vo2_max": ("VO2 Max", "health", "health"),
    "apple_health_exercise": ("Exercise Minutes", "health", "health"),
    "apple_health_daylight": ("Time in Daylight", "health", "health"),
    "apple_health_respiratory_rate": ("Respiratory Rate", "health", "health"),
}

WINDOWS_SHELL = frozenset({
    "explorer.exe",
    "SearchHost.exe",
    "ShellHost.exe",
    "ShellExperienceHost.exe",
    "StartMenuExperienceHost.exe",
    "SystemSettings.exe",
    "SnippingTool.exe",
})


def _now_utc() -> str:
    return format_utc(datetime.now(UTC))


def ensure_subject(
    conn: sqlite3.Connection,
    name: str,
    etype: str,
    category: str,
) -> int:
    now = _now_utc()
    row = conn.execute("SELECT id FROM subjects WHERE name = ?", (name,)).fetchone()
    if row:
        return int(row["id"])
    cur = conn.execute(
        "INSERT INTO subjects (name, type, category, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
        (name, etype, category, now, now),
    )
    return int(cur.lastrowid)


def upsert_alias(
    conn: sqlite3.Connection,
    identifier: str,
    subject_id: int,
    proposed_by: str = "llm",
    confidence: float | None = None,
) -> None:
    now = _now_utc()
    conn.execute(
        """
        INSERT INTO aliases (identifier, subject_id, proposed_by, confidence, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(identifier) DO UPDATE SET
            subject_id = excluded.subject_id,
            proposed_by = excluded.proposed_by,
            confidence = excluded.confidence,
            updated_at = excluded.updated_at
        """,
        (identifier, subject_id, proposed_by, confidence, now, now),
    )


def _deterministic_classification(identifier: str, sources: set[str], kinds: set[str]) -> tuple[str, str, str] | None:
    if identifier in BUILTIN_IDENTIFIERS:
        return BUILTIN_IDENTIFIERS[identifier]
    if "workout" in kinds:
        return (identifier, "workout", "health")
    if identifier in WINDOWS_SHELL:
        return ("Windows", "app", "system")
    if identifier in BROWSERS:
        return (BROWSERS[identifier], "app", "browsing")
    if {"message", "call", "email"} & kinds or sources == {"iphone_social"}:
        return (identifier, "contact", "communication")
    if {"commit", "ai_session"} & kinds:
        return (identifier, "project", "coding")
    if kinds == {"photo"} and identifier.startswith("place:"):
        return (identifier.removeprefix("place:"), "place", "offline")
    return None


def resolve_unseen_identifiers(conn: sqlite3.Connection, llm=None, on_batch=None, batch_size: int = 20) -> int:
    unseen_rows = conn.execute(
        """
        SELECT e.identifier
        FROM events e
        LEFT JOIN aliases a ON a.identifier = e.identifier
        WHERE a.identifier IS NULL AND e.identifier != ''
        GROUP BY e.identifier
        ORDER BY SUM(julianday(e.end) - julianday(e.start)) DESC, COUNT(*) DESC
        """
    ).fetchall()
    if not unseen_rows:
        return 0

    existing_subjects = [
        dict(r)
        for r in conn.execute(
            """
            SELECT s.id, s.name, s.type, s.category
            FROM subjects s
            LEFT JOIN aliases a ON a.subject_id = s.id
            LEFT JOIN events e ON e.identifier = a.identifier
            GROUP BY s.id
            ORDER BY COALESCE(SUM(julianday(e.end) - julianday(e.start)), 0) DESC, s.name
            """
        ).fetchall()
    ]
    resolved = 0

    for row in unseen_rows:
        identifier = row["identifier"]
        samples = conn.execute(
            "SELECT source, kind, metadata FROM events WHERE identifier = ? ORDER BY start DESC LIMIT 12",
            (identifier,),
        ).fetchall()
        sources = {s["source"] for s in samples}
        kinds = {s["kind"] for s in samples}

        rule_match = _deterministic_classification(identifier, sources, kinds)
        if rule_match:
            name, etype, cat = rule_match
            taken = conn.execute("SELECT type FROM subjects WHERE name = ?", (name,)).fetchone()
            if etype == "place" and taken and taken["type"] != "place":
                name = f"{name} (place)"
            with conn:
                subject_id = ensure_subject(conn, name, etype, cat)
                upsert_alias(conn, identifier, subject_id, proposed_by="rule", confidence=1.0)
            resolved += 1
            continue

        if llm is None:
            continue

        sample_titles: list[str] = []
        for s in samples:
            try:
                meta = json.loads(s["metadata"] or "{}")
            except json.JSONDecodeError:
                meta = {}
            title = meta.get("raw_title") or meta.get("title") or meta.get("message") or meta.get("summary") or ""
            if title and title not in sample_titles:
                sample_titles.append(str(title)[:120])

        proposal = llm.classify_identifier(identifier, sorted(sources), sample_titles, existing_subjects)
        if not proposal:
            continue

        existing = next((e for e in existing_subjects if e["name"].casefold() == proposal["name"].casefold()), None)
        if existing:
            proposal["name"] = existing["name"]
        with conn:
            subject_id = ensure_subject(conn, proposal["name"], proposal["type"], proposal["category"])
            if existing and existing["type"] == "contact" and proposal["type"] != "contact":
                update_subject(conn, subject_id, etype=proposal["type"], category=proposal["category"])
                existing.update(type=proposal["type"], category=proposal["category"])
            upsert_alias(
                conn,
                identifier,
                subject_id,
                proposed_by="llm",
                confidence=proposal.get("confidence"),
            )
            if not any(e["id"] == subject_id for e in existing_subjects):
                existing_subjects.append({
                    "id": subject_id,
                    "name": proposal["name"],
                    "type": proposal["type"],
                    "category": proposal["category"],
                })
        resolved += 1
        if on_batch and resolved % batch_size == 0:
            on_batch()

    return resolved


def list_subjects(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """
        SELECT
            e.id,
            e.name,
            e.type,
            e.category,
            e.created_at,
            e.updated_at,
            COUNT(DISTINCT a.identifier) AS alias_count
        FROM subjects e
        LEFT JOIN aliases a ON a.subject_id = e.id
        GROUP BY e.id
        ORDER BY e.name
        """
    ).fetchall()
    result = []
    for r in rows:
        item = dict(r)
        aliases = conn.execute(
            "SELECT identifier, proposed_by, confidence FROM aliases WHERE subject_id = ? ORDER BY identifier",
            (r["id"],),
        ).fetchall()
        item["aliases"] = [dict(a) for a in aliases]
        result.append(item)
    return result


def update_subject(
    conn: sqlite3.Connection,
    subject_id: int,
    name: str | None = None,
    etype: str | None = None,
    category: str | None = None,
) -> dict | None:
    row = conn.execute("SELECT * FROM subjects WHERE id = ?", (subject_id,)).fetchone()
    if not row:
        return None
    new_name = (name or row["name"]).strip()
    new_type = (etype or row["type"]).strip()
    new_cat = (category or row["category"]).strip()
    now = _now_utc()
    with conn:
        conn.execute(
            "UPDATE subjects SET name = ?, type = ?, category = ?, updated_at = ? WHERE id = ?",
            (new_name, new_type, new_cat, now, subject_id),
        )
    updated = conn.execute("SELECT * FROM subjects WHERE id = ?", (subject_id,)).fetchone()
    return dict(updated) if updated else None


def reassign_alias(
    conn: sqlite3.Connection,
    identifier: str,
    subject_id: int | None = None,
    name: str | None = None,
    etype: str | None = None,
    category: str | None = None,
) -> dict:
    with conn:
        if subject_id is not None:
            target = conn.execute("SELECT * FROM subjects WHERE id = ?", (subject_id,)).fetchone()
            if not target:
                raise ValueError(f"Subject {subject_id} not found")
            target_id = int(target["id"])
        else:
            if not name:
                raise ValueError("Either subject_id or name is required")
            target_id = ensure_subject(
                conn,
                name.strip(),
                (etype or "other").strip(),
                (category or "other").strip(),
            )
        upsert_alias(conn, identifier, target_id, proposed_by="user", confidence=1.0)
        conn.execute(
            "INSERT OR IGNORE INTO stale_days (logical_day) SELECT DISTINCT logical_day FROM v_events WHERE identifier = ?",
            (identifier,),
        )
    ent = conn.execute("SELECT * FROM subjects WHERE id = ?", (target_id,)).fetchone()
    return {"identifier": identifier, "subject": dict(ent)}


def subject_detail(conn: sqlite3.Connection, subject_id: int, start_day: str, end_day: str) -> dict | None:
    row = conn.execute("SELECT * FROM subjects WHERE id = ?", (subject_id,)).fetchone()
    if not row:
        return None
    identifiers = []
    for r in conn.execute(
        """
        SELECT e.identifier, MAX(a.proposed_by) AS proposed_by,
               COALESCE(SUM(CASE WHEN e.logical_day BETWEEN ? AND ? THEN e.duration_secs END), 0) AS range_secs,
               SUM(e.duration_secs) AS total_secs
        FROM v_events e LEFT JOIN aliases a ON a.identifier = e.identifier
        WHERE e.subject_id = ?
        GROUP BY e.identifier
        ORDER BY range_secs DESC, total_secs DESC
        """,
        (start_day, end_day, subject_id),
    ):
        titles = conn.execute(
            """
            SELECT json_extract(metadata, '$.title') AS title FROM v_events
            WHERE identifier = ? AND json_extract(metadata, '$.title') IS NOT NULL
              AND json_extract(metadata, '$.title') != identifier
            GROUP BY title ORDER BY SUM(duration_secs) DESC LIMIT 1
            """,
            (r["identifier"],),
        ).fetchall()
        identifiers.append({**dict(r), "titles": [t["title"] for t in titles]})
    return {**dict(row), "identifiers": identifiers, "stretches": subject_stretches(conn, subject_id, start_day, end_day)}


STRETCH_JOIN_SECS = 300
TIME_KINDS = ("window", "workout", "sleep", "note")


def subject_stretches(conn: sqlite3.Connection, subject_id: int, start_day: str, end_day: str) -> list[dict]:
    events = conn.execute(
        f"""
        SELECT start, end, start_local, end_local, duration_secs, identifier, metadata FROM v_events
        WHERE subject_id = ? AND logical_day BETWEEN ? AND ? AND kind IN ({",".join("?" * len(TIME_KINDS))})
        ORDER BY start
        """,
        (subject_id, start_day, end_day, *TIME_KINDS),
    ).fetchall()
    stretches: list[dict] = []
    for ev in events:
        last = stretches[-1] if stretches else None
        if last and (parse_utc(ev["start"]) - last["_end"]).total_seconds() <= STRETCH_JOIN_SECS:
            last["end_local"] = max(last["end_local"], ev["end_local"])
            last["_end"] = max(last["_end"], parse_utc(ev["end"]))
        else:
            last = {"start": ev["start"], "start_local": ev["start_local"], "end_local": ev["end_local"],
                    "_end": parse_utc(ev["end"]), "secs": 0.0, "_titles": {}}
            stretches.append(last)
        last["secs"] += ev["duration_secs"]
        title = (json.loads(ev["metadata"] or "{}").get("title") or "").strip()
        if title and title != ev["identifier"]:
            last["_titles"][title] = last["_titles"].get(title, 0) + ev["duration_secs"]
    if not stretches:
        return []
    acts = conn.execute(
        "SELECT id, start, end FROM activities WHERE end > ? AND start < ? ORDER BY start",
        (stretches[0]["start"], format_utc(stretches[-1]["_end"])),
    ).fetchall()
    out = []
    for st in reversed(stretches):
        titles = st.pop("_titles")
        end = format_utc(st.pop("_end"))
        act = next((a for a in acts if a["start"] <= st["start"] < a["end"]), None) or next(
            (a for a in acts if a["start"] < end and a["end"] > st["start"]), None
        )
        out.append({**st, "secs": round(st["secs"], 1), "title": max(titles, key=titles.get) if titles else "",
                    "activity_id": act["id"] if act else None})
    return out
