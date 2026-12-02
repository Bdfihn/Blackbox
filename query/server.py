"""
server.py — Lightweight Flask server for the query UI.
Serves the web interface at port 8080 and exposes /api/query and /api/dashboard.
"""

import os
import re
import logging
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from flask import Flask, request, jsonify, send_from_directory
from flask_cors import CORS
from qdrant_client import QdrantClient
from rag import answer, build_date_filter, QDRANT_HOST, QDRANT_PORT, COLLECTION

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

app = Flask(__name__, static_folder="static")
CORS(app)

DIARY_DIR = Path(os.getenv("DIARY_DIR", "/app/diary"))
qdrant    = QdrantClient(host=QDRANT_HOST, port=QDRANT_PORT)

_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _valid_date(date: str) -> bool:
    return bool(_DATE_RE.fullmatch(date))


def _scroll_all(date_filter, *, with_payload: bool) -> list:
    points = []
    offset = None
    while True:
        results, offset = qdrant.scroll(
            collection_name=COLLECTION,
            scroll_filter=date_filter,
            limit=1000,
            offset=offset,
            with_payload=with_payload,
            with_vectors=False,
        )
        points.extend(results)
        if offset is None:
            break
    return points


@app.route("/")
def index():
    return send_from_directory("static", "index.html")


@app.route("/favicon.ico")
def favicon():
    return send_from_directory("static", "favicon.svg", mimetype="image/svg+xml")


@app.route("/api/query", methods=["POST"])
def query():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid request body"}), 400

    question = (data.get("question") or "").strip()
    date_filter = data.get("date")       # optional YYYY-MM-DD
    date_from   = data.get("date_from")  # optional YYYY-MM-DD
    date_to     = data.get("date_to")    # optional YYYY-MM-DD

    if not question:
        return jsonify({"error": "question is required"}), 400

    for d in (date_filter, date_from, date_to):
        if d and not _valid_date(d):
            return jsonify({"error": "Invalid date format"}), 400

    log.info(f"Query: {question!r} (date={date_filter}, range={date_from}..{date_to})")
    result = answer(question, date_filter=date_filter, date_from=date_from, date_to=date_to)
    return jsonify(result)


@app.route("/api/diary", methods=["GET"])
def list_diary():
    """Return list of available diary entries."""
    entries = sorted(
        [f.stem for f in DIARY_DIR.glob("*.md")],
        reverse=True
    )
    return jsonify({"entries": entries})


@app.route("/api/diary/<date>", methods=["GET"])
def get_diary(date: str):
    """Return the content of a specific diary entry."""
    if not _valid_date(date):
        return jsonify({"error": "Invalid date format"}), 400
    path = DIARY_DIR / f"{date}.md"
    if not path.exists():
        return jsonify({"error": "Not found"}), 404
    return jsonify({"date": date, "content": path.read_text(encoding="utf-8")})


@app.route("/api/diary/<date>/timeline", methods=["GET"])
def get_timeline(date: str):
    """Return all activity chunks for a date, sorted by time."""
    if not _valid_date(date):
        return jsonify({"error": "Invalid date format"}), 400

    points = _scroll_all(build_date_filter(date), with_payload=True)
    chunks = [
        {
            "time": p.payload.get("window_start", "")[:16].replace("T", " "),
            "apps": p.payload.get("apps", []),
            "text": p.payload.get("text", ""),
        }
        for p in points
    ]
    chunks.sort(key=lambda c: c["time"])
    return jsonify({"date": date, "chunks": chunks})


@app.route("/api/diary/<date>", methods=["DELETE"])
def delete_diary(date: str):
    """Delete a diary entry and its Qdrant points."""
    if not _valid_date(date):
        return jsonify({"error": "Invalid date format"}), 400

    chunk_ids = [str(p.id) for p in _scroll_all(build_date_filter(date), with_payload=False)]

    if chunk_ids:
        qdrant.delete(collection_name=COLLECTION, points_selector=chunk_ids)
        log.info(f"Deleted {len(chunk_ids)} Qdrant points for {date}")

    path = DIARY_DIR / f"{date}.md"
    if path.exists():
        path.unlink()
        log.info(f"Deleted diary file: {path}")
    elif not chunk_ids:
        return jsonify({"error": "Not found"}), 404

    return jsonify({"deleted": date, "chunks_removed": len(chunk_ids)})


