from datetime import datetime
import logging
import re
import sqlite3

from ..tz import UTC
from .base import IngestResult
from .iphone_backup import from_apple_secs, open_backup_db, to_apple_secs

log = logging.getLogger(__name__)

_BUNDLE_NAMES = {
    "com.apple.MobileSMS": "Messages",
    "com.apple.mobilephone": "Phone",
    "com.apple.mobilemail": "Mail",
    "com.apple.facetime": "FaceTime",
}


def readable_app(bundle_id: str) -> str:
    return _BUNDLE_NAMES.get(bundle_id, bundle_id)


def _junction_cols(conn: sqlite3.Connection) -> tuple[str | None, str | None]:
    rows = conn.execute("PRAGMA table_info(Z_2INTERACTIONRECIPIENT)").fetchall()
    interactions_col = None
    recipients_col = None
    for row in rows:
        col = row[1].upper()
        if "INTERACTIONS" in col:
            interactions_col = row[1]
        elif "RECIPIENTS" in col:
            recipients_col = row[1]
    return interactions_col, recipients_col


def _is_self(name: str | None, self_phone: str) -> bool:
    if not name or not self_phone:
        return False
    digits = re.sub(r"\D", "", name)[-10:]
    return bool(digits and digits == self_phone)


class IPhoneSocialSource:
    name = "iphone_social"

    def __init__(self, backup, self_phone: str = "", backup_ts: datetime | None = None):
        self._backup = backup
        self._self_phone = re.sub(r"\D", "", self_phone)[-10:]
        self._backup_ts = backup_ts

    def ingest(self, start: datetime, end: datetime) -> IngestResult:
        if self._backup_ts is not None and self._backup_ts <= start:
            return IngestResult(events=[], coverage=[], error=False)

        eff_end = min(end, self._backup_ts) if self._backup_ts is not None else end
        if eff_end <= start:
            return IngestResult(events=[], coverage=[], error=False)

        apple_start = to_apple_secs(start)
        apple_end = to_apple_secs(eff_end)

        try:
            with open_backup_db(self._backup, "Library/CoreDuet/People/interactionC.db") as conn:
                if conn is None:
                    return IngestResult(events=[], coverage=[], error=False)
                interactions_col, recipients_col = _junction_cols(conn)
                if interactions_col and recipients_col:
                    rows = conn.execute(
                        f"""
                        SELECT
                            i.ZSTARTDATE,
                            i.ZBUNDLEID,
                            i.ZDIRECTION,
                            c1.ZDISPLAYNAME AS sender_name,
                            c2.ZDISPLAYNAME AS recipient_name
                        FROM ZINTERACTIONS i
                        LEFT JOIN ZCONTACTS c1 ON c1.Z_PK = i.ZSENDER
                        LEFT JOIN Z_2INTERACTIONRECIPIENT jr
                            ON jr.{interactions_col} = i.Z_PK
                        LEFT JOIN ZCONTACTS c2 ON c2.Z_PK = jr.{recipients_col}
                        WHERE i.ZSTARTDATE >= ? AND i.ZSTARTDATE < ?
                        """,
                        (apple_start, apple_end),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """
                        SELECT
                            i.ZSTARTDATE,
                            i.ZBUNDLEID,
                            i.ZDIRECTION,
                            c1.ZDISPLAYNAME AS sender_name,
                            NULL AS recipient_name
                        FROM ZINTERACTIONS i
                        LEFT JOIN ZCONTACTS c1 ON c1.Z_PK = i.ZSENDER
                        WHERE i.ZSTARTDATE >= ? AND i.ZSTARTDATE < ?
                        """,
                        (apple_start, apple_end),
                    ).fetchall()
        except Exception as exc:
            log.error("iphone_social error: %s", exc)
            return IngestResult(events=[], coverage=[], error=True)

        events: list[dict] = []
        for start_date, bundle_id, direction, sender_name, recipient_name in rows:
            ts = from_apple_secs(start_date).astimezone(UTC)
            app = readable_app(bundle_id or "")
            contacts = [
                n.strip()
                for n in (sender_name, recipient_name)
                if n and n.strip() and not _is_self(n, self._self_phone)
            ]
            identifier = contacts[0] if contacts else app
            events.append({
                "start": ts,
                "end": ts,
                "kind": "interaction",
                "identifier": identifier,
                "metadata": {
                    "app": app,
                    "bundle_id": bundle_id or "",
                    "direction": direction,
                    "sender": sender_name,
                    "recipient": recipient_name,
                    "contacts": sorted(set(contacts)),
                },
            })

        events.sort(key=lambda e: e["start"])
        return IngestResult(events=events, coverage=[(start, eff_end)], error=False)
