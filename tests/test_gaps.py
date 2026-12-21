from datetime import datetime, timedelta

from fastapi.testclient import TestClient

from blackbox.activities import rebuild_day_activities
from blackbox.db import connect_rw, init_db, replace_window
from blackbox.gaps import named_subjects, open_gaps, place_segments, reopen_answer, resolve_clock, save_answer, seed_activity_subjects
from blackbox.llm import OllamaGateway
from blackbox.server import create_app
from blackbox.subjects import ensure_subject, resolve_unseen_identifiers, update_subject, upsert_alias
from blackbox.tz import UTC

T = datetime(2026, 7, 1, 0, 0, tzinfo=UTC)


def _at(hours: float) -> datetime:
    return T + timedelta(hours=hours)


def _windows(conn, tz, spans: list[tuple[float, float]], covered: tuple[float, float] | None = None) -> None:
    with conn:
        code_id = ensure_subject(conn, "VS Code", "app", "coding")
        upsert_alias(conn, "Code.exe", code_id, "rule")
    events = [
        {"start": _at(s), "end": _at(e), "kind": "window", "identifier": "Code.exe", "metadata": {}}
        for s, e in spans
    ]
    lo, hi = _at(covered[0] if covered else spans[0][0]), _at(covered[1] if covered else spans[-1][1])
    replace_window(conn, "activitywatch", lo, hi, events, [(lo, hi)], tz, 4)


def _rebuild(conn, tz) -> None:
    for day in ("2026-07-01", "2026-07-02"):
        rebuild_day_activities(conn, day, tz, 4)


def _seg(time: str, subject: str, title: str, start: float, end: float) -> dict:
    return {"time": time, "subject": subject, "title": title,
            "start": _at(start).strftime("%Y-%m-%dT%H:%M:%SZ"), "end": _at(end).strftime("%Y-%m-%dT%H:%M:%SZ")}


def test_asks_about_hour_long_daytime_gaps_until_answered_or_skipped(db_conn, test_config):
    tz = test_config.tz
    _windows(db_conn, tz, [(15, 15.5), (17, 17.5), (17.8, 18.2), (39, 39.5)])
    _rebuild(db_conn, tz)
    now = _at(40)

    gaps = open_gaps(db_conn, tz, 4, now)
    assert [(g["start"], g["end"]) for g in gaps] == [("2026-07-01T15:30:00Z", "2026-07-01T17:00:00Z")]
    assert gaps[0]["start_local"] == "2026-07-01T10:30:00"
    assert gaps[0]["text"] == ""

    assert open_gaps(db_conn, tz, 4, _at(17 + 48.5)) == []

    replace_window(
        db_conn, "note", _at(15.5), _at(17),
        [{"start": _at(15.5), "end": _at(17), "kind": "note_draft", "identifier": "", "metadata": {"text": "went out"}}],
        [], tz, 4,
    )
    assert open_gaps(db_conn, tz, 4, now)[0]["text"] == "went out"

    save_answer(db_conn, _at(15.5), _at(17), "", [], tz, 4)
    assert open_gaps(db_conn, tz, 4, now) == []


def test_afk_time_with_the_pc_on_is_still_asked_about(db_conn, test_config):
    tz = test_config.tz
    _windows(db_conn, tz, [(15, 15.5), (17, 17.5)], covered=(15, 17.5))
    replace_window(
        db_conn, "claude_code", _at(15.2), _at(16.8),
        [{"start": _at(15.2), "end": _at(16.8), "kind": "ai_session", "identifier": "blackbox", "metadata": {}}],
        [(_at(15.2), _at(16.8))], tz, 4,
    )
    _rebuild(db_conn, tz)

    gaps = open_gaps(db_conn, tz, 4, _at(20))
    assert [(g["start"], g["end"]) for g in gaps] == [("2026-07-01T15:30:00Z", "2026-07-01T17:00:00Z")]


