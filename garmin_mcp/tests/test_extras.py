"""The extras (fetched with the app's sign-in), the Home Assistant entities and MQTT publishing."""

import base64
import datetime as dt
import json
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest
from conftest import pack
from garmin_mcp_server.extras import Collector, ExtraStore, dated_records, measures
from garmin_mcp_server.fitstore import FitStore
from garmin_mcp_server.official import PersonalApi
from garmin_mcp_server.publish import (
    AVAILABILITY,
    MqttPublisher,
    Sources,
    build_entities,
)
from garmin_mcp_server.store import GarminDB
from garmin_mcp_server.tools import Tools
from garmin_mcp_server.unofficial import (
    ConnectApi,
    ConnectError,
    RateLimited,
    TokenNotReady,
    _read_only_client_class,
)

TODAY = dt.date(2026, 1, 3)


def jwt(expires_in: float) -> str:
    claims = (
        base64.urlsafe_b64encode(json.dumps({"exp": time.time() + expires_in}).encode())
        .decode()
        .rstrip("=")
    )
    return f"e30.{claims}.sig"


def token_file(path: Path, expires_in: int = 86400) -> Path:
    path.write_text(
        json.dumps(
            {
                "di_token": jwt(expires_in),
                "di_refresh_token": "refresh",
                "di_client_id": "c",
            }
        )
    )
    return path


