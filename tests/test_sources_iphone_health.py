from contextlib import contextmanager
from datetime import datetime, timezone
import sqlite3
from unittest.mock import patch

from blackbox.sources.iphone_backup import APPLE_EPOCH
from blackbox.sources.iphone_health import IPhoneHealthSource
from blackbox.tz import UTC

_WINDOW_START = datetime(2024, 1, 15, 4, 0, tzinfo=UTC)
_WINDOW_END = datetime(2024, 1, 16, 4, 0, tzinfo=UTC)
_TS = (datetime(2024, 1, 15, 14, 23, 0, tzinfo=timezone.utc) - APPLE_EPOCH).total_seconds()


def _make_db():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE samples (ROWID INTEGER PRIMARY KEY, start_date REAL, end_date REAL, data_type INTEGER)")
    conn.execute("CREATE TABLE quantity_samples (ROWID INTEGER PRIMARY KEY, quantity REAL)")
    conn.execute("CREATE TABLE category_samples (ROWID INTEGER PRIMARY KEY, value INTEGER)")
    conn.execute(
        "CREATE TABLE workout_activities (ROWID INTEGER PRIMARY KEY, activity_type INTEGER, start_date REAL, end_date REAL, duration REAL, is_primary_activity INTEGER)"
    )
    conn.execute("CREATE TABLE workout_statistics (workout_activity_id INTEGER, data_type INTEGER, quantity REAL)")
    return conn


def _insert_q(conn, rowid, dtype, qty, start=_TS):
    conn.execute("INSERT INTO samples VALUES (?, ?, ?, ?)", (rowid, start, start, dtype))
    conn.execute("INSERT INTO quantity_samples VALUES (?, ?)", (rowid, qty))


def _insert_c(conn, rowid, dtype, val, start=_TS, end=None):
    conn.execute("INSERT INTO samples VALUES (?, ?, ?, ?)", (rowid, start, end or start, dtype))
    conn.execute("INSERT INTO category_samples VALUES (?, ?)", (rowid, val))


@contextmanager
def _mock_db(conn):
    yield conn


def test_health_source_extracts_sleep_vitals_steps_and_workouts():
    conn = _make_db()
    _insert_q(conn, 1, 7, 450)
    _insert_q(conn, 2, 139, 42.0, start=_TS + 60)
    _insert_q(conn, 3, 172, 70.0, start=_TS + 90)
    _insert_q(conn, 4, 61, 0.25, start=_TS + 120)
    _insert_c(conn, 5, 63, 4, start=_TS + 300, end=_TS + 3900)
    _insert_c(conn, 6, 63, 0, start=_TS + 300, end=_TS + 3900)
    conn.execute("INSERT INTO workout_activities VALUES (1, 50, ?, ?, 1800, 1)", (_TS + 5000, _TS + 6800))
    conn.execute("INSERT INTO workout_statistics VALUES (1, 10, 250)")

    src = IPhoneHealthSource(None, backup_ts=_WINDOW_END)
    with patch("blackbox.sources.iphone_health.open_backup_db", side_effect=lambda *a, **kw: _mock_db(conn)):
        res = src.ingest(_WINDOW_START, _WINDOW_END)

    assert not res.error
    kinds = {e["kind"] for e in res.events}
    assert {"steps", "hrv", "respiratory_rate", "sleep", "sleep_in_bed", "workout"} <= kinds

    hrv = [e for e in res.events if e["kind"] == "hrv"]
    assert len(hrv) == 1
    assert hrv[0]["metadata"]["value"] == 42.0

    resp = [e for e in res.events if e["kind"] == "respiratory_rate"]
    assert resp[0]["metadata"]["value"] == 15.0

    workouts = [e for e in res.events if e["kind"] == "workout"]
    assert workouts[0]["identifier"] == "Strength Training"
    assert workouts[0]["metadata"]["calories"] == 250


def test_health_source_respects_backup_ts_cap():
    src = IPhoneHealthSource(None, backup_ts=_WINDOW_START)
    res = src.ingest(_WINDOW_START, _WINDOW_END)
    assert res.events == []
    assert res.coverage == []


def test_sleep_values_follow_healthkit_so_brief_wakes_are_not_counted_as_sleep():
    conn = _make_db()
    for rowid, (offset, minutes, value) in enumerate([(0, 40, 1), (40, 20, 3), (60, 2, 2), (62, 30, 4), (92, 25, 5)], start=1):
        _insert_c(conn, rowid, 63, value, start=_TS + offset * 60, end=_TS + (offset + minutes) * 60)

    src = IPhoneHealthSource(None, backup_ts=_WINDOW_END)
    with patch("blackbox.sources.iphone_health.open_backup_db", side_effect=lambda *a, **kw: _mock_db(conn)):
        res = src.ingest(_WINDOW_START, _WINDOW_END)

    stages = [(e["kind"], e["metadata"]["stage"]) for e in sorted(res.events, key=lambda e: e["start"])]
    assert stages == [("sleep", "asleep"), ("sleep", "core"), ("sleep_awake", "awake"), ("sleep", "deep"), ("sleep", "rem")]
