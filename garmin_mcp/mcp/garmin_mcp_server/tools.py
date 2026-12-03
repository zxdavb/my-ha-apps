"""The tools, as plain functions over GarminDB and FitStore (server.py exposes them over MCP)."""

from __future__ import annotations

import datetime as dt
import json
import time
from typing import Any

from . import glossary
from .fitstore import FitStore, summarize
from .official import ApiError, NotConfigured
from .store import GarminDB, unpack

INTRADAY_KINDS = {
    "hr": "Heart rate through the day (5-minute averages, bpm)",
    "stress": "Stress level through the day (5-minute averages, 0-100)",
    "bb": "Body Battery through the day (5-minute averages, 0-100)",
    "resp": "Respiration through the day (5-minute averages, breaths/min)",
    "steps": "Steps per 15 minutes",
    "sleep": "The night ending on this day: sleep stages and readings through the night",
}
MAX_OUTPUT_CHARS = 200_000
# Readings through the night are stored about every minute; averaged into 5-minute steps by default
SLEEP_INTERVAL_MIN = 5


class ToolError(ValueError):
    """A problem the assistant can fix by asking differently; shown to it as the tool's error."""


def _date(value: str | None, name: str, default: dt.date | None = None) -> dt.date:
    if not value:
        if default is None:
            raise ToolError(f"{name} is required (YYYY-MM-DD)")
        return default
    try:
        return dt.date.fromisoformat(str(value)[:10])
    except ValueError as e:
        raise ToolError(f"{name} must be a date like 2026-01-31, not {value!r}") from e


def _clock(minutes: float) -> str:
    minutes = int(round(minutes)) % 1440
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _round(value: Any, digits: int = 2) -> Any:
    return round(value, digits) if isinstance(value, float) else value


