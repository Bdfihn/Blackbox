from datetime import datetime, timedelta
import logging
import re
from urllib.parse import urlsplit

import requests

from ..tz import parse_utc
from .base import IngestResult, merge_intervals

log = logging.getLogger(__name__)

_AW_HEADERS = {"Host": "localhost:5600"}
_COVERAGE_GAP_SECS = 180.0
_FTS_MIN_SECS = 30.0

BROWSERS = {
    "zen.exe": "Zen Browser",
    "chrome.exe": "Google Chrome",
    "firefox.exe": "Mozilla Firefox",
    "msedge.exe": "Microsoft Edge",
}
_HOSTS = frozenset({"javaw.exe", "java.exe"})
_AWAY_APPS = frozenset({"LockApp.exe"})
_TITLE_SEP_RE = re.compile(r"\s+[-|–—]\s+")
_NOTIFICATION_COUNT_RE = re.compile(r"^\(\d+\)\s*")
_MAX_BARE_SITE_WORDS = 3


def strip_browser_suffix(app: str, title: str) -> str:
    browser = BROWSERS.get(app)
    if not browser:
        return title.strip()
    return re.sub(rf"\s+[-—]\s+{re.escape(browser)}$", "", title).strip()


def _domain(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


def identify(app: str, title: str, url: str | None = None) -> str:
    if app in BROWSERS:
        if url and _domain(url):
            return _domain(url)
        parts = _TITLE_SEP_RE.split(_NOTIFICATION_COUNT_RE.sub("", title))
        site = parts[-1].strip()
        if len(parts) > 1 or (site and len(site.split()) <= _MAX_BARE_SITE_WORDS):
            return site
        return app
    if app in _HOSTS:
        program = re.split(r"\*|\s+\d", _TITLE_SEP_RE.split(title)[0])[0].strip()
        return program or app
    return app


def _spans(events: list[dict], start: datetime, end: datetime):
    for ev in events:
        ts = parse_utc(ev["timestamp"])
        dur = float(ev.get("duration") or 0.0)
        if dur <= 0:
            continue
        lo, hi = max(ts, start), min(ts + timedelta(seconds=dur), end)
        if hi > lo:
            yield lo, hi, ev.get("data") or {}


def _match_url(
    title: str,
    start: datetime,
    end: datetime,
    web_events: list[tuple[datetime, datetime, str, str]],
) -> str | None:
    best_url, best_overlap = None, 0.0
    for ws, we, wtitle, url in web_events:
        if ws >= end or we <= start or not wtitle or wtitle not in title:
            continue
        overlap = (min(end, we) - max(start, ws)).total_seconds()
        if overlap > best_overlap:
            best_url, best_overlap = url, overlap
    return best_url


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
        web_buckets = [b for b in bucket_ids if "web" in b.lower()]

        active_intervals, afk_coverage = self._afk_intervals(afk_buckets, start, end)
        web_events = self._web_events(web_buckets, start, end)
        raw_events: list[dict] = []
        window_coverage_raw: list[tuple[datetime, datetime]] = []
        had_error = False

        for bucket_id in window_buckets:
            try:
                for clamped_s, clamped_e, data in _spans(self._fetch_events(bucket_id, start, end), start, end):
                    window_coverage_raw.append((clamped_s, clamped_e))
                    raw_app = data.get("app") or "unknown"
                    if raw_app in _AWAY_APPS:
                        continue
                    raw_title = data.get("title") or ""
                    title = strip_browser_suffix(raw_app, raw_title)
                    pieces = (
                        _clip_to_intervals(clamped_s, clamped_e, active_intervals)
                        if active_intervals is not None
                        else [(clamped_s, clamped_e)]
                    )
                    for ps, pe in pieces:
                        url = _match_url(raw_title, ps, pe, web_events) if raw_app in BROWSERS else None
                        meta = {"app": raw_app, "title": title, "raw_title": raw_title, "bucket": bucket_id}
                        if url:
                            meta["url"] = url
                        long_enough = (pe - ps).total_seconds() >= _FTS_MIN_SECS
                        raw_events.append({
                            "start": ps,
                            "end": pe,
                            "kind": "window",
                            "identifier": identify(raw_app, title, url),
                            "metadata": meta,
                            "fts_text": f"{raw_app} {title}".strip() if title and long_enough else "",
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
                for lo, hi, data in _spans(self._fetch_events(bucket_id, start, end), start, end):
                    observed.append((lo, hi))
                    if data.get("status") == "not-afk":
                        active.append((lo, hi))
        except Exception as exc:
            log.error("Error fetching AFK buckets: %s", exc)
            return None, None
        return merge_intervals(active), merge_intervals(observed, _COVERAGE_GAP_SECS)

    def _web_events(
        self,
        web_buckets: list[str],
        start: datetime,
        end: datetime,
    ) -> list[tuple[datetime, datetime, str, str]]:
        out: list[tuple[datetime, datetime, str, str]] = []
        for bucket_id in web_buckets:
            try:
                for lo, hi, data in _spans(self._fetch_events(bucket_id, start, end), start, end):
                    if data.get("url"):
                        out.append((lo, hi, data.get("title") or "", data["url"]))
            except Exception as exc:
                log.error("Error fetching ActivityWatch web bucket %s: %s", bucket_id, exc)
        return out
