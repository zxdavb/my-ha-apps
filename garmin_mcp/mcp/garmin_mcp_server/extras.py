"""Extra Garmin data that the Garmin Connect app does not collect, fetched with its sign-in (read-only).

What, and from where (Garmin Connect's own API; see unofficial.py for the sign-in):

- training_status    /metrics-service/metrics/trainingstatus/aggregated/{day}: training load balance
                     (low/high aerobic, anaerobic, with targets) and the optimal chronic load range
- running_tolerance  /metrics-service/metrics/runningtolerance/stats (daily)
- stamina            /metrics-service/metrics/stamina-curve/latest (running)
- ftp_running/_cycling  /biometric-service/stats/functionalThresholdPower/range: FTP history per sport
- power_to_weight    /biometric-service/stats/powerToWeight/range (history, every sport) and .../latest
- daily_events       /wellness-service/wellness/dailyEvents: movement the watch detected on its own
- calendar           /calendar-service/year/{y}/month/{m}: scheduled workouts, Garmin Coach sessions included
- workouts           /workout-service/workout/{id}: steps and targets of today's and the next workout
- training_plan      /trainingplan-service/trainingplan/fbt-adaptive|phased/{id}: the plan's own detail
- sensors            /device-service/sensors: paired sensors (heart-rate straps, ...) and their batteries
- last_sync          /device-service/deviceservice/mylastused: the watch's last upload
- activity_workouts  /activity-service/activity/{id}/workouts: the planned workout an activity followed

Everything is kept in /data/mcp/mcp.db (tables extra_*): each answer as it came (extra_raw, compressed
like the app's raw table), numbers per day (extra_daily, next to the app's daily table in the tools),
and "now" values (extra_current). Answers whose shape is not documented are read generically: every
number of every dated record becomes a metric named <dataset>.<field>, so nothing is lost while the
shape is learnt.

Recent data is fetched every `interval_s` (default an hour); history is filled in slowly backwards,
one request per tick, up to `history_days`.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import sqlite3
import threading
import time
import zlib
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Protocol, TypeGuard

from .store import GarminDB, unpack
from .unofficial import ConnectError, RateLimited, TokenNotReady


class Api(Protocol):
    """What the collector needs of Garmin Connect's API (unofficial.ConnectApi, or a fake in the tests)."""

    requests: int
    last_error: str | None

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any: ...


logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS extra_raw (dataset TEXT NOT NULL, key TEXT NOT NULL, fetched_at INTEGER NOT NULL,
    body BLOB NOT NULL, PRIMARY KEY (dataset, key)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS extra_daily (metric TEXT NOT NULL, day TEXT NOT NULL, value REAL NOT NULL,
    PRIMARY KEY (metric, day)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS extra_current (name TEXT PRIMARY KEY, fetched_at INTEGER NOT NULL, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS extra_progress (dataset TEXT PRIMARY KEY, last_fetch INTEGER, last_error TEXT,
    oldest TEXT, done INTEGER NOT NULL DEFAULT 0);
"""

WORKOUT_ITEM_TYPES = ("workout", "fbtAdaptiveWorkout")
RATE_LIMIT_PAUSE_S = 3600
TOKEN_WAIT_S = 300
# Fields that are identifiers or timestamps, not measurements
_NOT_MEASURES = re.compile(
    r"(Pk|PK|Id|ID|^id|^pk|[Vv]ersion|[Ss]equence|Timestamp(GMT|Local)?|^timestamp|Time(GMT|Local)"
    r"|Date|^date)$"
)
_DATE_KEYS = (
    "calendarDate",
    "date",
    "startDate",
    "from",
    "fromDate",
    "measurementDate",
    "startTimestampLocal",
)
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}")


# Reading answers ---------------------------------------------------------------


def _day(value: Any) -> str | None:
    text = str(value or "")
    return text[:10] if _DAY.match(text) else None


def _is_number(value: Any) -> TypeGuard[int | float]:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def measures(record: dict[str, Any]) -> dict[str, float]:
    """The numbers in a record that are measurements (not ids, versions or timestamps)."""
    return {
        k: float(v)
        for k, v in record.items()
        if _is_number(v) and not _NOT_MEASURES.search(k) and abs(v) < 1e11
    }


def scalars(record: Any) -> dict[str, Any]:
    """A record's plain fields (no nested objects), without empty ones."""
    if not isinstance(record, dict):
        return {}
    return {
        k: v
        for k, v in record.items()
        if isinstance(v, (str, int, float, bool)) and v != ""
    }


def dated_records(
    answer: Any, context: str | None = None, depth: int = 0
) -> Iterator[tuple[str, dict[str, Any], str | None]]:
    """Every dict in an answer that has a date and measurements: (day, record, the key it was under)."""
    if depth > 5:
        return
    if isinstance(answer, list):
        for item in answer:
            yield from dated_records(item, context, depth + 1)
    elif isinstance(answer, dict):
        day = next(
            (_day(answer.get(k)) for k in _DATE_KEYS if _day(answer.get(k))), None
        )
        if day is None and context and _day(context):
            day = _day(context)  # maps keyed by date: {"2026-01-01": {...}}
        if day and measures(answer):
            yield day, answer, context
        for key, value in answer.items():
            if isinstance(value, (dict, list)):
                yield from dated_records(value, key, depth + 1)


def _slug(text: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(text or "").lower()).strip("_")


def _primary(entries: Any) -> dict[str, Any]:
    """The primary training device's entry of a {deviceId: {...}} map (Garmin's per-device answers)."""
    values = [
        v
        for v in (entries.values() if isinstance(entries, dict) else entries or [])
        if isinstance(v, dict)
    ]
    return next(
        (v for v in values if v.get("primaryTrainingDevice")),
        values[0] if values else {},
    )


def _as_list(answer: Any, *keys: str) -> list[Any]:
    if isinstance(answer, list):
        return answer
    if isinstance(answer, dict):
        for key in keys:
            value = answer.get(key)
            if isinstance(value, list):
                return value
        lists = [v for v in answer.values() if isinstance(v, list)]
        if len(lists) == 1:
            return lists[0]
    return []


def trim_step(step: dict[str, Any]) -> dict[str, Any]:
    """One workout step, flattened (a repeat group keeps its steps)."""

    def key(value: Any, name: str) -> Any:
        return value.get(name) if isinstance(value, dict) else None

    if step.get("type") == "RepeatGroupDTO" or isinstance(
        step.get("workoutSteps"), list
    ):
        out = {
            "repeat": step.get("numberOfIterations"),
            "steps": [
                trim_step(s)
                for s in step.get("workoutSteps") or []
                if isinstance(s, dict)
            ],
        }
    else:
        out = {
            "type": key(step.get("stepType"), "stepTypeKey"),
            "description": step.get("description"),
            "end": key(step.get("endCondition"), "conditionTypeKey"),
            "end_value": step.get("endConditionValue"),
            "target": key(step.get("targetType"), "workoutTargetTypeKey"),
            "target_low": step.get("targetValueOne"),
            "target_high": step.get("targetValueTwo"),
            "zone": step.get("zoneNumber"),
        }
        if out["target"] in (None, "no.target"):
            for name in ("target", "target_low", "target_high", "zone"):
                out.pop(name, None)
        if out.get("end") == "lap.button":
            out.pop("end_value", None)
    return {
        k: (round(v, 2) if isinstance(v, float) else v)
        for k, v in out.items()
        if v is not None
    }


def workout_steps(workout: dict[str, Any]) -> dict[str, Any]:
    steps = []
    for segment in workout.get("workoutSegments") or []:
        if isinstance(segment, dict):
            steps += [
                trim_step(s)
                for s in segment.get("workoutSteps") or []
                if isinstance(s, dict)
            ]
    out = {
        "estimated_distance_m": workout.get("estimatedDistanceInMeters"),
        "estimated_duration_s": workout.get("estimatedDurationInSecs"),
        "description": workout.get("description"),
        "steps": steps,
    }
    return {k: v for k, v in out.items() if v not in (None, [], "")}


# Storage ---------------------------------------------------------------------------


class ExtraStore:
    """The extra_* tables in /data/mcp/mcp.db."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._db() as db:
            # WAL: the tools read this database (read-only) while the extras write to it
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    def _db(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        return db

    def put_raw(self, dataset: str, key: str, answer: Any) -> None:
        with self._lock, self._db() as db:
            db.execute(
                "INSERT OR REPLACE INTO extra_raw VALUES (?, ?, ?, ?)",
                (
                    dataset,
                    str(key),
                    int(time.time()),
                    zlib.compress(json.dumps(answer).encode()),
                ),
            )

    def raw(self, dataset: str, key: str) -> tuple[Any, int] | None:
        with self._db() as db:
            row = db.execute(
                "SELECT body, fetched_at FROM extra_raw WHERE dataset = ? AND key = ?",
                (dataset, str(key)),
            ).fetchone()
        return (unpack(row["body"]), row["fetched_at"]) if row else None

    def raw_keys(self, dataset: str) -> set[str]:
        with self._db() as db:
            return {
                r[0]
                for r in db.execute(
                    "SELECT key FROM extra_raw WHERE dataset = ?", (dataset,)
                )
            }

    def put_daily(self, rows: dict[tuple[str, str], float]) -> int:
        if not rows:
            return 0
        with self._lock, self._db() as db:
            db.executemany(
                "INSERT OR REPLACE INTO extra_daily VALUES (?, ?, ?)",
                [(metric, day, value) for (metric, day), value in rows.items()],
            )
        return len(rows)

    def latest(self, metric: str) -> tuple[str, float] | None:
        with self._db() as db:
            row = db.execute(
                "SELECT day, value FROM extra_daily WHERE metric = ? ORDER BY day DESC LIMIT 1",
                (metric,),
            ).fetchone()
        return (row["day"], row["value"]) if row else None

    def latest_with_prefix(self, prefix: str) -> dict[str, tuple[str, float]]:
        """{metric: (day, value)} of every metric starting with prefix, its newest day."""
        with self._db() as db:
            rows = db.execute(
                "SELECT metric, day, value FROM extra_daily d WHERE metric LIKE ? || '%' AND day ="
                " (SELECT MAX(day) FROM extra_daily e WHERE e.metric = d.metric)",
                (prefix,),
            ).fetchall()
        return {r["metric"]: (r["day"], r["value"]) for r in rows}

    def put_current(self, name: str, value: Any) -> None:
        with self._lock, self._db() as db:
            db.execute(
                "INSERT OR REPLACE INTO extra_current VALUES (?, ?, ?)",
                (name, int(time.time()), json.dumps(value, default=str)),
            )

    def current(self, name: str) -> Any:
        with self._db() as db:
            row = db.execute(
                "SELECT body FROM extra_current WHERE name = ?", (name,)
            ).fetchone()
        return json.loads(row["body"]) if row else None

    def current_names(self) -> dict[str, int]:
        with self._db() as db:
            return {
                r[0]: r[1]
                for r in db.execute(
                    "SELECT name, fetched_at FROM extra_current ORDER BY name"
                )
            }

    def progress(self) -> dict[str, dict[str, Any]]:
        with self._db() as db:
            return {
                r["dataset"]: dict(r)
                for r in db.execute("SELECT * FROM extra_progress ORDER BY dataset")
            }

    def note(
        self,
        dataset: str,
        error: str | None = None,
        oldest: str | None = None,
        done: bool | None = None,
        fetched: bool = True,
    ) -> None:
        with self._lock, self._db() as db:
            db.execute(
                "INSERT OR IGNORE INTO extra_progress (dataset) VALUES (?)", (dataset,)
            )
            if fetched:
                db.execute(
                    "UPDATE extra_progress SET last_fetch = ?, last_error = ? WHERE dataset = ?",
                    (int(time.time()), error, dataset),
                )
            elif error is not None:
                db.execute(
                    "UPDATE extra_progress SET last_error = ? WHERE dataset = ?",
                    (error, dataset),
                )
            if oldest is not None:
                db.execute(
                    "UPDATE extra_progress SET oldest = ? WHERE dataset = ?",
                    (oldest, dataset),
                )
            if done is not None:
                db.execute(
                    "UPDATE extra_progress SET done = ? WHERE dataset = ?",
                    (int(done), dataset),
                )


# Collecting -------------------------------------------------------------------------


class Collector:
    """Fetches the extras: recent values every `interval_s`, history backwards one request per tick."""

    def __init__(
        self,
        api: Api,
        store: ExtraStore,
        garmin_db: GarminDB,
        interval_s: float = 3600,
        history_days: int = 365,
        today: Callable[[], dt.date] = dt.date.today,
    ):
        self.api = api
        self.store = store
        self.garmin_db = garmin_db
        self.interval_s = interval_s
        self.history_days = max(0, int(history_days))
        self.today = today
        self.paused_until = 0.0
        self.note = "starting"
        self.last_cycle = 0.0
        self.changed = (
            threading.Event()
        )  # set after new data, so the MQTT publisher sends it at once
        self._backfills: dict[str, tuple[int, Callable[[dt.date, dt.date], None]]] = {
            # dataset: (days per request, fetch(first day, last day))
            "training_status": (1, lambda a, b: self.training_status(b)),
            "daily_events": (1, lambda a, b: self.daily_events(b)),
            "running_tolerance": (28, self.running_tolerance),
            "ftp_running": (365, lambda a, b: self.ftp("RUNNING", a, b)),
            "ftp_cycling": (365, lambda a, b: self.ftp("CYCLING", a, b)),
            "power_to_weight": (365, self.power_to_weight),
        }

    # One data set at a time ---------------------------------------------------------

    def _get(
        self, dataset: str, key: str, path: str, params: dict[str, Any] | None = None
    ) -> Any:
        answer = self.api.get(path, params)
        if answer is not None:
            self.store.put_raw(dataset, key, answer)
            if logger.isEnabledFor(logging.DEBUG):
                shape = (
                    sorted(answer)[:30]
                    if isinstance(answer, dict)
                    else f"list of {len(answer)}"
                    if isinstance(answer, list)
                    else type(answer).__name__
                )
                logger.debug("%s %s: %s", dataset, key, shape)
        return answer

    def training_status(self, day: dt.date) -> None:
        answer = self._get(
            "training_status",
            day.isoformat(),
            f"/metrics-service/metrics/trainingstatus/aggregated/{day.isoformat()}",
        )
        if not isinstance(answer, dict):
            return
        rows: dict[tuple[str, str], float] = {}
        balance = _primary(
            (answer.get("mostRecentTrainingLoadBalance") or {}).get(
                "metricsTrainingLoadBalanceDTOMap"
            )
        )
        balance_day = _day(balance.get("calendarDate"))
        names = {
            "monthlyLoadAerobicLow": "load_low_aerobic",
            "monthlyLoadAerobicHigh": "load_high_aerobic",
            "monthlyLoadAnaerobic": "load_anaerobic",
        }
        if balance_day:
            for key, metric in names.items():
                for suffix, field in (
                    ("", key),
                    ("_min", f"{key}TargetMin"),
                    ("_max", f"{key}TargetMax"),
                ):
                    value = balance.get(field)
                    if _is_number(value):
                        rows[(metric + suffix, balance_day)] = float(value)
        status = _primary(
            (answer.get("mostRecentTrainingStatus") or {}).get(
                "latestTrainingStatusData"
            )
        )
        status_day = _day(status.get("calendarDate"))
        load = status.get("acuteTrainingLoadDTO") or {}
        if status_day:
            for field, metric in (
                ("minTrainingLoadChronic", "load_chronic_min"),
                ("maxTrainingLoadChronic", "load_chronic_max"),
                ("fitnessTrend", "fitness_trend"),
            ):
                value = load.get(field) if field in load else status.get(field)
                if _is_number(value):
                    rows[(metric, status_day)] = float(value)
        self.store.put_daily(rows)
        if day >= self.today() - dt.timedelta(days=1):
            if balance_day:
                self.store.put_current(
                    "training_load_balance",
                    {
                        "day": balance_day,
                        "feedback": balance.get("trainingBalanceFeedbackPhrase"),
                        **{
                            metric + suffix: balance.get(field)
                            for key, metric in names.items()
                            for suffix, field in (
                                ("", key),
                                ("_min", f"{key}TargetMin"),
                                ("_max", f"{key}TargetMax"),
                            )
                        },
                    },
                )
            if status_day:
                self.store.put_current(
                    "training_status_detail",
                    {
                        "day": status_day,
                        "status_phrase": status.get("trainingStatusFeedbackPhrase"),
                        "sport": status.get("sport"),
                        "fitness_trend": status.get("fitnessTrend"),
                        "paused": status.get("trainingPaused"),
                        "acwr_status": load.get("acwrStatus"),
                        "load_acute": load.get("dailyTrainingLoadAcute"),
                        "load_chronic": load.get("dailyTrainingLoadChronic"),
                        "load_chronic_min": load.get("minTrainingLoadChronic"),
                        "load_chronic_max": load.get("maxTrainingLoadChronic"),
                        "acwr": load.get("dailyAcuteChronicWorkloadRatio"),
                    },
                )

    def _generic(
        self,
        dataset: str,
        answer: Any,
        prefix: str | None = None,
        by: str | None = None,
    ) -> dict[str, Any]:
        """Every dated record's numbers as <prefix>.<field> (or <prefix>_<record[by]>.<field>) metrics."""
        rows: dict[tuple[str, str], float] = {}
        newest: dict[str, tuple[str, dict[str, Any]]] = {}
        for day, record, context in dated_records(answer):
            name = prefix or dataset
            if by:
                group = _slug(record.get(by) or context)
                if group and not _day(group):
                    name = f"{name}_{group}"
            for field, value in measures(record).items():
                rows[(f"{name}.{field}", day)] = value
            if day >= newest.get(name, ("", {}))[0]:
                newest[name] = (day, record)
        self.store.put_daily(rows)
        return {
            name: {"day": day, **scalars(record)}
            for name, (day, record) in newest.items()
        }

    def running_tolerance(self, first: dt.date, last: dt.date) -> None:
        answer = self._get(
            "running_tolerance",
            f"{first}_{last}",
            "/metrics-service/metrics/runningtolerance/stats",
            {
                "startDate": first.isoformat(),
                "endDate": last.isoformat(),
                "aggregation": "daily",
            },
        )
        newest = self._generic("running_tolerance", answer)
        if newest and last >= self.today() - dt.timedelta(days=1):
            self.store.put_current("running_tolerance", newest.get("running_tolerance"))

    def stamina(self, day: dt.date) -> None:
        answer = self._get(
            "stamina",
            day.isoformat(),
            "/metrics-service/metrics/stamina-curve/latest",
            {"calendarDate": day.isoformat(), "sportType": "running"},
        )
        if not isinstance(answer, dict) or not answer:
            return
        values = scalars(answer)
        when = (
            next((_day(answer.get(k)) for k in _DATE_KEYS if _day(answer.get(k))), None)
            or day.isoformat()
        )
        self.store.put_daily(
            {(f"stamina.{k}", when): v for k, v in measures(values).items()}
        )
        curves = {k: len(v) for k, v in answer.items() if isinstance(v, list)}
        self.store.put_current(
            "stamina",
            {"day": when, **values, **({"curve_points": curves} if curves else {})},
        )

    def ftp(self, sport: str, first: dt.date, last: dt.date) -> None:
        answer = self._get(
            f"ftp_{sport.lower()}",
            f"{first}_{last}",
            f"/biometric-service/stats/functionalThresholdPower/range/{first}/{last}",
            {"sport": sport, "aggregation": "daily", "aggregationStrategy": "LATEST"},
        )
        self._generic(f"ftp_{sport.lower()}", answer)

    def power_to_weight(self, first: dt.date, last: dt.date) -> None:
        answer = self._get(
            "power_to_weight",
            f"{first}_{last}",
            f"/biometric-service/stats/powerToWeight/range/{first}/{last}",
            {"aggregation": "daily"},
        )
        self._generic("power_to_weight", answer, "ptw", by="sport")

    def power_to_weight_latest(self, day: dt.date) -> None:
        answer = self._get(
            "power_to_weight_latest",
            day.isoformat(),
            f"/biometric-service/biometric/powerToWeight/latest/{day.isoformat()}",
        )
        entries = [e for e in _as_list(answer) if isinstance(e, dict)] or (
            [answer] if isinstance(answer, dict) else []
        )
        if entries:
            self.store.put_current("power_to_weight", [scalars(e) for e in entries])

    def daily_events(self, day: dt.date) -> None:
        answer = self._get(
            "daily_events",
            day.isoformat(),
            "/wellness-service/wellness/dailyEvents",
            {"calendarDate": day.isoformat()},
        )
        if answer is None:
            return
        events = [
            e
            for e in _as_list(answer, "dailyEvents", "events", "calendarEvents")
            if isinstance(e, dict)
        ]
        seconds = 0.0
        for event in events:
            if _is_number(event.get("durationInMillis")):
                seconds += event["durationInMillis"] / 1000
            elif _is_number(event.get("durationInSeconds")):
                seconds += event["durationInSeconds"]
            elif _is_number(event.get("duration")):
                # Seconds, unless it is too large to be (then milliseconds)
                seconds += (
                    event["duration"] / 1000
                    if event["duration"] > 86_400
                    else event["duration"]
                )
        key = day.isoformat()
        self.store.put_daily(
            {
                ("moves_detected", key): float(len(events)),
                ("moves_detected_min", key): round(seconds / 60, 1),
            }
        )
        if day >= self.today() - dt.timedelta(days=1):
            self.store.put_current(
                "detected_moves_" + ("today" if day == self.today() else "yesterday"),
                {
                    "day": key,
                    "count": len(events),
                    "minutes": round(seconds / 60, 1),
                    "events": [scalars(e) for e in events][:20],
                },
            )

    def calendar(self, today: dt.date) -> None:
        items: dict[tuple[Any, ...], dict[str, Any]] = {}
        months = [
            (today.year, today.month),
            (today.year + today.month // 12, today.month % 12 + 1),
        ]
        if today.day <= 28:  # the last 4 weeks reach back into last month
            back = today - dt.timedelta(days=28)
            if (back.year, back.month) != months[0]:
                months.insert(0, (back.year, back.month))
        for year, month in months:
            answer = self._get(
                "calendar",
                f"{year}-{month:02d}",
                f"/calendar-service/year/{year}/month/{month - 1}",
            )
            for item in (
                answer.get("calendarItems") or [] if isinstance(answer, dict) else []
            ):
                if isinstance(item, dict):
                    items[(item.get("id"), item.get("itemType"), item.get("date"))] = (
                        item
                    )
        workouts = sorted(
            (
                i
                for i in items.values()
                if i.get("itemType") in WORKOUT_ITEM_TYPES and _day(i.get("date"))
            ),
            key=lambda i: i["date"],
        )
        trimmed = [
            {k: v for k, v in scalars(w).items() if v is not None} for w in workouts
        ]
        upcoming = [w for w in trimmed if w["date"] >= today.isoformat()]
        for workout in upcoming[:2]:
            workout_id = workout.get("workoutId")
            if (
                isinstance(workout_id, int)
                and not isinstance(workout_id, bool)
                and workout_id > 0
            ):
                detail = self.workout(workout_id)
                if detail:
                    workout.update(workout_steps(detail))
        past = [
            w
            for w in trimmed
            if (today - dt.timedelta(days=28)).isoformat()
            <= w["date"]
            < today.isoformat()
        ]
        self.store.put_current(
            "scheduled_workouts", {"upcoming": upcoming[:14], "past_4_weeks": past}
        )
        self.store.put_current("plan_adherence", self._adherence(past))

    def _adherence(self, planned: list[dict[str, Any]]) -> dict[str, Any]:
        """Which planned workouts of the last 4 weeks have an activity of the same sport on their day."""
        days = sorted({w["date"] for w in planned})
        done_by_day: dict[str, list[str]] = {}
        if days:
            for row in self.garmin_db.query(
                "SELECT day, type FROM activities WHERE day >= ? AND day <= ?",
                (days[0], days[-1]),
            ):
                done_by_day.setdefault(row["day"], []).append(row["type"] or "")
        done, missed = 0, []
        for workout in planned:
            sport = str(workout.get("sportTypeKey") or "").lower()
            types = done_by_day.get(workout["date"], [])
            if any(not sport or sport in t or t in sport for t in types):
                done += 1
            else:
                missed.append(
                    {
                        "date": workout["date"],
                        "title": workout.get("title"),
                        "sport": sport or None,
                    }
                )
        return {
            "planned": len(planned),
            "done": done,
            "missed": missed,
            "percent": round(100 * done / len(planned)) if planned else None,
        }

    def workout(self, workout_id: int) -> dict[str, Any] | None:
        """A workout's definition, fetched once a day at most."""
        cached = self.store.raw("workouts", str(workout_id))
        if (
            cached
            and time.time() - cached[1] < 20 * 3600
            and isinstance(cached[0], dict)
        ):
            return cached[0]
        answer = self._get(
            "workouts", str(workout_id), f"/workout-service/workout/{workout_id}"
        )
        return answer if isinstance(answer, dict) else None

    def training_plan(self) -> None:
        row = self.garmin_db.one(
            "SELECT body FROM snapshots WHERE name = 'training_plans'"
        )
        plans = _as_list(unpack(row["body"]) if row else None, "trainingPlanList")
        active = [
            p
            for p in plans
            if isinstance(p, dict)
            and str((p.get("trainingStatus") or {}).get("statusKey") or "").lower()
            not in ("completed", "cancelled", "deleted")
        ]
        if not active:
            self.store.put_current("training_plan", None)
            return
        plan = active[0]
        plan_id = plan.get("trainingPlanId")
        kind = (
            "fbt-adaptive"
            if "ADAPTIVE" in str(plan.get("trainingPlanCategory") or "").upper()
            else "phased"
        )
        detail = self._get(
            "training_plan",
            str(plan_id),
            f"/trainingplan-service/trainingplan/{kind}/{plan_id}",
        )
        detail = detail if isinstance(detail, dict) else {}
        merged = {**scalars(plan), **scalars(detail)}
        today = self.today()
        start, end = _day(merged.get("startDate")), _day(merged.get("endDate"))
        out: dict[str, Any] = {
            k: merged.get(k)
            for k in (
                "trainingPlanId",
                "name",
                "trainingPlanCategory",
                "durationInWeeks",
                "avgWeeklyWorkouts",
                "startDate",
                "endDate",
            )
            if merged.get(k) is not None
        }
        out["status"] = (plan.get("trainingStatus") or {}).get("statusKey")
        out["level"] = (plan.get("trainingLevel") or {}).get("levelKey")
        if start:
            out["week"] = (today - dt.date.fromisoformat(start)).days // 7 + 1
        if end:
            out["days_left"] = (dt.date.fromisoformat(end) - today).days
        for key in ("adaptivePlanPhases", "planPhases", "phases"):
            phases = [p for p in detail.get(key) or [] if isinstance(p, dict)]
            for phase in phases:
                a = _day(phase.get("startDate") or phase.get("phaseStartDate"))
                b = _day(phase.get("endDate") or phase.get("phaseEndDate"))
                if a and b and a <= today.isoformat() <= b:
                    out["phase"] = {k: v for k, v in scalars(phase).items()}
            if phases:
                out["phases"] = len(phases)
        out["detail_fields"] = sorted(
            k for k, v in detail.items() if v not in (None, [], {})
        )[:60]
        self.store.put_current("training_plan", out)

    def sensors(self) -> None:
        answer = self._get("sensors", "now", "/device-service/sensors")
        if answer is not None:
            self.store.put_current(
                "paired_sensors",
                [
                    scalars(s)
                    for s in _as_list(answer, "sensors")
                    if isinstance(s, dict)
                ],
            )

    def last_sync(self) -> None:
        answer = self._get(
            "last_sync", "now", "/device-service/deviceservice/mylastused"
        )
        if isinstance(answer, dict):
            upload = answer.get("lastUsedDeviceUploadTime")
            synced = (
                dt.datetime.fromtimestamp(float(upload) / 1000, dt.UTC).isoformat()
                if _is_number(upload)
                else None
            )
            self.store.put_current(
                "last_sync",
                {"device": answer.get("lastUsedDeviceName"), "synced": synced},
            )

    def activity_workouts(self) -> None:
        """For recent activities: the planned workout each followed, fetched once per activity."""
        since = (self.today() - dt.timedelta(days=3)).isoformat()
        known = self.store.raw_keys("activity_workouts")
        recent = self.garmin_db.query(
            "SELECT id, day, name, type FROM activities WHERE day >= ? ORDER BY start_ts DESC",
            (since,),
        )
        for activity in recent[:5]:
            if str(activity["id"]) not in known:
                answer = self.api.get(
                    f"/activity-service/activity/{activity['id']}/workouts"
                )
                self.store.put_raw(
                    "activity_workouts",
                    str(activity["id"]),
                    answer if answer is not None else [],
                )
        for activity in recent:
            cached = self.store.raw("activity_workouts", str(activity["id"]))
            entries = [
                e
                for e in _as_list(cached[0] if cached else None)
                if isinstance(e, dict)
            ] or (
                [cached[0]]
                if cached and isinstance(cached[0], dict) and cached[0]
                else []
            )
            if entries:
                self.store.put_current(
                    "last_workout_followed",
                    {
                        "activity_id": activity["id"],
                        "activity": activity["name"],
                        "day": activity["day"],
                        **scalars(entries[0]),
                    },
                )
                return

    # Scheduling ----------------------------------------------------------------------

    def recent(self) -> None:
        """Everything recent, in one go. Raises TokenNotReady / RateLimited to stop the round."""
        today = self.today()
        yesterday = today - dt.timedelta(days=1)

        def both(fetch: Callable[[dt.date], None]) -> Callable[[], None]:
            def run() -> None:
                fetch(today)
                fetch(yesterday)

            return run

        def power_to_weight() -> None:
            self.power_to_weight(today - dt.timedelta(days=30), today)
            self.power_to_weight_latest(today)

        steps: list[tuple[str, Callable[[], None]]] = [
            ("training_status", both(self.training_status)),
            (
                "running_tolerance",
                lambda: self.running_tolerance(today - dt.timedelta(days=13), today),
            ),
            ("stamina", lambda: self.stamina(today)),
            (
                "ftp_running",
                lambda: self.ftp("RUNNING", today - dt.timedelta(days=30), today),
            ),
            (
                "ftp_cycling",
                lambda: self.ftp("CYCLING", today - dt.timedelta(days=30), today),
            ),
            ("power_to_weight", power_to_weight),
            ("daily_events", both(self.daily_events)),
            ("calendar", lambda: self.calendar(today)),
            ("training_plan", self.training_plan),
            ("sensors", self.sensors),
            ("last_sync", self.last_sync),
            ("activity_workouts", self.activity_workouts),
        ]
        for name, step in steps:
            try:
                step()
                self.store.note(name)
            except (TokenNotReady, RateLimited):
                raise
            except ConnectError as e:
                self.store.note(name, error=str(e))
                logger.warning("Extras, %s: %s", name, e)
            except Exception as e:  # one data set's surprise must not stop the others
                self.store.note(name, error=f"{type(e).__name__}: {e}")
                logger.exception("Extras, %s failed", name)
        self.last_cycle = time.time()
        self.changed.set()

    def backfill_step(self) -> bool:
        """One request of history for the data set with the most left to fetch. False when all are done."""
        if not self.history_days:
            return False
        start_of_history = self.today() - dt.timedelta(days=self.history_days)
        progress = self.store.progress()
        todo = []
        for name, (days, fetch) in self._backfills.items():
            entry = progress.get(name) or {}
            if entry.get("done"):
                continue
            # Recent rounds cover the last month; history starts below it
            oldest = (
                dt.date.fromisoformat(entry["oldest"])
                if entry.get("oldest")
                else self.today() - dt.timedelta(days=30)
            )
            if oldest <= start_of_history:
                self.store.note(name, done=True, fetched=False)
                continue
            todo.append((oldest, name, days, fetch))
        if not todo:
            return False
        oldest, name, days, fetch = max(todo)  # the one furthest from done
        first = max(start_of_history, oldest - dt.timedelta(days=days))
        try:
            fetch(first, oldest - dt.timedelta(days=1))
            self.store.note(name, oldest=first.isoformat(), fetched=False)
        except (TokenNotReady, RateLimited):
            raise
        except ConnectError as e:
            # Skip the window: a range Garmin refuses (too old, no data) must not stop the history
            self.store.note(
                name,
                oldest=first.isoformat(),
                error=f"history {first}: {e}",
                fetched=False,
            )
        return True

    def tick(self) -> None:
        if time.time() < self.paused_until:
            return
        try:
            if time.time() - self.last_cycle >= self.interval_s:
                self.note = "fetching recent data"
                self.recent()
                self.note = "running"
            elif self.backfill_step():
                self.note = "running; filling in history"
            else:
                self.note = "running; history complete"
        except TokenNotReady as e:
            self.paused_until = time.time() + TOKEN_WAIT_S
            self.note = f"waiting: {e}"
        except RateLimited:
            self.paused_until = time.time() + RATE_LIMIT_PAUSE_S
            self.note = "paused for an hour: Garmin asked to slow down (HTTP 429)"
            logger.warning("Extras: %s", self.note)

    def run_forever(self, stop: threading.Event, tick_s: float = 60) -> None:
        logger.info(
            "Extras started: recent data every %s min, history %s days",
            round(self.interval_s / 60),
            self.history_days,
        )
        while not stop.is_set():
            self.tick()
            stop.wait(tick_s)

    def status(self) -> dict[str, Any]:
        return {
            "state": self.note,
            "paused_until": dt.datetime.fromtimestamp(self.paused_until)
            .astimezone()
            .isoformat(timespec="minutes")
            if self.paused_until > time.time()
            else None,
            "requests_since_start": self.api.requests,
            "last_error": self.api.last_error,
            "datasets": self.store.progress(),
        }
