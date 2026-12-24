from datetime import datetime, timedelta
from fastapi.testclient import TestClient

from blackbox.db import connect_rw, init_db, replace_window
from blackbox.subjects import ensure_subject, upsert_alias
from blackbox.activities import rebuild_day_activities
from blackbox.server import create_app
from blackbox.tz import UTC


def test_security_host_header_and_no_cors(test_config):
    app = create_app(test_config)
    with TestClient(app) as client:
        ok = client.get("/api/health", headers={"Host": "localhost:8080"})
        assert ok.status_code == 200
        assert "access-control-allow-origin" not in {k.lower() for k in ok.headers.keys()}

        bad = client.get("/api/health", headers={"Host": "evil.example.com"})
        assert bad.status_code == 403


def test_restored_tabs_never_reuse_stored_data(test_config):
    with TestClient(create_app(test_config)) as client:
        for path in ("/api/health", "/api/gaps"):
            assert client.get(path).headers["cache-control"] == "no-store"


def test_dashboard_activity_edit_and_alias_reassignment(test_config):
    conn = connect_rw(test_config.db_path)
    init_db(conn, test_config.tz, test_config.day_boundary_hour)
    with conn:
        code_id = ensure_subject(conn, "VS Code", "app", "coding")
        upsert_alias(conn, "Code.exe", code_id, "rule")
    t0 = datetime(2026, 7, 1, 15, 0, tzinfo=UTC)
    replace_window(
        conn,
        "activitywatch",
        t0,
        t0 + timedelta(hours=1),
        [{"start": t0, "end": t0 + timedelta(hours=1), "kind": "window", "identifier": "Code.exe", "metadata": {"title": "app.py"}}],
        [(t0, t0 + timedelta(hours=1))],
        test_config.tz,
        4,
    )
    rebuild_day_activities(conn, "2026-07-01", test_config.tz, 4)
    conn.close()

    app = create_app(test_config)
    with TestClient(app) as client:
        dash = client.get("/api/dashboard?start=2026-07-01&end=2026-07-01").json()
        assert len(dash["activities"]) == 1
        act_id = dash["activities"][0]["id"]

        detail = client.get(f"/api/activities/{act_id}").json()
        assert len(detail["events"]) == 1

        patched = client.patch(f"/api/activities/{act_id}", json={"title": "Refactored app.py"}).json()
        assert patched["title"] == "Refactored app.py"
        assert patched["title_source"] == "user"

        reassigned = client.put("/api/aliases/Code.exe", json={"name": "Cursor", "type": "app", "category": "productivity"})
        assert reassigned.status_code == 200

        dash2 = client.get("/api/dashboard?start=2026-07-01&end=2026-07-01").json()
        assert dash2["subject_totals"][0]["subject"] == "Cursor"
        assert dash2["subject_totals"][0]["category"] == "productivity"

        narrowed = client.get("/api/dashboard?start=2026-07-01&end=2026-07-01&subject_category=gaming").json()
        assert narrowed["subject_totals"] == []
        assert len(narrowed["activities"]) == len(dash2["activities"])
        assert narrowed["category_totals"] == dash2["category_totals"]


def test_changing_the_day_start_regroups_coverage_and_persists_settings(test_config):
    conn = connect_rw(test_config.db_path)
    init_db(conn, test_config.tz, test_config.day_boundary_hour)
    s = datetime(2026, 7, 1, 13, 0, tzinfo=UTC)
    e = s + timedelta(hours=24)
    replace_window(conn, "activitywatch", s, e, [], [(s, e)], test_config.tz, 4)
    conn.close()

    def hours_by_day():
        c = connect_rw(test_config.db_path)
        try:
            return {
                r[0]: round(r[1], 2)
                for r in c.execute(
                    "SELECT logical_day, SUM((julianday(end) - julianday(start)) * 24) FROM v_coverage GROUP BY logical_day"
                )
            }
        finally:
            c.close()

    restarts = []
    with TestClient(create_app(test_config, restart=lambda: restarts.append(1))) as client:
        assert hours_by_day() == {"2026-07-01": 20.0, "2026-07-02": 4.0}
        saved = client.put("/api/settings", json={"day_boundary_hour": 7, "models": {"title": "other:model"}})
        assert saved.status_code == 200 and restarts == [1]
        assert client.put("/api/settings", json={"day_boundary_hour": 30}).status_code == 400

    with TestClient(create_app(test_config, restart=lambda: None)) as client:
        settings = client.get("/api/settings").json()
        assert settings["day_boundary_hour"] == 7
        assert settings["models"]["title"] == "other:model"
        assert hours_by_day() == {"2026-07-01": 23.0, "2026-07-02": 1.0}


def test_dashboard_day_includes_a_night_that_started_the_evening_before(test_config):
    conn = connect_rw(test_config.db_path)
    init_db(conn, test_config.tz, 4)
    with conn:
        upsert_alias(conn, "apple_health_sleep", ensure_subject(conn, "Sleep", "sleep", "sleep"), "rule")
    bed, wake = datetime(2026, 7, 2, 3, 0, tzinfo=UTC), datetime(2026, 7, 2, 14, 0, tzinfo=UTC)
    events = [{"start": bed, "end": wake, "kind": "sleep", "identifier": "apple_health_sleep", "metadata": {"stage": "core"}}]
    replace_window(conn, "iphone_health", bed, wake, events, [(bed, wake)], test_config.tz, 4)
    for day in ("2026-07-01", "2026-07-02"):
        rebuild_day_activities(conn, day, test_config.tz, 4)
    conn.close()

    with TestClient(create_app(test_config)) as client:
        for day in ("2026-07-01", "2026-07-02"):
            acts = client.get(f"/api/dashboard?start={day}&end={day}").json()["activities"]
            assert [(a["logical_day"], a["category"]) for a in acts] == [("2026-07-02", "sleep")]


def test_dashboard_photos_follow_the_timeline_rows(test_config):
    conn = connect_rw(test_config.db_path)
    init_db(conn, test_config.tz, 4)
    photo = "22222222-2222-2222-2222-222222222222"
    at = datetime(2026, 7, 2, 7, 0, tzinfo=UTC)
    events = [{"start": at, "end": at, "kind": "photo", "identifier": "place:home",
               "metadata": {"photo_id": photo, "place": "Home", "video": False}}]
    replace_window(conn, "iphone_photos", at - timedelta(hours=1), at + timedelta(hours=1), events, [], test_config.tz, 4)
    conn.close()

    with TestClient(create_app(test_config)) as client:
        night_of = client.get("/api/dashboard?start=2026-07-01&end=2026-07-01").json()["photos"]
        assert night_of == [{"id": photo, "time_local": "2026-07-02T02:00:00", "place": "Home"}]
        assert client.get("/api/dashboard?start=2026-07-02&end=2026-07-02").json()["photos"] == []
