from datetime import datetime, timedelta
import json
import re
import sqlite3
from zoneinfo import ZoneInfo

from .db import replace_window
from .subjects import ensure_subject, upsert_alias
from .tz import format_utc, logical_day_for_dt, parse_utc, sleep_day_for_dt

GAP_MIN_SECS = 3600.0
GAP_LOOKBACK = timedelta(hours=48)
LATE_EVIDENCE_LOOKBACK = timedelta(days=7)
GUESS_ROUND_SECS = 300
ANSWER_KINDS = ("note", "note_skipped")
DEFAULT_MINUTES = 30
ACTIVITY_SUBJECTS = (
    ("Driving", "offline", "any travel: car, transit, walking somewhere"),
    ("Eating", "offline", "meals, eating out, takeout"),
    ("Cooking", "offline", "making food"),
    ("Chores", "offline", "cleaning, laundry, repairs, helping family or friends with tasks"),
    ("Errands", "offline", "shopping, groceries, pickups, non-medical appointments"),
    ("Socializing", "offline", "hanging out, parties, events, potlucks, conventions"),
    ("Personal care", "offline", "showering, getting ready"),
    ("Resting", "offline", "naps, lounging"),
    ("Exercise", "health", "gym, sports, walks for exercise"),
    ("Medical", "health", "doctor, dentist, therapy"),
    ("Work", "productivity", "job, school, studying"),
    ("Watching", "media", "TV and movies away from the PC"),
)
_CLOCK_RE = re.compile(r"(\d{1,2})(?::(\d{2}))?\s*(?:([ap])\.?m?\.?(?![a-z]))?", re.IGNORECASE)


def _local(dt: datetime, tz: ZoneInfo) -> str:
    return dt.astimezone(tz).strftime("%Y-%m-%dT%H:%M:%S")


def open_gaps(conn: sqlite3.Connection, tz: ZoneInfo, boundary_hour: int, now: datetime) -> list[dict]:
    since = now - GAP_LOOKBACK
    late_since = now - LATE_EVIDENCE_LOOKBACK
    first_draft = conn.execute("SELECT MIN(start) AS at FROM events WHERE source = 'note' AND kind = 'note_draft'").fetchone()["at"]
    scan_from = min(late_since, parse_utc(first_draft) if first_draft else late_since) - timedelta(days=1)
    rows = conn.execute(
        "SELECT start, end, category FROM activities WHERE end > ? ORDER BY start",
        (format_utc(scan_from - timedelta(days=6)),),
    ).fetchall()
    notes = conn.execute(
        "SELECT start, end, kind, metadata FROM v_events WHERE source = 'note' AND end > ?",
        (format_utc(scan_from),),
    ).fetchall()
    photos = photos_between(conn, scan_from, now, tz)
    answered = [(parse_utc(r["start"]), parse_utc(r["end"])) for r in notes if r["kind"] in ANSWER_KINDS]
    drafts = [r for r in notes if r["kind"] == "note_draft"]
    gaps: list[dict] = []
    prev_end: datetime | None = None
    woke = False
    for r in rows:
        start, end = parse_utc(r["start"]), parse_utc(r["end"])
        if prev_end is not None and (start - prev_end).total_seconds() >= GAP_MIN_SECS:
            day = logical_day_for_dt(start, tz, boundary_hour)
            one_day = logical_day_for_dt(prev_end, tz, boundary_hour) == day or (woke and sleep_day_for_dt(prev_end, tz) == day)
            inside = [p for p in photos if prev_end <= p["at"] < start]
            draft = next(
                (d for d in drafts if parse_utc(d["start"]) < start and parse_utc(d["end"]) > prev_end),
                None,
            )
            recent = draft is not None or start >= (late_since if woke or inside else since)
            if one_day and recent and not any(s < start and e > prev_end for s, e in answered):
                gaps.append({
                    "start": format_utc(prev_end),
                    "end": format_utc(start),
                    "start_local": _local(prev_end, tz),
                    "end_local": _local(start, tz),
                    "text": _meta(draft).get("text", "") if draft else "",
                    "photos": [photo_ref(p) for p in inside],
                })
        if prev_end is None or end > prev_end:
            prev_end, woke = end, r["category"] == "sleep"
    return gaps


