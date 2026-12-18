from datetime import datetime, timedelta

import pytest

from blackbox.db import display_name, replace_window
from blackbox.pipeline import Pipeline
from blackbox.subjects import (
    ensure_subject,
    merge_subject,
    reassign_alias,
    resolve_unseen_identifiers,
    subject_detail,
    update_subject,
    upsert_alias,
)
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


def _two_launchers(db_conn, test_config):
    t0 = datetime(2026, 7, 1, 15, 0, tzinfo=UTC)
    with db_conn:
        game = ensure_subject(db_conn, "League of Legends", "game", "gaming")
        client = ensure_subject(db_conn, "League Client", "app", "gaming")
        chat = ensure_subject(db_conn, "Discord", "app", "communication")
        upsert_alias(db_conn, "League of Legends.exe", game, "llm")
        upsert_alias(db_conn, "LeagueClientUx.exe", client, "llm")
        upsert_alias(db_conn, "Discord.exe", chat, "rule")
    events = [
        ("LeagueClientUx.exe", 0, 30),
        ("League of Legends.exe", 30, 70),
        ("Discord.exe", 70, 73),
        ("LeagueClientUx.exe", 73, 110),
    ]
    replace_window(
        db_conn, "activitywatch", t0, t0 + timedelta(hours=3),
        [{"start": t0 + timedelta(minutes=a), "end": t0 + timedelta(minutes=b), "kind": "window", "identifier": i, "metadata": {}} for i, a, b in events],
        [(t0, t0 + timedelta(hours=3))], test_config.tz, 4,
    )
    return game, client, chat


def test_merging_subjects_rebuilds_past_activities_under_the_survivor(db_conn, test_config):
    game, client, _ = _two_launchers(db_conn, test_config)
    pipeline = Pipeline(test_config, llm=None)
    pipeline.build_stale()
    assert db_conn.execute("SELECT main_subject FROM v_activities").fetchone()["main_subject"] == "League Client"

    merge_subject(db_conn, client, game)
    pipeline.build_stale()

    rows = db_conn.execute("SELECT main_subject, side_subjects FROM v_activities").fetchall()
    assert [r["main_subject"] for r in rows] == ["League of Legends"]
    assert "League" not in rows[0]["side_subjects"]
    assert db_conn.execute("SELECT COUNT(*) FROM subjects WHERE id = ?", (client,)).fetchone()[0] == 0
    assert db_conn.execute("SELECT COUNT(*) FROM stale_days").fetchone()[0] == 0


def test_subject_detail_counts_side_appearances_and_time_of_day(db_conn, test_config):
    game, _, chat = _two_launchers(db_conn, test_config)
    Pipeline(test_config, llm=None).build_stale()

    detail = subject_detail(db_conn, chat, "2026-07-01", "2026-07-01")

    assert [a["role"] for a in detail["activities"]] == ["side"]
    assert sum(detail["hours"]) == pytest.approx(sum(d["secs"] for d in detail["days"])) == 180
    assert detail["hours"][11] == 180
    assert detail["first_seen"].startswith("2026-07-01T11:10")