def test_draft_times_use_what_was_said_and_split_the_rest_by_rough_length(test_config):
    tz = test_config.tz
    start, end = _at(15.5), _at(19)
    assert resolve_clock("around 2", start, end, tz) == _at(19)
    assert resolve_clock("left at 1:15pm", start, end, tz) == _at(18.25)
    assert resolve_clock("around 11 and then", start, end, tz) == _at(16)
    assert resolve_clock("7am", start, end, tz) is None
    assert resolve_clock("09:30", start, end, tz, twenty_four=True) is None

    placed = place_segments(
        [
            {"subject": "Driving", "title": "Drove to Dad's", "minutes": 20, "time": ""},
            {"subject": "Chores", "title": "Car batteries", "minutes": 90, "time": ""},
            {"subject": "Eating", "title": "McDonald's at Walmart", "minutes": 30, "time": "12:30"},
            {"subject": "Driving", "title": "Drove home", "minutes": 15, "time": "nonsense"},
        ],
        start, end, tz,
    )
    assert [p["time"] for p in placed] == ["10:30", "10:50", "12:30", "13:30"]
    assert placed[0]["start"] == "2026-07-01T15:30:00Z"
    assert placed[-1]["end"] == "2026-07-01T19:00:00Z"
    assert all(a["end"] == b["start"] for a, b in zip(placed, placed[1:]))

    copied_end = place_segments(
        [
            {"subject": "Cooking", "title": "Chuck roast", "minutes": 45, "time": "10:30 AM"},
            {"subject": "Personal care", "title": "Showered", "minutes": 20, "time": "2:00 PM"},
        ],
        start, end + timedelta(seconds=52), tz,
    )
    assert [p["time"] for p in copied_end] == ["10:30", "12:55"]


def test_answer_becomes_activities_with_reusable_subjects(db_conn, test_config):
    tz = test_config.tz
    _windows(db_conn, tz, [(15, 15.5), (18, 18.5)])
    seed_activity_subjects(db_conn)
    driving_id = db_conn.execute("SELECT id FROM subjects WHERE name = 'Driving'").fetchone()[0]
    update_subject(db_conn, driving_id, name="Commute")
    replace_window(
        db_conn, "iphone_health", _at(16.5), _at(17),
        [{"start": _at(16.5), "end": _at(17), "kind": "workout", "identifier": "Basketball", "metadata": {}}],
        [(_at(16.5), _at(17))], tz, 4,
    )
    save_answer(
        db_conn, _at(15.5), _at(18), "drove to the Y and played pickup with Sam",
        [
            _seg("10:30", "Commute", "Drove to the Y", 15.5, 16),
            _seg("11:00", "Exercise", "Pickup basketball with Sam", 16, 18),
        ],
        tz, 4,
    )
    _rebuild(db_conn, tz)

    acts = db_conn.execute(
        "SELECT start, end, main_subject, main_subject_type, category, title FROM v_activities "
        "WHERE json_extract(details, '$.note') = 1 ORDER BY start"
    ).fetchall()
    assert [(a["start"][11:16], a["end"][11:16], a["main_subject"], a["category"], a["title"]) for a in acts] == [
        ("15:30", "16:00", "Commute", "offline", "Drove to the Y"),
        ("16:00", "16:30", "Exercise", "health", "Pickup basketball with Sam"),
        ("17:00", "18:00", "Exercise", "health", "Pickup basketball with Sam"),
    ]
    assert {a["main_subject_type"] for a in acts} == {"activity"}
    assert open_gaps(db_conn, tz, 4, _at(20)) == []

    class NoLLM:
        def classify_identifier(self, *args):
            raise AssertionError("answers resolve when saved")

    resolve_unseen_identifiers(db_conn, NoLLM())


