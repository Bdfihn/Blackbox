from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
import sqlite3
import statistics

from .db import execute_readonly
from .sources.base import fmt_duration

BASELINE_DAYS = 28
MIN_BASELINE_DAYS = 7
MIN_GROUP_DAYS = 7
MIN_SCORE = 1.0
MAX_CHANGES = 6


@dataclass(frozen=True)
class Measure:
    key: str
    label: str
    unit: str
    min_diff: float


MEASURES = (
    Measure("sleep_secs", "Sleep", "duration", 1200),
    Measure("bedtime_hour", "Bedtime", "clock", 0.33),
    Measure("wake_hour", "Wake time", "clock", 0.33),
    Measure("sleep_deep_secs", "Deep sleep", "duration", 600),
    Measure("active_secs", "Screen time", "duration", 1800),
    Measure("late_screen_secs", "Screen time after 22:00", "duration", 900),
    Measure("coding_secs", "Coding", "duration", 900),
    Measure("gaming_secs", "Gaming", "duration", 900),
    Measure("media_secs", "Media", "duration", 900),
    Measure("browsing_secs", "Browsing", "duration", 900),
    Measure("communication_secs", "Communication", "duration", 600),
    Measure("productivity_secs", "Productivity", "duration", 900),
    Measure("commits", "Commits", "count", 1),
    Measure("ai_sessions", "AI sessions", "count", 1),
    Measure("steps", "Steps", "count", 1000),
    Measure("resting_hr", "Resting HR", "bpm", 2),
    Measure("hrv_ms", "HRV", "ms", 5),
    Measure("messages", "Messages", "count", 5),
)
MEASURE_BY_KEY = {m.key: m for m in MEASURES}


def format_value(unit: str, value: float | None) -> str:
    if value is None:
        return "no data"
    if unit == "duration":
        return fmt_duration(value)
    if unit == "clock":
        minutes = round(value * 60) % (24 * 60)
        return f"{minutes // 60:02d}:{minutes % 60:02d}"
    if unit == "bpm":
        return f"{value:.0f} bpm"
    if unit == "ms":
        return f"{value:.0f} ms"
    return f"{value:,.1f}".rstrip("0").rstrip(".")


def format_diff(unit: str, diff: float) -> str:
    sign = "+" if diff >= 0 else "-"
    if unit == "clock":
        minutes = round(abs(diff) * 60)
        return f"{sign}{fmt_duration(minutes * 60)}"
    return sign + format_value(unit, abs(diff))


def _shift(day: str, days: int) -> str:
    return (date.fromisoformat(day) + timedelta(days=days)).isoformat()


def _score(range_vals: list[float], base_vals: list[float], min_diff: float) -> dict | None:
    if not range_vals or len(base_vals) < MIN_BASELINE_DAYS:
        return None
    range_mean = statistics.fmean(range_vals)
    base_mean = statistics.fmean(base_vals)
    diff = range_mean - base_mean
    if abs(diff) < min_diff:
        return None
    spread = statistics.stdev(base_vals)
    score = diff / spread if spread > 0 else float("inf")
    if abs(score) < MIN_SCORE:
        return None
    return {
        "range_mean": range_mean,
        "baseline_mean": base_mean,
        "diff": diff,
        "range_days": len(range_vals),
        "baseline_days": len(base_vals),
        "score": score,
    }


def _measure_changes(conn: sqlite3.Connection, start: str, end: str, base_start: str, base_end: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM v_days WHERE logical_day >= ? AND logical_day <= ?",
        (base_start, end),
    ).fetchall()
    in_range = [r for r in rows if r["logical_day"] >= start]
    in_base = [r for r in rows if r["logical_day"] <= base_end]
    changes = []
    for m in MEASURES:
        scored = _score(
            [r[m.key] for r in in_range if r[m.key] is not None],
            [r[m.key] for r in in_base if r[m.key] is not None],
            m.min_diff,
        )
        if scored:
            changes.append({"kind": "measure", "key": m.key, "label": m.label, "unit": m.unit, **scored})
    return changes


