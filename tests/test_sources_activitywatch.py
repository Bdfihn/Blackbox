from datetime import datetime

from blackbox.sources.activitywatch import ActivityWatchSource, identify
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


def test_browser_time_is_attributed_to_the_site_not_the_browser():
    assert identify("zen.exe", "Boss Guide - YouTube") == "YouTube"
    assert identify("zen.exe", "(3) YouTube") == "YouTube"
    assert identify("zen.exe", "Inbox - me@bu.edu - Boston University Mail") == "Boston University Mail"
    assert identify("chrome.exe", "Ranked run | Kuutar.moe", "https://www.ostguessr.kuutar.moe/ranked") == "ostguessr.kuutar.moe"
    assert identify("zen.exe", "") == "zen.exe"
    assert identify("zen.exe", "A long page title without any site name in it") == "zen.exe"


def test_java_programs_are_named_from_their_window():
    assert identify("javaw.exe", "Minecraft* 26.4 - Singleplayer") == "Minecraft"
    assert identify("javaw.exe", "") == "javaw.exe"
    assert identify("Code.exe", "db.py - Visual Studio Code") == "Code.exe"


def test_browser_window_takes_url_from_matching_web_extension_event(monkeypatch):
    src = _mock_source(monkeypatch, {
        "aw-watcher-window_pc": [_ev("2026-07-01T10:00:00Z", 300, app="zen.exe", title="Video - YouTube — Zen Browser")],
        "aw-watcher-web-firefox_pc": [
            _ev("2026-07-01T10:00:00Z", 300, url="https://mail.google.com/", title="Inbox"),
            _ev("2026-07-01T10:01:00Z", 200, url="https://www.youtube.com/watch?v=1", title="Video - YouTube"),
        ],
    })
    res = src.ingest(START, END)
    assert [e["identifier"] for e in res.events] == ["youtube.com"]
    assert res.events[0]["metadata"]["title"] == "Video - YouTube"
    assert res.events[0]["metadata"]["url"] == "https://www.youtube.com/watch?v=1"


def test_lock_screen_is_not_active_time(monkeypatch):
    src = _mock_source(monkeypatch, {
        "aw-watcher-window_pc": [_ev("2026-07-01T10:00:00Z", 300, app="LockApp.exe", title="Windows Default Lock Screen")],
    })
    res = src.ingest(START, END)
    assert res.events == []
    assert len(res.coverage) == 1
