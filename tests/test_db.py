from datetime import datetime, timezone
import sqlite3

from blackbox.db import backup_daily, get_watermark, replace_window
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


def _nightly_sleep(db_conn, test_config, chunks, covered_until):
    from datetime import timedelta
    from blackbox.activities import rebuild_day_activities

    events = [
        {"start": s, "end": s + timedelta(hours=h), "kind": "sleep", "identifier": "apple_health_sleep", "metadata": {"stage": "core"}}
        for s, h in chunks
    ]
    cov_start = chunks[0][0] - timedelta(hours=12)
    replace_window(db_conn, "iphone_health", cov_start, covered_until, events, [(cov_start, covered_until)], test_config.tz, 4)
    for day in ("2026-07-01", "2026-07-02", "2026-07-03"):
        rebuild_day_activities(db_conn, day, test_config.tz, 4)


def _sleep_by_day(db_conn, ranged=None):
    from blackbox.db import days_select

    if ranged:
        params = {"start": ranged[0], "end": ranged[1], "lo": "2026-06-30", "hi": "2026-07-05"}
        rows = db_conn.execute(f"SELECT logical_day, sleep_secs FROM ({days_select(ranged=True)})", params)
    else:
        rows = db_conn.execute("SELECT logical_day, sleep_secs FROM v_days")
    return {r["logical_day"]: r["sleep_secs"] for r in rows}


def test_a_night_counts_once_on_the_day_you_wake_up_including_going_back_to_sleep(db_conn, test_config):
    _nightly_sleep(
        db_conn, test_config,
        [(datetime(2026, 7, 2, 7, 0, tzinfo=UTC), 4), (datetime(2026, 7, 2, 13, 0, tzinfo=UTC), 2)],
        covered_until=datetime(2026, 7, 3, 12, 0, tzinfo=UTC),
    )
    assert _sleep_by_day(db_conn) == {"2026-07-01": None, "2026-07-02": 6 * 3600, "2026-07-03": 0}
    assert db_conn.execute("SELECT COUNT(*) FROM activities WHERE category = 'sleep'").fetchone()[0] == 1


def test_a_night_that_ends_before_the_day_boundary_still_counts_for_the_wake_day(db_conn, test_config):
    _nightly_sleep(
        db_conn, test_config,
        [(datetime(2026, 7, 2, 4, 0, tzinfo=UTC), 4.5)],
        covered_until=datetime(2026, 7, 3, 12, 0, tzinfo=UTC),
    )
    assert _sleep_by_day(db_conn)["2026-07-02"] == 4.5 * 3600


def test_an_afternoon_nap_counts_for_the_day_it_happens(db_conn, test_config):
    _nightly_sleep(
        db_conn, test_config,
        [(datetime(2026, 7, 2, 20, 0, tzinfo=UTC), 1)],
        covered_until=datetime(2026, 7, 3, 12, 0, tzinfo=UTC),
    )
    assert _sleep_by_day(db_conn)["2026-07-02"] == 3600


def test_a_days_sleep_is_unknown_unless_phone_data_covers_the_night_before_it(db_conn, test_config):
    _nightly_sleep(
        db_conn, test_config,
        [(datetime(2026, 7, 2, 7, 0, tzinfo=UTC), 6)],
        covered_until=datetime(2026, 7, 2, 18, 0, tzinfo=UTC),
    )
    assert _sleep_by_day(db_conn) == {"2026-07-01": None, "2026-07-02": 6 * 3600}
    assert _sleep_by_day(db_conn, ranged=("2026-07-02", "2026-07-02")) == {"2026-07-02": 6 * 3600}


def test_daily_backup_is_a_complete_copy_made_once_a_day_and_old_ones_are_pruned(db_conn, test_config, tmp_path):
    folder = tmp_path / "backups"
    folder.mkdir()
    db_conn.execute("INSERT INTO settings (key, value) VALUES ('mine', 'kept')")
    db_conn.commit()

    assert backup_daily(test_config.db_path, folder, "2026-07-01")
    assert not backup_daily(test_config.db_path, folder, "2026-07-01")
    copy = sqlite3.connect(folder / "blackbox-2026-07-01.db")
    assert copy.execute("SELECT value FROM settings WHERE key = 'mine'").fetchone()[0] == "kept"
    assert copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    copy.close()

    for day in range(2, 10):
        backup_daily(test_config.db_path, folder, f"2026-07-{day:02d}")
    assert [p.name for p in sorted(folder.iterdir())] == [f"blackbox-2026-07-{day:02d}.db" for day in range(3, 10)]
    assert not test_config.db_path.with_name("backup.tmp").exists()
