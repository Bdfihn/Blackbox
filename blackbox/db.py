from datetime import datetime
import json
from pathlib import Path
import re
import shutil
import sqlite3
from zoneinfo import ZoneInfo

from .tz import build_tz_transitions, format_utc, logical_day_for_dt, parse_utc, sleep_day_for_dt, split_interval_by_logical_day

BACKUPS_KEPT = 7

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS tz_transitions (
    utc_start TEXT PRIMARY KEY,
    utc_end TEXT NOT NULL,
    offset_secs INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    start TEXT NOT NULL,
    end TEXT NOT NULL,
    source TEXT NOT NULL,
    kind TEXT NOT NULL,
    identifier TEXT NOT NULL,
    metadata TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_events_source_start ON events(source, start, end);
CREATE INDEX IF NOT EXISTS idx_events_start ON events(start);
CREATE INDEX IF NOT EXISTS idx_events_identifier ON events(identifier);
CREATE INDEX IF NOT EXISTS idx_events_kind_start ON events(kind, start);

CREATE TABLE IF NOT EXISTS subjects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    type TEXT NOT NULL,
    category TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS aliases (
    identifier TEXT PRIMARY KEY,
    subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
    proposed_by TEXT NOT NULL DEFAULT 'llm',
    confidence REAL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_aliases_subject ON aliases(subject_id);

CREATE TABLE IF NOT EXISTS activities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    start TEXT NOT NULL,
    end TEXT NOT NULL,
    logical_day TEXT NOT NULL,
    main_subject_id INTEGER REFERENCES subjects(id) ON DELETE SET NULL,
    main_fallback_name TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'other',
    side_subjects TEXT NOT NULL DEFAULT '[]',
    details TEXT NOT NULL DEFAULT '{}',
    title TEXT NOT NULL DEFAULT '',
    title_source TEXT NOT NULL DEFAULT 'pending',
    event_count INTEGER NOT NULL DEFAULT 0,
    focused_secs REAL NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_activities_day ON activities(logical_day);
CREATE INDEX IF NOT EXISTS idx_activities_start ON activities(start, end);

CREATE TABLE IF NOT EXISTS coverage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    start TEXT NOT NULL,
    end TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_coverage_source_start ON coverage(source, start, end);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stale_days (
    logical_day TEXT PRIMARY KEY
);

CREATE VIRTUAL TABLE IF NOT EXISTS fts_search USING fts5(
    doc_type,
    doc_id UNINDEXED,
    logical_day UNINDEXED,
    source UNINDEXED,
    title,
    body
);
"""


def views_sql(boundary_hour: int) -> str:
    boundary_secs = boundary_hour * 3600
    return f"""
DROP VIEW IF EXISTS v_days;
DROP VIEW IF EXISTS v_coverage;
DROP VIEW IF EXISTS v_activities;
DROP VIEW IF EXISTS v_events;

CREATE VIEW v_events AS
SELECT
    e.id,
    e.start,
    e.end,
    strftime('%Y-%m-%dT%H:%M:%S', e.start, printf('%+d seconds', COALESCE(t.offset_secs, 0))) AS start_local,
    strftime('%Y-%m-%dT%H:%M:%S', e.end, printf('%+d seconds', COALESCE(t_end.offset_secs, COALESCE(t.offset_secs, 0)))) AS end_local,
    date(e.start, printf('%+d seconds', COALESCE(t.offset_secs, 0) - {boundary_secs})) AS logical_day,
    ROUND((julianday(e.end) - julianday(e.start)) * 86400.0, 2) AS duration_secs,
    e.source,
    e.kind,
    e.identifier,
    sub.id AS subject_id,
    COALESCE(sub.name, display_name(e.identifier)) AS subject,
    COALESCE(sub.type, 'unknown') AS subject_type,
    COALESCE(sub.category, 'uncategorized') AS category,
    e.metadata
FROM events e
LEFT JOIN tz_transitions t ON e.start >= t.utc_start AND e.start < t.utc_end
LEFT JOIN tz_transitions t_end ON e.end >= t_end.utc_start AND e.end < t_end.utc_end
LEFT JOIN aliases a ON a.identifier = e.identifier
LEFT JOIN subjects sub ON sub.id = a.subject_id;

CREATE VIEW v_activities AS
SELECT
    s.id,
    s.start,
    s.end,
    strftime('%Y-%m-%dT%H:%M:%S', s.start, printf('%+d seconds', COALESCE(t.offset_secs, 0))) AS start_local,
    strftime('%Y-%m-%dT%H:%M:%S', s.end, printf('%+d seconds', COALESCE(t_end.offset_secs, COALESCE(t.offset_secs, 0)))) AS end_local,
    s.logical_day,
    ROUND((julianday(s.end) - julianday(s.start)) * 86400.0, 2) AS duration_secs,
    s.focused_secs,
    s.event_count,
    s.main_subject_id,
    COALESCE(sub.name, s.main_fallback_name) AS main_subject,
    COALESCE(sub.type, 'unknown') AS main_subject_type,
    COALESCE(sub.category, s.category) AS category,
    s.side_subjects,
    s.details,
    s.title,
    s.title_source
FROM activities s
LEFT JOIN tz_transitions t ON s.start >= t.utc_start AND s.start < t.utc_end
LEFT JOIN tz_transitions t_end ON s.end >= t_end.utc_start AND s.end < t_end.utc_end
LEFT JOIN subjects sub ON sub.id = s.main_subject_id;

CREATE VIEW v_coverage AS
SELECT
    c.id,
    c.source,
    c.start,
    c.end,
    strftime('%Y-%m-%dT%H:%M:%S', c.start, printf('%+d seconds', COALESCE(t.offset_secs, 0))) AS start_local,
    strftime('%Y-%m-%dT%H:%M:%S', c.end, printf('%+d seconds', COALESCE(t_end.offset_secs, COALESCE(t.offset_secs, 0)))) AS end_local,
    date(c.start, printf('%+d seconds', COALESCE(t.offset_secs, 0) - {boundary_secs})) AS logical_day,
    ROUND((julianday(c.end) - julianday(c.start)) * 86400.0, 2) AS covered_secs,
    ROUND((julianday(c.end) - julianday(c.start)) * 24.0, 3) AS covered_hours
FROM coverage c
LEFT JOIN tz_transitions t ON c.start >= t.utc_start AND c.start < t.utc_end
LEFT JOIN tz_transitions t_end ON c.end >= t_end.utc_start AND c.end < t_end.utc_end;

CREATE VIEW v_days AS
{days_select()};
"""


def days_select(ranged: bool = False) -> str:
    in_range = "logical_day BETWEEN :start AND :end"
    if ranged:
        coverage = f"(SELECT * FROM v_coverage WHERE {in_range})"
        events = f"(SELECT * FROM v_events WHERE start >= :lo AND start < :hi AND {in_range})"
        activities = f"(SELECT * FROM activities WHERE {in_range})"
        sleep = f"(SELECT * FROM v_activities WHERE {in_range})"
        health_coverage = "(SELECT * FROM v_coverage WHERE logical_day BETWEEN date(:start, '-1 day') AND :end)"
    else:
        coverage, events, activities, sleep = "v_coverage", "v_events", "activities", "v_activities"
        health_coverage = "v_coverage"
    return f"""
WITH all_days AS (
    SELECT logical_day FROM {coverage}
    UNION
    SELECT logical_day FROM {events}
    UNION
    SELECT logical_day FROM {activities}
),
cov AS (
    SELECT
        logical_day,
        SUM(CASE WHEN source = 'activitywatch' THEN covered_hours ELSE 0 END) AS aw_covered_hours,
        SUM(CASE WHEN source = 'git' THEN covered_hours ELSE 0 END) AS git_covered_hours,
        SUM(CASE WHEN source = 'claude_code' THEN covered_hours ELSE 0 END) AS claude_code_covered_hours,
        SUM(CASE WHEN source = 'agy' THEN covered_hours ELSE 0 END) AS agy_covered_hours,
        SUM(CASE WHEN source = 'iphone_health' THEN covered_hours ELSE 0 END) AS iphone_health_covered_hours,
        SUM(CASE WHEN source = 'iphone_social' THEN covered_hours ELSE 0 END) AS iphone_social_covered_hours
    FROM {coverage}
    GROUP BY logical_day
),
health_days AS (
    SELECT DISTINCT logical_day FROM {health_coverage} WHERE source = 'iphone_health' AND covered_hours > 0
),
night_known AS (
    SELECT h.logical_day FROM health_days h JOIN health_days p ON p.logical_day = date(h.logical_day, '-1 day')
),
sleep_seg AS (
    SELECT
        s.logical_day,
        SUM(s.focused_secs) AS sleep_secs,
        MIN(s.start_local) AS sleep_start_local,
        MAX(s.end_local) AS sleep_end_local,
        SUM(COALESCE(CAST(json_extract(s.details, '$.deep_secs') AS REAL), 0)) AS sleep_deep_secs,
        SUM(COALESCE(CAST(json_extract(s.details, '$.rem_secs') AS REAL), 0)) AS sleep_rem_secs,
        SUM(COALESCE(CAST(json_extract(s.details, '$.core_secs') AS REAL), 0)) AS sleep_core_secs
    FROM {sleep} s
    WHERE s.category = 'sleep'
    GROUP BY s.logical_day
),
ev AS (
    SELECT
        logical_day,
        SUM(CASE WHEN source = 'activitywatch' THEN duration_secs ELSE 0 END) AS aw_active_secs,
        SUM(CASE WHEN source = 'activitywatch' AND category = 'coding' THEN duration_secs ELSE 0 END) AS coding_secs,
        SUM(CASE WHEN source = 'activitywatch' AND category = 'gaming' THEN duration_secs ELSE 0 END) AS gaming_secs,
        SUM(CASE WHEN source = 'activitywatch' AND category = 'browsing' THEN duration_secs ELSE 0 END) AS browsing_secs,
        SUM(CASE WHEN source = 'activitywatch' AND category = 'media' THEN duration_secs ELSE 0 END) AS media_secs,
        SUM(CASE WHEN source = 'activitywatch' AND category = 'communication' THEN duration_secs ELSE 0 END) AS communication_secs,
        SUM(CASE WHEN source = 'activitywatch' AND category = 'productivity' THEN duration_secs ELSE 0 END) AS productivity_secs,
        SUM(CASE WHEN source = 'activitywatch' AND category NOT IN ('coding', 'gaming', 'browsing', 'media', 'communication', 'productivity') THEN duration_secs ELSE 0 END) AS other_secs,
        SUM(CASE WHEN source = 'git' AND kind = 'commit' THEN 1 ELSE 0 END) AS commits,
        SUM(CASE WHEN source IN ('claude_code', 'agy') AND kind = 'ai_session' THEN 1 ELSE 0 END) AS ai_sessions,
        SUM(CASE WHEN source = 'iphone_health' AND kind = 'steps' THEN COALESCE(CAST(json_extract(metadata, '$.steps') AS REAL), 0) ELSE 0 END) AS steps,
        AVG(CASE WHEN source = 'iphone_health' AND kind = 'resting_hr' THEN CAST(json_extract(metadata, '$.value') AS REAL) END) AS resting_hr,
        AVG(CASE WHEN source = 'iphone_health' AND kind = 'hrv' THEN CAST(json_extract(metadata, '$.value') AS REAL) END) AS hrv_ms,
        AVG(CASE WHEN source = 'iphone_health' AND kind = 'walking_hr' THEN CAST(json_extract(metadata, '$.value') AS REAL) END) AS walking_hr,
        SUM(CASE WHEN source = 'iphone_health' AND kind = 'exercise_min' THEN CAST(json_extract(metadata, '$.value') AS REAL) END) AS exercise_min,
        SUM(CASE WHEN source = 'iphone_health' AND kind = 'daylight_min' THEN CAST(json_extract(metadata, '$.value') AS REAL) END) AS daylight_min,
        SUM(CASE WHEN source = 'iphone_health' AND kind = 'workout' THEN 1 ELSE 0 END) AS workouts,
        SUM(CASE WHEN source = 'iphone_social' AND kind = 'message' THEN 1 ELSE 0 END) AS messages,
        SUM(CASE WHEN source = 'iphone_social' AND kind = 'call' THEN 1 ELSE 0 END) AS calls,
        SUM(CASE WHEN source = 'iphone_social' AND kind = 'email' THEN 1 ELSE 0 END) AS emails
    FROM {events}
    GROUP BY logical_day
)
SELECT
    d.logical_day,
    CASE WHEN hn.logical_day IS NOT NULL THEN COALESCE(ss.sleep_secs, 0) ELSE NULL END AS sleep_secs,
    CASE WHEN hn.logical_day IS NOT NULL THEN COALESCE(ss.sleep_deep_secs, 0) ELSE NULL END AS sleep_deep_secs,
    CASE WHEN hn.logical_day IS NOT NULL THEN COALESCE(ss.sleep_rem_secs, 0) ELSE NULL END AS sleep_rem_secs,
    CASE WHEN hn.logical_day IS NOT NULL THEN COALESCE(ss.sleep_core_secs, 0) ELSE NULL END AS sleep_core_secs,
    ss.sleep_start_local,
    ss.sleep_end_local,
    CASE WHEN COALESCE(cov.aw_covered_hours, 0) > 0 THEN COALESCE(ev.aw_active_secs, 0) ELSE NULL END AS active_secs,
    CASE WHEN COALESCE(cov.aw_covered_hours, 0) > 0 THEN COALESCE(ev.coding_secs, 0) ELSE NULL END AS coding_secs,
    CASE WHEN COALESCE(cov.aw_covered_hours, 0) > 0 THEN COALESCE(ev.gaming_secs, 0) ELSE NULL END AS gaming_secs,
    CASE WHEN COALESCE(cov.aw_covered_hours, 0) > 0 THEN COALESCE(ev.browsing_secs, 0) ELSE NULL END AS browsing_secs,
    CASE WHEN COALESCE(cov.aw_covered_hours, 0) > 0 THEN COALESCE(ev.media_secs, 0) ELSE NULL END AS media_secs,
    CASE WHEN COALESCE(cov.aw_covered_hours, 0) > 0 THEN COALESCE(ev.communication_secs, 0) ELSE NULL END AS communication_secs,
    CASE WHEN COALESCE(cov.aw_covered_hours, 0) > 0 THEN COALESCE(ev.productivity_secs, 0) ELSE NULL END AS productivity_secs,
    CASE WHEN COALESCE(cov.aw_covered_hours, 0) > 0 THEN COALESCE(ev.other_secs, 0) ELSE NULL END AS other_secs,
    CASE WHEN COALESCE(cov.git_covered_hours, 0) > 0 THEN COALESCE(ev.commits, 0) ELSE NULL END AS commits,
    CASE WHEN COALESCE(cov.claude_code_covered_hours, 0) + COALESCE(cov.agy_covered_hours, 0) > 0 THEN COALESCE(ev.ai_sessions, 0) ELSE NULL END AS ai_sessions,
    CASE WHEN COALESCE(cov.iphone_health_covered_hours, 0) > 0 THEN COALESCE(ev.steps, 0) ELSE NULL END AS steps,
    CASE WHEN COALESCE(cov.iphone_health_covered_hours, 0) > 0 THEN ev.resting_hr ELSE NULL END AS resting_hr,
    CASE WHEN COALESCE(cov.iphone_health_covered_hours, 0) > 0 THEN ev.hrv_ms ELSE NULL END AS hrv_ms,
    CASE WHEN COALESCE(cov.iphone_health_covered_hours, 0) > 0 THEN ev.walking_hr ELSE NULL END AS walking_hr,
    CASE WHEN COALESCE(cov.iphone_health_covered_hours, 0) > 0 THEN ev.exercise_min ELSE NULL END AS exercise_min,
    CASE WHEN COALESCE(cov.iphone_health_covered_hours, 0) > 0 THEN ev.daylight_min ELSE NULL END AS daylight_min,
    CASE WHEN COALESCE(cov.iphone_health_covered_hours, 0) > 0 THEN COALESCE(ev.workouts, 0) ELSE NULL END AS workouts,
    CASE WHEN COALESCE(cov.iphone_social_covered_hours, 0) > 0 THEN COALESCE(ev.messages, 0) ELSE NULL END AS messages,
    CASE WHEN COALESCE(cov.iphone_social_covered_hours, 0) > 0 THEN COALESCE(ev.calls, 0) ELSE NULL END AS calls,
    CASE WHEN COALESCE(cov.iphone_social_covered_hours, 0) > 0 THEN COALESCE(ev.emails, 0) ELSE NULL END AS emails,
    ROUND(COALESCE(cov.aw_covered_hours, 0), 2) AS aw_covered_hours,
    ROUND(COALESCE(cov.git_covered_hours, 0), 2) AS git_covered_hours,
    ROUND(COALESCE(cov.claude_code_covered_hours, 0), 2) AS claude_code_covered_hours,
    ROUND(COALESCE(cov.agy_covered_hours, 0), 2) AS agy_covered_hours,
    ROUND(COALESCE(cov.iphone_health_covered_hours, 0), 2) AS iphone_health_covered_hours,
    ROUND(COALESCE(cov.iphone_social_covered_hours, 0), 2) AS iphone_social_covered_hours
FROM all_days d
LEFT JOIN cov ON cov.logical_day = d.logical_day
LEFT JOIN night_known hn ON hn.logical_day = d.logical_day
LEFT JOIN sleep_seg ss ON ss.logical_day = d.logical_day
LEFT JOIN ev ON ev.logical_day = d.logical_day
"""


_BUILD_SUFFIX_RE = re.compile(r"(-Win64-Shipping|-Win64|_x64|\.exe)$", re.IGNORECASE)
_CAMEL_RE = re.compile(r"(?<=[a-z])(?=[A-Z])")


def display_name(identifier: str | None) -> str | None:
    if identifier is None:
        return None
    name = identifier
    while (stripped := _BUILD_SUFFIX_RE.sub("", name)) != name:
        name = stripped
    if name != identifier and " " not in name:
        name = _CAMEL_RE.sub(" ", name)
    return name or identifier


def backup_daily(db_path: str | Path, backup_dir: Path, day: str) -> bool:
    target = backup_dir / f"blackbox-{day}.db"
    if target.exists():
        return False
    snapshot = Path(db_path).with_name("backup.tmp")
    partial = backup_dir / "blackbox.partial"
    snapshot.unlink(missing_ok=True)
    try:
        conn = connect_rw(db_path)
        try:
            conn.execute("VACUUM INTO ?", (str(snapshot),))
        finally:
            conn.close()
        shutil.copyfile(snapshot, partial)
        partial.replace(target)
    finally:
        snapshot.unlink(missing_ok=True)
        partial.unlink(missing_ok=True)
    for old in sorted(backup_dir.glob("blackbox-*.db"))[:-BACKUPS_KEPT]:
        old.unlink()
    return True


def connect_rw(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.create_function("display_name", 1, display_name, deterministic=True)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def connect_ro(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path).resolve()
    uri = f"file:{path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.create_function("display_name", 1, display_name, deterministic=True)
    conn.execute("PRAGMA query_only=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def init_db(conn: sqlite3.Connection, tz: ZoneInfo, boundary_hour: int = 4) -> None:
    conn.executescript(SCHEMA_SQL)
    transitions = build_tz_transitions(tz)
    conn.execute("DELETE FROM tz_transitions")
    conn.executemany(
        "INSERT INTO tz_transitions (utc_start, utc_end, offset_secs) VALUES (?, ?, ?)",
        transitions,
    )
    conn.executescript(views_sql(boundary_hour))
    conn.commit()


def read_settings(db_path: str | Path) -> dict[str, str]:
    conn = connect_rw(db_path)
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        return {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM settings")}
    finally:
        conn.close()


def write_settings(conn: sqlite3.Connection, values: dict[str, str]) -> None:
    with conn:
        conn.executemany(
            "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            list(values.items()),
        )


def regroup_days(conn: sqlite3.Connection, tz: ZoneInfo, boundary_hour: int) -> None:
    rows = conn.execute("SELECT source, start, end FROM coverage ORDER BY source, start").fetchall()
    merged: list[list] = []
    for r in rows:
        start, end = parse_utc(r["start"]), parse_utc(r["end"])
        if merged and merged[-1][0] == r["source"] and start <= merged[-1][2]:
            merged[-1][2] = max(merged[-1][2], end)
        else:
            merged.append([r["source"], start, end])
    with conn:
        conn.execute("DELETE FROM coverage")
        conn.executemany(
            "INSERT INTO coverage (source, start, end) VALUES (?, ?, ?)",
            [
                (source, format_utc(seg_s), format_utc(seg_e))
                for source, start, end in merged
                for seg_s, seg_e, _ in split_interval_by_logical_day(start, end, tz, boundary_hour)
            ],
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO stale_days (logical_day)
            SELECT logical_day FROM v_events UNION SELECT logical_day FROM v_coverage
            UNION SELECT logical_day FROM activities
            """
        )


def get_watermark(conn: sqlite3.Connection, source: str) -> datetime | None:
    row = conn.execute(
        "SELECT MAX(end) AS max_end FROM coverage WHERE source = ?",
        (source,),
    ).fetchone()
    if row and row["max_end"]:
        return parse_utc(row["max_end"])
    return None


def replace_window(
    conn: sqlite3.Connection,
    source: str,
    win_start: datetime,
    win_end: datetime,
    events: list[dict],
    coverage_intervals: list[tuple[datetime, datetime]],
    tz: ZoneInfo,
    boundary_hour: int = 4,
) -> list[str]:
    win_start_str = format_utc(win_start)
    win_end_str = format_utc(win_end)
    touched_days: set[str] = set()

    for _, _, day_str in split_interval_by_logical_day(win_start, win_end, tz, boundary_hour):
        touched_days.add(day_str)

    with conn:
        existing_ev_ids = [
            r["id"]
            for r in conn.execute(
                "SELECT id FROM events WHERE source = ? AND start >= ? AND start < ?",
                (source, win_start_str, win_end_str),
            ).fetchall()
        ]
        if existing_ev_ids:
            placeholders = ",".join("?" * len(existing_ev_ids))
            conn.execute(
                f"DELETE FROM fts_search WHERE doc_type = 'event' AND doc_id IN ({placeholders})",
                [str(i) for i in existing_ev_ids],
            )
        conn.execute(
            "DELETE FROM events WHERE source = ? AND start >= ? AND start < ?",
            (source, win_start_str, win_end_str),
        )

        overlapping_cov = conn.execute(
            "SELECT id, start, end FROM coverage WHERE source = ? AND end > ? AND start < ?",
            (source, win_start_str, win_end_str),
        ).fetchall()
        for row in overlapping_cov:
            conn.execute("DELETE FROM coverage WHERE id = ?", (row["id"],))
            if row["start"] < win_start_str:
                conn.execute(
                    "INSERT INTO coverage (source, start, end) VALUES (?, ?, ?)",
                    (source, row["start"], win_start_str),
                )
            if row["end"] > win_end_str:
                conn.execute(
                    "INSERT INTO coverage (source, start, end) VALUES (?, ?, ?)",
                    (source, win_end_str, row["end"]),
                )

        fts_rows = []
        for ev in events:
            ev_start = format_utc(ev["start"])
            ev_end = format_utc(ev["end"])
            meta = ev.get("metadata") or {}
            meta_json = meta if isinstance(meta, str) else json.dumps(meta, ensure_ascii=False)
            cur = conn.execute(
                "INSERT INTO events (start, end, source, kind, identifier, metadata) VALUES (?, ?, ?, ?, ?, ?)",
                (ev_start, ev_end, source, ev["kind"], ev["identifier"], meta_json),
            )
            ev_id = cur.lastrowid
            if ev["kind"] == "sleep":
                touched_days.add(sleep_day_for_dt(ev["end"], tz))
            fts_text = ev.get("fts_text")
            if fts_text:
                day_str = logical_day_for_dt(ev["start"], tz, boundary_hour)
                fts_rows.append(("event", str(ev_id), day_str, source, ev["identifier"], fts_text))

        if fts_rows:
            conn.executemany(
                "INSERT INTO fts_search (doc_type, doc_id, logical_day, source, title, body) VALUES (?, ?, ?, ?, ?, ?)",
                fts_rows,
            )

        cov_inserts = []
        for c_start, c_end in sorted(coverage_intervals):
            clamped_s = max(c_start, win_start)
            clamped_e = min(c_end, win_end)
            if clamped_e <= clamped_s:
                continue
            for seg_s, seg_e, day_str in split_interval_by_logical_day(clamped_s, clamped_e, tz, boundary_hour):
                cov_inserts.append((source, format_utc(seg_s), format_utc(seg_e)))
                touched_days.add(day_str)

        if cov_inserts:
            conn.executemany(
                "INSERT INTO coverage (source, start, end) VALUES (?, ?, ?)",
                cov_inserts,
            )

        conn.executemany(
            "INSERT OR IGNORE INTO stale_days (logical_day) VALUES (?)",
            [(d,) for d in touched_days],
        )

    return sorted(touched_days)
