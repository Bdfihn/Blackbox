from datetime import datetime, timedelta

from blackbox.db import replace_window
from blackbox.entities import ensure_entity, upsert_alias
from blackbox.segments import rebuild_day_segments
from blackbox.tz import UTC


def test_segments_keep_brief_interruption_and_split_sustained_switch(db_conn, test_config):
    tz = test_config.tz
    with db_conn:
        code_id = ensure_entity(db_conn, "VS Code", "app", "coding")
        discord_id = ensure_entity(db_conn, "Discord", "app", "communication")
        elden_id = ensure_entity(db_conn, "Elden Ring", "game", "gaming")
        upsert_alias(db_conn, "Code.exe", code_id, "rule")
        upsert_alias(db_conn, "Discord.exe", discord_id, "rule")
        upsert_alias(db_conn, "EldenRing.exe", elden_id, "rule")

    t0 = datetime(2026, 7, 1, 15, 0, tzinfo=UTC)
    events = [
        {"start": t0, "end": t0 + timedelta(minutes=25), "kind": "window", "identifier": "Code.exe", "metadata": {}},
        {"start": t0 + timedelta(minutes=25), "end": t0 + timedelta(minutes=26), "kind": "window", "identifier": "Discord.exe", "metadata": {}},
        {"start": t0 + timedelta(minutes=26), "end": t0 + timedelta(minutes=45), "kind": "window", "identifier": "Code.exe", "metadata": {}},
        {"start": t0 + timedelta(minutes=45), "end": t0 + timedelta(minutes=75), "kind": "window", "identifier": "EldenRing.exe", "metadata": {}},
    ]
    replace_window(db_conn, "activitywatch", t0, t0 + timedelta(hours=2), events, [(t0, t0 + timedelta(hours=2))], tz, 4)

    rebuild_day_segments(db_conn, "2026-07-01", tz, 4)
    segs = db_conn.execute("SELECT * FROM v_segments WHERE logical_day = '2026-07-01' ORDER BY start").fetchall()
    assert len(segs) == 2
    assert segs[0]["primary_entity"] == "VS Code"
    assert segs[0]["focused_secs"] == 2700.0
    assert segs[1]["primary_entity"] == "Elden Ring"
    assert segs[1]["focused_secs"] == 1800.0

    with db_conn:
        db_conn.execute("UPDATE segments SET label = 'Custom coding work', label_source = 'user' WHERE id = ?", (segs[0]["id"],))

    rebuild_day_segments(db_conn, "2026-07-01", tz, 4)
    segs_after = db_conn.execute("SELECT * FROM v_segments WHERE logical_day = '2026-07-01' ORDER BY start").fetchall()
    assert segs_after[0]["label"] == "Custom coding work"
    assert segs_after[0]["label_source"] == "user"


def test_sleep_crossing_4am_boundary_stays_one_segment(db_conn, test_config):
    tz = test_config.tz
    with db_conn:
        sleep_id = ensure_entity(db_conn, "Sleep", "sleep", "sleep")
        upsert_alias(db_conn, "apple_health_sleep", sleep_id, "rule")

    s1 = datetime(2026, 7, 2, 6, 0, tzinfo=UTC)
    s2 = datetime(2026, 7, 2, 9, 0, tzinfo=UTC)
    s3 = datetime(2026, 7, 2, 13, 30, tzinfo=UTC)
    events = [
        {"start": s1, "end": s2, "kind": "sleep", "identifier": "apple_health_sleep", "metadata": {"stage": "core"}},
        {"start": s2, "end": s3, "kind": "sleep", "identifier": "apple_health_sleep", "metadata": {"stage": "rem"}},
    ]
    replace_window(db_conn, "iphone_health", s1, s3, events, [(s1, s3)], tz, 4)

    rebuild_day_segments(db_conn, "2026-07-01", tz, 4)
    rebuild_day_segments(db_conn, "2026-07-02", tz, 4)

    day1 = db_conn.execute("SELECT * FROM v_segments WHERE logical_day = '2026-07-01' AND primary_category = 'sleep'").fetchall()
    day2 = db_conn.execute("SELECT * FROM v_segments WHERE logical_day = '2026-07-02' AND primary_category = 'sleep'").fetchall()
    assert len(day1) == 1
    assert day1[0]["focused_secs"] == 27000.0
    assert len(day2) == 0