def photos_between(conn: sqlite3.Connection, start: datetime, end: datetime, tz: ZoneInfo) -> list[dict]:
    rows = conn.execute(
        "SELECT start, metadata FROM events WHERE source = 'iphone_photos' AND kind = 'photo' AND start >= ? AND start < ? ORDER BY start",
        (format_utc(start), format_utc(end)),
    ).fetchall()
    out = []
    for r in rows:
        meta = _meta(r)
        at = parse_utc(r["start"])
        out.append({"id": meta.get("photo_id", ""), "at": at, "time_local": _local(at, tz), "place": meta.get("place", "")})
    return [p for p in out if p["id"]]


def photo_ref(photo: dict) -> dict:
    return {k: photo[k] for k in ("id", "time_local", "place")}


def _meta(row) -> dict:
    try:
        return json.loads(row["metadata"] or "{}")
    except json.JSONDecodeError:
        return {}


def resolve_clock(raw: str, start: datetime, end: datetime, tz: ZoneInfo, twenty_four: bool = False) -> datetime | None:
    match = _CLOCK_RE.search(raw or "")
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2) or 0)
    meridiem = (match.group(3) or "").lower()
    if hour > 23 or minute > 59:
        return None
    if twenty_four:
        hours = [hour]
    elif meridiem and hour <= 12:
        hours = [hour % 12 + (12 if meridiem == "p" else 0)]
    elif hour <= 12:
        hours = [hour % 12, hour % 12 + 12]
    else:
        hours = [hour]
    local_start = start.astimezone(tz)
    for day_offset in (0, 1):
        day = local_start.date() + timedelta(days=day_offset)
        for h in hours:
            candidate = datetime(day.year, day.month, day.day, h, minute, tzinfo=tz).astimezone(start.tzinfo)
            if start <= candidate <= end:
                return candidate
    return None


def place_segments(segments: list[dict], start: datetime, end: datetime, tz: ZoneInfo) -> list[dict]:
    if not segments:
        return []
    pins: list[datetime | None] = [start] + [None] * (len(segments) - 1) + [end]
    last = start
    for i, seg in enumerate(segments[1:], start=1):
        pinned = resolve_clock(seg.get("time", ""), start, end, tz)
        if pinned and last < pinned and (pinned - start).total_seconds() >= 60 and (end - pinned).total_seconds() >= 60:
            pins[i] = pinned
            last = pinned
    weights = [max(5, int(seg.get("minutes") or DEFAULT_MINUTES)) for seg in segments]
    i = 0
    while i < len(pins) - 1:
        j = i + 1
        while pins[j] is None:
            j += 1
        span, total = pins[j] - pins[i], sum(weights[i:j])
        for k in range(i + 1, j):
            guess = pins[i] + span * (sum(weights[i:k]) / total)
            rounded = round(guess.timestamp() / GUESS_ROUND_SECS) * GUESS_ROUND_SECS
            pins[k] = min(max(datetime.fromtimestamp(rounded, tz=start.tzinfo), pins[k - 1]), pins[j])
        i = j
    return [
        {**seg, "start": format_utc(pins[i]), "end": format_utc(pins[i + 1]), "time": pins[i].astimezone(tz).strftime("%H:%M")}
        for i, seg in enumerate(segments)
    ]


def save_answer(
    conn: sqlite3.Connection,
    start: datetime,
    end: datetime,
    text: str,
    segments: list[dict],
    tz: ZoneInfo,
    boundary_hour: int,
) -> None:
    events = []
    if not segments:
        events.append({"start": start, "end": end, "kind": "note_skipped", "identifier": "", "metadata": {}})
    with conn:
        for seg in segments:
            if conn.execute("SELECT 1 FROM aliases WHERE identifier = ?", (seg["subject"],)).fetchone():
                continue
            row = conn.execute("SELECT id FROM subjects WHERE name = ?", (seg["subject"],)).fetchone()
            if not row:
                raise ValueError(f"{seg['subject']} is not a subject")
            upsert_alias(conn, seg["subject"], int(row["id"]), proposed_by="user")
    for seg in segments:
        events.append({
            "start": parse_utc(seg["start"]),
            "end": parse_utc(seg["end"]),
            "kind": "note",
            "identifier": seg["subject"],
            "metadata": {"title": seg["title"], "text": text},
            "fts_text": f"{seg['subject']} {seg['title']} {text}",
        })
    replace_window(conn, "note", start, end, [e for e in events if e["end"] > e["start"]], [], tz, boundary_hour)


