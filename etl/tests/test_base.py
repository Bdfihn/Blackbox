from datetime import datetime
import os

from sources.base import Chunk, _compact_transcript, floor_dt, fmt_duration
from sources.iphone_backup import find_backup


def test_floor_dt_15min():
    ts = datetime(2024, 1, 15, 9, 47, 33)
    assert floor_dt(ts, 15) == datetime(2024, 1, 15, 9, 45, 0)


def test_floor_dt_60min():
    ts = datetime(2024, 1, 15, 9, 47, 33)
    assert floor_dt(ts, 60) == datetime(2024, 1, 15, 9, 0, 0)


def test_chunk_metadata_defaults_to_empty_dict():
    c = Chunk(window_start="2024-01-15T14:00:00", text="hello", source="test")
    assert c.metadata == {}


def test_chunk_metadata_accepts_arbitrary_keys():
    c = Chunk(
        window_start="2024-01-15T14:00:00",
        text="hello",
        source="test",
        metadata={"lat": 40.7128, "lon": -74.006},
    )
    assert c.metadata["lat"] == 40.7128
    assert c.metadata["lon"] == -74.006


def test_fmt_duration_minutes_only():
    assert fmt_duration(600) == "10m"


def test_fmt_duration_hours_only():
    assert fmt_duration(7200) == "2h"


def test_fmt_duration_hours_and_minutes():
    assert fmt_duration(5400) == "1h 30m"


def test_fmt_duration_zero():
    assert fmt_duration(0) == "0m"


def test_compact_transcript_preserves_head_and_tail():
    head = "HEAD " * 5000
    tail = "TAIL " * 5000
    long_text = head + ("MIDDLE " * 5000) + tail
    compacted = _compact_transcript(long_text, max_chars=2000)
    assert len(compacted) <= 2000
    assert compacted.startswith("HEAD")
    assert compacted.endswith("TAIL ")


def test_find_backup_picks_newest_manifest(monkeypatch, tmp_path):
    dir1 = tmp_path / "b1"
    dir2 = tmp_path / "b2"
    old_udid = dir1 / "old-udid"
    new_udid = dir2 / "new-udid"
    old_udid.mkdir(parents=True)
    new_udid.mkdir(parents=True)
    old_manifest = old_udid / "Manifest.db"
    new_manifest = new_udid / "Manifest.db"
    old_manifest.write_text("old")
    new_manifest.write_text("new")
    os.utime(old_manifest, (1000, 1000))
    os.utime(new_manifest, (2000, 2000))

    monkeypatch.setenv("IPHONE_BACKUP_PATH", str(dir1))
    monkeypatch.setenv("IPHONE_BACKUP_PATH2", str(dir2))
    assert find_backup() == (str(dir2), "new-udid")
