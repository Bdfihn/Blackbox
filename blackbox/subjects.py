from datetime import datetime, timedelta
import json
import sqlite3

from .db import mark_identifier_days_stale
from .tz import UTC, format_utc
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
    return None


def resolve_unseen_identifiers(conn: sqlite3.Connection, llm=None, on_batch=None, batch_size: int = 20) -> int:
    unseen_rows = conn.execute(
        """
        SELECT e.identifier
        FROM events e
        LEFT JOIN aliases a ON a.identifier = e.identifier
        WHERE a.identifier IS NULL
        GROUP BY e.identifier
        ORDER BY SUM(julianday(e.end) - julianday(e.start)) DESC, COUNT(*) DESC
        """
    ).fetchall()
    if not unseen_rows:
        return 0

    existing_subjects = [
        dict(r)
        for r in conn.execute("SELECT id, name, type, category FROM subjects ORDER BY name").fetchall()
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
        mark_identifier_days_stale(conn, [identifier])
    ent = conn.execute("SELECT * FROM subjects WHERE id = ?", (target_id,)).fetchone()
    return {"identifier": identifier, "subject": dict(ent)}


def merge_subject(conn: sqlite3.Connection, source_id: int, target_id: int) -> dict:
    if source_id == target_id:
        raise ValueError("A subject cannot be merged into itself")
    target = conn.execute("SELECT * FROM subjects WHERE id = ?", (target_id,)).fetchone()
    if not target or not conn.execute("SELECT 1 FROM subjects WHERE id = ?", (source_id,)).fetchone():
        raise ValueError("Subject not found")
    identifiers = [r[0] for r in conn.execute("SELECT identifier FROM aliases WHERE subject_id = ?", (source_id,))]
    with conn:
        for identifier in identifiers:
            upsert_alias(conn, identifier, target_id, proposed_by="user", confidence=1.0)
        if identifiers:
            mark_identifier_days_stale(conn, identifiers)
        conn.execute("DELETE FROM subjects WHERE id = ?", (source_id,))
    return dict(target)


def _hour_buckets(spans: list[tuple[str, str]]) -> list[float]:
    buckets = [0.0] * 24
    for start_local, end_local in spans:
        lo = datetime.fromisoformat(start_local)
        hi = datetime.fromisoformat(end_local)
        while lo < hi:
            edge = lo.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
            step_end = min(edge, hi)
            buckets[lo.hour] += (step_end - lo).total_seconds()
            lo = step_end
    return [round(b, 1) for b in buckets]


def subject_detail(conn: sqlite3.Connection, subject_id: int, start_day: str, end_day: str) -> dict | None:
    subject = conn.execute("SELECT id, name, type, category FROM subjects WHERE id = ?", (subject_id,)).fetchone()
    if not subject:
        return None

    span = conn.execute(
        "SELECT MIN(start_local) AS first_seen, MAX(end_local) AS last_seen, COUNT(*) AS events FROM v_events WHERE subject_id = ?",
        (subject_id,),
    ).fetchone()
    aliases = [
        dict(r)
        for r in conn.execute(
            """
            SELECT a.identifier, a.proposed_by, COALESCE(SUM(e.duration_secs), 0) AS total_secs, COUNT(e.id) AS events
            FROM aliases a
            LEFT JOIN v_events e ON e.identifier = a.identifier
            WHERE a.subject_id = ?
            GROUP BY a.identifier
            ORDER BY total_secs DESC, events DESC
            """,
            (subject_id,),
        )
    ]

    in_range = conn.execute(
        """
        SELECT logical_day, start_local, end_local, duration_secs
        FROM v_events
        WHERE subject_id = ? AND logical_day >= ? AND logical_day <= ?
        """,
        (subject_id, start_day, end_day),
    ).fetchall()
    per_day: dict[str, dict] = {}
    for ev in in_range:
        day = per_day.setdefault(ev["logical_day"], {"logical_day": ev["logical_day"], "secs": 0.0, "events": 0})
        day["secs"] += ev["duration_secs"] or 0.0
        day["events"] += 1

    activities = [
        dict(r)
        for r in conn.execute(
            """
            SELECT a.id, a.logical_day, a.start_local, a.end_local, a.duration_secs, a.title, a.main_subject, a.category,
                   CASE WHEN a.main_subject_id = :sid THEN 'main' ELSE 'side' END AS role
            FROM v_activities a
            WHERE a.logical_day >= :start AND a.logical_day <= :end
              AND (a.main_subject_id = :sid
                   OR EXISTS (SELECT 1 FROM json_each(a.side_subjects) j WHERE json_extract(j.value, '$.subject_id') = :sid))
            ORDER BY a.start DESC
            """,
            {"sid": subject_id, "start": start_day, "end": end_day},
        )
    ]

    return {
        **dict(subject),
        "first_seen": span["first_seen"],
        "last_seen": span["last_seen"],
        "all_time_events": span["events"],
        "aliases": aliases,
        "days": [dict(d, secs=round(d["secs"], 1)) for d in sorted(per_day.values(), key=lambda d: d["logical_day"])],
        "hours": _hour_buckets([(ev["start_local"], ev["end_local"]) for ev in in_range if ev["duration_secs"]]),
        "activities": activities,
    }
