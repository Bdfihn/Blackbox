from contextlib import contextmanager
from datetime import datetime, timezone
import sqlite3
from unittest.mock import patch

import pytest

from blackbox.sources.iphone_backup import APPLE_EPOCH
from blackbox.sources.iphone_social import IPhoneSocialSource, split_group_sender
from blackbox.tz import UTC

_START = datetime(2024, 1, 15, 4, 0, tzinfo=UTC)
_END = datetime(2024, 1, 16, 4, 0, tzinfo=UTC)
_TS_APPLE = (datetime(2024, 1, 15, 14, 23, 0, tzinfo=timezone.utc) - APPLE_EPOCH).total_seconds()

_OLD_JUNCTION = ("Z_2INTERACTIONS", "Z_3RECIPIENTS")
_NEW_JUNCTION = ("Z_3INTERACTIONRECIPIENT", "Z_2RECIPIENTS")


def _make_db(junction, contacts, interactions, recipients):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE ZCONTACTS (Z_PK INTEGER PRIMARY KEY, ZDISPLAYNAME TEXT)")
    conn.execute(
        "CREATE TABLE ZINTERACTIONS (Z_PK INTEGER PRIMARY KEY, ZSTARTDATE REAL, ZBUNDLEID TEXT, ZDIRECTION INTEGER, ZSENDER INTEGER, ZGROUPNAME TEXT)"
    )
    conn.execute(f"CREATE TABLE Z_2INTERACTIONRECIPIENT ({junction[0]} INTEGER, {junction[1]} INTEGER)")
    conn.executemany("INSERT INTO ZCONTACTS VALUES (?, ?)", contacts)
    conn.executemany("INSERT INTO ZINTERACTIONS VALUES (?, ?, ?, ?, ?, ?)", [(pk, _TS_APPLE, *rest) for pk, *rest in interactions])
    conn.executemany("INSERT INTO Z_2INTERACTIONRECIPIENT VALUES (?, ?)", recipients)
    conn.commit()
    return conn


def _ingest(conn):
    @contextmanager
    def _mock_db(*args, **kwargs):
        yield conn

    src = IPhoneSocialSource(None, self_phone="555-123-4567", backup_ts=_END)
    with patch("blackbox.sources.iphone_social.open_backup_db", side_effect=_mock_db):
        return src.ingest(_START, _END)


@pytest.mark.parametrize("junction", [_OLD_JUNCTION, _NEW_JUNCTION])
def test_messages_are_attributed_to_the_other_person_never_to_self(junction):
    conn = _make_db(
        junction,
        contacts=[(1, "+15551234567"), (2, "Me Myself"), (3, "Alice")],
        interactions=[
            (1, "com.apple.MobileSMS", 1, 2, None),
            (2, "com.apple.MobileSMS", 0, 3, None),
            (3, "com.apple.MobileSMS", 1, 1, None),
        ],
        recipients=[(1, 3), (3, 3)],
    )
    res = _ingest(conn)
    assert not res.error
    assert [e["identifier"] for e in res.events] == ["Alice", "Alice", "Alice"]
    assert [e["metadata"]["direction"] for e in res.events] == ["out", "in", "out"]
    assert all(e["kind"] == "message" and e["start"] == e["end"] for e in res.events)


def test_group_message_is_one_conversation_not_one_per_recipient():
    conn = _make_db(
        _NEW_JUNCTION,
        contacts=[(1, "+15551234567"), (2, "Bob"), (3, "alice")],
        interactions=[(1, "com.apple.MobileSMS", 1, 1, None)],
        recipients=[(1, 2), (1, 3)],
    )
    res = _ingest(conn)
    assert len(res.events) == 1
    assert res.events[0]["identifier"] == "alice, Bob"


def test_discord_group_is_the_same_conversation_whatever_the_member_order():
    assert split_group_sender("nayr (Bdfihn, snow, nayr)") == ("nayr", "Bdfihn, nayr, snow")
    assert split_group_sender("snow (nayr, Bdfihn, snow)") == ("snow", "Bdfihn, nayr, snow")
    assert split_group_sender("ExpoSeed (#general, The Crossover Episode)") == ("ExpoSeed", "The Crossover Episode #general")
    assert split_group_sender("nonfunctioning") == ("nonfunctioning", None)


def test_email_is_its_own_kind_and_keeps_the_subject_line():
    conn = _make_db(
        _NEW_JUNCTION,
        contacts=[(1, "Robinhood")],
        interactions=[(1, "com.google.Gmail", 0, 1, "Changes to your margin interest")],
        recipients=[],
    )
    res = _ingest(conn)
    assert res.events[0]["kind"] == "email"
    assert res.events[0]["identifier"] == "Robinhood"
    assert res.events[0]["metadata"]["subject_line"] == "Changes to your margin interest"
