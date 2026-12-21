from collections import defaultdict
from datetime import datetime, timedelta
import json
import sqlite3
from zoneinfo import ZoneInfo

from .sources.base import fmt_duration
from .tz import format_utc, logical_day_bounds, parse_utc, sleep_day_for_dt

GAP_BREAK_SECS = 900.0
BRIEF_INTERRUPTION_SECS = 300.0
SLEEP_GAP_SECS = 3 * 3600.0
SLEEP_LOOKAHEAD_HOURS = 12
SLEEP_LOOKBACK_HOURS = 24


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


def _tracked_intervals(conn: sqlite3.Connection, start_utc: datetime, end_utc: datetime) -> list[tuple[datetime, datetime]]:
    return [
        (parse_utc(r["start"]), parse_utc(r["end"]))
        for r in conn.execute(
            "SELECT start, end FROM coverage WHERE source = 'activitywatch' AND start < ? AND end > ?",
            (format_utc(end_utc), format_utc(start_utc)),
        )
    ]


def _load_events(conn: sqlite3.Connection, start_utc: datetime, end_utc: datetime) -> list[dict]:
    rows = conn.execute(
        """
        SELECT id, start, end, duration_secs, source, kind, identifier,
               subject_id, subject, subject_type, category, metadata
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


def _build_sleep_activities(
    conn: sqlite3.Connection,
    day_str: str,
    day_start: datetime,
    day_end: datetime,
    tz: ZoneInfo,
) -> tuple[list[dict], list[tuple[datetime, datetime]]]:
    lookahead_end = day_end + timedelta(hours=SLEEP_LOOKAHEAD_HOURS)
    rows = conn.execute(
        """
        SELECT id, start, end, duration_secs, kind, subject_id, subject, metadata
        FROM v_events
        WHERE source = 'iphone_health'
          AND kind IN ('sleep', 'sleep_awake')
          AND start >= ? AND start < ?
        ORDER BY start ASC
        """,
        (format_utc(day_start - timedelta(hours=SLEEP_LOOKBACK_HOURS)), format_utc(lookahead_end)),
    ).fetchall()

    sleep_rows = [r for r in rows if r["kind"] == "sleep"]
    if not sleep_rows:
        return [], []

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

    activities: list[dict] = []
    overlapping: list[tuple[datetime, datetime]] = []
    for sess in sessions:
        sleep_items = [x for x in sess if x["kind"] == "sleep"]
        if not sleep_items:
            continue
        sess_start = min(x["start_dt"] for x in sleep_items)
        sess_end = max(x["end_dt"] for x in sleep_items)
        if sess_start < day_end and sess_end > day_start:
            overlapping.append((sess_start, sess_end))
        if sleep_day_for_dt(sess_end, tz) != day_str:
            continue

        stage_secs: dict[str, float] = defaultdict(float)
        subject_id = sleep_items[0]["subject_id"]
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
        activities.append({
            "start_dt": sess_start,
            "end_dt": sess_end,
            "logical_day": day_str,
            "main_subject_id": subject_id,
            "main_fallback_name": "Sleep",
            "category": "sleep",
            "side_subjects": "[]",
            "details": json.dumps({
                "deep_secs": round(stage_secs.get("deep", 0.0), 1),
                "rem_secs": round(stage_secs.get("rem", 0.0), 1),
                "core_secs": round(stage_secs.get("core", 0.0), 1),
                "awake_secs": round(stage_secs.get("awake", 0.0), 1),
            }),
            "title": f"Sleep ({fmt_duration(total_sleep)})",
            "title_source": "rule",
            "event_count": len(sess),
            "focused_secs": round(total_sleep, 2),
        })
    return activities, overlapping


def _build_workout_activities(events: list[dict], day_str: str) -> list[dict]:
    activities: list[dict] = []
    for ev in events:
        if ev["kind"] != "workout":
            continue
        dur = (ev["end_dt"] - ev["start_dt"]).total_seconds()
        activities.append({
            "start_dt": ev["start_dt"],
            "end_dt": ev["end_dt"],
            "logical_day": day_str,
            "main_subject_id": ev["subject_id"],
            "main_fallback_name": ev["subject"],
            "category": "health",
            "side_subjects": "[]",
            "details": "{}",
            "title": f"{ev['subject']} ({fmt_duration(dur)})",
            "title_source": "rule",
            "event_count": 1,
            "focused_secs": round(dur, 2),
        })
    return activities


def _build_note_activities(
    events: list[dict],
    blocked: list[tuple[datetime, datetime]],
    day_str: str,
) -> list[dict]:
    activities: list[dict] = []
    for ev in events:
        if ev["source"] != "note" or ev["kind"] != "note":
            continue
        title = ev["meta"].get("title") or ev["subject"]
        for ps, pe in _subtract_intervals(ev["start_dt"], ev["end_dt"], blocked):
            secs = (pe - ps).total_seconds()
            if secs < 60.0:
                continue
            activities.append({
                "start_dt": ps,
                "end_dt": pe,
                "logical_day": day_str,
                "main_subject_id": ev["subject_id"],
                "main_fallback_name": ev["subject"],
                "category": ev["category"],
                "side_subjects": "[]",
                "details": json.dumps({"note": True}),
                "title": title,
                "title_source": "rule",
                "event_count": 1,
                "focused_secs": round(secs, 2),
            })
    return activities


def _finalize_screen_activity(
    items: list[dict],
    all_day_events: list[dict],
    day_str: str,
) -> dict | None:
    if not items:
        return None
    act_start = min(x["start_dt"] for x in items)
    act_end = max(x["end_dt"] for x in items)

    subject_secs: dict[tuple[int | None, str, str], float] = defaultdict(float)
    total_focused = 0.0
    for x in items:
        dur = (x["end_dt"] - x["start_dt"]).total_seconds()
        total_focused += dur
        key = (x["subject_id"], x["subject"], x["category"])
        subject_secs[key] += dur

    ranked = sorted(subject_secs.items(), key=lambda kv: kv[1], reverse=True)
    (main_id, main_name, main_cat), _ = ranked[0]
    side = [
        {
            "subject_id": eid,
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
        if ev["kind"] in ("window", "commit", "ai_session", "message", "call")
        and ev["start_dt"] < act_end
        and ev["end_dt"] >= act_start
    )

    return {
        "start_dt": act_start,
        "end_dt": act_end,
        "logical_day": day_str,
        "main_subject_id": main_id,
        "main_fallback_name": main_name,
        "category": main_cat,
        "side_subjects": json.dumps(side, ensure_ascii=False),
        "details": "{}",
        "title": f"{main_name} ({fmt_duration(total_focused)})",
        "title_source": "pending",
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
    subject_totals: dict[str, float] = defaultdict(float)

    for item in block:
        dur = (item["end_dt"] - item["start_dt"]).total_seconds()
        name = item["subject"]

        if not cur_group:
            cur_group.append(item)
            subject_totals[name] += dur
            cur_dominant = name
            continue

        if name == cur_dominant:
            if challenger_items:
                cur_group.extend(challenger_items)
                for ci in challenger_items:
                    subject_totals[ci["subject"]] += (ci["end_dt"] - ci["start_dt"]).total_seconds()
                challenger_items = []
                challenger_name = None
                challenger_secs = 0.0
            cur_group.append(item)
            subject_totals[name] += dur
            cur_dominant = max(subject_totals, key=subject_totals.get)
            continue

        if challenger_name is None or challenger_name == name:
            challenger_name = name
            challenger_items.append(item)
            challenger_secs += dur
        else:
            if dur >= BRIEF_INTERRUPTION_SECS:
                cur_group.extend(challenger_items)
                for ci in challenger_items:
                    subject_totals[ci["subject"]] += (ci["end_dt"] - ci["start_dt"]).total_seconds()
                challenger_name = name
                challenger_items = [item]
                challenger_secs = dur
            else:
                challenger_items.append(item)
                continue

        if challenger_secs >= BRIEF_INTERRUPTION_SECS and sum(subject_totals.values()) >= BRIEF_INTERRUPTION_SECS:
            groups.append(cur_group)
            cur_group = list(challenger_items)
            subject_totals = defaultdict(float)
            for ci in cur_group:
                subject_totals[ci["subject"]] += (ci["end_dt"] - ci["start_dt"]).total_seconds()
            cur_dominant = challenger_name
            challenger_name = None
            challenger_items = []
            challenger_secs = 0.0

    if challenger_items:
        cur_group.extend(challenger_items)
    if cur_group:
        groups.append(cur_group)
    return groups


def _build_screen_activities(
    events: list[dict],
    blocked: list[tuple[datetime, datetime]],
    day_str: str,
    tracked: list[tuple[datetime, datetime]] | None = None,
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
        for ps, pe in _subtract_intervals(ev["start_dt"], ev["end_dt"], blocked + aw_intervals + (tracked or [])):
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

    activities: list[dict] = []
    for block in blocks:
        for group in _split_block_by_sustained_switch(block):
            act = _finalize_screen_activity(group, events, day_str)
            if act and act["focused_secs"] >= 30.0:
                activities.append(act)
    return activities


def rebuild_day_activities(
    conn: sqlite3.Connection,
    day_str: str,
    tz: ZoneInfo,
    boundary_hour: int = 4,
) -> list[int]:
    day_start, day_end = logical_day_bounds(day_str, tz, boundary_hour)
    events = _load_events(conn, day_start, day_end)

    sleep_acts, nights = _build_sleep_activities(conn, day_str, day_start, day_end, tz)
    workout_acts = _build_workout_activities(events, day_str)
    measured = sorted(nights + [(s["start_dt"], s["end_dt"]) for s in workout_acts])
    note_acts = _build_note_activities(events, measured, day_str)
    blocked = sorted(measured + [(s["start_dt"], s["end_dt"]) for s in note_acts])
    activity_acts = _build_screen_activities(events, blocked, day_str, _tracked_intervals(conn, day_start, day_end))

    all_acts = sorted(sleep_acts + workout_acts + note_acts + activity_acts, key=lambda s: s["start_dt"])

    existing_titles = conn.execute(
        """
        SELECT start, end, main_subject_id, title, title_source
        FROM activities
        WHERE logical_day = ? AND title_source IN ('user', 'llm')
        """,
        (day_str,),
    ).fetchall()

    for act in all_acts:
        for ex in existing_titles:
            if ex["main_subject_id"] != act["main_subject_id"]:
                continue
            if ex["title_source"] == "user":
                kept = abs((act["start_dt"] - parse_utc(ex["start"])).total_seconds()) <= 60.0
            else:
                kept = ex["start"] == format_utc(act["start_dt"]) and ex["end"] == format_utc(act["end_dt"])
            if kept:
                act["title"] = ex["title"]
                act["title_source"] = ex["title_source"]
                break

    previous = conn.execute(
        "SELECT id, start, end, main_subject_id FROM activities WHERE logical_day = ?", (day_str,)
    ).fetchall()
    taken: set[int] = set()
    for act in all_acts:
        best, best_overlap = None, 0.0
        for prev in previous:
            if prev["id"] in taken or prev["main_subject_id"] != act["main_subject_id"]:
                continue
            overlap = (min(act["end_dt"], parse_utc(prev["end"])) - max(act["start_dt"], parse_utc(prev["start"]))).total_seconds()
            if overlap > best_overlap:
                best, best_overlap = prev["id"], overlap
        act["id"] = best
        if best is not None:
            taken.add(best)

    with conn:
        old_ids = [
            str(r["id"])
            for r in conn.execute("SELECT id FROM activities WHERE logical_day = ?", (day_str,)).fetchall()
        ]
        if old_ids:
            placeholders = ",".join("?" * len(old_ids))
            conn.execute(
                f"DELETE FROM fts_search WHERE doc_type = 'activity' AND doc_id IN ({placeholders})",
                old_ids,
            )
        conn.execute("DELETE FROM activities WHERE logical_day = ?", (day_str,))

        inserted_ids: list[int] = []
        for act in all_acts:
            cur = conn.execute(
                """
                INSERT INTO activities (
                    id, start, end, logical_day, main_subject_id, main_fallback_name,
                    category, side_subjects, details, title, title_source,
                    event_count, focused_secs
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    act["id"],
                    format_utc(act["start_dt"]),
                    format_utc(act["end_dt"]),
                    act["logical_day"],
                    act["main_subject_id"],
                    act["main_fallback_name"],
                    act["category"],
                    act["side_subjects"],
                    act["details"],
                    act["title"],
                    act["title_source"],
                    act["event_count"],
                    act["focused_secs"],
                ),
            )
            act_id = int(cur.lastrowid)
            inserted_ids.append(act_id)
            conn.execute(
                "INSERT INTO fts_search (doc_type, doc_id, logical_day, source, title, body) VALUES (?, ?, ?, ?, ?, ?)",
                ("activity", str(act_id), day_str, "activities", act["main_fallback_name"], act["title"]),
            )

    return inserted_ids


