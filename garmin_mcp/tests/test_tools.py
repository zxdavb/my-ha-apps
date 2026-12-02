import sqlite3
import threading

import pytest
from conftest import FakeGarmin

from garmin_mcp_server.fitstore import FitStore
from garmin_mcp_server.official import PersonalApi
from garmin_mcp_server.store import GarminDB
from garmin_mcp_server.tools import ToolError, Tools


def test_status(tools):
    status = tools.get_status()
    assert status["database"]["activities"] == 2
    assert status["datasets"][0]["dataset"] == "sleep" and status["datasets"][0]["history_complete"] is True
    assert 9 <= status["minutes_since_last_update"] <= 11


def test_metrics_include_unknown_names(tools):
    metrics = {m["metric"]: m for m in tools.list_metrics()}
    assert metrics["hr_resting"]["unit"] == "bpm" and metrics["hr_resting"]["days"] == 3
    assert metrics["new_metric_s"]["unit"] == "s"


def test_series_buckets(tools):
    day = tools.get_daily_series(["hr_resting"], "2026-01-01", "2026-12-31")
    assert day["metrics"]["hr_resting"]["points"] == [["2026-01-01", 50.0], ["2026-01-02", 52.0], ["2026-02-01", 48.0]]
    month = tools.get_daily_series(["hr_resting", "steps", "nope"], "2026-01-01", "2026-12-31", "month", "avg")
    assert month["metrics"]["hr_resting"]["points"] == [["2026-01", 51.0, 2], ["2026-02", 48.0, 1]]
    assert month["no_data"] == ["nope"]
    week = tools.get_daily_series(["steps"], "2026-01-01", "2026-01-31", "week", "sum")
    assert week["metrics"]["steps"]["points"] == [["2025-12-29", 22000.0, 2]]  # Monday-start weeks
    with pytest.raises(ToolError):
        tools.get_daily_series(["steps"], "2026-02-01", "2026-01-01")


def test_day_and_intraday(tools):
    day = tools.get_day("2026-01-01")
    assert day["metrics"]["steps"]["value"] == 10000
    assert day["activities"][0]["id"] == 111 and day["events"][0]["kind"] == "weight"
    assert sorted(day["intraday_available"]) == ["hr", "sleep"]
    hr = tools.get_intraday("hr", "2026-01-01")
    assert hr["points"][-1] == ["12:05", 90]
    night = tools.get_intraday("sleep", "2026-01-01")
    assert night["stages"][1][2] == "deep" and night["restless_moments"] == 3
    assert tools.get_intraday("stress", "2026-01-01")["available"] is False


def test_activities(tools):
    found = tools.search_activities(activity_type="running")
    assert found["matching"] == 1 and found["activities"][0]["distance_km"] == 10.0
    assert found["activities"][0]["calories"] == 700
    assert tools.search_activities(text="gym")["activities"][0]["id"] == 222
    assert tools.search_activities(min_distance_km=5)["matching"] == 1
    run = tools.get_activity(111, include_samples=True, max_samples=10)
    assert run["hr_zone_minutes"][:2] == [10.0, 20.0]
    assert run["summary_extra"] == {"avgPower": 250}
    assert [lap["avg_hr"] for lap in run["laps"]] == [148, 152]
    assert run["weather"] == {"temp": 8, "windSpeed": 12}
    assert run["samples"]["count"] == 10 and len(run["samples"]["hr"]) == 10
    gym = tools.get_activity(222)
    assert gym["strength_sets"] == [{"exercise": "barbell squat", "reps": 8, "weight_kg": 60.0}]
    track = tools.get_activity_track(111, max_points=10)
    assert track["stored_points"] == 100 and len(track["points"]) == 10
    with pytest.raises(ToolError):
        tools.get_activity(999)


def test_events_snapshots(tools):
    assert tools.list_events("weight")["events"][0]["weight"] == 76800
    with pytest.raises(ToolError, match="weight"):
        tools.list_events("nope")
    assert tools.get_snapshot("gear")["data"] == [{"displayName": "Shoes"}]


def test_sql_reads_and_unpacks(tools):
    result = tools.query_sql("SELECT json_extract(unpack(body), '$[0].calendarDate') AS d FROM raw;")
    assert result["rows"] == [["2026-01-01"]]
    blob = tools.query_sql("SELECT body FROM snapshots")
    assert blob["rows"][0][0].startswith("<blob")
    assert tools.query_sql("SELECT * FROM daily", max_rows=2)["truncated"] is True


