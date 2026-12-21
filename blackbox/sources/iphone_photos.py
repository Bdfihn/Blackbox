from datetime import datetime
import logging
import os
from pathlib import Path
import re
import shutil
import tempfile

from .base import IngestResult
from .iphone_backup import from_apple_secs, open_backup_db, to_apple_secs

log = logging.getLogger(__name__)

CAMERA_BUNDLES = ("com.apple.camera", "com.apple.camera.CameraMessagesApp")
THUMB_NAME = "5005.JPG"
PLACE_PREFIX = "place:"
_UUID_RE = re.compile(r"^[0-9A-F-]{36}$")

_PHOTOS_SQL = f"""
    SELECT a.ZUUID, a.ZDATECREATED, a.ZDIRECTORY, a.ZFILENAME, a.ZKIND, m.ZTITLE
    FROM ZASSET a
    JOIN ZADDITIONALASSETATTRIBUTES aa ON aa.ZASSET = a.Z_PK
    LEFT JOIN ZMOMENT m ON m.Z_PK = a.ZMOMENT
    WHERE a.ZTRASHEDSTATE = 0 AND a.ZHIDDEN = 0
      AND aa.ZIMPORTEDBYBUNDLEIDENTIFIER IN ({", ".join("?" * len(CAMERA_BUNDLES))})
      AND a.ZDATECREATED >= ? AND a.ZDATECREATED < ?
    ORDER BY a.ZDATECREATED
"""


def valid_photo_id(photo_id: str) -> bool:
    return bool(_UUID_RE.match(photo_id))


def prune_thumbnails(thumbs_dir: Path, keep: set[str]) -> int:
    if not thumbs_dir.is_dir():
        return 0
    removed = 0
    for path in thumbs_dir.glob("*.jpg"):
        if path.stem not in keep:
            path.unlink(missing_ok=True)
            removed += 1
    return removed


class IPhonePhotosSource:
    name = "iphone_photos"
    refresh_from_start = True

    def __init__(self, backup, thumbs_dir: Path, backup_ts: datetime | None = None):
        self._backup = backup
        self._thumbs_dir = thumbs_dir
        self._backup_ts = backup_ts

    def ingest(self, start: datetime, end: datetime) -> IngestResult:
        eff_end = min(end, self._backup_ts) if self._backup_ts is not None else end
        if eff_end <= start:
            return IngestResult()
        try:
            with open_backup_db(self._backup, "Media/PhotoData/Photos.sqlite") as conn:
                if conn is None:
                    return IngestResult(error=True)
                rows = conn.execute(_PHOTOS_SQL, (*CAMERA_BUNDLES, to_apple_secs(start), to_apple_secs(eff_end))).fetchall()
        except Exception as exc:
            log.error("iphone_photos error: %s", exc)
            return IngestResult(error=True)

        self._thumbs_dir.mkdir(parents=True, exist_ok=True)
        events = []
        for photo_id, created, directory, filename, kind, place in rows:
            if not photo_id or not valid_photo_id(photo_id):
                continue
            self._save_thumbnail(photo_id, directory, filename)
            at = from_apple_secs(created)
            place = " ".join((place or "").split())
            events.append({
                "start": at,
                "end": at,
                "kind": "photo",
                "identifier": f"{PLACE_PREFIX}{place}" if place else "",
                "metadata": {"photo_id": photo_id, "place": place, "video": kind == 1},
            })
        return IngestResult(events=events, coverage=[(start, eff_end)])

    def _save_thumbnail(self, photo_id: str, directory: str, filename: str) -> None:
        target = self._thumbs_dir / f"{photo_id}.jpg"
        if target.exists():
            return
        tmpdir = tempfile.mkdtemp()
        try:
            result = self._backup.getFileDecryptedCopy(
                relativePath=f"Media/PhotoData/Thumbnails/V2/{directory}/{filename}/{THUMB_NAME}", targetFolder=tmpdir
            )
            path = result and result.get("decryptedFilePath")
            if path and os.path.exists(path):
                shutil.move(path, target)
        except Exception as exc:
            log.warning("thumbnail for %s failed: %s", photo_id, exc)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