def test_draft_and_save_through_the_api(test_config, monkeypatch):
    conn = connect_rw(test_config.db_path)
    init_db(conn, test_config.tz, 4)
    _windows(conn, test_config.tz, [(15, 15.5), (18, 18.5)])
    _rebuild(conn, test_config.tz)
    conn.close()

    seen = {}

    def fake_extract(self, text, start_clock, end_clock, activities):
        seen["args"] = (text, start_clock, end_clock, [a["name"] for a in activities])
        return [
            {"subject": "Driving", "title": "Drove to Amy's", "minutes": 20, "time": ""},
            {"subject": "Socializing", "title": "Amy's birthday dinner", "minutes": 120, "time": "11"},
        ]

    monkeypatch.setattr(OllamaGateway, "extract_note", fake_extract)
    gap = {"start": "2026-07-01T15:30:00Z", "end": "2026-07-01T18:00:00Z"}
    app = create_app(test_config)
    with TestClient(app) as client:
        result = client.post("/api/gaps/draft", json={**gap, "text": " drove to amy's bday dinner "}).json()
        draft = result["segments"]
        assert seen["args"][:3] == ("drove to amy's bday dinner", "Wed 10:30 AM", "Wed 01:00 PM")
        assert "Driving" in seen["args"][3] and "Socializing" in seen["args"][3]
        assert {"name": "Exercise", "category": "health"} in result["activities"]
        assert [(s["time"], s["subject"]) for s in draft] == [("10:30", "Driving"), ("11:00", "Socializing")]

        invented = [{**draft[0], "subject": "Potluck"}, {**draft[1]}]
        assert client.post("/api/gaps", json={**gap, "text": "x", "segments": invented}).status_code == 400

        bad = [{**draft[0]}, {**draft[1], "time": "10:00"}]
        assert client.post("/api/gaps", json={**gap, "text": "x", "segments": bad}).status_code == 400

        reviewed = [{**draft[0]}, {**draft[1], "time": "11:15"}]
        assert client.post("/api/gaps", json={**gap, "text": "drove to amy's bday dinner", "segments": reviewed}).json() == {"saved": 2}

        dash = client.get("/api/dashboard?start=2026-07-01&end=2026-07-01").json()
        totals = {t["category"]: t["total_secs"] for t in dash["category_totals"]}
        assert totals["offline"] == 9000.0
        subjects = {t["subject"]: (t["total_secs"], t["subject_type"]) for t in dash["subject_totals"]}
        assert subjects["Driving"] == (2700.0, "activity")
        assert subjects["Socializing"] == (6300.0, "activity")
        assert all(t["subject_id"] is not None for t in dash["subject_totals"] if t["subject_type"] == "activity")


def test_an_answer_that_names_a_tracked_subject_counts_toward_it(test_config, monkeypatch):
    conn = connect_rw(test_config.db_path)
    init_db(conn, test_config.tz, 4)
    _windows(conn, test_config.tz, [(15, 15.5), (18, 18.5)])
    with conn:
        youtube_id = ensure_subject(conn, "YouTube", "site", "media")
        upsert_alias(conn, "youtube.com", youtube_id, "rule")
        ensure_subject(conn, "Discord", "app", "communication")
    _rebuild(conn, test_config.tz)
    conn.close()

    offered = {}

    def fake_extract(self, text, start_clock, end_clock, activities):
        offered[text] = [a["name"] for a in activities]
        return [{"subject": "YouTube", "title": "YouTube on phone", "minutes": 60, "time": ""}]

    monkeypatch.setattr(OllamaGateway, "extract_note", fake_extract)
    gap = {"start": "2026-07-01T15:30:00Z", "end": "2026-07-01T18:00:00Z"}
    with TestClient(create_app(test_config)) as client:
        draft = client.post("/api/gaps/draft", json={**gap, "text": "watched YouTube on my phone"}).json()
        assert "YouTube" in offered["watched YouTube on my phone"] and "Watching" in offered["watched YouTube on my phone"]
        assert "Discord" not in offered["watched YouTube on my phone"]
        assert {"name": "YouTube", "category": "media"} in draft["activities"]

        unnamed = [{**draft["segments"][0], "subject": "Discord"}]
        assert client.post("/api/gaps", json={**gap, "text": "watched YouTube on my phone", "segments": unnamed}).status_code == 400
        assert client.post("/api/gaps", json={**gap, "text": "watched tv", "segments": draft["segments"]}).status_code == 400
        assert client.post("/api/gaps", json={**gap, "text": "watched YouTube on my phone", "segments": draft["segments"]}).json() == {"saved": 1}

        dash = client.get("/api/dashboard?start=2026-07-01&end=2026-07-01").json()
        subjects = {t["subject"]: t["total_secs"] for t in dash["subject_totals"]}
        assert subjects["YouTube"] == 9000.0
        assert "Watching" not in subjects


def test_a_short_name_offers_a_subject_only_when_it_is_unambiguous(db_conn):
    with db_conn:
        for name, category in [
            ("League of Legends", "gaming"), ("League of Legends Wiki", "gaming"),
            ("Google Maps", "browsing"), ("Google Docs", "productivity"), ("YouTube", "media"),
        ]:
            ensure_subject(db_conn, name, "app", category)
        ensure_subject(db_conn, "Sam Lee", "contact", "communication")

    def offered(text):
        return [s["name"] for s in named_subjects(db_conn, text)]

    assert offered("played league after dinner") == ["League of Legends"]
    assert offered("looked something up on google") == []
    assert offered("used google maps on the way") == ["Google Maps"]
    assert offered("youtube with sam") == ["YouTube"]


