from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

UTC = timezone.utc


def format_utc(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(raw: str) -> datetime:
    cleaned = raw.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def parse_iso_ts(raw: str) -> datetime | None:
    try:
        return parse_utc(raw)
    except (ValueError, AttributeError, TypeError):
        return None


def logical_day_bounds(day_str: str, tz: ZoneInfo, boundary_hour: int = 4) -> tuple[datetime, datetime]:
    d = date.fromisoformat(day_str)
    start_local = datetime.combine(d, time(boundary_hour, 0, 0), tzinfo=tz)
    end_local = datetime.combine(d + timedelta(days=1), time(boundary_hour, 0, 0), tzinfo=tz)
    return start_local.astimezone(UTC), end_local.astimezone(UTC)


def sleep_day_for_dt(wake: datetime, tz: ZoneInfo) -> str:
    return wake.astimezone(tz).date().isoformat()


def logical_day_for_dt(dt: datetime, tz: ZoneInfo, boundary_hour: int = 4) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    local_dt = dt.astimezone(tz)
    shifted = local_dt - timedelta(hours=boundary_hour)
    return shifted.date().isoformat()


def split_interval_by_logical_day(
    start_utc: datetime,
    end_utc: datetime,
    tz: ZoneInfo,
    boundary_hour: int = 4,
) -> list[tuple[datetime, datetime, str]]:
    if end_utc <= start_utc:
        return []
    result: list[tuple[datetime, datetime, str]] = []
    cur = start_utc.astimezone(UTC)
    end = end_utc.astimezone(UTC)
    while cur < end:
        day_str = logical_day_for_dt(cur, tz, boundary_hour)
        _, day_end_utc = logical_day_bounds(day_str, tz, boundary_hour)
        seg_end = min(end, day_end_utc)
        if seg_end > cur:
            result.append((cur, seg_end, day_str))
        if seg_end <= cur:
            break
        cur = seg_end
    return result


def build_tz_transitions(tz: ZoneInfo, start_year: int = 2015, end_year: int = 2036) -> list[tuple[str, str, int]]:
    cur = datetime(start_year, 1, 1, 0, 0, 0, tzinfo=UTC)
    limit = datetime(end_year + 1, 1, 1, 0, 0, 0, tzinfo=UTC)
    cur_offset = int(cur.astimezone(tz).utcoffset().total_seconds())
    seg_start = cur
    transitions: list[tuple[str, str, int]] = []

    while cur < limit:
        nxt = min(cur + timedelta(days=1), limit)
        nxt_offset = int(nxt.astimezone(tz).utcoffset().total_seconds())
        if nxt_offset != cur_offset:
            probe = cur
            while probe < nxt:
                probe_next = probe + timedelta(minutes=15)
                p_offset = int(probe_next.astimezone(tz).utcoffset().total_seconds())
                if p_offset != cur_offset:
                    transitions.append((format_utc(seg_start), format_utc(probe_next), cur_offset))
                    seg_start = probe_next
                    cur_offset = p_offset
                    break
                probe = probe_next
        cur = nxt

    transitions.append((format_utc(seg_start), format_utc(limit), cur_offset))
    return transitions