# Garmin's answers, as far as they are known (training status and sensors as seen on a real account)
ANSWERS = {
    "/metrics-service/metrics/trainingstatus/aggregated/2026-01-03": {
        "mostRecentTrainingLoadBalance": {
            "metricsTrainingLoadBalanceDTOMap": {
                "1": {
                    "calendarDate": "2026-01-03",
                    "monthlyLoadAerobicLow": 1066.45,
                    "monthlyLoadAerobicHigh": 1008.38,
                    "monthlyLoadAnaerobic": 200.13,
                    "monthlyLoadAerobicLowTargetMin": 474,
                    "monthlyLoadAerobicLowTargetMax": 1018,
                    "monthlyLoadAerobicHighTargetMin": 831,
                    "monthlyLoadAerobicHighTargetMax": 1375,
                    "monthlyLoadAnaerobicTargetMin": 435,
                    "monthlyLoadAnaerobicTargetMax": 761,
                    "trainingBalanceFeedbackPhrase": "ANAEROBIC_SHORTAGE",
                    "primaryTrainingDevice": True,
                }
            }
        },
        "mostRecentTrainingStatus": {
            "latestTrainingStatusData": {
                "1": {
                    "calendarDate": "2026-01-03",
                    "trainingStatus": 4,
                    "fitnessTrend": 2,
                    "primaryTrainingDevice": True,
                    "trainingStatusFeedbackPhrase": "MAINTAINING_2",
                    "acuteTrainingLoadDTO": {
                        "acwrStatus": "OPTIMAL",
                        "dailyTrainingLoadAcute": 503,
                        "maxTrainingLoadChronic": 858,
                        "minTrainingLoadChronic": 457.6,
                        "dailyTrainingLoadChronic": 572,
                        "dailyAcuteChronicWorkloadRatio": 0.8,
                    },
                }
            }
        },
    },
    "/metrics-service/metrics/runningtolerance/stats": [
        {
            "calendarDate": "2026-01-02",
            "runningTolerance": 40.0,
            "acuteLoad": 30.5,
            "userProfilePk": 9,
        },
        {
            "calendarDate": "2026-01-03",
            "runningTolerance": 42.0,
            "acuteLoad": 31.5,
            "userProfilePk": 9,
        },
    ],
    "/metrics-service/metrics/stamina-curve/latest": {
        "calendarDate": "2026-01-03",
        "potentialStamina": 88,
        "curve": [[0, 100], [60, 80]],
    },
    "/biometric-service/stats/powerToWeight/range/2025-12-04/2026-01-03": {
        "RUNNING": [
            {
                "calendarDate": "2026-01-01",
                "functionalThresholdPower": 380,
                "powerToWeight": 4.9,
            }
        ],
        "CYCLING": [
            {
                "calendarDate": "2025-12-20",
                "functionalThresholdPower": 218,
                "powerToWeight": 2.8,
            }
        ],
    },
    "/biometric-service/biometric/powerToWeight/latest/2026-01-03": [
        {
            "sport": "RUNNING",
            "functionalThresholdPower": 383,
            "powerToWeight": 5.0,
            "weight": 76.6,
            "isStale": False,
        }
    ],
    "/wellness-service/wellness/dailyEvents": [
        {"calendarDate": "2026-01-03", "duration": 1200, "activityType": "walking"},
        {"calendarDate": "2026-01-03", "duration": 600},
    ],
    "/calendar-service/year/2026/month/0": {
        "calendarItems": [
            {
                "id": 1,
                "itemType": "workout",
                "date": "2026-01-01",
                "title": "Base",
                "sportTypeKey": "running",
                "atpPlanId": 7,
            },
            {
                "id": 2,
                "itemType": "workout",
                "date": "2026-01-02",
                "title": "Tempo",
                "sportTypeKey": "running",
            },
            {
                "id": 3,
                "itemType": "fbtAdaptiveWorkout",
                "date": "2026-01-03",
                "title": "Intervals",
                "sportTypeKey": "running",
                "workoutId": 55,
            },
            {
                "id": 4,
                "itemType": "workout",
                "date": "2026-01-05",
                "title": "Long Run",
                "sportTypeKey": "running",
            },
            {"id": 9, "itemType": "weight", "date": "2026-01-01"},
        ]
    },
    "/workout-service/workout/55": {
        "estimatedDurationInSecs": 2400,
        "workoutSegments": [
            {
                "workoutSteps": [
                    {
                        "type": "ExecutableStepDTO",
                        "stepType": {"stepTypeKey": "warmup"},
                        "endCondition": {"conditionTypeKey": "lap.button"},
                        "endConditionValue": 0.0,
                        "targetType": {"workoutTargetTypeKey": "no.target"},
                    },
                    {
                        "type": "RepeatGroupDTO",
                        "numberOfIterations": 5,
                        "workoutSteps": [
                            {
                                "stepType": {"stepTypeKey": "interval"},
                                "endCondition": {"conditionTypeKey": "time"},
                                "endConditionValue": 180.0,
                                "targetType": {
                                    "workoutTargetTypeKey": "heart.rate.zone"
                                },
                                "zoneNumber": 4,
                            }
                        ],
                    },
                ]
            }
        ],
    },
    "/trainingplan-service/trainingplan/fbt-adaptive/7": {
        "name": "5K plan",
        "adaptivePlanPhases": [
            {
                "startDate": "2025-12-28",
                "endDate": "2026-01-10",
                "trainingPhase": "BUILD",
            }
        ],
    },
    "/device-service/sensors": [
        {
            "deviceName": "Polar HRM",
            "batteryLevel": 12,
            "batteryStatus": "LOW",
            "sensorType": "HEART_RATE",
            "serialNumber": 16823,
            "lastConnected": "2026-01-02T15:34:04.0",
        }
    ],
    "/device-service/deviceservice/mylastused": {
        "lastUsedDeviceName": "fenix",
        "lastUsedDeviceUploadTime": 1767427200000,
    },
    "/activity-service/activity/111/workouts": [
        {"workoutName": "Base", "workoutId": 1}
    ],
}


class FakeApi:
    def __init__(
        self,
        answers: dict[str, Any] = ANSWERS,
        fail: dict[str, Exception] | None = None,
    ) -> None:
        self.answers = answers
        self.fail = fail or {}
        self.calls: list[tuple[str, dict[str, Any] | None]] = []
        self.requests = 0
        self.last_error: str | None = None

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        self.calls.append((path, params))
        self.requests += 1
        if path in self.fail:
            raise self.fail[path]
        return self.answers.get(path)