def _subject_changes(conn: sqlite3.Connection, start: str, end: str, base_start: str, base_end: str) -> list[dict]:
    covered = [
        r[0]
        for r in conn.execute(
            "SELECT logical_day FROM v_days WHERE aw_covered_hours > 0 AND logical_day >= ? AND logical_day <= ?",
            (base_start, end),
        )
    ]
    range_days = [d for d in covered if d >= start]
    base_days = [d for d in covered if d <= base_end]
    if not range_days or len(base_days) < MIN_BASELINE_DAYS:
        return []

    per_subject: dict[int, dict] = {}
    for r in conn.execute(
        """
        SELECT subject_id, subject, logical_day, SUM(duration_secs) AS secs
        FROM v_events
        WHERE source = 'activitywatch' AND subject_id IS NOT NULL AND logical_day >= ? AND logical_day <= ?
        GROUP BY subject_id, logical_day
        """,
        (base_start, end),
    ):
        entry = per_subject.setdefault(r["subject_id"], {"name": r["subject"], "by_day": {}})
        entry["by_day"][r["logical_day"]] = r["secs"]

    changes = []
    for subject_id, entry in per_subject.items():
        scored = _score(
            [entry["by_day"].get(d, 0.0) for d in range_days],
            [entry["by_day"].get(d, 0.0) for d in base_days],
            900,
        )
        if scored:
            changes.append({
                "kind": "subject",
                "key": f"subject:{subject_id}",
                "subject_id": subject_id,
                "label": entry["name"],
                "unit": "duration",
                **scored,
            })
    return changes


def baseline_changes(conn: sqlite3.Connection, start: str, end: str) -> dict:
    base_start = _shift(start, -BASELINE_DAYS)
    base_end = _shift(start, -1)
    history = conn.execute(
        "SELECT COUNT(*) FROM v_days WHERE logical_day >= ? AND logical_day <= ? AND (aw_covered_hours > 0 OR iphone_health_covered_hours > 0)",
        (base_start, base_end),
    ).fetchone()[0]

    changes = _measure_changes(conn, start, end, base_start, base_end) + _subject_changes(conn, start, end, base_start, base_end)
    changes.sort(key=lambda c: abs(c["score"]), reverse=True)
    for c in changes:
        c["score"] = None if c["score"] == float("inf") else round(c["score"], 2)
        c["range_text"] = format_value(c["unit"], c["range_mean"])
        c["baseline_text"] = format_value(c["unit"], c["baseline_mean"])
        c["diff_text"] = format_diff(c["unit"], c["diff"])

    return {
        "baseline_start": base_start,
        "baseline_end": base_end,
        "baseline_days": history,
        "enough_history": history >= MIN_BASELINE_DAYS,
        "changes": changes[:MAX_CHANGES],
    }


def _group_stats(values: list[float], unit: str | None) -> dict:
    if not values:
        return {"n": 0, "mean": None, "median": None}
    mean = statistics.fmean(values)
    median = statistics.median(values)
    out = {"n": len(values), "mean": round(mean, 3), "median": round(median, 3)}
    if unit:
        out["mean_text"] = format_value(unit, mean)
        out["median_text"] = format_value(unit, median)
    return out


def compare(db_path: Path, condition: str, outcome: str, lag: int = 0) -> dict:
    columns, rows, _ = execute_readonly(
        db_path,
        f"""
        SELECT logical_day,
               CASE WHEN ({condition}) THEN 1 WHEN NOT ({condition}) THEN 0 END AS flag,
               ({outcome}) AS outcome
        FROM v_days
        ORDER BY logical_day
        """,
    )
    flags = {r[0]: r[1] for r in rows}
    outcomes = {r[0]: r[2] for r in rows}
    unit = MEASURE_BY_KEY[outcome.strip()].unit if outcome.strip() in MEASURE_BY_KEY else None

    points = []
    excluded = 0
    for day, flag in flags.items():
        outcome_day = _shift(day, lag)
        value = outcomes.get(outcome_day)
        if flag is None or value is None:
            excluded += 1
            continue
        points.append({"day": day, "outcome_day": outcome_day, "group": bool(flag), "value": float(value)})

    yes = [p["value"] for p in points if p["group"]]
    no = [p["value"] for p in points if not p["group"]]
    smaller = min(len(yes), len(no))
    result = {
        "condition": condition,
        "outcome": outcome,
        "lag": lag,
        "unit": unit,
        "condition_true": _group_stats(yes, unit),
        "condition_false": _group_stats(no, unit),
        "excluded_days": excluded,
        "points": points,
        "reliable": smaller >= MIN_GROUP_DAYS,
    }
    if yes and no:
        diff = statistics.fmean(yes) - statistics.fmean(no)
        result["difference"] = round(diff, 3)
        if unit:
            result["difference_text"] = format_diff(unit, diff)
    if not result["reliable"]:
        result["note"] = f"The smaller group has only {smaller} days; too few to trust (need {MIN_GROUP_DAYS})."
    return result