def _night(conn, tz, bed: float, wake: float) -> None:
    with conn:
        upsert_alias(conn, "apple_health_sleep", ensure_subject(conn, "Sleep", "sleep", "sleep"), "rule")
    replace_window(
        conn, "iphone_health", _at(bed), _at(wake),
        [{"start": _at(bed), "end": _at(wake), "kind": "sleep", "identifier": "apple_health_sleep", "metadata": {"stage": "core"}}],
        [(_at(bed), _at(wake))], tz, 4,
    )


def test_the_morning_after_an_early_wake_is_asked_about_once_sleep_data_arrives(db_conn, test_config):
    tz = test_config.tz
    _windows(db_conn, tz, [(15, 16)])
    _night(db_conn, tz, 4, 8.5)
    _rebuild(db_conn, tz)

    gaps = open_gaps(db_conn, tz, 4, _at(15 + 72))
    assert [(g["start_local"], g["end_local"]) for g in gaps] == [("2026-07-01T03:30:00", "2026-07-01T10:00:00")]


def test_a_stretch_from_waking_into_the_next_day_is_not_asked_about(db_conn, test_config):
    tz = test_config.tz
    _windows(db_conn, tz, [(39, 40)])
    _night(db_conn, tz, 4, 8.5)
    _rebuild(db_conn, tz)

    assert open_gaps(db_conn, tz, 4, _at(41)) == []


def test_photos_bring_back_an_older_unanswered_gap_until_it_is_answered(db_conn, test_config):
    tz = test_config.tz
    _windows(db_conn, tz, [(15, 15.5), (18, 18.5)])
    _rebuild(db_conn, tz)
    later = _at(18 + 96)
    assert open_gaps(db_conn, tz, 4, later) == []

    photo = "11111111-1111-1111-1111-111111111111"
    replace_window(
        db_conn, "iphone_photos", _at(12), _at(24),
        [{"start": _at(16.5), "end": _at(16.5), "kind": "photo", "identifier": "Space Center Houston",
          "metadata": {"photo_id": photo, "place": "Space Center Houston", "video": False}}],
        [(_at(12), _at(24))], tz, 4,
    )
    gaps = open_gaps(db_conn, tz, 4, later)
    assert [g["photos"] for g in gaps] == [[{"id": photo, "time_local": "2026-07-01T11:30:00", "place": "Space Center Houston"}]]

    save_answer(db_conn, _at(15.5), _at(18), "", [], tz, 4)
    assert open_gaps(db_conn, tz, 4, later) == []


def test_an_answer_can_be_reopened_with_its_words_or_deleted(db_conn, test_config):
    tz = test_config.tz
    seed_activity_subjects(db_conn)
    _windows(db_conn, tz, [(15, 15.5), (19.5, 20)])
    _rebuild(db_conn, tz)
    save_answer(
        db_conn, _at(15.5), _at(19.5), "showered then drove",
        [_seg("10:30", "Personal care", "Shower", 15.5, 16), _seg("11:00", "Driving", "Drove", 16, 19.5)],
        tz, 4,
    )
    _rebuild(db_conn, tz)
    later = _at(24 * 30)
    assert open_gaps(db_conn, tz, 4, later) == []

    assert reopen_answer(db_conn, _at(16), _at(19.5), True, tz, 4)
    _rebuild(db_conn, tz)
    assert [(g["start"], g["end"], g["text"]) for g in open_gaps(db_conn, tz, 4, later)] == [
        ("2026-07-01T15:30:00Z", "2026-07-01T19:30:00Z", "showered then drove")
    ]
    assert db_conn.execute("SELECT COUNT(*) FROM v_activities WHERE json_extract(details, '$.note') = 1").fetchone()[0] == 0

    save_answer(db_conn, _at(15.5), _at(19.5), "shower", [_seg("10:30", "Personal care", "Shower", 15.5, 19.5)], tz, 4)
    assert reopen_answer(db_conn, _at(15.5), _at(19.5), False, tz, 4)
    _rebuild(db_conn, tz)
    assert open_gaps(db_conn, tz, 4, _at(20)) == []
    assert db_conn.execute("SELECT COUNT(*) FROM v_activities WHERE json_extract(details, '$.note') = 1").fetchone()[0] == 0