@pytest.fixture
def garmin_db(db_path: Path) -> GarminDB:
    db = sqlite3.connect(db_path)
    plans = {
        "trainingPlanList": [
            {
                "trainingPlanId": 7,
                "trainingPlanCategory": "FBT_ADAPTIVE",
                "name": "Parkrun plan",
                "trainingStatus": {"statusKey": "Scheduled"},
                "startDate": "2025-12-20T00:00:00.0",
                "endDate": "2026-01-24T00:00:00.0",
                "durationInWeeks": 5,
            }
        ]
    }
    db.execute("INSERT INTO snapshots VALUES ('training_plans', 0, ?)", (pack(plans),))
    events = [
        {
            "eventName": "Parkrun",
            "date": "2026-01-24",
            "race": False,
            "completionTarget": {"value": 5, "unit": "kilometer"},
            "eventCustomization": {
                "trainingPlanId": 7,
                "projectedRaceTimeDurationSeconds": 1287,
                "predictedRaceTimeDurationSeconds": 1295,
            },
        }
    ]
    db.execute(
        "INSERT INTO snapshots VALUES ('upcoming_events', 0, ?)", (pack(events),)
    )
    lactate = {
        "speed_and_heart_rate": {
            "speed": 0.35555,
            "heartRate": 158,
            "calendarDate": "2025-11-25T16:50:11",
        }
    }
    db.execute(
        "INSERT INTO snapshots VALUES ('lactate_threshold', 0, ?)", (pack(lactate),)
    )
    db.executemany(
        "INSERT INTO daily VALUES (?, ?, ?)",
        [("load_acute", "2026-01-03", 503), ("race_5k_s", "2026-01-03", 1295)],
    )
    # The run (training load 120) is on 2026-01-01: within the last 7 days of TODAY
    db.commit()
    db.close()
    return GarminDB(db_path)


@pytest.fixture
def collected(garmin_db: GarminDB, tmp_path: Path) -> tuple[Collector, ExtraStore]:
    store = ExtraStore(tmp_path / "mcp" / "mcp.db")
    collector = Collector(
        FakeApi(), store, garmin_db, history_days=60, today=lambda: TODAY
    )
    collector.recent()
    return collector, store


# Reading answers -----------------------------------------------------------------------


def test_generic_reading_skips_ids_and_timestamps() -> None:
    assert measures(
        {
            "value": 1,
            "userProfilePk": 5,
            "version": 3,
            "startTimestampGMT": 2,
            "recoveryTime": 4,
            "calendarDate": "x",
            "big": 1_700_000_000_000,
        }
    ) == {"value": 1.0, "recoveryTime": 4.0}
    found = list(
        dated_records(
            {
                "RUNNING": [{"calendarDate": "2026-01-01", "ftp": 300}],
                "2026-01-02": {"score": 5},
            }
        )
    )
    assert (
        "2026-01-01",
        {"calendarDate": "2026-01-01", "ftp": 300},
        "RUNNING",
    ) in found
    assert found[-1][0] == "2026-01-02"


# The sign-in: read-only ------------------------------------------------------------------


def test_read_only_client_never_renews_or_writes(tmp_path: Path) -> None:
    client = _read_only_client_class()()
    with pytest.raises(TokenNotReady):
        client._refresh_session()
    with pytest.raises(RuntimeError):
        client.dump(str(tmp_path))


def test_token_due_for_renewal_waits_for_the_app(tmp_path: Path) -> None:
    path = token_file(
        tmp_path / "garmin_tokens.json", expires_in=60
    )  # inside the library's 15-minute margin
    before = path.read_text()
    with pytest.raises(TokenNotReady, match="renew"):
        ConnectApi(path, min_gap_s=0).get("/x")
    assert path.read_text() == before
    with pytest.raises(TokenNotReady, match="not signed in"):
        ConnectApi(tmp_path / "missing.json", min_gap_s=0).get("/x")


def test_requests_use_the_newest_token_and_map_errors(tmp_path: Path) -> None:
    from garminconnect import GarminConnectConnectionError, GarminConnectNotFoundError

    path = token_file(tmp_path / "garmin_tokens.json")
    seen = []

    class Client(_read_only_client_class()):  # type: ignore[misc]
        def connectapi(self, url: str, **kwargs: Any) -> Any:
            seen.append((url, self.di_token))
            if url == "/missing":
                raise GarminConnectNotFoundError("404")
            if url == "/slow":
                error = GarminConnectConnectionError("429")
                error.response = type("R", (), {"status_code": 429})()
                raise error
            if url == "/broken":
                raise GarminConnectConnectionError("500")
            return {"ok": True}

    api = ConnectApi(path, min_gap_s=0, client_class=Client)
    assert api.get("/a") == {"ok": True}
    assert api.get("/missing") is None
    with pytest.raises(RateLimited):
        api.get("/slow")
    with pytest.raises(ConnectError):
        api.get("/broken")
    # The app renews the token: the next request reads the new one
    time.sleep(0.01)
    token_file(path)
    new_token = json.loads(path.read_text())["di_token"]
    api.get("/b")
    assert seen[-1] == ("/b", new_token)


