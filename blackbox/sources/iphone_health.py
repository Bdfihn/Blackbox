from datetime import datetime, timedelta
import logging

from ..tz import UTC
from .base import IngestResult, fmt_duration
from .iphone_backup import from_apple_secs, open_backup_db, to_apple_secs

log = logging.getLogger(__name__)

_STEPS_TYPE = 7
_HR_TYPE = 5
_DISTANCE_TYPE = 8
_BASAL_CAL_TYPE = 9
_ACTIVE_CAL_TYPE = 10
_SLEEP_TYPE = 63
_HRV_TYPE = 139
_RESTING_HR_TYPE = 118
_RESP_RATE_TYPE = 61
_VO2_MAX_TYPE = 124
_WALKING_HR_TYPE = 137
_EXERCISE_MIN_TYPE = 75
_DAYLIGHT_TYPE = 279
_EFFORT_TYPE = 286

_SLEEP_STAGE_MAP = {
    0: ("sleep_in_bed", "in_bed"),
    1: ("sleep", "asleep"),
    2: ("sleep_awake", "awake"),
    3: ("sleep", "core"),
    4: ("sleep", "deep"),
    5: ("sleep", "rem"),
}

_WORKOUT_NAMES = {
    1: "American Football", 2: "Archery", 3: "Australian Football",
    4: "Badminton", 5: "Baseball", 6: "Basketball",
    7: "Bowling", 8: "Boxing", 9: "Climbing",
    10: "Cricket", 11: "Cross Training", 12: "Curling",
    13: "Cycling", 14: "Dance", 16: "Elliptical",
    17: "Equestrian Sports", 18: "Fencing", 19: "Fishing",
    20: "Functional Strength Training", 21: "Golf", 22: "Gymnastics",
    23: "Handball", 24: "Hiking", 25: "Hockey",
    26: "Hunting", 27: "Lacrosse", 28: "Martial Arts",
    29: "Mind & Body", 30: "Mixed Metabolic Cardio", 31: "Paddle Sports",
    32: "Play", 33: "Preparation & Recovery", 34: "Racquetball",
    35: "Rowing", 36: "Rugby", 37: "Running",
    38: "Sailing", 39: "Skating", 40: "Snow Sports",
    41: "Soccer", 42: "Softball", 43: "Squash",
    44: "Stair Climbing", 45: "Surfing", 46: "Swimming",
    47: "Table Tennis", 48: "Tennis", 49: "Track & Field",
    50: "Strength Training", 51: "Volleyball", 52: "Walking",
    53: "Water Fitness", 54: "Water Polo", 55: "Water Sports",
    56: "Wrestling", 57: "Yoga", 58: "Barre",
    59: "Core Training", 60: "Cross Country Skiing", 61: "Downhill Skiing",
    62: "Flexibility", 63: "HIIT", 64: "Jump Rope",
    65: "Kickboxing", 66: "Pilates", 67: "Snowboarding",
    68: "Stairs", 69: "Step Training", 70: "Wheelchair Walk Pace",
    71: "Wheelchair Run Pace", 72: "Tai Chi", 73: "Mixed Cardio",
    74: "Hand Cycling", 75: "Disc Sports", 76: "Fitness Gaming",
    77: "Cardio Dance", 78: "Social Dance", 79: "Pickleball",
    80: "Cooldown", 82: "Swim Bike Run", 83: "Transition",
    84: "Underwater Diving", 3000: "Other",
}

_QUANTITY_SQL = (
    "SELECT s.start_date, qs.quantity "
    "FROM samples s JOIN quantity_samples qs ON qs.ROWID = s.ROWID "
    "WHERE s.data_type = ? AND s.start_date >= ? AND s.start_date < ? "
    "ORDER BY s.start_date ASC"
)


