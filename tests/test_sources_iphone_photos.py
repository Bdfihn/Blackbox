from datetime import datetime, timedelta
import os
import shutil
import sqlite3

from blackbox.db import connect_rw, init_db
from blackbox.pipeline import Pipeline
from blackbox.sources.iphone_backup import to_apple_secs
from blackbox.sources.iphone_photos import IPhonePhotosSource
from blackbox.tz import UTC

T = datetime(2026, 7, 1, 18, 0, tzinfo=UTC)
CAMERA_ID = "11111111-1111-1111-1111-111111111111"
SECOND_ID = "22222222-2222-2222-2222-222222222222"


class _Backup:
    def __init__(self, root):
        self.root = root

    def getFileDecryptedCopy(self, relativePath, targetFolder):
        src = os.path.join(self.root, relativePath)
        if not os.path.exists(src):
            return None
        dst = os.path.join(targetFolder, os.path.basename(relativePath))
        shutil.copy(src, dst)
        return {"decryptedFilePath": dst}


def _library(root, assets):
    db_path = os.path.join(root, "Media/PhotoData/Photos.sqlite")
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    if os.path.exists(db_path):
        os.remove(db_path)
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE ZASSET (Z_PK INTEGER PRIMARY KEY, ZUUID TEXT, ZDATECREATED REAL, ZDIRECTORY TEXT, ZFILENAME TEXT, "
        "ZKIND INTEGER, ZTRASHEDSTATE INTEGER, ZHIDDEN INTEGER, ZMOMENT INTEGER)"
    )
    conn.execute("CREATE TABLE ZADDITIONALASSETATTRIBUTES (ZASSET INTEGER, ZIMPORTEDBYBUNDLEIDENTIFIER TEXT)")
    conn.execute("CREATE TABLE ZMOMENT (Z_PK INTEGER PRIMARY KEY, ZTITLE TEXT)")
    conn.execute("INSERT INTO ZMOMENT VALUES (1, 'Space\u00a0Center Houston')")
    for pk, (uuid, at, bundle, trashed, hidden) in enumerate(assets, start=1):
        filename = f"IMG_{pk:04d}.JPG"
        conn.execute(
            "INSERT INTO ZASSET VALUES (?, ?, ?, 'DCIM/100APPLE', ?, 0, ?, ?, 1)",
            (pk, uuid, to_apple_secs(at), filename, trashed, hidden),
        )
        conn.execute("INSERT INTO ZADDITIONALASSETATTRIBUTES VALUES (?, ?)", (pk, bundle))
        thumb = os.path.join(root, f"Media/PhotoData/Thumbnails/V2/DCIM/100APPLE/{filename}/5005.JPG")
        os.makedirs(os.path.dirname(thumb), exist_ok=True)
        with open(thumb, "wb") as f:
            f.write(b"\xff\xd8jpeg")
    conn.commit()
    conn.close()


def test_only_photos_taken_with_the_camera_become_events_with_a_place_and_thumbnail(tmp_path):
    root = str(tmp_path / "backup")
    _library(root, [
        (CAMERA_ID, T, "com.apple.camera", 0, 0),
        ("33333333-3333-3333-3333-333333333333", T, "com.apple.springboard", 0, 0),
        ("44444444-4444-4444-4444-444444444444", T, "com.apple.MobileSMS", 0, 0),
        ("55555555-5555-5555-5555-555555555555", T, "com.apple.camera", 1, 0),
        ("66666666-6666-6666-6666-666666666666", T, "com.apple.camera", 0, 1),
    ])
    thumbs = tmp_path / "photos"
    res = IPhonePhotosSource(_Backup(root), thumbs, backup_ts=T + timedelta(days=1)).ingest(T - timedelta(days=1), T + timedelta(days=2))

    assert not res.error
    assert [(e["kind"], e["identifier"], e["start"], e["end"], e["metadata"]["photo_id"]) for e in res.events] == [
        ("photo", "place:Space Center Houston", T, T, CAMERA_ID),
    ]
    assert res.coverage == [(T - timedelta(days=1), T + timedelta(days=1))]
    assert sorted(p.name for p in thumbs.iterdir()) == [f"{CAMERA_ID}.jpg"]


def test_a_photo_deleted_on_the_phone_disappears_with_its_thumbnail(tmp_path, test_config):
    conn = connect_rw(test_config.db_path)
    init_db(conn, test_config.tz, 4)
    conn.close()
    root = str(tmp_path / "backup")
    pipeline = Pipeline(test_config, llm=None)
    window = (T - timedelta(days=1), T + timedelta(days=1))

    _library(root, [(CAMERA_ID, T, "com.apple.camera", 0, 0), (SECOND_ID, T + timedelta(hours=1), "com.apple.camera", 0, 0)])
    pipeline.ingest_window(IPhonePhotosSource(_Backup(root), test_config.photos_dir, backup_ts=window[1]), *window)
    _library(root, [(SECOND_ID, T + timedelta(hours=1), "com.apple.camera", 0, 0)])
    pipeline.ingest_window(IPhonePhotosSource(_Backup(root), test_config.photos_dir, backup_ts=window[1]), *window)

    conn = connect_rw(test_config.db_path)
    ids = [r[0] for r in conn.execute("SELECT json_extract(metadata, '$.photo_id') FROM events WHERE kind = 'photo'")]
    conn.close()
    assert ids == [SECOND_ID]
    assert sorted(p.name for p in test_config.photos_dir.iterdir()) == [f"{SECOND_ID}.jpg"]
