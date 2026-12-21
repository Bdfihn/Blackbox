from datetime import datetime

from blackbox.db import display_name, replace_window
from blackbox.subjects import ensure_subject, reassign_alias, resolve_unseen_identifiers, update_subject, upsert_alias
from blackbox.tz import UTC


class _FakeLLM:
    def classify_identifier(self, identifier, sources, sample_titles, existing_subjects):
        if identifier == "EldenRing.exe":
            return {"name": "Elden Ring", "type": "game", "category": "gaming", "confidence": 0.95}
        return {"name": identifier, "type": "app", "category": "other", "confidence": 0.5}


def test_resolve_unseen_and_update_reflects_across_past_events(db_conn, test_config):
    tz = test_config.tz
    s = datetime(2026, 7, 1, 15, 0, tzinfo=UTC)
    e = datetime(2026, 7, 1, 17, 0, tzinfo=UTC)
    replace_window(
        db_conn,
        "activitywatch",
        s,
        e,
        [
            {"start": s, "end": e, "kind": "window", "identifier": "EldenRing.exe", "metadata": {"title": "ELDEN RING"}},
            {"start": s, "end": s, "kind": "commit", "identifier": "Blackbox", "metadata": {}},
        ],
        [(s, e)],
        tz,
        4,
    )
    replace_window(
        db_conn,
        "git",
        s,
        e,
        [{"start": s, "end": s, "kind": "commit", "identifier": "Blackbox", "metadata": {"message": "init"}}],
        [(s, e)],
        tz,
        4,
    )

    count = resolve_unseen_identifiers(db_conn, _FakeLLM())
    assert count == 2

    rows = db_conn.execute("SELECT identifier, subject, category FROM v_events ORDER BY identifier").fetchall()
    by_ident = {r["identifier"]: dict(r) for r in rows}
    assert by_ident["EldenRing.exe"]["subject"] == "Elden Ring"
    assert by_ident["EldenRing.exe"]["category"] == "gaming"
    assert by_ident["Blackbox"]["category"] == "coding"

    ent_id = db_conn.execute("SELECT id FROM subjects WHERE name = 'Elden Ring'").fetchone()[0]
    update_subject(db_conn, ent_id, name="ELDEN RING", category="media")
    updated = db_conn.execute("SELECT subject, category FROM v_events WHERE identifier = 'EldenRing.exe'").fetchone()
    assert updated["subject"] == "ELDEN RING"
    assert updated["category"] == "media"

    reassign_alias(db_conn, "EldenRing.exe", name="FromSoft Gaming", etype="game", category="gaming")
    reassigned = db_conn.execute("SELECT subject, category FROM v_events WHERE identifier = 'EldenRing.exe'").fetchone()
    assert reassigned["subject"] == "FromSoft Gaming"
    assert reassigned["category"] == "gaming"


def test_a_site_joining_an_email_sender_takes_the_sites_category(db_conn):
    db_conn.executemany(
        "INSERT INTO events (source, kind, start, end, identifier, metadata) VALUES (?, ?, ?, ?, ?, '{}')",
        [
            ("iphone_social", "email", "2026-07-01T14:00:00Z", "2026-07-01T14:00:00Z", "Twitch"),
            ("activitywatch", "window", "2026-07-01T15:00:00Z", "2026-07-01T17:00:00Z", "twitch.tv"),
        ],
    )
    resolve_unseen_identifiers(db_conn)

    class _TwitchLLM:
        def classify_identifier(self, identifier, sources, sample_titles, existing_subjects):
            return {"name": "twitch", "type": "site", "category": "media", "confidence": 0.9}

    resolve_unseen_identifiers(db_conn, _TwitchLLM())
    rows = db_conn.execute("SELECT DISTINCT subject, category FROM v_events").fetchall()
    assert [tuple(r) for r in rows] == [("Twitch", "media")]


def test_unresolved_executables_never_display_as_raw_file_names():
    assert display_name("SilverPalaceClient-Win64-Shipping.exe") == "Silver Palace Client"
    assert display_name("Stardew Valley.exe") == "Stardew Valley"
    assert display_name("GenshinImpact.exe") == "Genshin Impact"
    assert display_name("YouTube") == "YouTube"