def title_pending_activities(conn: sqlite3.Connection, llm, day_str: str | None = None, limit: int = 30) -> int:
    if llm is None:
        return 0

    where = "WHERE title_source = 'pending' AND end < ?"
    params: list = [format_utc(datetime.now(ZoneInfo("UTC")) - timedelta(minutes=15))]
    if day_str:
        where += " AND logical_day = ?"
        params.append(day_str)
    params.append(limit)

    rows = conn.execute(
        f"""
        SELECT id, start, end, logical_day, main_subject, category, side_subjects, focused_secs
        FROM v_activities
        {where}
        ORDER BY start DESC
        LIMIT ?
        """,
        params,
    ).fetchall()

    updated = 0
    for act in rows:
        ev_rows = conn.execute(
            """
            SELECT source, kind, subject, duration_secs, metadata
            FROM v_events
            WHERE start < ? AND end >= ?
            ORDER BY duration_secs DESC, start ASC
            LIMIT 25
            """,
            (act["end"], act["start"]),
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
                t = f"{ev['subject']}: {meta['title']}"
                if t not in titles:
                    titles.append(t[:120])
            elif ev["kind"] == "commit" and meta.get("message"):
                commits.append(f"{ev['subject']}: {meta['message'][:100]}")
            elif ev["kind"] == "ai_session" and meta.get("summary") and act["category"] == "coding":
                ai_summaries.append(meta["summary"][:200])

        if not titles and not commits and not ai_summaries:
            title = f"{act['main_subject']} ({fmt_duration(act['focused_secs'])})"
            with conn:
                conn.execute(
                    "UPDATE activities SET title = ?, title_source = 'rule' WHERE id = ?",
                    (title, act["id"]),
                )
            updated += 1
            continue

        context = {
            "main_subject": act["main_subject"],
            "category": act["category"],
            "duration": fmt_duration(act["focused_secs"]),
            "window_titles": titles[:8],
            "commits": commits[:5],
            "ai_summaries": ai_summaries[:3],
        }
        title = llm.title_activity(context)
        if not title:
            continue

        with conn:
            conn.execute(
                "UPDATE activities SET title = ?, title_source = 'llm' WHERE id = ?",
                (title, act["id"]),
            )
            conn.execute(
                "DELETE FROM fts_search WHERE doc_type = 'activity' AND doc_id = ?",
                (str(act["id"]),),
            )
            conn.execute(
                "INSERT INTO fts_search (doc_type, doc_id, logical_day, source, title, body) VALUES (?, ?, ?, ?, ?, ?)",
                ("activity", str(act["id"]), act["logical_day"], "activities", act["main_subject"], title),
            )
        updated += 1

    return updated


def get_activity_detail(conn: sqlite3.Connection, activity_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM v_activities WHERE id = ?", (activity_id,)).fetchone()
    if not row:
        return None
    act = dict(row)
    ev_rows = conn.execute(
        """
        SELECT id, start, end, start_local, end_local, duration_secs, source, kind, identifier,
               subject_id, subject, category, metadata
        FROM v_events
        WHERE start < ? AND end >= ? AND kind != 'photo'
        ORDER BY start ASC
        """,
        (act["end"], act["start"]),
    ).fetchall()
    act_start, act_end = parse_utc(act["start"]), parse_utc(act["end"])
    events = []
    for r in ev_rows:
        ev = dict(r)
        ev["_s"] = max(parse_utc(ev["start"]), act_start)
        ev["_e"] = min(parse_utc(ev["end"]), act_end)
        events.append(ev)
    windows = [(ev["_s"], ev["_e"]) for ev in events if ev["kind"] == "window" and ev["_e"] > ev["_s"]]
    tracked = _tracked_intervals(conn, act_start, act_end)
    for ev in events:
        s, e = ev.pop("_s"), ev.pop("_e")
        if e <= s:
            counted = 0.0
        elif ev["kind"] == "ai_session":
            counted = sum((pe - ps).total_seconds() for ps, pe in _subtract_intervals(s, e, windows + tracked))
        else:
            counted = (e - s).total_seconds()
        ev["counted_secs"] = round(counted, 1)
    act["events"] = events
    return act
