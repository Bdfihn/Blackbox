from collections import defaultdict
from datetime import datetime, timedelta
import json
import sqlite3
from zoneinfo import ZoneInfo

from .sources.base import fmt_duration
from .tz import format_utc, logical_day_bounds, parse_utc

GAP_BREAK_SECS = 900.0
BRIEF_INTERRUPTION_SECS = 300.0
SLEEP_GAP_SECS = 1800.0
SLEEP_LOOKAHEAD_HOURS = 12


def _subtract_intervals(
    start: datetime,
    end: datetime,
    blocked: list[tuple[datetime, datetime]],
) -> list[tuple[datetime, datetime]]:
    pieces = [(start, end)]
    for bs, be in blocked:
        next_pieces: list[tuple[datetime, datetime]] = []
        for ps, pe in pieces:
            if be <= ps or bs >= pe:
                next_pieces.append((ps, pe))
            else:
                if ps < bs:
                    next_pieces.append((ps, bs))
                if pe > be:
                    next_pieces.append((be, pe))
        pieces = next_pieces
    return pieces


def _overlaps_any(start: datetime, end: datetime, intervals: list[tuple[datetime, datetime]]) -> bool:
    for s, e in intervals:
        if s < end and e > start:
            return True
    return False


def _load_events(conn: sqlite3.Connection, start_utc: datetime, end_utc: datetime) -> list[dict]:
    rows = conn.execute(
        """
        SELECT id, start, end, duration_secs, source, kind, identifier,
               entity_id, entity_name, entity_type, category, metadata
        FROM v_events
        WHERE start >= ? AND start < ?
        ORDER BY start ASC
        """,
        (format_utc(start_utc), format_utc(end_utc)),
    ).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        item["start_dt"] = parse_utc(item["start"])
        item["end_dt"] = parse_utc(item["end"])
        try:
            item["meta"] = json.loads(item["metadata"] or "{}")
        except json.JSONDecodeError:
            item["meta"] = {}
        out.append(item)
    return out


def _build_sleep_segments(
    conn: sqlite3.Connection,
    day_str: str,
    day_start: datetime,
    day_end: datetime,
) -> list[dict]:
    lookahead_end = day_end + timedelta(hours=SLEEP_LOOKAHEAD_HOURS)
    rows = conn.execute(
        """
        SELECT id, start, end, duration_secs, kind, entity_id, entity_name, metadata
        FROM v_events
        WHERE source = 'iphone_health'
          AND kind IN ('sleep', 'sleep_awake')
          AND start >= ? AND start < ?
        ORDER BY start ASC
        """,
        (format_utc(day_start - timedelta(hours=SLEEP_LOOKAHEAD_HOURS)), format_utc(lookahead_end)),
    ).fetchall()

    sleep_rows = [r for r in rows if r["kind"] == "sleep"]
    if not sleep_rows:
        return []

    sessions: list[list[dict]] = []
    current: list[dict] = []
    cur_end: datetime | None = None

    for r in rows:
        s_dt = parse_utc(r["start"])
        e_dt = parse_utc(r["end"])
        if e_dt <= s_dt:
            continue
        item = dict(r)
        item["start_dt"] = s_dt
        item["end_dt"] = e_dt
        if not current:
            if r["kind"] == "sleep":
                current = [item]
                cur_end = e_dt
        elif (s_dt - cur_end).total_seconds() <= SLEEP_GAP_SECS:
            current.append(item)
            cur_end = max(cur_end, e_dt)
        else:
            if any(x["kind"] == "sleep" for x in current):
                sessions.append(current)
            current = [item] if r["kind"] == "sleep" else []
            cur_end = e_dt if current else None

    if current and any(x["kind"] == "sleep" for x in current):
        sessions.append(current)

    segments: list[dict] = []
    for sess in sessions:
        sleep_items = [x for x in sess if x["kind"] == "sleep"]
        if not sleep_items:
            continue
        sess_start = min(x["start_dt"] for x in sleep_items)
        sess_end = max(x["end_dt"] for x in sleep_items)
        if not (day_start <= sess_start < day_end):
            continue

        stage_secs: dict[str, float] = defaultdict(float)
        entity_id = sleep_items[0]["entity_id"]
        for x in sess:
            try:
                stage = json.loads(x["metadata"] or "{}").get("stage", "asleep")
            except json.JSONDecodeError:
                stage = "asleep"
            dur = (x["end_dt"] - x["start_dt"]).total_seconds()
            stage_secs[stage] += dur

        total_sleep = sum(
            v for k, v in stage_secs.items() if k in ("core", "deep", "rem", "asleep")
        )
        segments.append({
            "start_dt": sess_start,
            "end_dt": sess_end,
            "logical_day": day_str,
            "primary_entity_id": entity_id,
            "primary_fallback_name": "Sleep",
            "primary_category": "sleep",
            "secondary_entities": json.dumps({
                "deep_secs": round(stage_secs.get("deep", 0.0), 1),
                "rem_secs": round(stage_secs.get("rem", 0.0), 1),
                "core_secs": round(stage_secs.get("core", 0.0), 1),
                "awake_secs": round(stage_secs.get("awake", 0.0), 1),
            }),
            "label": f"Sleep ({fmt_duration(total_sleep)})",
            "label_source": "rule",
            "event_count": len(sess),
            "focused_secs": round(total_sleep, 2),
        })
    return segments


