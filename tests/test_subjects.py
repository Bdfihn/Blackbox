from datetime import datetime

from blackbox.db import display_name, replace_window
from blackbox.subjects import reassign_alias, resolve_unseen_identifiers, update_subject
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