# Collecting -------------------------------------------------------------------------------


def test_training_load_balance(collected: tuple[Collector, ExtraStore]) -> None:
    _, store = collected
    assert store.latest("load_low_aerobic") == ("2026-01-03", 1066.45)
    assert store.latest("load_anaerobic_max") == ("2026-01-03", 761)
    assert store.latest("load_chronic_min") == ("2026-01-03", 457.6)
    balance = store.current("training_load_balance")
    assert (
        balance["feedback"] == "ANAEROBIC_SHORTAGE"
        and balance["load_high_aerobic_min"] == 831
    )
    assert store.current("training_status_detail")["acwr_status"] == "OPTIMAL"


def test_generic_data_sets(collected: tuple[Collector, ExtraStore]) -> None:
    _, store = collected
    assert store.latest("running_tolerance.runningTolerance") == ("2026-01-03", 42.0)
    assert store.latest("running_tolerance.userProfilePk") is None
    assert store.current("running_tolerance")["runningTolerance"] == 42.0
    assert store.current("stamina")["potentialStamina"] == 88 and store.current(
        "stamina"
    )["curve_points"] == {"curve": 2}
    assert store.latest("ptw_running.functionalThresholdPower") == ("2026-01-01", 380)
    assert store.latest("ptw_cycling.powerToWeight") == ("2025-12-20", 2.8)
    assert store.current("power_to_weight")[0]["functionalThresholdPower"] == 383
    assert store.latest("moves_detected_min") == ("2026-01-03", 30.0)
    assert store.current("detected_moves_today")["count"] == 2


def test_calendar_plan_and_devices(collected: tuple[Collector, ExtraStore]) -> None:
    _, store = collected
    scheduled = store.current("scheduled_workouts")
    assert [w["title"] for w in scheduled["upcoming"]] == ["Intervals", "Long Run"]
    steps = scheduled["upcoming"][0]["steps"]
    assert steps[0] == {"type": "warmup", "end": "lap.button"}
    assert steps[1]["repeat"] == 5 and steps[1]["steps"][0]["zone"] == 4
    assert [w["title"] for w in scheduled["past_4_weeks"]] == ["Base", "Tempo"]
    # The run on 2026-01-01 matches Base; nothing was done on 2026-01-02
    adherence = store.current("plan_adherence")
    assert (
        adherence["planned"] == 2
        and adherence["done"] == 1
        and adherence["percent"] == 50
    )
    assert adherence["missed"][0]["title"] == "Tempo"
    plan = store.current("training_plan")
    assert plan["name"] == "5K plan" and plan["week"] == 3 and plan["days_left"] == 21
    assert plan["phase"]["trainingPhase"] == "BUILD"
    assert store.current("paired_sensors")[0]["batteryLevel"] == 12
    assert store.current("last_sync")["synced"].startswith("2026-01-03T08:00")
    assert store.current("last_workout_followed")["workoutName"] == "Base"


def test_one_failing_data_set_does_not_stop_the_others(
    garmin_db: GarminDB, tmp_path: Path
) -> None:
    store = ExtraStore(tmp_path / "mcp.db")
    api = FakeApi(fail={"/device-service/sensors": ConnectError(500, "boom")})
    Collector(api, store, garmin_db, today=lambda: TODAY).recent()
    assert store.progress()["sensors"]["last_error"] == "boom"
    assert store.current("last_sync") is not None


def test_rate_limit_and_sign_in_pause_the_collector(
    garmin_db: GarminDB, tmp_path: Path
) -> None:
    store = ExtraStore(tmp_path / "mcp.db")
    collector = Collector(
        FakeApi(fail={"/device-service/sensors": RateLimited("429")}),
        store,
        garmin_db,
        today=lambda: TODAY,
    )
    collector.tick()
    assert (
        collector.note.startswith("paused")
        and collector.paused_until > time.time() + 3000
    )
    collector = Collector(
        FakeApi(
            fail={
                "/metrics-service/metrics/trainingstatus/aggregated/2026-01-03": TokenNotReady(
                    "not signed in"
                )
            }
        ),
        store,
        garmin_db,
        today=lambda: TODAY,
    )
    collector.tick()
    assert collector.note == "waiting: not signed in" and collector.last_cycle == 0