def _build_workout_segments(events: list[dict], day_str: str) -> list[dict]:
    segments: list[dict] = []
    for ev in events:
        if ev["kind"] != "workout":
            continue
        dur = (ev["end_dt"] - ev["start_dt"]).total_seconds()
        segments.append({
            "start_dt": ev["start_dt"],
            "end_dt": ev["end_dt"],
            "logical_day": day_str,
            "primary_entity_id": ev["entity_id"],
            "primary_fallback_name": ev["entity_name"],
            "primary_category": "health",
            "secondary_entities": "[]",
            "label": f"{ev['entity_name']} ({fmt_duration(dur)})",
            "label_source": "rule",
            "event_count": 1,
            "focused_secs": round(dur, 2),
        })
    return segments


def _finalize_activity_segment(
    items: list[dict],
    all_day_events: list[dict],
    day_str: str,
) -> dict | None:
    if not items:
        return None
    seg_start = min(x["start_dt"] for x in items)
    seg_end = max(x["end_dt"] for x in items)

    entity_secs: dict[tuple[int | None, str, str], float] = defaultdict(float)
    total_focused = 0.0
    for x in items:
        dur = (x["end_dt"] - x["start_dt"]).total_seconds()
        total_focused += dur
        key = (x["entity_id"], x["entity_name"], x["category"])
        entity_secs[key] += dur

    ranked = sorted(entity_secs.items(), key=lambda kv: kv[1], reverse=True)
    (prim_id, prim_name, prim_cat), _ = ranked[0]
    secondary = [
        {
            "entity_id": eid,
            "name": name,
            "category": cat,
            "duration_secs": round(secs, 1),
        }
        for (eid, name, cat), secs in ranked[1:]
        if secs >= 10.0
    ]

    overlapping_count = sum(
        1
        for ev in all_day_events
        if ev["kind"] in ("window", "commit", "ai_session", "interaction")
        and ev["start_dt"] < seg_end
        and ev["end_dt"] >= seg_start
    )

    return {
        "start_dt": seg_start,
        "end_dt": seg_end,
        "logical_day": day_str,
        "primary_entity_id": prim_id,
        "primary_fallback_name": prim_name,
        "primary_category": prim_cat,
        "secondary_entities": json.dumps(secondary, ensure_ascii=False),
        "label": f"{prim_name} ({fmt_duration(total_focused)})",
        "label_source": "pending",
        "event_count": max(overlapping_count, len(items)),
        "focused_secs": round(total_focused, 2),
    }


def _split_block_by_sustained_switch(block: list[dict]) -> list[list[dict]]:
    if not block:
        return []
    groups: list[list[dict]] = []
    cur_group: list[dict] = []
    cur_dominant: str | None = None
    challenger_name: str | None = None
    challenger_items: list[dict] = []
    challenger_secs = 0.0
    entity_totals: dict[str, float] = defaultdict(float)

    for item in block:
        dur = (item["end_dt"] - item["start_dt"]).total_seconds()
        name = item["entity_name"]

        if not cur_group:
            cur_group.append(item)
            entity_totals[name] += dur
            cur_dominant = name
            continue

        if name == cur_dominant:
            if challenger_items:
                cur_group.extend(challenger_items)
                for ci in challenger_items:
                    entity_totals[ci["entity_name"]] += (ci["end_dt"] - ci["start_dt"]).total_seconds()
                challenger_items = []
                challenger_name = None
                challenger_secs = 0.0
            cur_group.append(item)
            entity_totals[name] += dur
            cur_dominant = max(entity_totals, key=entity_totals.get)
            continue

        if challenger_name is None or challenger_name == name:
            challenger_name = name
            challenger_items.append(item)
            challenger_secs += dur
        else:
            if dur >= BRIEF_INTERRUPTION_SECS:
                cur_group.extend(challenger_items)
                for ci in challenger_items:
                    entity_totals[ci["entity_name"]] += (ci["end_dt"] - ci["start_dt"]).total_seconds()
                challenger_name = name
                challenger_items = [item]
                challenger_secs = dur
            else:
                challenger_items.append(item)
                continue

        if challenger_secs >= BRIEF_INTERRUPTION_SECS and sum(entity_totals.values()) >= BRIEF_INTERRUPTION_SECS:
            groups.append(cur_group)
            cur_group = list(challenger_items)
            entity_totals = defaultdict(float)
            for ci in cur_group:
                entity_totals[ci["entity_name"]] += (ci["end_dt"] - ci["start_dt"]).total_seconds()
            cur_dominant = challenger_name
            challenger_name = None
            challenger_items = []
            challenger_secs = 0.0

    if challenger_items:
        cur_group.extend(challenger_items)
    if cur_group:
        groups.append(cur_group)
    return groups