class Tools:
    def __init__(
        self,
        db: GarminDB,
        fits: FitStore,
        extras: Any = None,
        collector: Any = None,
        publisher: Any = None,
    ):
        self.db = db
        self.fits = fits
        self.extras = extras  # extras.ExtraStore: the "now" values the extras keep
        self.collector = collector  # extras.Collector, for its status
        self.publisher = publisher  # publish.MqttPublisher, for its status

    # Overview --------------------------------------------------------------

    def get_status(self) -> dict[str, Any]:
        counts = self.db.one(
            "SELECT (SELECT COUNT(DISTINCT day) FROM daily) AS days_with_data, (SELECT MIN(day) FROM daily) AS first_day,"
            " (SELECT MAX(day) FROM daily) AS last_day, (SELECT COUNT(*) FROM activities) AS activities,"
            " (SELECT COUNT(*) FROM tracks) AS gps_tracks, (SELECT COUNT(*) FROM activity_details) AS activity_details,"
            " (SELECT COUNT(*) FROM intraday) AS intraday_days, (SELECT COUNT(*) FROM events) AS events"
        )
        datasets = self.db.query(
            "SELECT p.dataset, p.oldest, c.newest AS complete_up_to, p.done AS history_complete, p.rows,"
            " p.last_fetch, p.last_error FROM progress p LEFT JOIN coverage c ON c.dataset = p.dataset ORDER BY p.dataset"
        )
        last_fetch = max((d["last_fetch"] or 0 for d in datasets), default=0)
        for d in datasets:
            d["history_complete"] = bool(d["history_complete"])
            d["last_fetch"] = _iso_ts(d["last_fetch"])
        return {
            "today": dt.date.today().isoformat(),
            "database": counts,
            "last_update_from_garmin": _iso_ts(last_fetch),
            "minutes_since_last_update": round((time.time() - last_fetch) / 60)
            if last_fetch
            else None,
            "freshness_note": (
                "Data comes from the Garmin Connect app's database, updated every 30 minutes by default. The last 2-14"
                " days of each data set are fetched again on every update, so recent days can still change."
            ),
            "datasets": datasets,
            "official_api": {
                "configured": self.fits.api.configured,
                "last_error": self.fits.api.last_error,
                "requests_since_start": self.fits.api.requests,
            },
            "activity_files": self.fits.stats(),
            "extras": self.collector.status() if self.collector else "off",
            "mqtt": self.publisher.status() if self.publisher else "off",
        }

    def describe_database(self) -> dict[str, Any]:
        with self.db.connect() as db:
            tables = {}
            for (name,) in db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
            ):
                tables[name] = [
                    f"{r[1]} {r[2]}" for r in db.execute(f"PRAGMA table_info({name})")
                ]
            intraday = [r[0] for r in db.execute("SELECT DISTINCT kind FROM intraday")]
            events = [r[0] for r in db.execute("SELECT DISTINCT kind FROM events")]
            snapshots = [
                r[0] for r in db.execute("SELECT name FROM snapshots ORDER BY name")
            ]
            raw = [
                dict(r)
                for r in db.execute(
                    "SELECT dataset, COUNT(*) AS answers FROM raw GROUP BY dataset"
                )
            ]
            if self.db.has_extra:
                for (name,) in db.execute(
                    "SELECT name FROM extra.sqlite_master WHERE type = 'table' ORDER BY name"
                ):
                    tables[f"extra.{name}"] = [
                        f"{r[1]} {r[2]}"
                        for r in db.execute(f"PRAGMA extra.table_info({name})")
                    ]
                extra_raw = [
                    dict(r)
                    for r in db.execute(
                        "SELECT dataset, COUNT(*) AS answers FROM extra.extra_raw GROUP BY dataset"
                    )
                ]
            else:
                extra_raw = []
        return {
            "tables": tables,
            "notes": {
                "daily": "One value per (metric, day). Use list_metrics for names, meanings and units.",
                "activities": "One row per activity; distance_m metres, duration_s/moving_s seconds, avg_speed m/s,"
                " start_ts epoch seconds UTC, start_local local time, body = Garmin's answer (compressed).",
                "tracks": "points = JSON [[lat, lon, ...], ...], thinned.",
                "activity_details": "body = Garmin's splits/details/weather/sets answers (compressed).",
                "intraday": "data = JSON; see get_intraday for the kinds and their shape.",
                "events": "body = JSON text (weigh-ins, blood pressure, badges, ECG, ...).",
                "snapshots": "Things that only exist as 'now' (gear, devices, records, lifetime totals); body compressed.",
                "raw": "Every Garmin answer kept as it came, keyed (dataset, 'start_end'); body compressed.",
                "compressed": "Compressed columns (raw.body, activities.body, activity_details.body, snapshots.body,"
                " extra.extra_raw.body) are readable in query_sql with unpack(column), e.g."
                " json_extract(unpack(body), '$.x').",
                "extra": "The MCP server's own data, fetched with the app's sign-in (training load balance, running"
                " tolerance, stamina, FTP and power-to-weight history, detected movement, the workout"
                " calendar, training plan, paired sensors): extra.extra_daily (same shape as daily; its"
                " metrics are in list_metrics), extra.extra_current (now values, JSON text; get_snapshot"
                " reads them), extra.extra_raw (each answer as Garmin sent it), extra.extra_progress,"
                " extra.fit_files (the FIT file index).",
            },
            "intraday_kinds": intraday,
            "event_kinds": events,
            "snapshot_names": snapshots,
            "raw_answers_by_dataset": raw,
            "extra_raw_answers_by_dataset": extra_raw,
            "extra_now_values": sorted(self.extras.current_names())
            if self.extras
            else [],
        }

    def list_metrics(self) -> list[dict[str, Any]]:
        rows = self.db.query(
            f"SELECT metric, COUNT(*) AS days, MIN(day) AS first_day, MAX(day) AS last_day FROM {self.db.daily_source()}"
            " GROUP BY metric ORDER BY metric"
        )
        return [{**r, **glossary.describe(r["metric"])} for r in rows]

    # Days and series -------------------------------------------------------

    def get_daily_series(
        self,
        metrics: list[str],
        start: str,
        end: str | None = None,
        bucket: str = "day",
        stat: str = "avg",
    ) -> dict[str, Any]:
        if not metrics:
            raise ToolError("give at least one metric (see list_metrics)")
        first = _date(start, "start")
        last = _date(end, "end", dt.date.today())
        if last < first:
            raise ToolError("end is before start")
        if bucket not in ("day", "week", "month", "year"):
            raise ToolError("bucket must be day, week, month or year")
        if stat not in ("avg", "sum", "min", "max", "count"):
            raise ToolError("stat must be avg, sum, min, max or count")
        key = {
            "day": "day",
            "week": "date(day, '-' || ((CAST(strftime('%w', day) AS INTEGER) + 6) % 7) || ' days')",
            "month": "substr(day, 1, 7)",
            "year": "substr(day, 1, 4)",
        }[bucket]
        marks = ",".join("?" * len(metrics))
        rows = self.db.query(
            f"SELECT metric, {key} AS period, {stat.upper()}(value) AS value, COUNT(*) AS n FROM {self.db.daily_source()}"
            f" WHERE metric IN ({marks}) AND day >= ? AND day <= ? GROUP BY metric, period ORDER BY metric, period",
            (*metrics, first.isoformat(), last.isoformat()),
        )
        series: dict[str, list[Any]] = {m: [] for m in metrics}
        for r in rows:
            point = [r["period"], _round(r["value"])]
            if bucket != "day":
                point.append(r["n"])
            series[r["metric"]].append(point)
        unknown = [m for m in metrics if not series[m]]
        return {
            "bucket": bucket,
            "stat": stat if bucket != "day" else "value",
            "point_format": "[period, value]"
            if bucket == "day"
            else "[period start, value, days with data]",
            "metrics": {
                m: {**glossary.describe(m), "points": series[m]} for m in metrics
            },
            "no_data": unknown,
        }

    def get_day(self, day: str) -> dict[str, Any]:
        date = _date(day, "day").isoformat()
        values = self.db.query(
            f"SELECT metric, value FROM {self.db.daily_source()} WHERE day = ? ORDER BY metric",
            (date,),
        )
        activities = self._activity_rows("WHERE day = ?", (date,), "start_ts", 50)
        events = self.db.query(
            "SELECT kind, id, ts, body FROM events WHERE day = ? ORDER BY ts", (date,)
        )
        intraday = [
            r["kind"]
            for r in self.db.query("SELECT kind FROM intraday WHERE day = ?", (date,))
        ]
        return {
            "day": date,
            "metrics": {
                v["metric"]: {
                    "value": _round(v["value"]),
                    "unit": glossary.describe(v["metric"])["unit"],
                }
                for v in values
            },
            "activities": activities,
            "events": [
                {"kind": e["kind"], "id": e["id"], **_loads(e["body"])} for e in events
            ],
            "intraday_available": intraday,
        }

    def get_intraday(
        self, kind: str, day: str, interval_min: int | None = None
    ) -> dict[str, Any]:
        if kind not in INTRADAY_KINDS:
            raise ToolError(f"kind must be one of: {', '.join(INTRADAY_KINDS)}")
        if interval_min is not None and not 1 <= int(interval_min) <= 240:
            raise ToolError("interval_min must be 1 to 240")
        date = _date(day, "day").isoformat()
        row = self.db.one(
            "SELECT data FROM intraday WHERE kind = ? AND day = ?", (kind, date)
        )
        if not row:
            return {
                "day": date,
                "kind": kind,
                "available": False,
                "note": "Not stored for this day (data set off, not imported yet, or nothing recorded).",
            }
        data = json.loads(row["data"])
        if kind != "sleep":
            points = _bucket(data, interval_min) if interval_min else data
            out: dict[str, Any] = {
                "day": date,
                "kind": kind,
                "description": INTRADAY_KINDS[kind],
                "points": [[_clock(m), v] for m, v in points],
                "point_format": "[local time HH:MM, value]",
            }
            if interval_min:
                out["interval_min"] = int(interval_min)
            return out
        interval = int(interval_min or SLEEP_INTERVAL_MIN)
        return {
            "day": date,
            "kind": kind,
            "description": INTRADAY_KINDS[kind],
            **_night(data, interval),
        }

    # Activities ------------------------------------------------------------

    _ACTIVITY_COLUMNS = (
        "id, day, start_local, type, name, location, ROUND(distance_m / 1000.0, 2) AS distance_km,"
        " ROUND(duration_s / 60.0, 1) AS duration_min, ROUND(moving_s / 60.0, 1) AS moving_min,"
        " ROUND(elevation_gain_m) AS climb_m, ROUND(avg_hr) AS avg_hr, ROUND(max_hr) AS max_hr,"
        " ROUND(avg_speed * 3.6, 2) AS avg_kmh, ROUND(calories) AS calories, steps, ROUND(training_load, 1) AS training_load,"
        " ROUND(aerobic_te, 1) AS aerobic_te, ROUND(anaerobic_te, 1) AS anaerobic_te, ROUND(vo2max, 1) AS vo2max, has_track"
    )

    def _activity_rows(
        self, where: str, params: tuple[Any, ...], order: str, limit: int
    ) -> list[dict[str, Any]]:
        return self.db.query(
            f"SELECT {self._ACTIVITY_COLUMNS} FROM activities {where} ORDER BY {order} LIMIT ?",
            (*params, int(limit)),
        )

    def search_activities(
        self,
        start: str | None = None,
        end: str | None = None,
        activity_type: str | None = None,
        text: str | None = None,
        min_distance_km: float | None = None,
        min_duration_min: float | None = None,
        order: str = "newest",
        limit: int = 50,
    ) -> dict[str, Any]:
        clauses: list[str] = []
        params: list[Any] = []
        if start:
            clauses.append("day >= ?")
            params.append(_date(start, "start").isoformat())
        if end:
            clauses.append("day <= ?")
            params.append(_date(end, "end").isoformat())
        if activity_type:
            clauses.append("(type = ? OR type LIKE ?)")
            params += [activity_type, f"%{activity_type}%"]
        if text:
            clauses.append("(name LIKE ? OR location LIKE ?)")
            params += [f"%{text}%", f"%{text}%"]
        if min_distance_km is not None:
            clauses.append("distance_m >= ?")
            params.append(float(min_distance_km) * 1000)
        if min_duration_min is not None:
            clauses.append("duration_s >= ?")
            params.append(float(min_duration_min) * 60)
        orders = {
            "newest": "start_ts DESC",
            "oldest": "start_ts",
            "longest": "duration_s DESC",
            "farthest": "distance_m DESC",
            "hardest": "training_load DESC",
        }
        if order not in orders:
            raise ToolError(f"order must be one of: {', '.join(orders)}")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        limit = max(1, min(int(limit), 500))
        total = self.db.scalar(
            f"SELECT COUNT(*) FROM activities {where}", tuple(params)
        )
        types = self.db.query(
            "SELECT type, COUNT(*) AS n FROM activities GROUP BY type ORDER BY n DESC"
        )
        return {
            "matching": total,
            "returned": min(total or 0, limit),
            "activities": self._activity_rows(
                where, tuple(params), orders[order], limit
            ),
            "activity_types_in_database": {t["type"]: t["n"] for t in types},
        }

    def get_activity(
        self, activity_id: int, include_samples: bool = False, max_samples: int = 300
    ) -> dict[str, Any]:
        rows = self._activity_rows("WHERE id = ?", (int(activity_id),), "start_ts", 1)
        if not rows:
            raise ToolError(
                f"no activity {activity_id} in the database (see search_activities)"
            )
        result: dict[str, Any] = dict(rows[0])
        body = (
            unpack(
                self.db.scalar(
                    "SELECT body FROM activities WHERE id = ?", (int(activity_id),)
                )
            )
            or {}
        )
        zones = [body.get(f"hrTimeInZone_{i}") for i in range(1, 6)]
        if any(z is not None for z in zones):
            result["hr_zones"] = self._hr_zones(zones, result.get("type"))
        result["summary_extra"] = {
            k: _round(v)
            for k, v in body.items()
            if k in _ACTIVITY_EXTRAS and v is not None
        }
        details = unpack(
            self.db.scalar(
                "SELECT body FROM activity_details WHERE activity_id = ?",
                (int(activity_id),),
            )
        )
        if details is None:
            result["details"] = (
                "not fetched yet by the Garmin Connect app (activity details data set)"
            )
        else:
            result["laps"] = _laps(details.get("splits"))
            sets = _sets(details.get("sets"))
            if sets:
                result["strength_sets"] = sets
            weather = details.get("weather")
            if isinstance(weather, dict):
                result["weather"] = _weather(weather)
            if include_samples:
                result["samples"] = _samples(details.get("details"), max_samples)
        entry = self.fits.entry(int(activity_id))
        result["activity_file"] = (
            entry["status"]
            if entry
            else "not fetched yet (get_activity_fit fetches it)"
        )
        return result

    def _hr_zones(
        self, seconds: list[Any], activity_type: str | None
    ) -> dict[str, Any]:
        """Minutes in each heart-rate zone, with the zone's bpm range where Garmin's zone settings are stored."""
        zones: dict[str, Any] = {
            f"z{i}": {"minutes": round(s / 60, 1) if s else 0}
            for i, s in enumerate(seconds, 1)
        }
        row = self.db.one("SELECT body FROM snapshots WHERE name = 'heart_rate_zones'")
        floors = _zone_floors(unpack(row["body"]) if row else None, activity_type)
        if floors:
            bounds, top = floors
            for i in range(1, 6):
                high = bounds[i] - 1 if i < 5 else top
                zones[f"z{i}"]["bpm"] = (
                    f"{bounds[i - 1]}-{high}" if high else f"{bounds[i - 1]}+"
                )
            zones["note"] = (
                "bpm ranges are Garmin's current zone settings, which may differ from those when this"
                " activity was recorded"
            )
        return zones

    def get_activity_track(
        self, activity_id: int, max_points: int = 500
    ) -> dict[str, Any]:
        row = self.db.one(
            "SELECT points FROM tracks WHERE activity_id = ?", (int(activity_id),)
        )
        if not row:
            return {
                "activity_id": activity_id,
                "available": False,
                "note": "No GPS track stored (indoor activity, or not fetched yet).",
            }
        points = json.loads(row["points"])
        step = max(1, -(-len(points) // max(1, int(max_points))))
        return {
            "activity_id": activity_id,
            "stored_points": len(points),
            "every_nth": step,
            "point_format": "[latitude, longitude]",
            "points": [p[:2] for p in points[::step]],
        }

    def get_activity_fit(
        self,
        activity_id: int,
        include_records: bool = False,
        max_records: int = 500,
        record_fields: list[str] | None = None,
        include_laps: bool = False,
        include_events: bool = False,
    ) -> dict[str, Any]:
        if not self.db.one(
            "SELECT id FROM activities WHERE id = ?", (int(activity_id),)
        ):
            raise ToolError(
                f"no activity {activity_id} in the database (see search_activities)"
            )
        try:
            path = self.fits.get(int(activity_id))
        except NotConfigured as e:
            return {"available": False, "reason": str(e)}
        except ApiError as e:
            reason = (
                "Garmin has no file for this activity" if e.status == 404 else str(e)
            )
            return {"available": False, "reason": reason}
        return {
            "available": True,
            **summarize(
                path,
                include_records,
                max(10, min(int(max_records), 5000)),
                record_fields,
                include_laps,
                include_events,
            ),
        }

    # Events, snapshots, SQL --------------------------------------------------

    def list_events(
        self,
        kind: str,
        start: str | None = None,
        end: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        kinds = [
            r["kind"]
            for r in self.db.query("SELECT DISTINCT kind FROM events ORDER BY kind")
        ]
        if kind not in kinds:
            raise ToolError(
                f"kind must be one of the stored kinds: {', '.join(kinds) or '(none stored yet)'}"
            )
        first = _date(start, "start").isoformat() if start else ""
        last = _date(end, "end").isoformat() if end else "9999"
        rows = self.db.query(
            "SELECT id, ts, day, body FROM events WHERE kind = ? AND COALESCE(day, '') >= ? AND COALESCE(day, '') <= ?"
            " ORDER BY ts DESC LIMIT ?",
            (kind, first, last, max(1, min(int(limit), 1000))),
        )
        return {
            "kind": kind,
            "events": [
                {"id": r["id"], "day": r["day"], **_loads(r["body"])} for r in rows
            ],
        }

    def get_snapshot(self, name: str) -> dict[str, Any]:
        row = self.db.one(
            "SELECT body, fetched_at FROM snapshots WHERE name = ?", (name,)
        )
        if row:
            return {
                "name": name,
                "fetched": _iso_ts(row["fetched_at"]),
                "data": _cap(unpack(row["body"])),
            }
        extra = self.extras.current_names() if self.extras else {}
        if name in extra:
            return {
                "name": name,
                "fetched": _iso_ts(extra[name]),
                "source": "extras (fetched by the MCP server)",
                "data": _cap(self.extras.current(name)),
            }
        names = [
            r["name"] for r in self.db.query("SELECT name FROM snapshots ORDER BY name")
        ] + sorted(extra)
        raise ToolError(
            f"name must be one of: {', '.join(names) or '(none stored yet)'}"
        )

    def query_sql(self, sql: str, max_rows: int = 200) -> dict[str, Any]:
        statement = sql.strip().rstrip(";").strip()
        if ";" in statement:
            raise ToolError("one statement at a time")
        try:
            result = self.db.run_select(
                statement, max(1, min(int(max_rows), 2000)), timeout_s=15
            )
        except TimeoutError as e:
            raise ToolError(f"{e}; narrow the query") from e
        except (
            Exception
        ) as e:  # sqlite errors, including "not authorized" for anything but reading
            raise ToolError(f"SQL error: {e}") from e
        capped: dict[str, Any] = _cap(result)
        return capped


# Helpers ----------------------------------------------------------------------

_ACTIVITY_EXTRAS = (
    "averageRunningCadenceInStepsPerMinute",
    "maxRunningCadenceInStepsPerMinute",
    "averageBikingCadenceInRevPerMinute",
    "avgPower",
    "maxPower",
    "normPower",
    "avgStrideLength",
    "avgVerticalOscillation",
    "avgGroundContactTime",
    "avgVerticalRatio",
    "lactateThresholdBpm",
    "minTemperature",
    "maxTemperature",
    "elevationLoss",
    "minElevation",
    "maxElevation",
    "trainingEffectLabel",
    "aerobicTrainingEffectMessage",
    "anaerobicTrainingEffectMessage",
    "moderateIntensityMinutes",
    "vigorousIntensityMinutes",
    "totalSets",
    "activeSets",
    "totalReps",
    "poolLength",
    "activeLengths",
    "averageSwimCadenceInStrokesPerMinute",
    "averageSwolf",
    "description",
    "deviceId",
)
# Garmin's activity weather comes in °F and mph: cyberjunky's dashboard says so and converts it the same way
# (app-garminconnect src/web/activities.js, weatherText), and the device temperatures in FIT files agree.
_WEATHER_F = (
    ("temp", "temp_c"),
    ("apparentTemp", "feels_like_c"),
    ("dewPoint", "dew_point_c"),
)
_WEATHER_MPH = (("windSpeed", "wind_kmh"), ("windGust", "wind_gust_kmh"))
_SAMPLE_KEYS = {
    "hr": ("directHeartRate",),
    "speed_ms": ("directSpeed", "directEnhancedSpeed"),
    "elevation_m": ("directElevation", "directEnhancedElevation"),
    "power_w": ("directPower",),
    "cadence": ("directRunCadence", "directBikeCadence", "directDoubleCadence"),
    "distance_m": ("sumDistance",),
    "time_s": ("sumDuration", "sumElapsedDuration"),
}


def _number(value: Any) -> float | None:
    return (
        value
        if isinstance(value, (int, float)) and not isinstance(value, bool)
        else None
    )


def _weather(weather: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, name in _WEATHER_F:
        if _number(weather.get(key)) is not None:
            out[name] = round((weather[key] - 32) * 5 / 9, 1)
    if _number(weather.get("relativeHumidity")) is not None:
        out["humidity_pct"] = weather["relativeHumidity"]
    for key, name in _WEATHER_MPH:
        if _number(weather.get(key)) is not None:
            out[name] = round(weather[key] * 1.609344, 1)
    if weather.get("windDirectionCompassPoint"):
        out["wind_from"] = str(weather["windDirectionCompassPoint"]).upper()
    description = (
        (weather.get("weatherTypeDTO") or {}).get("desc")
        if isinstance(weather.get("weatherTypeDTO"), dict)
        else None
    )
    if description:
        out["description"] = description
    if weather.get("issueDate"):
        out["observed"] = weather["issueDate"]
    return out


def _zone_floors(
    answer: Any, activity_type: str | None
) -> tuple[list[int], int | None] | None:
    """Zone 1-5 lower bounds and the max heart rate, from Garmin's heart-rate zone settings.

    Garmin answers with one entry per sport (DEFAULT, RUNNING, CYCLING, ...), each with zone1Floor to
    zone5Floor and maxHeartRateUsed; the activity's sport is used when it has its own zones.
    """
    entries = [
        e
        for e in (answer if isinstance(answer, list) else [answer])
        if isinstance(e, dict)
    ]
    family = (activity_type or "").lower()
    wanted = (
        "RUNNING"
        if "run" in family
        else "CYCLING"
        if ("cycl" in family or "bik" in family)
        else "SWIMMING"
        if "swim" in family
        else "DEFAULT"
    )
    for sport in (wanted, "DEFAULT", None):
        for entry in entries:
            if (
                sport is not None
                and str(entry.get("sport") or "DEFAULT").upper() != sport
            ):
                continue
            floors = [
                f
                for f in (_number(entry.get(f"zone{i}Floor")) for i in range(1, 6))
                if f is not None
            ]
            if len(floors) == 5:
                top = _number(entry.get("maxHeartRateUsed"))
                return [int(f) for f in floors], int(top) if top else None
    return None


def _iso_ts(ts: Any) -> str | None:
    return (
        dt.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="minutes")
        if ts
        else None
    )


def _loads(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return {"body": text}
    return value if isinstance(value, dict) else {"body": value}


def _cap(value: Any) -> Any:
    text = json.dumps(value, default=str)
    if len(text) <= MAX_OUTPUT_CHARS:
        return value
    return {
        "truncated": True,
        "note": f"Answer was {len(text)} characters; showing the first {MAX_OUTPUT_CHARS}."
        " Ask for less (fewer rows, a narrower query).",
        "partial_json": text[:MAX_OUTPUT_CHARS],
    }


def _bucket(points: list[Any], interval: int) -> list[Any]:
    """[[minute, value], ...] averaged into steps of `interval` minutes, each labelled with its start."""
    if interval <= 1:
        return points
    sums: dict[int, list[Any]] = {}
    for minute, value in points:
        if value is None:
            continue
        slot = sums.setdefault(int(minute // interval) * interval, [0.0, 0])
        slot[0] += value
        slot[1] += 1
    out = []
    for minute, (total, n) in sorted(sums.items()):
        mean = round(total / n, 1)
        out.append([minute, int(mean) if mean == int(mean) else mean])
    return out


def _night(data: dict[str, Any], interval: int = 1) -> dict[str, Any]:
    start, offset = data.get("start"), data.get("offset_min") or 0
    local_start = (start or 0) / 60 + offset

    def clock(minutes_after: float) -> str:
        return _clock(local_start + minutes_after)

    out: dict[str, Any] = {}
    if start:
        out["fell_asleep"] = dt.datetime.fromtimestamp(
            start + offset * 60, dt.UTC
        ).strftime("%Y-%m-%d %H:%M")
    if data.get("end"):
        out["woke_up"] = dt.datetime.fromtimestamp(
            data["end"] + offset * 60, dt.UTC
        ).strftime("%Y-%m-%d %H:%M")
    out["stages"] = [
        [clock(a), clock(b), stage] for a, b, stage in data.get("stages") or []
    ]
    out["stage_format"] = "[from HH:MM, to HH:MM, deep|light|rem|awake]"
    for key, label in (
        ("hr", "heart_rate"),
        ("hrv", "hrv_ms"),
        ("spo2", "spo2_pct"),
        ("resp", "respiration"),
        ("stress", "stress"),
        ("bb", "body_battery"),
    ):
        points = _bucket(data.get(key) or [], interval)
        if points:
            out[label] = [[clock(m), v] for m, v in points]
    out["point_format"] = "[local time HH:MM, value]"
    out["interval_min"] = interval
    out["interval_note"] = (
        "readings averaged over this many minutes; interval_min=1 gives them as stored"
    )
    if data.get("restless") is not None:
        out["restless_moments"] = data["restless"]
    return out


def _as_list(data: Any, *keys: str) -> list[Any]:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in keys:
            value = data.get(key)
            if isinstance(value, list):
                return value
    return []


def _laps(splits: Any) -> list[dict[str, Any]]:
    laps = []
    for i, lap in enumerate(_as_list(splits, "lapDTOs", "laps"), 1):
        if not isinstance(lap, dict):
            continue
        row = {
            "lap": i,
            "distance_m": lap.get("distance"),
            "duration_s": lap.get("duration") or lap.get("elapsedDuration"),
            "moving_s": lap.get("movingDuration"),
            "avg_hr": lap.get("averageHR"),
            "max_hr": lap.get("maxHR"),
            "avg_speed_ms": lap.get("averageSpeed"),
            "climb_m": lap.get("elevationGain"),
            "avg_power_w": lap.get("averagePower"),
            "cadence": lap.get("averageRunCadence") or lap.get("averageBikeCadence"),
        }
        laps.append({k: _round(v) for k, v in row.items() if v is not None})
    return laps


def _sets(answer: Any) -> list[dict[str, Any]]:
    sets = []
    for entry in _as_list(answer, "exerciseSets"):
        if (
            not isinstance(entry, dict)
            or str(entry.get("setType") or "").upper() == "REST"
        ):
            continue
        names = [
            str(e.get("name") or e.get("category") or "").replace("_", " ").lower()
            for e in entry.get("exercises") or []
            if isinstance(e, dict)
        ]
        row = {
            "exercise": next((n for n in names if n), ""),
            "reps": entry.get("repetitionCount"),
            "weight_kg": round(entry["weight"] / 1000, 2)
            if isinstance(entry.get("weight"), (int, float))
            else None,
            "duration_s": _round(entry.get("duration")),
        }
        sets.append({k: v for k, v in row.items() if v not in (None, "")})
    return sets


def _samples(details: Any, max_samples: int) -> dict[str, Any]:
    """Garmin's per-activity samples (from get_activity_details), thinned, one list per channel."""
    if not isinstance(details, dict):
        return {}
    descriptors = details.get("metricDescriptors") or []
    index: dict[Any, int] = {
        d.get("key"): d["metricsIndex"]
        for d in descriptors
        if isinstance(d, dict) and isinstance(d.get("metricsIndex"), int)
    }
    metrics = [
        m.get("metrics")
        for m in details.get("activityDetailMetrics") or []
        if isinstance(m, dict)
    ]
    rows: list[list[Any]] = [r for r in metrics if isinstance(r, list)]
    if not rows:
        return {}
    step = max(1, -(-len(rows) // max(10, int(max_samples))))
    rows = rows[::step]
    out: dict[str, Any] = {"every_nth": step, "count": len(rows)}
    for name, keys in _SAMPLE_KEYS.items():
        key = next((k for k in keys if index.get(k) is not None), None)
        if key is None:
            continue
        i = index[key]
        values = [_round(r[i]) if i < len(r) else None for r in rows]
        if any(v is not None for v in values):
            out[name] = values
    return out
