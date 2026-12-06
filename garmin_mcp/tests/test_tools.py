import datetime as dt
import decimal
import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest
from conftest import FakeGarmin
from garmin_mcp_server import glossary
from garmin_mcp_server.fitstore import _LAP_SUMMARY, FitStore, _clean, summarize
from garmin_mcp_server.official import PersonalApi
from garmin_mcp_server.store import GarminDB
from garmin_mcp_server.tools import ToolError, Tools


def test_status(tools: Tools) -> None:
    status = tools.get_status()
    assert status["database"]["activities"] == 2
    assert (
        status["datasets"][0]["dataset"] == "sleep"
        and status["datasets"][0]["history_complete"] is True
    )
    assert 9 <= status["minutes_since_last_update"] <= 11


def test_metrics_include_unknown_names(tools: Tools) -> None:
    metrics = {m["metric"]: m for m in tools.list_metrics()}
    assert metrics["hr_resting"]["unit"] == "bpm" and metrics["hr_resting"]["days"] == 3
    assert metrics["new_metric_s"]["unit"] == "s"


def test_series_buckets(tools: Tools) -> None:
    day = tools.get_daily_series(["hr_resting"], "2026-01-01", "2026-12-31")
    assert day["metrics"]["hr_resting"]["points"] == [
        ["2026-01-01", 50.0],
        ["2026-01-02", 52.0],
        ["2026-02-01", 48.0],
    ]
    month = tools.get_daily_series(
        ["hr_resting", "steps", "nope"], "2026-01-01", "2026-12-31", "month", "avg"
    )
    assert month["metrics"]["hr_resting"]["points"] == [
        ["2026-01", 51.0, 2],
        ["2026-02", 48.0, 1],
    ]
    assert month["no_data"] == ["nope"]
    week = tools.get_daily_series(["steps"], "2026-01-01", "2026-01-31", "week", "sum")
    assert week["metrics"]["steps"]["points"] == [
        ["2025-12-29", 22000.0, 2]
    ]  # Monday-start weeks
    with pytest.raises(ToolError):
        tools.get_daily_series(["steps"], "2026-02-01", "2026-01-01")


def test_day_and_intraday(tools: Tools) -> None:
    day = tools.get_day("2026-01-01")
    assert day["metrics"]["steps"]["value"] == 10000
    assert day["activities"][0]["id"] == 111 and day["events"][0]["kind"] == "weight"
    assert sorted(day["intraday_available"]) == ["hr", "sleep"]
    hr = tools.get_intraday("hr", "2026-01-01")
    assert hr["points"][-1] == ["12:05", 90]
    night = tools.get_intraday("sleep", "2026-01-01")
    assert night["stages"][1][2] == "deep" and night["restless_moments"] == 3
    assert tools.get_intraday("stress", "2026-01-01")["available"] is False


def test_activities(tools: Tools) -> None:
    found = tools.search_activities(activity_type="running")
    assert found["matching"] == 1 and found["activities"][0]["distance_km"] == 10.0
    assert found["activities"][0]["calories"] == 700
    assert tools.search_activities(text="gym")["activities"][0]["id"] == 222
    assert tools.search_activities(min_distance_km=5)["matching"] == 1
    run = tools.get_activity(111, include_samples=True, max_samples=10)
    assert run["hr_zones"]["z1"] == {
        "minutes": 10.0,
        "bpm": "104-123",
    }  # the running zones
    assert (
        run["hr_zones"]["z2"]["minutes"] == 20.0
        and run["hr_zones"]["z5"]["bpm"] == "178-192"
    )
    assert run["summary_extra"] == {"avgPower": 250}
    assert [lap["avg_hr"] for lap in run["laps"]] == [148, 152]
    assert run["weather"] == {
        "temp_c": 12.8,
        "feels_like_c": 12.8,
        "dew_point_c": 12.2,
        "humidity_pct": 94,
        "wind_kmh": 16.1,
        "wind_from": "SW",
        "description": "Mist",
    }
    assert run["samples"]["count"] == 10 and len(run["samples"]["hr"]) == 10
    gym = tools.get_activity(222)
    assert gym["strength_sets"] == [
        {"exercise": "barbell squat", "reps": 8, "weight_kg": 60.0}
    ]
    track = tools.get_activity_track(111, max_points=10)
    assert track["stored_points"] == 100 and len(track["points"]) == 10
    with pytest.raises(ToolError):
        tools.get_activity(999)


def test_events_snapshots(tools: Tools) -> None:
    assert tools.list_events("weight")["events"][0]["weight"] == 76800
    with pytest.raises(ToolError, match="weight"):
        tools.list_events("nope")
    assert tools.get_snapshot("gear")["data"] == [{"displayName": "Shoes"}]