def _build_activity_segments(
    events: list[dict],
    blocked: list[tuple[datetime, datetime]],
    day_str: str,
) -> list[dict]:
    aw_items: list[dict] = []
    aw_intervals: list[tuple[datetime, datetime]] = []

    for ev in events:
        if ev["source"] != "activitywatch" or ev["kind"] != "window":
            continue
        for ps, pe in _subtract_intervals(ev["start_dt"], ev["end_dt"], blocked):
            aw_intervals.append((ps, pe))
            aw_items.append({**ev, "start_dt": ps, "end_dt": pe})

    ai_items: list[dict] = []
    for ev in events:
        if ev["kind"] != "ai_session":
            continue
        for ps, pe in _subtract_intervals(ev["start_dt"], ev["end_dt"], blocked):
            if not _overlaps_any(ps, pe, aw_intervals):
                ai_items.append({**ev, "start_dt": ps, "end_dt": pe})

    timeline_items = sorted(aw_items + ai_items, key=lambda x: x["start_dt"])
    if not timeline_items:
        return []

    blocks: list[list[dict]] = []
    cur_block: list[dict] = []
    prev_end: datetime | None = None

    for item in timeline_items:
        if not cur_block:
            cur_block = [item]
            prev_end = item["end_dt"]
            continue
        gap = (item["start_dt"] - prev_end).total_seconds()
        has_blocker = any(
            bs >= prev_end and be <= item["start_dt"]
            for bs, be in blocked
        )
        if gap > GAP_BREAK_SECS or has_blocker:
            blocks.append(cur_block)
            cur_block = [item]
        else:
            cur_block.append(item)
        prev_end = max(prev_end, item["end_dt"])

    if cur_block:
        blocks.append(cur_block)

    segments: list[dict] = []
    for block in blocks:
        for group in _split_block_by_sustained_switch(block):
            seg = _finalize_activity_segment(group, events, day_str)
            if seg and seg["focused_secs"] >= 30.0:
                segments.append(seg)
    return segments