class IPhoneHealthSource:
    name = "iphone_health"

    def __init__(self, backup, backup_ts: datetime | None = None):
        self._backup = backup
        self._backup_ts = backup_ts

    def ingest(self, start: datetime, end: datetime) -> IngestResult:
        if self._backup_ts is not None and self._backup_ts <= start:
            return IngestResult(events=[], coverage=[], error=False)

        eff_end = min(end, self._backup_ts) if self._backup_ts is not None else end
        if eff_end <= start:
            return IngestResult(events=[], coverage=[], error=False)

        apple_start = to_apple_secs(start)
        apple_end = to_apple_secs(eff_end)
        events: list[dict] = []

        try:
            with open_backup_db(self._backup, "Health/healthdb_secure.sqlite") as conn:
                if conn is None:
                    return IngestResult(events=[], coverage=[], error=True)
                events.extend(self._activity_events(conn, apple_start, apple_end))
                events.extend(self._sleep_events(conn, apple_start, apple_end))
                events.extend(self._vitals_events(conn, apple_start, apple_end))
                events.extend(self._workout_events(conn, apple_start, apple_end))
        except Exception as exc:
            log.error("iphone_health error: %s", exc)
            return IngestResult(events=[], coverage=[], error=True)

        events.sort(key=lambda e: e["start"])
        return IngestResult(events=events, coverage=[(start, eff_end)], error=False)

    def _activity_events(self, conn, apple_start: float, apple_end: float) -> list[dict]:
        rows = conn.execute(
            "SELECT s.start_date, qs.quantity, s.data_type "
            "FROM samples s JOIN quantity_samples qs ON qs.ROWID = s.ROWID "
            "WHERE s.data_type IN (?, ?, ?) AND s.start_date >= ? AND s.start_date < ?",
            (_STEPS_TYPE, _HR_TYPE, _EFFORT_TYPE, apple_start, apple_end),
        ).fetchall()

        hourly_steps: dict[datetime, float] = {}
        hourly_hr: dict[datetime, list[float]] = {}
        hourly_effort: dict[datetime, list[float]] = {}

        for start_ts, qty, data_type in rows:
            ts = from_apple_secs(start_ts).astimezone(UTC)
            hour = ts.replace(minute=0, second=0, microsecond=0)
            if data_type == _STEPS_TYPE:
                hourly_steps[hour] = hourly_steps.get(hour, 0.0) + float(qty)
            elif data_type == _HR_TYPE:
                hourly_hr.setdefault(hour, []).append(float(qty) * 60.0)
            else:
                hourly_effort.setdefault(hour, []).append(float(qty))

        events: list[dict] = []
        for hour, steps in sorted(hourly_steps.items()):
            events.append({
                "start": hour,
                "end": hour + timedelta(hours=1),
                "kind": "steps",
                "identifier": "iphone_steps",
                "metadata": {"steps": int(round(steps))},
            })
        for hour, hrs in sorted(hourly_hr.items()):
            events.append({
                "start": hour,
                "end": hour + timedelta(hours=1),
                "kind": "heart_rate",
                "identifier": "apple_watch_hr",
                "metadata": {"avg_bpm": round(sum(hrs) / len(hrs), 1), "samples": len(hrs)},
            })
        for hour, efforts in sorted(hourly_effort.items()):
            events.append({
                "start": hour,
                "end": hour + timedelta(hours=1),
                "kind": "physical_effort",
                "identifier": "apple_watch_effort",
                "metadata": {"avg_mets": round(sum(efforts) / len(efforts), 2), "samples": len(efforts)},
            })
        return events

    def _sleep_events(self, conn, apple_start: float, apple_end: float) -> list[dict]:
        rows = conn.execute(
            "SELECT s.start_date, s.end_date, cs.value "
            "FROM samples s JOIN category_samples cs ON cs.ROWID = s.ROWID "
            "WHERE s.data_type = ? AND s.start_date >= ? AND s.start_date < ? "
            "ORDER BY s.start_date ASC",
            (_SLEEP_TYPE, apple_start, apple_end),
        ).fetchall()

        events: list[dict] = []
        for start_ts, end_ts, value in rows:
            s_dt = from_apple_secs(start_ts).astimezone(UTC)
            e_dt = from_apple_secs(end_ts or start_ts).astimezone(UTC)
            if e_dt <= s_dt:
                continue
            kind, stage = _SLEEP_STAGE_MAP.get(int(value), ("sleep", "asleep"))
            events.append({
                "start": s_dt,
                "end": e_dt,
                "kind": kind,
                "identifier": "apple_health_sleep",
                "metadata": {"stage": stage, "raw_value": int(value)},
            })
        return events

    def _vitals_events(self, conn, apple_start: float, apple_end: float) -> list[dict]:
        specs = [
            (_RESTING_HR_TYPE, "resting_hr", "apple_health_resting_hr", "bpm", 1.0),
            (_HRV_TYPE, "hrv", "apple_health_hrv", "ms", 1.0),
            (_WALKING_HR_TYPE, "walking_hr", "apple_health_walking_hr", "bpm", 1.0),
            (_VO2_MAX_TYPE, "vo2_max", "apple_health_vo2_max", "ml/kg/min", 1.0),
            (_EXERCISE_MIN_TYPE, "exercise_min", "apple_health_exercise", "min", 1.0),
            (_DAYLIGHT_TYPE, "daylight_min", "apple_health_daylight", "min", 1.0),
            (_RESP_RATE_TYPE, "respiratory_rate", "apple_health_respiratory_rate", "breaths/min", 60.0),
        ]
        events: list[dict] = []
        for data_type, kind, identifier, unit, scale in specs:
            rows = conn.execute(_QUANTITY_SQL, (data_type, apple_start, apple_end)).fetchall()
            for ts_raw, qty in rows:
                ts = from_apple_secs(ts_raw).astimezone(UTC)
                events.append({
                    "start": ts,
                    "end": ts,
                    "kind": kind,
                    "identifier": identifier,
                    "metadata": {"value": round(float(qty) * scale, 2), "unit": unit},
                })
        return events

    def _workout_events(self, conn, apple_start: float, apple_end: float) -> list[dict]:
        workouts = conn.execute(
            "SELECT wa.ROWID, wa.activity_type, wa.start_date, wa.end_date, wa.duration "
            "FROM workout_activities wa "
            "WHERE wa.is_primary_activity = 1 "
            "  AND wa.start_date >= ? AND wa.start_date < ?",
            (apple_start, apple_end),
        ).fetchall()
        if not workouts:
            return []

        rowids = [w[0] for w in workouts]
        placeholders = ",".join("?" * len(rowids))
        stats_rows = conn.execute(
            f"SELECT workout_activity_id, data_type, quantity "
            f"FROM workout_statistics WHERE workout_activity_id IN ({placeholders})",
            rowids,
        ).fetchall()
        stats: dict[int, dict[int, float]] = {}
        for wa_id, data_type, qty in stats_rows:
            stats.setdefault(wa_id, {})[data_type] = float(qty)

        events: list[dict] = []
        for rowid, activity_type, start_ts, end_ts, duration_secs in workouts:
            s_dt = from_apple_secs(start_ts).astimezone(UTC)
            dur = float(duration_secs or ((end_ts or start_ts) - start_ts) or 0.0)
            e_dt = s_dt + timedelta(seconds=dur)
            if end_ts:
                candidate_end = from_apple_secs(end_ts).astimezone(UTC)
                if candidate_end > e_dt:
                    e_dt = candidate_end
            name = _WORKOUT_NAMES.get(int(activity_type), f"Workout {activity_type}")
            w_stats = stats.get(rowid, {})
            meta: dict = {"activity_type": int(activity_type), "workout_name": name}
            parts = [fmt_duration(dur)]
            if _HR_TYPE in w_stats:
                bpm = round(w_stats[_HR_TYPE] * 60.0)
                meta["avg_hr"] = bpm
                parts.append(f"avg HR {bpm}bpm")
            if _ACTIVE_CAL_TYPE in w_stats:
                kcal = round(w_stats[_ACTIVE_CAL_TYPE] + w_stats.get(_BASAL_CAL_TYPE, 0.0))
                meta["calories"] = kcal
                parts.append(f"{kcal} kcal")
            if _DISTANCE_TYPE in w_stats:
                km = round(w_stats[_DISTANCE_TYPE] / 1000.0, 2)
                meta["distance_km"] = km
                parts.append(f"{km:.2f}km")
            events.append({
                "start": s_dt,
                "end": e_dt,
                "kind": "workout",
                "identifier": name,
                "metadata": meta,
                "fts_text": f"{name}: {', '.join(parts)}",
            })
        return events
