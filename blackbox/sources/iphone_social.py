from datetime import datetime
import logging
import re
import sqlite3

from ..tz import UTC
from .base import IngestResult
from .iphone_backup import from_apple_secs, open_backup_db, to_apple_secs

log = logging.getLogger(__name__)

_BUNDLES = {
    "com.apple.MobileSMS": ("Messages", "message"),
    "com.hammerandchisel.discord": ("Discord", "message"),
    "com.tencent.xin": ("WeChat", "message"),
    "net.whatsapp.WhatsApp": ("WhatsApp", "message"),
    "ph.telegra.Telegraph": ("Telegram", "message"),
    "com.apple.mobilephone": ("Phone", "call"),
    "com.apple.InCallService": ("Phone", "call"),
    "com.apple.facetime": ("FaceTime", "call"),
    "com.apple.mobilemail": ("Mail", "email"),
    "com.google.Gmail": ("Gmail", "email"),
}
_ISOLATES_RE = re.compile("[\u2066-\u2069]")
_GROUP_SENDER_RE = re.compile(r"^(.*?) \((.+)\)$")
_SEP = "\x1f"


def _clean(name: str | None) -> str:
    return _ISOLATES_RE.sub("", name or "").strip()


def split_group_sender(display: str) -> tuple[str, str | None]:
    m = _GROUP_SENDER_RE.match(display)
    if not m:
        return display, None
    person, inner = m.group(1).strip(), m.group(2)
    parts = [p.strip() for p in inner.split(",") if p.strip()]
    if parts and parts[0].startswith("#"):
        return person, " ".join(parts[1:] + parts[:1])
    return person, ", ".join(sorted(parts, key=str.lower))


def _junction_cols(conn: sqlite3.Connection) -> tuple[str | None, str | None]:
    interactions_col = None
    recipients_col = None
    for row in conn.execute("PRAGMA table_info(Z_2INTERACTIONRECIPIENT)").fetchall():
        col = row[1].upper()
        if "INTERACTION" in col:
            interactions_col = row[1]
        elif "RECIPIENT" in col:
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

    def _query(self, conn: sqlite3.Connection, apple_start: float, apple_end: float) -> list[tuple]:
        interaction_cols = {r[1].upper() for r in conn.execute("PRAGMA table_info(ZINTERACTIONS)").fetchall()}
        group_name = "i.ZGROUPNAME" if "ZGROUPNAME" in interaction_cols else "NULL"
        interactions_col, recipients_col = _junction_cols(conn)
        if interactions_col and recipients_col:
            recipients_join = f"""
                LEFT JOIN Z_2INTERACTIONRECIPIENT jr ON jr.{interactions_col} = i.Z_PK
                LEFT JOIN ZCONTACTS c2 ON c2.Z_PK = jr.{recipients_col}
            """
            recipients = f"group_concat(c2.ZDISPLAYNAME, '{_SEP}')"
        else:
            recipients_join = ""
            recipients = "NULL"
        return conn.execute(
            f"""
            SELECT i.ZSTARTDATE, i.ZBUNDLEID, i.ZDIRECTION, c1.ZDISPLAYNAME, {recipients}, {group_name}
            FROM ZINTERACTIONS i
            LEFT JOIN ZCONTACTS c1 ON c1.Z_PK = i.ZSENDER
            {recipients_join}
            WHERE i.ZSTARTDATE >= ? AND i.ZSTARTDATE < ?
            GROUP BY i.Z_PK
            """,
            (apple_start, apple_end),
        ).fetchall()

    def ingest(self, start: datetime, end: datetime) -> IngestResult:
        if self._backup_ts is not None and self._backup_ts <= start:
            return IngestResult(events=[], coverage=[], error=False)

        eff_end = min(end, self._backup_ts) if self._backup_ts is not None else end
        if eff_end <= start:
            return IngestResult(events=[], coverage=[], error=False)

        try:
            with open_backup_db(self._backup, "Library/CoreDuet/People/interactionC.db") as conn:
                if conn is None:
                    return IngestResult(events=[], coverage=[], error=False)
                rows = self._query(conn, to_apple_secs(start), to_apple_secs(eff_end))
        except Exception as exc:
            log.error("iphone_social error: %s", exc)
            return IngestResult(events=[], coverage=[], error=True)

        events: list[dict] = []
        for start_date, bundle_id, direction, sender_raw, recipients_raw, group_raw in rows:
            bundle_id = bundle_id or ""
            app, kind = _BUNDLES.get(bundle_id, (bundle_id, "message"))
            outgoing = direction == 1
            sender = _clean(sender_raw)
            recipients = [_clean(r) for r in (recipients_raw or "").split(_SEP) if _clean(r)]
            others = recipients if outgoing else [sender]
            others = [n for n in others if n and not _is_self(n, self._self_phone)]

            person = others[0] if len(others) == 1 else None
            conversation = None
            if bundle_id == "com.hammerandchisel.discord" and sender:
                person, conversation = split_group_sender(sender)
            elif len(others) > 1:
                conversation = ", ".join(sorted(others, key=str.lower))

            identifier = conversation or person or app
            metadata = {
                "app": app,
                "bundle_id": bundle_id,
                "direction": "out" if outgoing else "in",
                "person": person,
                "contacts": sorted(set(others)),
            }
            if kind == "email" and group_raw:
                metadata["subject_line"] = _clean(group_raw)
            events.append({
                "start": from_apple_secs(start_date).astimezone(UTC),
                "end": from_apple_secs(start_date).astimezone(UTC),
                "kind": kind,
                "identifier": identifier,
                "metadata": metadata,
                "fts_text": metadata.get("subject_line", ""),
            })

        events.sort(key=lambda e: e["start"])
        return IngestResult(events=events, coverage=[(start, eff_end)], error=False)