def reopen_answer(conn: sqlite3.Connection, start: datetime, end: datetime, keep_text: bool, tz: ZoneInfo, boundary_hour: int) -> bool:
    notes = [
        (parse_utc(r["start"]), parse_utc(r["end"]), _meta(r).get("text", ""))
        for r in conn.execute("SELECT start, end, metadata FROM events WHERE source = 'note' AND kind = 'note' ORDER BY start")
    ]
    hit = next((n for n in notes if n[0] < end and n[1] > start), None)
    if hit is None:
        return False
    lo, hi, text = hit
    for s, e, t in notes:
        if t == text and s == hi:
            hi = e
    for s, e, t in reversed(notes):
        if t == text and e == lo:
            lo = s
    kind, metadata = ("note_draft", {"text": text}) if keep_text else ("note_skipped", {})
    replace_window(conn, "note", lo, hi, [{"start": lo, "end": hi, "kind": kind, "identifier": "", "metadata": metadata}], [], tz, boundary_hour)
    return True


def reviewed_segments(segments: list[dict], start: datetime, end: datetime, tz: ZoneInfo) -> list[dict]:
    bounds = [start]
    for seg in segments[1:]:
        at = resolve_clock(seg["time"], start, end, tz, twenty_four=True)
        if at is None or at <= bounds[-1] or at >= end:
            raise ValueError(f"{seg['time']} is out of order or outside the gap")
        bounds.append(at)
    bounds.append(end)
    return [{**seg, "start": format_utc(bounds[i]), "end": format_utc(bounds[i + 1])} for i, seg in enumerate(segments)]


def activity_subjects(conn: sqlite3.Connection, text: str = "") -> list[dict]:
    covers = {name: desc for name, _, desc in ACTIVITY_SUBJECTS}
    fixed = [
        {"name": r["name"], "category": r["category"], "covers": covers.get(r["name"], "")}
        for r in conn.execute("SELECT name, category FROM subjects WHERE type = 'activity' ORDER BY name")
    ]
    return fixed + named_subjects(conn, text)


def named_subjects(conn: sqlite3.Connection, text: str) -> list[dict]:
    words = text.casefold()
    if not words.strip():
        return []
    subjects = conn.execute(
        "SELECT name, category FROM subjects WHERE type NOT IN ('activity', 'contact') AND length(name) >= 3 ORDER BY name"
    ).fetchall()
    said = lambda phrase: re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", words) is not None
    picked = {r["name"]: r for r in subjects if said(r["name"].casefold())}
    families: dict[str, list] = {}
    for r in subjects:
        first = re.match(r"\w+", r["name"].casefold())
        if first and len(first.group()) >= 4 and " " in r["name"]:
            families.setdefault(first.group(), []).append(r)
    for word, family in families.items():
        root = min(family, key=lambda r: len(r["name"]))
        if said(word) and all(r["name"].casefold().startswith(root["name"].casefold()) for r in family):
            picked.setdefault(root["name"], root)
    return [
        {
            "name": r["name"],
            "category": r["category"],
            "covers": "they named this, so use it for what they did with it" if said(r["name"].casefold()) else "",
        }
        for r in sorted(picked.values(), key=lambda r: r["name"])
    ]


def seed_activity_subjects(conn: sqlite3.Connection) -> None:
    if conn.execute("SELECT 1 FROM settings WHERE key = 'activity_subjects_seeded'").fetchone():
        return
    with conn:
        for name, category, _ in ACTIVITY_SUBJECTS:
            subject_id = ensure_subject(conn, name, "activity", category)
            if not conn.execute("SELECT 1 FROM aliases WHERE identifier = ?", (name,)).fetchone():
                upsert_alias(conn, name, subject_id, proposed_by="rule")
        conn.execute("INSERT INTO settings (key, value) VALUES ('activity_subjects_seeded', '1')")