def test_sql_reads_and_unpacks(tools: Tools) -> None:
    result = tools.query_sql(
        "SELECT json_extract(unpack(body), '$[0].calendarDate') AS d FROM raw;"
    )
    assert result["rows"] == [["2026-01-01"]]
    blob = tools.query_sql("SELECT body FROM snapshots")
    assert blob["rows"][0][0].startswith("<blob")
    assert tools.query_sql("SELECT * FROM daily", max_rows=2)["truncated"] is True


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM daily",
        "INSERT INTO daily VALUES ('a', 'b', 1)",
        "UPDATE daily SET value = 0",
        "DROP TABLE daily",
        "ATTACH DATABASE '/tmp/x.db' AS x",
        "PRAGMA writable_schema = 1",
        "CREATE TABLE t (x)",
        "SELECT 1; DELETE FROM daily",
        "VACUUM",
    ],
)
def test_sql_refuses_anything_but_reading(
    tools: Tools, db_path: Path, sql: str
) -> None:
    with pytest.raises(ToolError):
        tools.query_sql(sql)
    assert (
        sqlite3.connect(db_path).execute("SELECT COUNT(*) FROM daily").fetchone()[0]
        == 6
    )


def test_sql_time_limit(tools: Tools, monkeypatch: pytest.MonkeyPatch) -> None:
    original = tools.db.run_select
    monkeypatch.setattr(
        tools.db, "run_select", lambda sql, rows, timeout_s: original(sql, rows, 0.2)
    )
    with pytest.raises(ToolError, match="longer"):
        tools.query_sql(
            "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT COUNT(*) FROM c"
        )


def test_fit_fetched_once_and_kept(tools: Tools, tmp_path: Path) -> None:
    first = tools.get_activity_fit(111)
    assert first["available"] is True and first["file"] == "111.fit"
    assert (
        first["sessions"]
        and first["records"]["count"] > 0
        and "heart_rate" in first["records"]["fields"]
    )
    downloads = [r for r in FakeGarmin.requests if r[0] == "GET"]
    assert downloads == [
        ("GET", "/download-service/files/activity/111", downloads[0][2])
    ]
    assert downloads[0][2].startswith("Bearer ")
    again = tools.get_activity_fit(
        111, include_records=True, max_records=20, record_fields=["heart_rate"]
    )
    assert (
        len([r for r in FakeGarmin.requests if r[0] == "GET"]) == 1
    )  # served from the store
    assert len(again["records"]["rows"]) <= 20 and set(again["records"]["rows"][0]) <= {
        "timestamp",
        "heart_rate",
    }
    assert (tmp_path / "mcp" / "fit" / "111.fit").exists()
    assert tools.get_activity(111)["activity_file"] == "ok"
    token_posts = [r for r in FakeGarmin.requests if r[0] == "POST"]
    assert len(token_posts) == 1 and token_posts[0][2] == "ApiKey good-key"


def test_fit_values_are_json_safe(tools: Tools) -> None:
    # fitparse gives localtime_into_day fields (e.g. user_profile.sleep_time) as dt.time
    assert _clean(dt.time(22, 30)) == "22:30:00"
    assert _clean(dt.date(2026, 12, 5)) == "2026-12-05"
    assert _clean(dt.datetime(2026, 12, 5, 7, 0)) == "2026-12-05T07:00:00Z"
    assert _clean((dt.time(6, 0), 1.23456, b"x")) == ["06:00:00", 1.2346, None]
    assert _clean(decimal.Decimal("1.5")) == "1.5"
    full = tools.get_activity_fit(
        111, include_records=True, include_laps=True, include_events=True
    )
    json.dumps(full)


def test_fit_from_a_newer_watch() -> None:
    # A Fenix 9 Pro run with Connect IQ developer fields (Advanced R&T Pacer); its user_profile
    # has sleep_time/wake_time, which once made every get_activity_fit fail
    path = Path(__file__).parent / "files" / "25297091933_ACTIVITY.fit"
    result = summarize(
        path, include_records=True, include_laps=True, include_events=True
    )
    json.dumps(result)
    assert result["user_profile"][0]["sleep_time"] == "23:30:00"
    assert {"pTime", "DistP"} <= set(result["records"]["fields"])
    assert result["records"]["count"] == 1295


def test_fit_missing_and_not_configured(
    tools: Tools, db_path: Path, tmp_path: Path
) -> None:
    missing = tools.get_activity_fit(222)
    assert missing == {
        "available": False,
        "reason": "Garmin has no file for this activity",
    }
    entry = tools.fits.entry(222)
    assert entry is not None and entry["status"] == "none"
    db = GarminDB(db_path)
    no_key = Tools(
        db, FitStore(tmp_path / "other", PersonalApi(None, tmp_path / "t.json"), db)
    )
    assert no_key.get_activity_fit(111)["available"] is False


def test_bad_key(db_path: Path, tmp_path: Path, garmin_api: str) -> None:
    db = GarminDB(db_path)
    tools = Tools(
        db,
        FitStore(
            tmp_path / "mcp", PersonalApi("wrong", tmp_path / "t.json", garmin_api), db
        ),
    )
    result = tools.get_activity_fit(111)
    assert result["available"] is False and "401" in result["reason"]


