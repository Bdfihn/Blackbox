from datetime import date, datetime, timedelta

import pytest

from blackbox.days import baseline_changes, compare
from blackbox.db import replace_window
from blackbox.subjects import ensure_subject, upsert_alias
from blackbox.tz import UTC


def _day(n: int) -> date:
    return date(2026, 6, 1) + timedelta(days=n)


def _seed_pc(conn, cfg, n: int, gaming_hours: float, late: bool = False):
    d = _day(n)
    start = datetime(d.year, d.month, d.day, 4 if late else 15, 0, tzinfo=UTC) + (timedelta(days=1) if late else timedelta())
    window_start = datetime(d.year, d.month, d.day, 9, 0, tzinfo=UTC)
    replace_window(
        conn, "activitywatch", window_start, window_start + timedelta(hours=24),
        [{"start": start, "end": start + timedelta(hours=gaming_hours), "kind": "window", "identifier": "Game.exe", "metadata": {}}] if gaming_hours else [],
        [(window_start, window_start + timedelta(hours=24))], cfg.tz, cfg.day_boundary_hour,
    )


def _seed_sleep(conn, cfg, n: int, hours: float):
    d = _day(n)
    window_start = datetime(d.year, d.month, d.day, 9, 0, tzinfo=UTC)
    bed = datetime(d.year, d.month, d.day, 5, 0, tzinfo=UTC) + timedelta(days=1)
    replace_window(
        conn, "iphone_health", window_start, window_start + timedelta(hours=24),
        [{"start": bed, "end": bed + timedelta(hours=hours), "kind": "sleep", "identifier": "apple_health_sleep", "metadata": {"stage": "core"}}],
        [(window_start, window_start + timedelta(hours=24))], cfg.tz, cfg.day_boundary_hour,
    )


@pytest.fixture
def game(db_conn):
    with db_conn:
        upsert_alias(db_conn, "Game.exe", ensure_subject(db_conn, "Game", "game", "gaming"), "rule")


def test_range_far_from_baseline_is_surfaced_and_uncovered_days_are_not_zero(db_conn, test_config, game):
    for n in range(28):
        _seed_pc(db_conn, test_config, n, 1.0 + (n % 3) * 0.1)
    for n in (28, 29, 30):
        _seed_pc(db_conn, test_config, n, 4.0)

    result = baseline_changes(db_conn, _day(28).isoformat(), _day(31).isoformat())

    assert result["enough_history"]
    gaming = next(c for c in result["changes"] if c["key"] == "gaming_secs")
    assert gaming["range_days"] == 3
    assert gaming["range_mean"] == pytest.approx(4 * 3600)
    assert gaming["diff"] > 0 and gaming["diff_text"].startswith("+")
    assert any(c["kind"] == "subject" and c["label"] == "Game" for c in result["changes"])


def test_ordinary_range_reports_no_changes(db_conn, test_config, game):
    for n in range(31):
        _seed_pc(db_conn, test_config, n, 1.0 + (n % 3) * 0.1)
    result = baseline_changes(db_conn, _day(28).isoformat(), _day(30).isoformat())
    assert result["enough_history"]
    assert result["changes"] == []


def test_no_comparison_without_enough_history(db_conn, test_config, game):
    for n in (25, 26, 27, 28):
        _seed_pc(db_conn, test_config, n, 1.0 if n < 28 else 6.0)
    result = baseline_changes(db_conn, _day(28).isoformat(), _day(28).isoformat())
    assert not result["enough_history"]
    assert result["changes"] == []


def test_compare_splits_days_reads_outcome_after_lag_and_skips_unknowns(db_conn, test_config, game):
    for n in range(20):
        late = n % 2 == 0
        _seed_pc(db_conn, test_config, n, 2.0 if late else 0.5, late=late)
        if n != 4:
            _seed_sleep(db_conn, test_config, n, 6.0 if late else 8.0)

    same_night = compare(test_config.db_path, "late_gaming_secs > 3600", "sleep_secs", lag=0)
    assert same_night["condition_true"]["n"] == 9
    assert same_night["condition_false"]["n"] == 10
    assert same_night["excluded_days"] >= 1
    assert same_night["difference"] == pytest.approx(-2 * 3600)
    assert same_night["difference_text"] == "-2h"
    assert same_night["reliable"]

    next_night = compare(test_config.db_path, "late_gaming_secs > 3600", "sleep_secs", lag=1)
    assert next_night["difference"] > 0


def test_compare_flags_groups_too_small_to_trust(db_conn, test_config, game):
    for n in range(4):
        _seed_pc(db_conn, test_config, n, 2.0, late=n < 2)
        _seed_sleep(db_conn, test_config, n, 7.0)
    result = compare(test_config.db_path, "late_gaming_secs > 3600", "sleep_secs")
    assert not result["reliable"]
    assert "too few" in result["note"]


def test_compare_cannot_write(db_conn, test_config):
    with pytest.raises(ValueError):
        compare(test_config.db_path, "1); DELETE FROM events; --", "sleep_secs")
