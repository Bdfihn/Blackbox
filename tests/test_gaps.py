from datetime import datetime, timedelta

from fastapi.testclient import TestClient

from blackbox.activities import rebuild_day_activities
from blackbox.db import connect_rw, init_db, replace_window
from blackbox.gaps import open_gaps, save_note
from blackbox.llm import OllamaGateway
from blackbox.server import create_app
from blackbox.subjects import ensure_subject, resolve_unseen_identifiers, upsert_alias
from blackbox.tz import UTC

T = datetime(2026, 7, 1, 0, 0, tzinfo=UTC)


def _at(hours: float) -> datetime:
    return T + timedelta(hours=hours)


def _windows(conn, tz, spans: list[tuple[float, float]]) -> None:
    with conn:
        code_id = ensure_subject(conn, "VS Code", "app", "coding")
        upsert_alias(conn, "Code.exe", code_id, "rule")
    events = [
        {"start": _at(s), "end": _at(e), "kind": "window", "identifier": "Code.exe", "metadata": {}}
        for s, e in spans
    ]
    lo, hi = _at(spans[0][0]), _at(spans[-1][1])
    replace_window(conn, "activitywatch", lo, hi, events, [(lo, hi)], tz, 4)


def _rebuild(conn, tz) -> None:
    for day in ("2026-07-01", "2026-07-02"):
        rebuild_day_activities(conn, day, tz, 4)


def test_asks_about_hour_long_daytime_gaps_until_answered_or_skipped(db_conn, test_config):
    tz = test_config.tz
    _windows(db_conn, tz, [(15, 15.5), (17, 17.5), (17.8, 18.2), (39, 39.5)])
    _rebuild(db_conn, tz)
    now = _at(40)

    gaps = open_gaps(db_conn, tz, 4, now)
    assert [(g["start"], g["end"]) for g in gaps] == [("2026-07-01T15:30:00Z", "2026-07-01T17:00:00Z")]
    assert gaps[0]["start_local"] == "2026-07-01T10:30:00"

    assert open_gaps(db_conn, tz, 4, _at(17 + 48.5)) == []

    save_note(db_conn, _at(15.5), _at(17), "", "", "", tz, 4)
    assert open_gaps(db_conn, tz, 4, now) == []


def test_answer_fills_the_gap_around_measured_workouts(db_conn, test_config):
    tz = test_config.tz
    _windows(db_conn, tz, [(15, 15.5), (17, 17.5)])
    replace_window(
        db_conn,
        "iphone_health",
        _at(16),
        _at(16.5),
        [{"start": _at(16), "end": _at(16.5), "kind": "workout", "identifier": "Basketball", "metadata": {}}],
        [(_at(16), _at(16.5))],
        tz,
        4,
    )
    save_note(db_conn, _at(15.5), _at(17), "played pickup with Sam at the Y", "Pickup basketball at the Y", "health", tz, 4)
    _rebuild(db_conn, tz)

    acts = db_conn.execute(
        "SELECT start, end, title, category, focused_secs FROM v_activities WHERE json_extract(details, '$.note') = 1 ORDER BY start"
    ).fetchall()
    assert [(a["start"], a["end"]) for a in acts] == [
        ("2026-07-01T15:30:00Z", "2026-07-01T16:00:00Z"),
        ("2026-07-01T16:30:00Z", "2026-07-01T17:00:00Z"),
    ]
    assert {a["title"] for a in acts} == {"Pickup basketball at the Y"}
    assert {a["category"] for a in acts} == {"health"}
    assert open_gaps(db_conn, tz, 4, _at(20)) == []

    class NoLLM:
        def classify_identifier(self, *args):
            raise AssertionError("notes must not be classified")

    resolve_unseen_identifiers(db_conn, NoLLM())
    assert db_conn.execute("SELECT COUNT(*) FROM aliases WHERE identifier = 'Pickup basketball at the Y'").fetchone()[0] == 0


def test_answering_through_the_api_counts_in_totals(test_config, monkeypatch):
    conn = connect_rw(test_config.db_path)
    init_db(conn, test_config.tz, 4)
    _windows(conn, test_config.tz, [(15, 15.5), (17, 17.5)])
    _rebuild(conn, test_config.tz)
    conn.close()

    seen = {}

    def fake_normalize(self, text, start_local, end_local):
        seen["args"] = (text, start_local, end_local)
        return {"title": "Birthday dinner", "category": "offline"}

    monkeypatch.setattr(OllamaGateway, "normalize_note", fake_normalize)
    app = create_app(test_config)
    with TestClient(app) as client:
        res = client.post(
            "/api/gaps",
            json={"start": "2026-07-01T15:30:00Z", "end": "2026-07-01T17:00:00Z", "text": "  went to Amy's birthday dinner  "},
        )
        assert res.json() == {"title": "Birthday dinner", "category": "offline"}
        assert seen["args"] == ("went to Amy's birthday dinner", "Wed 10:30 AM", "Wed 12:00 PM")

        dash = client.get("/api/dashboard?start=2026-07-01&end=2026-07-01").json()
        totals = {t["category"]: t["total_secs"] for t in dash["category_totals"]}
        assert totals["offline"] == 5400.0
        assert {"subject": "Birthday dinner", "category": "offline", "total_secs": 5400.0}.items() <= next(
            t for t in dash["subject_totals"] if t["subject"] == "Birthday dinner"
        ).items()
        assert any(a["title"] == "Birthday dinner" for a in dash["activities"])

        assert client.post("/api/gaps", json={"start": "2026-07-01T17:00:00Z", "end": "2026-07-01T15:30:00Z"}).status_code == 400
