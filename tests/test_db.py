from datetime import datetime, timezone

from blackbox.db import get_watermark, replace_window
from blackbox.tz import UTC, logical_day_bounds


def test_logical_day_boundary_and_dst_in_views(db_conn, test_config):
    tz = test_config.tz
    t1 = datetime(2026, 7, 1, 8, 30, tzinfo=UTC)
    t2 = datetime(2026, 7, 1, 9, 0, tzinfo=UTC)

    replace_window(
        db_conn,
        "activitywatch",
        datetime(2026, 7, 1, 8, 0, tzinfo=UTC),
        datetime(2026, 7, 1, 10, 0, tzinfo=UTC),
        [
            {"start": t1, "end": t1.replace(minute=45), "kind": "window", "identifier": "Code.exe", "metadata": {}},
            {"start": t2, "end": t2.replace(minute=15), "kind": "window", "identifier": "Code.exe", "metadata": {}},
        ],
        [(datetime(2026, 7, 1, 8, 0, tzinfo=UTC), datetime(2026, 7, 1, 10, 0, tzinfo=UTC))],
        tz,
        boundary_hour=4,
    )

    rows = db_conn.execute("SELECT start_local, logical_day, duration_secs FROM v_events ORDER BY start").fetchall()
    assert len(rows) == 2
    assert rows[0]["start_local"] == "2026-07-01T03:30:00"
    assert rows[0]["logical_day"] == "2026-06-30"
    assert rows[0]["duration_secs"] == 900.0
    assert rows[1]["start_local"] == "2026-07-01T04:00:00"
    assert rows[1]["logical_day"] == "2026-07-01"


def test_replace_window_is_idempotent_and_splits_coverage(db_conn, test_config):
    tz = test_config.tz
    s = datetime(2026, 7, 1, 8, 0, tzinfo=UTC)
    e = datetime(2026, 7, 1, 10, 0, tzinfo=UTC)

    ev = [{"start": s, "end": datetime(2026, 7, 1, 8, 30, tzinfo=UTC), "kind": "window", "identifier": "Code.exe", "metadata": {}}]
    replace_window(db_conn, "activitywatch", s, e, ev, [(s, e)], tz, 4)
    replace_window(db_conn, "activitywatch", s, e, ev, [(s, e)], tz, 4)

    count = db_conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    assert count == 1

    cov_rows = db_conn.execute("SELECT logical_day, covered_hours FROM v_coverage ORDER BY start").fetchall()
    assert len(cov_rows) == 2
    assert cov_rows[0]["logical_day"] == "2026-06-30"
    assert cov_rows[0]["covered_hours"] == 1.0
    assert cov_rows[1]["logical_day"] == "2026-07-01"
    assert cov_rows[1]["covered_hours"] == 1.0

    wm = get_watermark(db_conn, "activitywatch")
    assert wm == e


def test_v_days_null_when_uncovered_and_zero_when_covered(db_conn, test_config):
    tz = test_config.tz
    s, e = logical_day_bounds("2026-07-02", tz, 4)
    replace_window(db_conn, "activitywatch", s, e, [], [(s, s.replace(hour=13))], tz, 4)

    row = dict(db_conn.execute("SELECT * FROM v_days WHERE logical_day = '2026-07-02'").fetchone())
    assert row["aw_covered_hours"] > 0
    assert row["active_secs"] == 0
    assert row["sleep_secs"] is None
    assert row["commits"] is None
    assert row["steps"] is None


def test_a_night_crossing_the_day_boundary_counts_once_on_the_night_it_started(db_conn, test_config):
    from datetime import timedelta
    from blackbox.activities import rebuild_day_activities

    tz = test_config.tz
    bed = datetime(2026, 7, 2, 7, 0, tzinfo=UTC)
    stages = [("core", 2), ("deep", 2), ("rem", 2)]
    events, t = [], bed
    for stage, hours in stages:
        events.append({"start": t, "end": t + timedelta(hours=hours), "kind": "sleep", "identifier": "apple_health_sleep", "metadata": {"stage": stage}})
        t += timedelta(hours=hours)
    replace_window(db_conn, "iphone_health", bed - timedelta(hours=12), t + timedelta(hours=2), events, [(bed - timedelta(hours=12), t + timedelta(hours=2))], tz, 4)
    for day in ("2026-07-01", "2026-07-02"):
        rebuild_day_activities(db_conn, day, tz, 4)

    nights = {r["logical_day"]: r["sleep_secs"] for r in db_conn.execute("SELECT logical_day, sleep_secs FROM v_days WHERE logical_day IN ('2026-07-01', '2026-07-02')")}
    assert nights == {"2026-07-01": 6 * 3600, "2026-07-02": 0}