def test_backfill_fetches_all_then_stops(tools: Tools) -> None:
    stop = threading.Event()
    thread = threading.Thread(
        target=tools.fits.backfill_forever, args=(0.01, stop), daemon=True
    )
    thread.start()
    for _ in range(500):
        if tools.fits.backfill_note.startswith("complete"):
            break
        stop.wait(0.01)
    stop.set()
    stats = tools.fits.stats()
    assert stats["kept"]["files"] == 1 and stats["no_file_at_garmin"] == 1
    assert len([r for r in FakeGarmin.requests if r[0] == "GET"]) == 2


def test_backfill_pauses_on_rate_limit(tools: Tools) -> None:
    FakeGarmin.rate_limited = True
    stop = threading.Event()
    thread = threading.Thread(
        target=tools.fits.backfill_forever, args=(0.01, stop), daemon=True
    )
    thread.start()
    for _ in range(300):
        if "429" in tools.fits.backfill_note:
            break
        stop.wait(0.01)
    stop.set()
    assert "rate limit" in tools.fits.backfill_note
    assert len([r for r in FakeGarmin.requests if r[0] == "GET"]) == 1


def test_database_is_never_written(tools: Tools, db_path: Path) -> None:
    before = db_path.read_bytes()
    (
        tools.get_status(),
        tools.list_metrics(),
        tools.describe_database(),
        tools.get_activity(111),
    )
    assert db_path.read_bytes() == before


def test_sleep_readings_averaged(tools: Tools) -> None:
    default = tools.get_intraday("sleep", "2026-01-01")
    assert default["interval_min"] == 5 and len(default["heart_rate"]) == 96
    assert (
        default["heart_rate"][0] == ["23:00", 51.2] and default["spo2_pct"][0][1] == 95
    )
    every = tools.get_intraday("sleep", "2026-01-01", interval_min=1)
    assert len(every["heart_rate"]) == 480
    assert len(json.dumps(default)) < len(json.dumps(every)) / 3
    hourly = tools.get_intraday("hr", "2026-01-01", interval_min=60)
    assert (
        hourly["points"] == [["00:00", 54.5], ["12:00", 90]]
        and hourly["interval_min"] == 60
    )
    with pytest.raises(ToolError):
        tools.get_intraday("sleep", "2026-01-01", interval_min=0)


def test_activity_numbers_rounded(tools: Tools) -> None:
    for row in (
        tools.search_activities()["activities"][-1],
        tools.get_activity(111),
        tools.get_day("2026-01-01")["activities"][0],
    ):
        assert row["aerobic_te"] == 3.6 and row["anaerobic_te"] == 2.4


def test_hr_zones_without_zone_settings(db_path: Path, tmp_path: Path) -> None:
    db = sqlite3.connect(db_path)
    db.execute("DELETE FROM snapshots WHERE name = 'heart_rate_zones'")
    db.commit()
    db.close()
    gdb = GarminDB(db_path)
    zones = Tools(
        gdb, FitStore(tmp_path / "x", PersonalApi(None, tmp_path / "t.json"), gdb)
    ).get_activity(111)["hr_zones"]
    assert zones["z1"] == {"minutes": 10.0} and "note" not in zones


def test_performance_metrics_described() -> None:
    for name in (
        "running_economy.score",
        "cycling_ability.aerobicCapacity",
        "cycling_ability.aerobicEndurance",
        "cycling_ability.anaerobicCapacity",
        "critical_swim_speed.speed",
    ):
        assert "no description" not in glossary.describe(name)["description"]


def test_fit_summary_is_compact(tools: Tools) -> None:
    first = tools.get_activity_fit(
        111, include_records=True, max_records=10, record_fields=["heart_rate"]
    )
    text = json.dumps(first)
    assert (
        '"unit":' not in text and "null" not in text
    )  # no per-value units, no empty values
    assert (
        first["units"]["heart_rate"] == "bpm"
        and first["units"]["total_distance"] == "m"
    )
    assert set(first["laps"][0]) <= set(_LAP_SUMMARY) and "laps_note" in first
    assert first["events"]["count"] > 0 and "include_events" in first["events"]["note"]
    full = tools.get_activity_fit(111, include_laps=True, include_events=True)
    assert len(full["laps"][0]) > len(first["laps"][0]) and isinstance(
        full["events"], list
    )
    assert len(text) < 10_000


def test_server_answers_are_compact_json(tools: Tools) -> None:
    import anyio
    from garmin_mcp_server.server import build

    async def call() -> Any:
        return await build(tools, "127.0.0.1", 0).call_tool(
            "get_intraday", {"kind": "sleep", "day": "2026-01-01"}
        )

    content = anyio.run(call)
    blocks = content[0] if isinstance(content, tuple) else content
    expected = tools.get_intraday("sleep", "2026-01-01")
    assert blocks[0].text == json.dumps(
        expected, separators=(",", ":"), ensure_ascii=False
    )