def _aggregate_day(date: str) -> dict:
    """Aggregate Qdrant chunks for one date into dashboard data."""
    points = _scroll_all(build_date_filter(date), with_payload=True)

    stat_tracked_secs   = 0
    stat_commits        = 0
    stat_ai_sessions    = 0
    app_secs: dict[str, float]    = defaultdict(float)
    source_secs: dict[str, float] = defaultdict(float)
    timeline_bars: list[dict]     = []
    health: dict                  = {}
    ai_sessions: list[dict]       = []
    commits: list[dict]           = []
    social_events                 = 0
    social_contacts: set[str]     = set()

    for p in points:
        pay    = p.payload or {}
        source = pay.get("source", "unknown")
        secs   = pay.get("total_secs") or 0
        wstart = pay.get("window_start", "")
        text   = pay.get("text", "")
        apps   = pay.get("apps") or []
        meta   = pay.get("metadata") or {}
        kind   = meta.get("kind", "")

        # ── Stat cards ────────────────────────────────────────────────────────
        if source == "activitywatch":
            stat_tracked_secs += secs
        elif source == "git":
            stat_commits += 1
            commits.append({
                "start": wstart,
                "repo":  apps[0] if apps else "",
                "text":  text,
            })
        elif source in ("agy", "claude_code"):
            stat_ai_sessions += 1

        # ── App breakdown (AW only, top app per chunk) ────────────────────────
        if source == "activitywatch" and apps:
            app_secs[apps[0]] += secs

        # ── Source breakdown ──────────────────────────────────────────────────
        source_secs[source] += max(secs, 1)  # count-ish even for zero-secs chunks

        # ── Timeline bars ─────────────────────────────────────────────────────
        if wstart and secs > 0:
            # Clip label to first 80 chars so tooltip stays readable
            label = text[:80].lstrip("[")
            timeline_bars.append({
                "source": source,
                "start":  wstart,
                "secs":   secs,
                "label":  label,
            })

        # ── Health card ───────────────────────────────────────────────────────
        if source == "iphone_health":
            if kind == "sleep":
                health["sleep_secs"] = secs
                # Parse stage breakdown from text
                for stage, key in [("Deep", "deep_secs"), ("REM", "rem_secs"), ("Core", "core_secs")]:
                    m = re.search(rf"{stage} (\d+)h (\d+)m", text)
                    if not m:
                        m = re.search(rf"{stage} (\d+)m", text)
                        if m:
                            health[key] = int(m.group(1)) * 60
                    else:
                        health[key] = int(m.group(1)) * 3600 + int(m.group(2)) * 60

            elif kind == "vitals":
                for pattern, key, cast in [
                    (r"resting HR (\d+)bpm", "resting_hr", int),
                    (r"HRV (\d+)ms", "hrv_ms", int),
                    (r"walking HR avg (\d+)bpm", "walking_hr", int),
                    (r"VO2 max ([\d.]+) ml/kg/min", "vo2_max", float),
                    (r"(\d+) exercise min", "exercise_min", int),
                    (r"(\d+) min daylight", "daylight_min", int),
                ]:
                    m = re.search(pattern, text)
                    if m:
                        health[key] = cast(m.group(1))

            elif kind == "workout":
                workouts = health.setdefault("workouts", [])
                # Text format: "[YYYY-MM-DD HH:MM] WorkoutName: 32m 15s, ..."
                m = re.match(r"\[.*?\] (.+?):", text)
                wtype = m.group(1) if m else "Workout"
                workouts.append({"type": wtype, "secs": secs, "text": text})

            else:
                m = re.search(r"(\d+) steps", text)
                if m:
                    health["steps"] = health.get("steps", 0) + int(m.group(1))

        # ── Social summary ────────────────────────────────────────────────────
        if source == "iphone_social":
            social_events += meta.get("event_count", 0)
            for contact in meta.get("contacts") or []:
                social_contacts.add(contact)

        # ── AI sessions ───────────────────────────────────────────────────────
        if source in ("agy", "claude_code"):
            ai_sessions.append({
                "source":  source,
                "start":   wstart,
                "secs":    secs,
                "summary": text,
            })

    # Sort app breakdown descending
    sorted_apps = sorted(app_secs.items(), key=lambda x: x[1], reverse=True)
    app_breakdown = [{"app": a, "secs": int(s)} for a, s in sorted_apps]

    sorted_sources = sorted(source_secs.items(), key=lambda x: x[1], reverse=True)
    source_breakdown = [{"source": s, "secs": int(v)} for s, v in sorted_sources]

    timeline_bars.sort(key=lambda b: b["start"])
    social = (
        {"events": social_events, "contacts": sorted(social_contacts)}
        if social_events or social_contacts
        else None
    )

    return {
        "date": date,
        "stat_cards": {
            "tracked_secs":  int(stat_tracked_secs),
            "commits":       stat_commits,
            "ai_sessions":   stat_ai_sessions,
        },
        "app_breakdown":    app_breakdown,
        "source_breakdown": source_breakdown,
        "timeline_bars":    timeline_bars,
        "health":           health or None,
        "social":           social,
        "commits":          sorted(commits, key=lambda c: c["start"]),
        "ai_sessions":      sorted(ai_sessions, key=lambda s: s["start"]),
    }


@app.route("/api/dashboard/<date>", methods=["GET"])
def get_dashboard(date: str):
    """Return aggregated dashboard data for a single date."""
    if not _valid_date(date):
        return jsonify({"error": "Invalid date format"}), 400
    return jsonify(_aggregate_day(date))


@app.route("/api/dashboard/week/<date>", methods=["GET"])
def get_dashboard_week(date: str):
    """Return aggregated dashboard data for the 7-day week ending on <date>."""
    if not _valid_date(date):
        return jsonify({"error": "Invalid date format"}), 400
    end_dt = datetime.strptime(date, "%Y-%m-%d")
    days = []
    for offset in range(6, -1, -1):
        d = (end_dt - timedelta(days=offset)).strftime("%Y-%m-%d")
        days.append(_aggregate_day(d))
    return jsonify({"week_ending": date, "days": days})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080, debug=False)
