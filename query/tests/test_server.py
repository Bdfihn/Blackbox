import server


def test_get_diary_rejects_invalid_date():
    resp = server.app.test_client().get("/api/diary/not-a-date")
    assert resp.status_code == 400


def test_get_diary_404_when_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "DIARY_DIR", tmp_path)
    resp = server.app.test_client().get("/api/diary/2026-01-01")
    assert resp.status_code == 404


def test_get_diary_returns_content(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "DIARY_DIR", tmp_path)
    (tmp_path / "2026-01-01.md").write_text("# 2026-01-01\n\nSlept in.\n", encoding="utf-8")

    resp = server.app.test_client().get("/api/diary/2026-01-01")

    assert resp.status_code == 200
    assert resp.get_json() == {"date": "2026-01-01", "content": "# 2026-01-01\n\nSlept in.\n"}


def test_list_diary_returns_dates_newest_first(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "DIARY_DIR", tmp_path)
    (tmp_path / "2026-01-01.md").write_text("a", encoding="utf-8")
    (tmp_path / "2026-01-02.md").write_text("b", encoding="utf-8")

    resp = server.app.test_client().get("/api/diary")

    assert resp.get_json() == {"entries": ["2026-01-02", "2026-01-01"]}


def test_query_requires_question():
    resp = server.app.test_client().post("/api/query", json={"question": "  "})
    assert resp.status_code == 400


def test_query_handles_missing_json_body():
    resp = server.app.test_client().post("/api/query", data="", content_type="text/plain")
    assert resp.status_code == 400


def test_query_rejects_invalid_date_range():
    resp = server.app.test_client().post("/api/query", json={"question": "hi", "date_from": "bad"})
    assert resp.status_code == 400


def test_query_passes_date_range_to_answer(monkeypatch):
    captured = {}

    def fake_answer(question, **kwargs):
        captured["question"] = question
        captured.update(kwargs)
        return {"answer": "ok", "sources": [], "retrieved_chunks": [], "resolved_filter": {}}

    monkeypatch.setattr(server, "answer", fake_answer)
    resp = server.app.test_client().post(
        "/api/query",
        json={"question": "commits", "date_from": "2026-11-23", "date_to": "2026-11-29"},
    )
    assert resp.status_code == 200
    assert captured == {
        "question": "commits",
        "date_filter": None,
        "date_from": "2026-11-23",
        "date_to": "2026-11-29",
    }


def test_favicon():
    resp = server.app.test_client().get("/favicon.ico")
    assert resp.status_code == 200
    assert "image/svg+xml" in resp.content_type


# ── Dashboard ──────────────────────────────────────────────────────────────────

def _make_point(source, secs, apps=None, metadata=None, text="", window_start="2026-01-01T09:00:00"):
    """Build a minimal fake Qdrant point object."""
    class FakePoint:
        pass
    p = FakePoint()
    p.payload = {
        "source": source,
        "total_secs": secs,
        "apps": apps or [],
        "text": text,
        "window_start": window_start,
        "metadata": metadata or {},
    }
    return p


def test_dashboard_rejects_invalid_date():
    resp = server.app.test_client().get("/api/dashboard/not-a-date")
    assert resp.status_code == 400


def test_dashboard_week_rejects_invalid_date():
    resp = server.app.test_client().get("/api/dashboard/week/not-a-date")
    assert resp.status_code == 400


def test_dashboard_returns_expected_shape(monkeypatch):
    pts = [
        _make_point("activitywatch", 3600, apps=["VS Code"],
                    text="[2026-01-01 09:00-10:00] VS Code (1h)",
                    window_start="2026-01-01T09:00:00"),
        _make_point("git", 0, text="[2026-01-01 10:00] Git commit",
                    window_start="2026-01-01T10:00:00"),
        _make_point("agy", 900, text="[2026-01-01 11:00] Antigravity session",
                    window_start="2026-01-01T11:00:00"),
    ]
    monkeypatch.setattr(server, "_scroll_all", lambda *a, **kw: pts)

    resp = server.app.test_client().get("/api/dashboard/2026-01-01")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["date"] == "2026-01-01"
    assert data["stat_cards"]["tracked_secs"] == 3600
    assert data["stat_cards"]["commits"] == 1
    assert data["stat_cards"]["ai_sessions"] == 1
    assert data["app_breakdown"][0]["app"] == "VS Code"
    assert len(data["ai_sessions"]) == 1
    assert data["health"] is None


def test_dashboard_week_returns_7_days(monkeypatch):
    monkeypatch.setattr(server, "_scroll_all", lambda *a, **kw: [])

    resp = server.app.test_client().get("/api/dashboard/week/2026-01-07")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["week_ending"] == "2026-01-07"
    assert len(data["days"]) == 7
    assert data["days"][0]["date"] == "2026-01-01"
    assert data["days"][-1]["date"] == "2026-01-07"


def test_dashboard_aggregates_steps_vitals_social_and_commits(monkeypatch):
    pts = [
        _make_point("iphone_health", 3600,
                    text="[2026-01-01 09:00] Activity: 1200 steps, avg HR 82bpm.",
                    window_start="2026-01-01T09:00:00"),
        _make_point("iphone_health", 3600,
                    text="[2026-01-01 10:00] Activity: 800 steps.",
                    window_start="2026-01-01T10:00:00"),
        _make_point("iphone_health", 0, metadata={"kind": "vitals"},
                    text="[2026-01-01 04:00] Daily vitals: resting HR 60bpm, HRV 52ms, walking HR avg 98bpm, VO2 max 45.2 ml/kg/min, 35 exercise min, 40 min daylight.",
                    window_start="2026-01-01T04:00:00"),
        _make_point("iphone_social", 900, apps=["Messages"],
                    metadata={"event_count": 4, "contacts": ["Alice", "Bob"]},
                    text="[2026-01-01 12:00] Social activity: 4 Messages. Contacts: Alice, Bob.",
                    window_start="2026-01-01T12:00:00"),
        _make_point("git", 0, apps=["Blackbox"],
                    text='[2026-01-01 14:00] Git commit in Blackbox by User: "fix bugs" (abc1234)',
                    window_start="2026-01-01T14:00:00"),
    ]
    monkeypatch.setattr(server, "_scroll_all", lambda *a, **kw: pts)

    resp = server.app.test_client().get("/api/dashboard/2026-01-01")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["health"]["steps"] == 2000
    assert data["health"]["walking_hr"] == 98
    assert data["health"]["vo2_max"] == 45.2
    assert data["health"]["exercise_min"] == 35
    assert data["health"]["daylight_min"] == 40
    assert data["social"] == {"events": 4, "contacts": ["Alice", "Bob"]}
    assert len(data["commits"]) == 1
    assert data["commits"][0]["repo"] == "Blackbox"