def rebuild_day_segments(
    conn: sqlite3.Connection,
    day_str: str,
    tz: ZoneInfo,
    boundary_hour: int = 4,
) -> list[int]:
    day_start, day_end = logical_day_bounds(day_str, tz, boundary_hour)
    events = _load_events(conn, day_start, day_end)

    sleep_segs = _build_sleep_segments(conn, day_str, day_start, day_end)
    workout_segs = _build_workout_segments(events, day_str)
    blocked = sorted(
        [(s["start_dt"], s["end_dt"]) for s in sleep_segs + workout_segs]
    )
    activity_segs = _build_activity_segments(events, blocked, day_str)

    all_segs = sorted(sleep_segs + workout_segs + activity_segs, key=lambda s: s["start_dt"])

    existing_user_labels = conn.execute(
        """
        SELECT start, primary_entity_id, label
        FROM segments
        WHERE logical_day = ? AND label_source = 'user'
        """,
        (day_str,),
    ).fetchall()

    for seg in all_segs:
        seg_start_dt = seg["start_dt"]
        for ex in existing_user_labels:
            ex_dt = parse_utc(ex["start"])
            if (
                abs((seg_start_dt - ex_dt).total_seconds()) <= 60.0
                and ex["primary_entity_id"] == seg["primary_entity_id"]
            ):
                seg["label"] = ex["label"]
                seg["label_source"] = "user"
                break

    with conn:
        old_ids = [
            str(r["id"])
            for r in conn.execute("SELECT id FROM segments WHERE logical_day = ?", (day_str,)).fetchall()
        ]
        if old_ids:
            placeholders = ",".join("?" * len(old_ids))
            conn.execute(
                f"DELETE FROM fts_search WHERE doc_type = 'segment' AND doc_id IN ({placeholders})",
                old_ids,
            )
        conn.execute("DELETE FROM segments WHERE logical_day = ?", (day_str,))

        inserted_ids: list[int] = []
        for seg in all_segs:
            cur = conn.execute(
                """
                INSERT INTO segments (
                    start, end, logical_day, primary_entity_id, primary_fallback_name,
                    primary_category, secondary_entities, label, label_source,
                    event_count, focused_secs
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    format_utc(seg["start_dt"]),
                    format_utc(seg["end_dt"]),
                    seg["logical_day"],
                    seg["primary_entity_id"],
                    seg["primary_fallback_name"],
                    seg["primary_category"],
                    seg["secondary_entities"],
                    seg["label"],
                    seg["label_source"],
                    seg["event_count"],
                    seg["focused_secs"],
                ),
            )
            seg_id = int(cur.lastrowid)
            inserted_ids.append(seg_id)
            conn.execute(
                "INSERT INTO fts_search (doc_type, doc_id, logical_day, source, title, body) VALUES (?, ?, ?, ?, ?, ?)",
                ("segment", str(seg_id), day_str, "segments", seg["primary_fallback_name"], seg["label"]),
            )

    return inserted_ids


def label_pending_segments(conn: sqlite3.Connection, llm, day_str: str | None = None, limit: int = 30) -> int:
    if llm is None:
        return 0

    where = "WHERE label_source = 'pending'"
    params: list = []
    if day_str:
        where += " AND logical_day = ?"
        params.append(day_str)
    params.append(limit)

    rows = conn.execute(
        f"""
        SELECT id, start, end, logical_day, primary_entity, primary_category, secondary_entities, focused_secs
        FROM v_segments
        {where}
        ORDER BY start DESC
        LIMIT ?
        """,
        params,
    ).fetchall()

    updated = 0
    for seg in rows:
        ev_rows = conn.execute(
            """
            SELECT source, kind, entity_name, duration_secs, metadata
            FROM v_events
            WHERE start < ? AND end >= ?
            ORDER BY duration_secs DESC, start ASC
            LIMIT 25
            """,
            (seg["end"], seg["start"]),
        ).fetchall()

        titles: list[str] = []
        commits: list[str] = []
        ai_summaries: list[str] = []
        for ev in ev_rows:
            try:
                meta = json.loads(ev["metadata"] or "{}")
            except json.JSONDecodeError:
                meta = {}
            if ev["kind"] == "window" and meta.get("title"):
                t = f"{ev['entity_name']}: {meta['title']}"
                if t not in titles:
                    titles.append(t[:120])
            elif ev["kind"] == "commit" and meta.get("message"):
                commits.append(f"{ev['entity_name']}: {meta['message'][:100]}")
            elif ev["kind"] == "ai_session" and meta.get("summary"):
                ai_summaries.append(meta["summary"][:200])

        if not titles and not commits and not ai_summaries:
            label = f"{seg['primary_entity']} ({fmt_duration(seg['focused_secs'])})"
            with conn:
                conn.execute(
                    "UPDATE segments SET label = ?, label_source = 'rule' WHERE id = ?",
                    (label, seg["id"]),
                )
            updated += 1
            continue

        context = {
            "primary_entity": seg["primary_entity"],
            "category": seg["primary_category"],
            "duration": fmt_duration(seg["focused_secs"]),
            "window_titles": titles[:8],
            "commits": commits[:5],
            "ai_summaries": ai_summaries[:3],
        }
        label = llm.label_segment(context)
        if not label:
            continue

        with conn:
            conn.execute(
                "UPDATE segments SET label = ?, label_source = 'llm' WHERE id = ?",
                (label, seg["id"]),
            )
            conn.execute(
                "DELETE FROM fts_search WHERE doc_type = 'segment' AND doc_id = ?",
                (str(seg["id"]),),
            )
            conn.execute(
                "INSERT INTO fts_search (doc_type, doc_id, logical_day, source, title, body) VALUES (?, ?, ?, ?, ?, ?)",
                ("segment", str(seg["id"]), seg["logical_day"], "segments", seg["primary_entity"], label),
            )
        updated += 1

    return updated


def get_segment_detail(conn: sqlite3.Connection, segment_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM v_segments WHERE id = ?", (segment_id,)).fetchone()
    if not row:
        return None
    seg = dict(row)
    ev_rows = conn.execute(
        """
        SELECT id, start, end, start_local, end_local, duration_secs, source, kind, identifier,
               entity_id, entity_name, category, metadata
        FROM v_events
        WHERE start < ? AND end >= ?
        ORDER BY start ASC
        """,
        (seg["end"], seg["start"]),
    ).fetchall()
    seg["events"] = [dict(r) for r in ev_rows]
    return seg