def test_browser_windows_without_a_site_resolve_to_the_browser(db_conn):
    db_conn.execute(
        "INSERT INTO events (source, kind, start, end, identifier, metadata) VALUES ('activitywatch', 'window', '2026-07-01T15:00:00Z', '2026-07-01T15:10:00Z', 'zen.exe', '{}')"
    )
    resolve_unseen_identifiers(db_conn)
    row = db_conn.execute("SELECT subject, category FROM v_events").fetchone()
    assert (row["subject"], row["category"]) == ("Zen Browser", "browsing")


def _window(start, minutes, identifier, title):
    from datetime import timedelta

    return {
        "start": start,
        "end": start + timedelta(minutes=minutes),
        "kind": "window",
        "identifier": identifier,
        "metadata": {"title": title},
    }


def test_moving_an_identifier_rebuilds_past_activities_and_shows_in_subject_detail(db_conn, test_config):
    from datetime import timedelta

    from blackbox.activities import rebuild_day_activities
    from blackbox.subjects import ensure_subject, subject_detail, upsert_alias

    tz = test_config.tz
    s = datetime(2026, 7, 1, 15, 0, tzinfo=UTC)
    e = s + timedelta(hours=2)
    replace_window(
        db_conn,
        "activitywatch",
        s,
        e,
        [_window(s, 90, "mahjong-site", "Play Mahjong Online Free - American & Chinese Games")],
        [(s, e)],
        tz,
        4,
    )
    wrong = ensure_subject(db_conn, "American & Chinese Games", "game", "gaming")
    right = ensure_subject(db_conn, "Mahjong", "game", "gaming")
    upsert_alias(db_conn, "mahjong-site", wrong, proposed_by="llm", confidence=0.6)
    db_conn.execute("DELETE FROM stale_days")
    db_conn.commit()
    rebuild_day_activities(db_conn, "2026-07-01", tz, 4)
    assert db_conn.execute("SELECT main_subject_id FROM v_activities").fetchone()[0] == wrong

    detail = subject_detail(db_conn, wrong, "2026-07-01", "2026-07-01")
    assert [i["identifier"] for i in detail["identifiers"]] == ["mahjong-site"]
    assert detail["identifiers"][0]["range_secs"] == 5400
    assert detail["identifiers"][0]["titles"] == ["Play Mahjong Online Free - American & Chinese Games"]
    assert [(st["start_local"], st["end_local"], st["secs"], st["title"]) for st in detail["stretches"]] == [
        ("2026-07-01T10:00:00", "2026-07-01T11:30:00", 5400, "Play Mahjong Online Free - American & Chinese Games")
    ]
    assert detail["stretches"][0]["activity_id"] == db_conn.execute("SELECT id FROM activities").fetchone()[0]

    reassign_alias(db_conn, "mahjong-site", subject_id=right)
    stale = [r[0] for r in db_conn.execute("SELECT logical_day FROM stale_days")]
    assert stale == ["2026-07-01"]
    rebuild_day_activities(db_conn, "2026-07-01", tz, 4)
    assert db_conn.execute("SELECT main_subject_id FROM v_activities").fetchone()[0] == right
    assert subject_detail(db_conn, wrong, "2026-07-01", "2026-07-01")["stretches"] == []


def test_a_photo_place_never_joins_a_same_named_app_or_site(db_conn, test_config):
    with db_conn:
        upsert_alias(db_conn, "Home", ensure_subject(db_conn, "Cypress", "site", "browsing"), "llm")
    at = datetime(2026, 7, 1, 18, 0, tzinfo=UTC)
    photos = [
        {"start": at, "end": at, "kind": "photo", "identifier": f"place:{place}", "metadata": {}}
        for place in ("Home", "Cypress")
    ]
    replace_window(db_conn, "iphone_photos", at, at.replace(hour=19), photos, [], test_config.tz, 4)
    resolve_unseen_identifiers(db_conn, None)

    rows = db_conn.execute(
        "SELECT a.identifier, s.name, s.type FROM aliases a JOIN subjects s ON s.id = a.subject_id "
        "WHERE a.identifier LIKE 'place:%' ORDER BY a.identifier"
    ).fetchall()
    assert [tuple(r) for r in rows] == [("place:Cypress", "Cypress (place)", "place"), ("place:Home", "Home", "place")]
