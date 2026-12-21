from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import os
import shutil
import sqlite3
import tempfile
import weakref

APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=timezone.utc)


def from_apple_secs(apple_secs: float) -> datetime:
    return APPLE_EPOCH + timedelta(seconds=apple_secs)


def to_apple_secs(dt: datetime) -> float:
    return (dt.astimezone(timezone.utc) - APPLE_EPOCH).total_seconds()


def find_backup(backup_paths: tuple[str, ...] | list[str]) -> tuple[str, str, datetime] | None:
    candidates: list[tuple[float, str, str]] = []
    for path in backup_paths:
        if not path or not os.path.isdir(path):
            continue
        try:
            for entry in os.scandir(path):
                manifest = os.path.join(entry.path, "Manifest.db")
                if entry.is_dir() and os.path.exists(manifest):
                    candidates.append((os.path.getmtime(manifest), path, entry.name))
        except OSError:
            continue
    if not candidates:
        return None
    mtime, best_root, best_udid = max(candidates, key=lambda c: c[0])
    return best_root, best_udid, datetime.fromtimestamp(mtime, tz=timezone.utc)


def open_backup(udid: str, password: str, backuproot: str):
    from iOSbackup import iOSbackup

    backup = iOSbackup(udid=udid, cleartextpassword=password, backuproot=backuproot)
    manifest = getattr(backup, "manifestDB", None)
    if manifest:
        weakref.finalize(backup, _remove_sqlite_side_files, manifest)
    return backup


def _remove_sqlite_side_files(db_path: str) -> None:
    for suffix in ("-wal", "-shm", "-journal"):
        try:
            os.remove(db_path + suffix)
        except OSError:
            pass


@contextmanager
def open_backup_db(backup, relative_path: str):
    tmpdir = tempfile.mkdtemp()
    try:
        result = backup.getFileDecryptedCopy(relativePath=relative_path, targetFolder=tmpdir)
        if not result:
            yield None
            return
        db_path = result.get("decryptedFilePath") or os.path.join(tmpdir, os.path.basename(relative_path))
        conn = sqlite3.connect(db_path)
        try:
            yield conn
        finally:
            conn.close()
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
