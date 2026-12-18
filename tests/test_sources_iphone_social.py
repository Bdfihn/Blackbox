from contextlib import contextmanager
from datetime import datetime, timezone
import sqlite3
from unittest.mock import patch

from blackbox.sources.iphone_backup import APPLE_EPOCH
from blackbox.sources.iphone_social import IPhoneSocialSource
from blackbox.tz import UTC

_START = datetime(2024, 1, 15, 4, 0, tzinfo=UTC)
_END = datetime(2024, 1, 16, 4, 0, tzinfo=UTC)
_TS_APPLE = (datetime(2024, 1, 15, 14, 23, 0, tzinfo=timezone.utc) - APPLE_EPOCH).total_seconds()


def _make_db():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE ZCONTACTS (Z_PK INTEGER PRIMARY KEY, ZDISPLAYNAME TEXT)")
    conn.execute(
        "CREATE TABLE ZINTERACTIONS (Z_PK INTEGER PRIMARY KEY, ZSTARTDATE REAL, ZBUNDLEID TEXT, ZDIRECTION INTEGER, ZSENDER INTEGER)"
    )
    conn.execute("CREATE TABLE Z_2INTERACTIONRECIPIENT (Z_2INTERACTIONS INTEGER, Z_3RECIPIENTS INTEGER)")
    conn.execute("INSERT INTO ZCONTACTS VALUES (1, '+15551234567')")
    conn.execute("INSERT INTO ZCONTACTS VALUES (2, 'Alice')")
    conn.execute("INSERT INTO ZINTERACTIONS VALUES (1, ?, 'com.apple.MobileSMS', 1, 1)", (_TS_APPLE,))
    conn.execute("INSERT INTO Z_2INTERACTIONRECIPIENT VALUES (1, 2)")
    conn.commit()
    return conn


@contextmanager
def _mock_db(conn):
    yield conn


def test_social_source_filters_self_phone_and_emits_point_events():
    conn = _make_db()
    src = IPhoneSocialSource(None, self_phone="555-123-4567", backup_ts=_END)
    with patch("blackbox.sources.iphone_social.open_backup_db", side_effect=lambda *a, **kw: _mock_db(conn)):
        res = src.ingest(_START, _END)

    assert not res.error
    assert len(res.events) == 1
    ev = res.events[0]
    assert ev["start"] == ev["end"]
    assert ev["identifier"] == "Alice"
    assert ev["metadata"]["contacts"] == ["Alice"]
    assert ev["metadata"]["app"] == "Messages"
