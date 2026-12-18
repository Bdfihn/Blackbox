from datetime import datetime

from blackbox.sources.activitywatch import ActivityWatchSource, normalize_title
from blackbox.tz import UTC

START = datetime(2026, 7, 1, 4, 0, tzinfo=UTC)
END = datetime(2026, 7, 2, 4, 0, tzinfo=UTC)


def _ev(ts: str, duration: float, **data) -> dict:
    return {"timestamp": ts, "duration": duration, "data": data}


def _mock_source(monkeypatch, by_bucket: dict) -> ActivityWatchSource:
    src = ActivityWatchSource("http://aw")
    monkeypatch.setattr(src, "_fetch_buckets", lambda: list(by_bucket))
    monkeypatch.setattr(src, "_fetch_events", lambda b, s, e: by_bucket[b])
    return src


def test_window_clipped_to_not_afk_and_coverage_keeps_afk(monkeypatch):
    src = _mock_source(monkeypatch, {
        "aw-watcher-window_pc": [_ev("2026-07-01T10:00:00Z", 300, app="Code.exe", title="db.py")],
        "aw-watcher-afk_pc": [
            _ev("2026-07-01T10:00:00Z", 120, status="not-afk"),
            _ev("2026-07-01T10:02:00Z", 180, status="afk"),
        ],
    })
    res = src.ingest(START, END)
    assert not res.error
    assert len(res.events) == 1
    assert (res.events[0]["end"] - res.events[0]["start"]).total_seconds() == 120
    assert res.events[0]["identifier"] == "Code.exe"
    assert len(res.coverage) == 1
    assert (res.coverage[0][1] - res.coverage[0][0]).total_seconds() == 300


def test_window_during_afk_dropped(monkeypatch):
    src = _mock_source(monkeypatch, {
        "aw-watcher-window_pc": [_ev("2026-07-01T10:00:00Z", 300, app="chrome.exe", title="YouTube")],
        "aw-watcher-afk_pc": [_ev("2026-07-01T09:00:00Z", 7200, status="afk")],
    })
    res = src.ingest(START, END)
    assert res.events == []
    assert len(res.coverage) == 1


def test_unreachable_returns_error(monkeypatch):
    src = ActivityWatchSource("http://aw")
    monkeypatch.setattr(src, "_fetch_buckets", lambda: (_ for _ in ()).throw(RuntimeError("down")))
    res = src.ingest(START, END)
    assert res.error is True


def test_normalize_title():
    title, label = normalize_title("chrome.exe", "Boss Guide - YouTube - Google Chrome")
    assert title == "Boss Guide"
    assert label == "YouTube"