@pytest.mark.parametrize("sql", [
    "DELETE FROM daily", "INSERT INTO daily VALUES ('a', 'b', 1)", "UPDATE daily SET value = 0",
    "DROP TABLE daily", "ATTACH DATABASE '/tmp/x.db' AS x", "PRAGMA writable_schema = 1",
    "CREATE TABLE t (x)", "SELECT 1; DELETE FROM daily", "VACUUM",
])
def test_sql_refuses_anything_but_reading(tools, db_path, sql):
    with pytest.raises(ToolError):
        tools.query_sql(sql)
    assert sqlite3.connect(db_path).execute("SELECT COUNT(*) FROM daily").fetchone()[0] == 6


def test_sql_time_limit(tools, monkeypatch):
    original = tools.db.run_select
    monkeypatch.setattr(tools.db, "run_select", lambda sql, rows, timeout_s: original(sql, rows, 0.2))
    with pytest.raises(ToolError, match="longer"):
        tools.query_sql("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT COUNT(*) FROM c")


def test_fit_fetched_once_and_kept(tools, tmp_path):
    first = tools.get_activity_fit(111)
    assert first["available"] is True and first["file"] == "111.fit"
    assert first["sessions"] and first["records"]["count"] > 0 and "heart_rate" in first["records"]["fields"]
    downloads = [r for r in FakeGarmin.requests if r[0] == "GET"]
    assert downloads == [("GET", "/download-service/files/activity/111", downloads[0][2])]
    assert downloads[0][2].startswith("Bearer ")
    again = tools.get_activity_fit(111, include_records=True, max_records=20, record_fields=["heart_rate"])
    assert len([r for r in FakeGarmin.requests if r[0] == "GET"]) == 1  # served from the store
    assert len(again["records"]["rows"]) <= 20 and set(again["records"]["rows"][0]) <= {"timestamp", "heart_rate"}
    assert (tmp_path / "mcp" / "fit" / "111.fit").exists()
    assert tools.get_activity(111)["activity_file"] == "ok"
    token_posts = [r for r in FakeGarmin.requests if r[0] == "POST"]
    assert len(token_posts) == 1 and token_posts[0][2] == "ApiKey good-key"


def test_fit_missing_and_not_configured(tools, db_path, tmp_path):
    missing = tools.get_activity_fit(222)
    assert missing == {"available": False, "reason": "Garmin has no file for this activity"}
    assert tools.fits.entry(222)["status"] == "none"
    db = GarminDB(db_path)
    no_key = Tools(db, FitStore(tmp_path / "other", PersonalApi(None, tmp_path / "t.json"), db))
    assert no_key.get_activity_fit(111)["available"] is False


def test_bad_key(db_path, tmp_path, garmin_api):
    db = GarminDB(db_path)
    tools = Tools(db, FitStore(tmp_path / "mcp", PersonalApi("wrong", tmp_path / "t.json", garmin_api), db))
    result = tools.get_activity_fit(111)
    assert result["available"] is False and "401" in result["reason"]


def test_backfill_fetches_all_then_stops(tools):
    stop = threading.Event()
    thread = threading.Thread(target=tools.fits.backfill_forever, args=(0.01, stop), daemon=True)
    thread.start()
    for _ in range(500):
        if tools.fits.backfill_note.startswith("complete"):
            break
        stop.wait(0.01)
    stop.set()
    stats = tools.fits.stats()
    assert stats["kept"]["files"] == 1 and stats["no_file_at_garmin"] == 1
    assert len([r for r in FakeGarmin.requests if r[0] == "GET"]) == 2


def test_backfill_pauses_on_rate_limit(tools):
    FakeGarmin.rate_limited = True
    stop = threading.Event()
    thread = threading.Thread(target=tools.fits.backfill_forever, args=(0.01, stop), daemon=True)
    thread.start()
    for _ in range(300):
        if "429" in tools.fits.backfill_note:
            break
        stop.wait(0.01)
    stop.set()
    assert "rate limit" in tools.fits.backfill_note
    assert len([r for r in FakeGarmin.requests if r[0] == "GET"]) == 1


def test_database_is_never_written(tools, db_path):
    before = db_path.read_bytes()
    tools.get_status(), tools.list_metrics(), tools.describe_database(), tools.get_activity(111)
    assert db_path.read_bytes() == before