def test_history_goes_back_one_request_at_a_time(
    garmin_db: GarminDB, tmp_path: Path
) -> None:
    store = ExtraStore(tmp_path / "mcp.db")
    api = FakeApi(
        answers={},
        fail={
            "/metrics-service/metrics/runningtolerance/stats": ConnectError(
                400, "too old"
            )
        },
    )
    collector = Collector(api, store, garmin_db, history_days=40, today=lambda: TODAY)
    while collector.backfill_step():
        pass
    progress = store.progress()
    assert all(progress[name]["done"] for name in collector._backfills)
    days = [
        p
        for p, _ in api.calls
        if p.startswith("/metrics-service/metrics/trainingstatus/aggregated/")
    ]
    # From 31 days back (recent rounds cover the last month) to 40 days back, one day each
    assert (
        days[0].endswith("2025-12-03")
        and days[-1].endswith("2025-11-24")
        and len(days) == 10
    )
    assert "too old" in progress["running_tolerance"]["last_error"]
    assert (
        Collector(
            api, store, garmin_db, history_days=0, today=lambda: TODAY
        ).backfill_step()
        is False
    )


# Entities ---------------------------------------------------------------------------------


def test_entities(collected: tuple[Collector, ExtraStore], garmin_db: GarminDB) -> None:
    _, store = collected
    entities = {
        e.key: e
        for e in build_entities(
            Sources(garmin_db, store), {"problems": [], "fit_backlog": 3}, TODAY
        )
    }
    # Values the Garmin Connect integration already has are left to it
    for key in (
        "load_low_aerobic",
        "load_balance",
        "load_acute",
        "load_ratio",
        "lactate_threshold_hr",
        "ftp_running",
        "workout_today",
        "goal_race",
        "sensor_16823_battery",
        "last_sync",
    ):
        assert key not in entities
    assert (
        entities["load_7d"].state == 120
        and entities["load_28d"].attributes["activities"] == 1
    )
    assert (
        entities["running_tolerance"].state == 42.0 and entities["stamina"].state == 88
    )
    assert (
        entities["race_5k"].payload() == "1295.0"
        and entities["race_marathon"].payload() == "None"
    )
    assert entities["race_5k"].precision == 0 and entities["race_5k"].unit == "s"
    pace = entities["lactate_threshold_pace"]
    assert (
        pace.state == 281
        and pace.state_class == "measurement"
        and pace.attributes["pace"] == "4:41 /km"
    )
    assert entities["vo2max"].precision == 1
    assert entities["plan_adherence"].state == 50
    assert entities["moves_today"].state == 30.0
    assert entities["fit_backlog"].state == 3 and entities["fit_backlog"].diagnostic
    assert entities["newest_day"].state == "2026-02-01"


def test_entities_without_any_data(db_path: Path, tmp_path: Path) -> None:
    store = ExtraStore(tmp_path / "mcp.db")
    entities = {
        e.key: e
        for e in build_entities(
            Sources(GarminDB(tmp_path / "none.db"), store), {}, TODAY
        )
    }
    assert (
        entities["stamina"].payload() == "None"
        and entities["training_plan"].payload() == "None"
    )
    assert (
        entities["problem"].state is True
        and "missing" in entities["problem"].attributes["problems"][0]
    )


class FakeMqtt:
    def __init__(self) -> None:
        self.messages: list[tuple[str, str, bool]] = []

    def publish(
        self, topic: str, payload: str, qos: int = 0, retain: bool = False
    ) -> None:
        self.messages.append((topic, payload, retain))

    def username_pw_set(self, *args: Any) -> None:
        pass

    def will_set(self, *args: Any, **kwargs: Any) -> None:
        self.will = args

    def reconnect_delay_set(self, *args: Any) -> None:
        pass

    def connect_async(self, *args: Any, **kwargs: Any) -> None:
        pass

    def loop_start(self) -> None:
        pass


