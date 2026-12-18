from datetime import datetime, timedelta
import logging

import requests

from ..tz import parse_utc
from .base import IngestResult, merge_intervals

log = logging.getLogger(__name__)

_AW_HEADERS = {"Host": "localhost:5600"}
_COVERAGE_GAP_SECS = 180.0
_FTS_MIN_SECS = 30.0

_BROWSER_SUFFIXES = {
    "Google Chrome": "Chrome",
    "Mozilla Firefox": "Firefox",
    "Microsoft Edge": "Edge",
}
_SITE_SUFFIXES = ("YouTube",)


def normalize_title(app: str, title: str) -> tuple[str, str]:
    label = app[:-4] if app.lower().endswith(".exe") else app
    for browser, short in _BROWSER_SUFFIXES.items():
        suffix = f" - {browser}"
        if title.endswith(suffix):
            title = title[: -len(suffix)]
            label = short
            break
    for site in _SITE_SUFFIXES:
        suffix = f" - {site}"
        if title.endswith(suffix):
            title = title[: -len(suffix)]
            label = site
            break
    return title.strip(), label


def _clip_to_intervals(
    start: datetime,
    end: datetime,
    intervals: list[tuple[datetime, datetime]],
) -> list[tuple[datetime, datetime]]:
    out: list[tuple[datetime, datetime]] = []
    for s, e in intervals:
        if s >= end:
            break
        lo, hi = max(start, s), min(end, e)
        if hi > lo:
            out.append((lo, hi))
    return out


class ActivityWatchSource:
    name = "activitywatch"

    def __init__(self, aw_base: str):
        self._aw_base = aw_base.rstrip("/")

    def ingest(self, start: datetime, end: datetime) -> IngestResult:
        try:
            bucket_ids = self._fetch_buckets()
        except Exception as exc:
            log.error("Could not reach ActivityWatch at %s: %s", self._aw_base, exc)
            return IngestResult(error=True)

        window_buckets = [b for b in bucket_ids if "window" in b.lower()]
        afk_buckets = [b for b in bucket_ids if "afk" in b.lower()]

        active_intervals, afk_coverage = self._afk_intervals(afk_buckets, start, end)
        raw_events: list[dict] = []
        window_coverage_raw: list[tuple[datetime, datetime]] = []
        had_error = False

        for bucket_id in window_buckets:
            try:
                bucket_events = self._fetch_events(bucket_id, start, end)
                for ev in bucket_events:
                    ts = parse_utc(ev["timestamp"])
                    dur = float(ev.get("duration") or 0.0)
                    if dur <= 0:
                        continue
                    ev_end = ts + timedelta(seconds=dur)
                    clamped_s = max(ts, start)
                    clamped_e = min(ev_end, end)
                    if clamped_e <= clamped_s:
                        continue
                    window_coverage_raw.append((clamped_s, clamped_e))
                    pieces = (
                        _clip_to_intervals(clamped_s, clamped_e, active_intervals)
                        if active_intervals is not None
                        else [(clamped_s, clamped_e)]
                    )
                    data = ev.get("data") or {}
                    raw_app = data.get("app") or "unknown"
                    raw_title = data.get("title") or ""
                    clean_title, site_label = normalize_title(raw_app, raw_title)
                    for ps, pe in pieces:
                        piece_secs = (pe - ps).total_seconds()
                        meta = {
                            "app": raw_app,
                            "title": clean_title,
                            "raw_title": raw_title,
                            "site": site_label,
                            "bucket": bucket_id,
                        }
                        fts_text = f"{raw_app} {clean_title}".strip() if clean_title and piece_secs >= _FTS_MIN_SECS else ""
                        raw_events.append({
                            "start": ps,
                            "end": pe,
                            "kind": "window",
                            "identifier": raw_app,
                            "metadata": meta,
                            "fts_text": fts_text,
                        })
            except Exception as exc:
                had_error = True
                log.error("Error fetching ActivityWatch bucket %s: %s", bucket_id, exc)

        coverage = afk_coverage if afk_coverage is not None else merge_intervals(window_coverage_raw, _COVERAGE_GAP_SECS)
        raw_events.sort(key=lambda e: e["start"])
        return IngestResult(events=raw_events, coverage=coverage, error=had_error)

    def _fetch_buckets(self) -> list[str]:
        r = requests.get(
            f"{self._aw_base}/buckets/",
            timeout=10,
            allow_redirects=True,
            headers=_AW_HEADERS,
        )
        r.raise_for_status()
        return list(r.json())

    def _fetch_events(self, bucket_id: str, start: datetime, end: datetime) -> list[dict]:
        r = requests.get(
            f"{self._aw_base}/buckets/{bucket_id}/events",
            params={"start": start.isoformat(), "end": end.isoformat(), "limit": 10000},
            timeout=30,
            headers=_AW_HEADERS,
        )
        r.raise_for_status()
        return r.json()

    def _afk_intervals(
        self,
        afk_buckets: list[str],
        start: datetime,
        end: datetime,
    ) -> tuple[list[tuple[datetime, datetime]] | None, list[tuple[datetime, datetime]] | None]:
        if not afk_buckets:
            return None, None
        active: list[tuple[datetime, datetime]] = []
        observed: list[tuple[datetime, datetime]] = []
        try:
            for bucket_id in afk_buckets:
                for ev in self._fetch_events(bucket_id, start, end):
                    ts = parse_utc(ev["timestamp"])
                    dur = float(ev.get("duration") or 0.0)
                    if dur <= 0:
                        continue
                    ev_end = ts + timedelta(seconds=dur)
                    lo, hi = max(ts, start), min(ev_end, end)
                    if hi <= lo:
                        continue
                    observed.append((lo, hi))
                    if (ev.get("data") or {}).get("status") == "not-afk":
                        active.append((lo, hi))
        except Exception as exc:
            log.error("Error fetching AFK buckets: %s", exc)
            return None, None
        return merge_intervals(active), merge_intervals(observed, _COVERAGE_GAP_SECS)
