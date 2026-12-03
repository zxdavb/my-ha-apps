"""Home Assistant entities over MQTT (discovery), from the app's database and the extras.

All entities belong to one device, "Garmin Connect (MCP)". Values are published retained, so Home
Assistant has them after a restart; the availability topic goes "offline" when the app stops.
Entities whose source has no data yet are published as unknown ("None"). An entity that disappears
is removed from Home Assistant.

Only what Home Assistant can't otherwise have is published: values the Garmin Connect integration
already has (as a state or an attribute) are left to it, or to template sensors over it. VO2 max and
the lactate threshold pace are the exceptions: the integration has VO2 max as a whole number only,
and the lactate threshold as a speed only.

build_entities() is a plain function over the databases, so it is tested without a broker.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import logging
import threading
import time
from typing import Any

from .extras import ExtraStore, _slug
from .store import GarminDB, unpack

logger = logging.getLogger(__name__)

PREFIX = "garmin_mcp"
DISCOVERY = "homeassistant"
AVAILABILITY = f"{PREFIX}/availability"
# Collector data older than this is a problem (it updates every 30 minutes by default)
STALE_AFTER_S = 3 * 3600


@dataclasses.dataclass
class Entity:
    key: str
    name: str
    state: Any
    unit: str | None = None
    device_class: str | None = None
    state_class: str | None = None
    icon: str | None = None
    attributes: dict[str, Any] = dataclasses.field(default_factory=dict)
    diagnostic: bool = False
    component: str = "sensor"
    precision: int | None = (
        None  # Home Assistant's suggested_display_precision, in `unit`
    )

    def payload(self) -> str:
        if self.component == "binary_sensor":
            return "ON" if self.state else "OFF"
        if self.state is None:
            return "None"
        if isinstance(self.state, float):
            return str(round(self.state, 2))
        return str(self.state)


def _num(value: Any) -> float | None:
    return (
        float(value)
        if isinstance(value, (int, float)) and not isinstance(value, bool)
        else None
    )


class Sources:
    """Reads the newest values from garmin.db (the app's) and mcp.db (the extras)."""

    def __init__(self, garmin_db: GarminDB, extras: ExtraStore):
        self.db = garmin_db
        self.extras = extras

    def daily(self, metric: str) -> tuple[str, float] | tuple[None, None]:
        try:
            row = self.db.one(
                "SELECT day, value FROM daily WHERE metric = ? ORDER BY day DESC LIMIT 1",
                (metric,),
            )
        except Exception:  # noqa: BLE001 - the app's database may not exist yet
            row = None
        if row:
            return row["day"], row["value"]
        latest = self.extras.latest(metric)
        return latest if latest else (None, None)

    def daily_prefix(self, prefix: str) -> dict[str, tuple[str, float]]:
        try:
            rows = self.db.query(
                "SELECT metric, day, value FROM daily d WHERE metric LIKE ? || '%' AND day ="
                " (SELECT MAX(day) FROM daily e WHERE e.metric = d.metric)",
                (prefix,),
            )
        except Exception:  # noqa: BLE001
            rows = []
        return {
            r["metric"]: (r["day"], r["value"]) for r in rows
        } | self.extras.latest_with_prefix(prefix)

    def snapshot(self, name: str) -> Any:
        try:
            row = self.db.one("SELECT body FROM snapshots WHERE name = ?", (name,))
        except Exception:  # noqa: BLE001
            return None
        return unpack(row["body"]) if row else None


def _iso(ts: float | None) -> str | None:
    return dt.datetime.fromtimestamp(ts, dt.UTC).isoformat() if ts else None


def _label(phrase: Any) -> str | None:
    return str(phrase).lower() if phrase else None


def build_entities(
    src: Sources, status: dict[str, Any] | None = None, today: dt.date | None = None
) -> list[Entity]:
    """Every entity, with its current value. `status` carries the apps' health (see server.py)."""
    today = today or dt.date.today()
    status = status or {}
    out: list[Entity] = []
    cur = src.extras.current

    # 1. Training load (the Garmin Connect integration has the 4-week balance, acute and chronic load) ------
    out.extend(_activity_load(src, today))

    # 2. Running ------------------------------------------------------------------------
    tolerance = cur("running_tolerance") or {}
    out.append(
        Entity(
            "running_tolerance",
            "Running tolerance",
            _pick(tolerance, ("tolerance", "max", "upper", "limit")),
            state_class="measurement",
            icon="mdi:run-fast",
            attributes=tolerance,
            precision=0,
        )
    )
    stamina = cur("stamina") or {}
    out.append(
        Entity(
            "stamina",
            "Stamina potential",
            _pick(stamina, ("potential", "stamina", "max")),
            state_class="measurement",
            icon="mdi:battery-heart-variant",
            attributes=stamina,
            precision=0,
        )
    )
    for key, name in (
        ("5k", "5K"),
        ("10k", "10K"),
        ("half", "half marathon"),
        ("marathon", "marathon"),
    ):
        day, seconds = src.daily(f"race_{key}_s")
        out.append(
            Entity(
                f"race_{key}",
                f"Race prediction {name}",
                seconds,
                "s",
                "duration",
                "measurement",
                "mdi:flag-checkered",
                {"day": day},
                precision=0,
            )
        )
    # The integration has these too, but VO2 max only as a whole number and the lactate threshold only as a speed
    day, vo2 = src.daily("vo2max")
    out.append(
        Entity(
            "vo2max",
            "VO2 max (precise)",
            vo2,
            "mL/(kg·min)",
            None,
            "measurement",
            "mdi:heart-pulse",
            {"day": day},
            precision=1,
        )
    )
    out.append(_lactate_pace(src))
    for prefix, name in (
        ("running_economy.", "Running economy"),
        ("cycling_ability.", "Cycling ability"),
        ("critical_swim_speed.", "Critical swim speed"),
    ):
        for metric, (day, value) in sorted(src.daily_prefix(prefix).items()):
            field = metric[len(prefix) :]
            out.append(
                Entity(
                    _slug(metric),
                    f"{name} {field}",
                    value,
                    state_class="measurement",
                    icon="mdi:speedometer",
                    attributes={"day": day},
                    precision=2,
                )
            )

    # 3. Plan (the integration has today's and the next workout, and the goal race) ---------------
    out.extend(_plan(src))

    # 4. Health of the app -----------------------------------------------------------------------
    out.extend(_health(src, status))

    # 5. Detected movement ------------------------------------------------------------------------
    for when in ("today", "yesterday"):
        moves = cur(f"detected_moves_{when}") or {}
        fresh = (
            moves.get("day")
            == (today if when == "today" else today - dt.timedelta(days=1)).isoformat()
        )
        out.append(
            Entity(
                f"moves_{when}",
                f"Detected movement {when}",
                moves.get("minutes") if fresh else None,
                "min",
                "duration",
                "measurement",
                "mdi:walk",
                {"count": moves.get("count"), "day": moves.get("day")} if fresh else {},
                precision=0,
            )
        )
    return out


def _pick(record: dict[str, Any], words: tuple[str, ...]) -> float | None:
    """A record's first number whose name has one of `words` in it (for answers not yet fully known)."""
    for word in words:
        for key, value in record.items():
            if word in key.lower() and _num(value) is not None:
                return _num(value)
    return None


def _activity_load(src: Sources, today: dt.date) -> list[Entity]:
    """Training load of the last 7 and 28 days, from the app's activities, by Garmin's training-effect label."""
    since = (today - dt.timedelta(days=27)).isoformat()
    try:
        rows = src.db.query(
            "SELECT day, training_load, body FROM activities WHERE day >= ? AND training_load > 0",
            (since,),
        )
    except Exception:  # noqa: BLE001
        rows = []
    week_start = (today - dt.timedelta(days=6)).isoformat()
    week, month = 0.0, 0.0
    labels: dict[str, float] = {}
    for row in rows:
        load = row["training_load"] or 0
        month += load
        if row["day"] >= week_start:
            week += load
        label = (
            _label(
                (unpack(row["body"]) or {}).get("trainingEffectLabel")
                if row["body"]
                else None
            )
            or "unknown"
        )
        labels[label] = round(labels.get(label, 0) + load, 1)
    return [
        Entity(
            "load_7d",
            "Training load (7 days)",
            round(week, 1),
            state_class="measurement",
            icon="mdi:weight-lifter",
            attributes={"activities": sum(1 for r in rows if r["day"] >= week_start)},
            precision=0,
        ),
        Entity(
            "load_28d",
            "Training load (4 weeks)",
            round(month, 1),
            state_class="measurement",
            icon="mdi:weight-lifter",
            precision=0,
            attributes={
                "activities": len(rows),
                "by_training_effect": dict(sorted(labels.items(), key=lambda x: -x[1])),
            },
        ),
    ]


def _lactate_pace(src: Sources) -> Entity:
    lactate = (src.snapshot("lactate_threshold") or {}).get(
        "speed_and_heart_rate"
    ) or {}
    speed = _num(lactate.get("speed"))
    # Read as tens of m/s (inferred, not documented): taken as m/s, a real 0.3556 would be 47 min/km, while the
    # same account's race predictions are around 4:20 /km; as tens of m/s it is 3.556 m/s, 4:41 /km
    pace = 1000 / (speed * 10) if speed else None
    return Entity(
        "lactate_threshold_pace",
        "Lactate threshold pace",
        round(pace) if pace else None,
        "s",
        "duration",
        "measurement",
        "mdi:speedometer",
        {
            "per": "km",
            "pace": f"{int(pace // 60)}:{int(pace % 60):02d} /km" if pace else None,
            "garmin_speed": speed,
            "day": str(lactate.get("calendarDate") or "")[:10] or None,
            "note": "Garmin's speed read as tens of m/s (inferred, not documented)",
        },
        precision=0,
    )


def _plan(src: Sources) -> list[Entity]:
    cur = src.extras.current
    plan = cur("training_plan") or {}
    out = [
        Entity(
            "training_plan",
            "Training plan",
            plan.get("name"),
            icon="mdi:calendar-check",
            attributes=plan,
        )
    ]
    adherence = cur("plan_adherence") or {}
    out.append(
        Entity(
            "plan_adherence",
            "Planned workouts done (4 weeks)",
            adherence.get("percent"),
            "%",
            None,
            "measurement",
            "mdi:check-decagram",
            {k: v for k, v in adherence.items() if k != "percent"},
            precision=0,
        )
    )
    followed = cur("last_workout_followed") or {}
    out.append(
        Entity(
            "last_workout_followed",
            "Last workout followed",
            followed.get("workoutName") or followed.get("activity"),
            icon="mdi:clipboard-check",
            attributes=followed,
        )
    )
    return out


def _health(src: Sources, status: dict[str, Any]) -> list[Entity]:
    try:
        progress = src.db.query("SELECT dataset, last_fetch, last_error FROM progress")
        newest_day = src.db.scalar("SELECT MAX(day) FROM daily")
        newest_activity = src.db.scalar("SELECT MAX(start_ts) FROM activities")
    except Exception:  # noqa: BLE001
        progress, newest_day, newest_activity = [], None, None
    last_update = max((p["last_fetch"] or 0 for p in progress), default=0) or None
    problems = [
        f"Garmin Connect app, {p['dataset']}: {p['last_error']}"
        for p in progress
        if p["last_error"]
    ]
    if not progress:
        problems.append(
            "The Garmin Connect app's database is missing: sign in to Garmin in the app's dashboard"
        )
    elif last_update and time.time() - last_update > STALE_AFTER_S:
        problems.append(
            f"The Garmin Connect app has not updated for {round((time.time() - last_update) / 3600)} hours"
        )
    for name, entry in (src.extras.progress() or {}).items():
        if entry.get("last_error"):
            problems.append(f"Extras, {name}: {entry['last_error']}")
    problems += [p for p in status.get("problems") or [] if p]
    extras = status.get("extras") or {}
    return [
        Entity(
            "problem",
            "Problem",
            bool(problems),
            device_class="problem",
            component="binary_sensor",
            diagnostic=True,
            attributes={"problems": problems[:20]},
        ),
        Entity(
            "last_update",
            "Last update from Garmin",
            _iso(last_update),
            device_class="timestamp",
            diagnostic=True,
        ),
        Entity(
            "newest_day",
            "Newest daily data",
            newest_day,
            device_class="date",
            diagnostic=True,
        ),
        Entity(
            "newest_activity",
            "Newest activity",
            _iso(newest_activity),
            device_class="timestamp",
            diagnostic=True,
        ),
        Entity(
            "extras_state",
            "Extras",
            extras.get("state"),
            icon="mdi:cloud-download",
            diagnostic=True,
            attributes={"requests_since_start": extras.get("requests_since_start")},
        ),
        Entity(
            "fit_backlog",
            "Activities without FIT file",
            status.get("fit_backlog"),
            icon="mdi:file-clock",
            state_class="measurement",
            diagnostic=True,
            precision=0,
        ),
    ]


# MQTT ------------------------------------------------------------------------------------------


class MqttPublisher:
    def __init__(
        self,
        host: str,
        port: int,
        username: str | None,
        password: str | None,
        version: str,
        client_factory: Any = None,
        announced: dict[str, str] | None = None,
    ):
        self.host, self.port = host, port
        self.username, self.password = username, password
        self.version = version
        self._factory = client_factory
        self.client: Any = None
        self.connected = threading.Event()
        self._configured: dict[
            str, str
        ] = {}  # key -> discovery topic, announced since the last connect
        # Every entity ever announced and not removed, kept across restarts (server.py saves it in mcp.db),
        # so an entity that disappeared while the app was stopped is still removed from Home Assistant
        self.announced: dict[str, str] = dict(announced or {})
        self._states: dict[str, str] = {}
        self.last_publish: float | None = None
        self.last_error: str | None = None

    def start(self) -> None:
        if self._factory:
            client = self._factory()
        else:
            import paho.mqtt.client as mqtt
            from paho.mqtt.enums import CallbackAPIVersion

            client = mqtt.Client(CallbackAPIVersion.VERSION2, client_id=PREFIX)
        if self.username:
            client.username_pw_set(self.username, self.password)
        client.will_set(AVAILABILITY, "offline", qos=1, retain=True)
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.reconnect_delay_set(5, 300)
        client.connect_async(self.host, self.port, keepalive=60)
        client.loop_start()
        self.client = client

    def _on_connect(
        self,
        client: Any,
        userdata: Any,
        flags: Any,
        reason: Any,
        properties: Any = None,
    ) -> None:
        if getattr(reason, "is_failure", False):
            self.last_error = f"MQTT broker refused the connection: {reason}"
            logger.warning(self.last_error)
            return
        client.publish(AVAILABILITY, "online", qos=1, retain=True)
        # Announce everything again: a restarted broker without persistence has forgotten it
        self._configured.clear()
        self._states.clear()
        self.last_error = None
        self.connected.set()
        logger.info("Connected to the MQTT broker %s:%s", self.host, self.port)

    def _on_disconnect(
        self,
        client: Any,
        userdata: Any,
        flags: Any,
        reason: Any,
        properties: Any = None,
    ) -> None:
        self.connected.clear()

    def device(self) -> dict[str, Any]:
        return {
            "identifiers": [PREFIX],
            "name": "Garmin Connect (MCP)",
            "manufacturer": "Garmin",
            "model": "My Garmin Connect app",
            "sw_version": self.version,
        }

    def config(self, entity: Entity) -> dict[str, Any]:
        topic = f"{PREFIX}/{entity.key}"
        config: dict[str, Any] = {
            "name": entity.name,
            "unique_id": f"{PREFIX}_{entity.key}",
            "default_entity_id": f"{entity.component}.garmin_{entity.key}",
            "state_topic": f"{topic}/state",
            "json_attributes_topic": f"{topic}/attributes",
            "availability_topic": AVAILABILITY,
            "device": self.device(),
        }
        for field, value in (
            ("unit_of_measurement", entity.unit),
            ("device_class", entity.device_class),
            ("state_class", entity.state_class),
            ("icon", entity.icon),
        ):
            if value:
                config[field] = value
        if entity.precision is not None:
            config["suggested_display_precision"] = entity.precision
        if entity.diagnostic:
            config["entity_category"] = "diagnostic"
        return config

    def publish(self, entities: list[Entity]) -> int:
        """Announce new entities, send changed values, remove entities that are gone. Returns messages sent."""
        if not self.connected.is_set():
            return 0
        sent = 0
        keys = set()
        for entity in entities:
            keys.add(entity.key)
            discovery = f"{DISCOVERY}/{entity.component}/{PREFIX}/{entity.key}/config"
            if entity.key not in self._configured:
                self.client.publish(
                    discovery, json.dumps(self.config(entity)), qos=1, retain=True
                )
                self._configured[entity.key] = discovery
                self.announced[entity.key] = discovery
                sent += 1
            state = entity.payload()
            attributes = json.dumps(
                {k: v for k, v in (entity.attributes or {}).items() if v is not None},
                default=str,
            )
            if self._states.get(entity.key) != state + attributes:
                self.client.publish(
                    f"{PREFIX}/{entity.key}/attributes", attributes, qos=1, retain=True
                )
                self.client.publish(
                    f"{PREFIX}/{entity.key}/state", state, qos=1, retain=True
                )
                self._states[entity.key] = state + attributes
                sent += 2
        for key in [k for k in self.announced if k not in keys]:
            topic = self.announced.pop(key)
            self._configured.pop(key, None)
            self._states.pop(key, None)
            self.client.publish(topic, "", qos=1, retain=True)
            # Its retained values go too, so nothing is left behind on the broker
            self.client.publish(f"{PREFIX}/{key}/state", "", qos=1, retain=True)
            self.client.publish(f"{PREFIX}/{key}/attributes", "", qos=1, retain=True)
            sent += 3
        self.last_publish = time.time()
        return sent

    def stop(self) -> None:
        if self.client is not None:
            self.client.publish(AVAILABILITY, "offline", qos=1, retain=True)
            self.client.loop_stop()
            self.client.disconnect()

    def status(self) -> dict[str, Any]:
        return {
            "broker": f"{self.host}:{self.port}",
            "connected": self.connected.is_set(),
            "entities": len(self._configured),
            "last_publish": _iso(self.last_publish),
            "last_error": self.last_error,
        }