def test_mqtt_discovery_values_and_removal(
    collected: tuple[Collector, ExtraStore], garmin_db: GarminDB
) -> None:
    _, store = collected
    entities = build_entities(Sources(garmin_db, store), {}, TODAY)
    publisher = MqttPublisher(
        "core-mosquitto", 1883, "u", "p", "0.1.3-ha5", client_factory=FakeMqtt
    )
    publisher.start()
    client = publisher.client
    assert client.will[:2] == (AVAILABILITY, "offline")
    assert publisher.publish(entities) == 0  # not connected yet
    publisher._on_connect(client, None, None, 0)
    publisher.publish(entities)
    topics = {t: p for t, p, _ in client.messages}
    config = json.loads(topics["homeassistant/sensor/garmin_mcp/race_5k/config"])
    assert config["unique_id"] == "garmin_mcp_race_5k"
    assert config["default_entity_id"] == "sensor.garmin_race_5k"
    assert (
        config["device"]["identifiers"] == ["garmin_mcp"]
        and config["availability_topic"] == AVAILABILITY
    )
    assert (
        config["unit_of_measurement"] == "s"
        and config["suggested_display_precision"] == 0
    )
    assert topics["garmin_mcp/race_5k/state"] == "1295.0"
    assert json.loads(topics["garmin_mcp/race_5k/attributes"])["day"] == "2026-01-03"
    assert "suggested_display_precision" not in json.loads(
        topics["homeassistant/sensor/garmin_mcp/training_plan/config"]
    )
    assert "entity_category" in json.loads(
        topics["homeassistant/sensor/garmin_mcp/fit_backlog/config"]
    )
    assert "homeassistant/binary_sensor/garmin_mcp/problem/config" in topics
    # Nothing changed: nothing is sent again
    client.messages.clear()
    assert publisher.publish(entities) == 0
    # A restart, and entities have gone (one from an older version among them): removed from Home Assistant
    announced = dict(publisher.announced) | {
        "sensor_16823_battery_low": "homeassistant/binary_sensor/garmin_mcp/sensor_16823_battery_low/config"
    }
    later = MqttPublisher(
        "core-mosquitto",
        1883,
        None,
        None,
        "x",
        client_factory=FakeMqtt,
        announced=announced,
    )
    later.start()
    later._on_connect(later.client, None, None, 0)
    later.publish([e for e in entities if e.key != "moves_today"])
    removed = [
        t for t, p, _ in later.client.messages if p == "" and t.endswith("/config")
    ]
    assert sorted(removed) == [
        "homeassistant/binary_sensor/garmin_mcp/sensor_16823_battery_low/config",
        "homeassistant/sensor/garmin_mcp/moves_today/config",
    ]
    assert (
        "moves_today" not in later.announced
        and "sensor_16823_battery_low" not in later.announced
    )


# Tools --------------------------------------------------------------------------------------


def test_tools_read_the_extras(
    collected: tuple[Collector, ExtraStore],
    db_path: Path,
    tmp_path: Path,
    garmin_api: str,
) -> None:
    collector, store = collected
    db = GarminDB(db_path, store.path)
    api = PersonalApi("good-key", tmp_path / "mcp" / "token.json", garmin_api)
    tools = Tools(db, FitStore(tmp_path / "mcp", api, db), store, collector)
    metrics = {m["metric"]: m for m in tools.list_metrics()}
    assert (
        metrics["load_low_aerobic"]["unit"] == "load"
        and metrics["hr_resting"]["days"] == 3
    )
    assert metrics["ptw_running.functionalThresholdPower"]["description"].startswith(
        "Power-to-weight history, running"
    )
    series = tools.get_daily_series(
        ["load_anaerobic", "steps"], "2026-01-01", "2026-01-31"
    )
    assert series["metrics"]["load_anaerobic"]["points"] == [["2026-01-03", 200.13]]
    assert tools.get_day("2026-01-03")["metrics"]["moves_detected"]["value"] == 2
    snapshot = tools.get_snapshot("training_load_balance")
    assert (
        snapshot["source"].startswith("extras")
        and snapshot["data"]["feedback"] == "ANAEROBIC_SHORTAGE"
    )
    with pytest.raises(ValueError, match="paired_sensors"):
        tools.get_snapshot("nope")
    rows = tools.query_sql(
        "SELECT value FROM extra.extra_daily WHERE metric = 'load_low_aerobic'"
    )["rows"]
    assert rows == [[1066.45]]
    with pytest.raises(ValueError):
        tools.query_sql("DELETE FROM extra.extra_daily")
    described = tools.describe_database()
    assert (
        "extra.extra_current" in described["tables"]
        and "stamina" in described["extra_now_values"]
    )
    status = tools.get_status()
    assert (
        status["extras"]["datasets"]["calendar"]["last_error"] is None
        and status["mqtt"] == "off"
    )
