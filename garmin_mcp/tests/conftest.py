"""Fixtures: a small garmin.db with the Garmin Connect app's schema, and a stand-in for Garmin's Personal API.

The schema is read from the app's src/database.py when GARMIN_APP_SRC points at a checkout of
cyberjunky/home-assistant-apps/app-garminconnect (the upstream-update workflow does this, so the
tests run against the schema of the commit being updated to); otherwise the copy below is used.
"""

import io
import json
import os
import re
import sqlite3
import sys
import threading
import time
import zipfile
import zlib
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent / "mcp"))

from garmin_mcp_server.fitstore import FitStore  # noqa: E402
from garmin_mcp_server.official import PersonalApi  # noqa: E402
from garmin_mcp_server.store import GarminDB  # noqa: E402
from garmin_mcp_server.tools import Tools  # noqa: E402

SCHEMA_COPY = """
CREATE TABLE IF NOT EXISTS raw (dataset TEXT NOT NULL, key TEXT NOT NULL, fetched_at INTEGER NOT NULL, body BLOB NOT NULL,
    PRIMARY KEY (dataset, key)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS daily (metric TEXT NOT NULL, day TEXT NOT NULL, value REAL NOT NULL, PRIMARY KEY (metric, day)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS activities (
    id INTEGER PRIMARY KEY, start_ts INTEGER NOT NULL, start_local TEXT NOT NULL, day TEXT NOT NULL,
    type TEXT, parent_type TEXT, name TEXT, distance_m REAL, duration_s REAL, moving_s REAL,
    elevation_gain_m REAL, avg_hr REAL, max_hr REAL, calories REAL, avg_speed REAL, max_speed REAL,
    steps INTEGER, training_load REAL, aerobic_te REAL, anaerobic_te REAL, vo2max REAL,
    start_lat REAL, start_lon REAL, location TEXT, has_track INTEGER NOT NULL DEFAULT 0,
    body_battery REAL, body BLOB);
CREATE TABLE IF NOT EXISTS tracks (activity_id INTEGER PRIMARY KEY, fetched_at INTEGER NOT NULL, points TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS activity_details (activity_id INTEGER PRIMARY KEY, fetched_at INTEGER NOT NULL, body BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS intraday (kind TEXT NOT NULL, day TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY (kind, day)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS events (kind TEXT NOT NULL, id TEXT NOT NULL, ts INTEGER, day TEXT, body TEXT NOT NULL, PRIMARY KEY (kind, id)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS snapshots (name TEXT PRIMARY KEY, fetched_at INTEGER NOT NULL, body BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS coverage (dataset TEXT PRIMARY KEY, newest TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS progress (dataset TEXT PRIMARY KEY, oldest TEXT, done INTEGER NOT NULL DEFAULT 0, last_fetch INTEGER,
    last_error TEXT, rows INTEGER NOT NULL DEFAULT 0);
"""


def schema() -> str:
    source = os.getenv("GARMIN_APP_SRC")
    if source:
        text = (Path(source) / "src" / "database.py").read_text()
        match = re.search(r'^SCHEMA = """(.*?)"""', text, flags=re.S | re.M)
        assert match, "SCHEMA not found in the app's src/database.py"
        return match.group(1)
    return SCHEMA_COPY


def pack(value: Any) -> bytes:
    return zlib.compress(json.dumps(value).encode())


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "garmin.db"
    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(schema())
    db.executemany(
        "INSERT INTO daily VALUES (?, ?, ?)",
        [
            ("hr_resting", "2026-01-01", 50),
            ("hr_resting", "2026-01-02", 52),
            ("hr_resting", "2026-02-01", 48),
            ("steps", "2026-01-01", 10000),
            ("steps", "2026-01-02", 12000),
            ("new_metric_s", "2026-01-01", 5),
        ],
    )
    activity = {
        "activityId": 111,
        "hrTimeInZone_1": 600,
        "hrTimeInZone_2": 1200,
        "avgPower": 250,
    }
    db.execute(
        "INSERT INTO activities (id, start_ts, start_local, day, type, name, distance_m, duration_s, avg_hr,"
        " avg_speed, calories, training_load, aerobic_te, anaerobic_te, location, has_track, body) VALUES"
        " (111, 1767254400, '2026-01-01 08:00:00', '2026-01-01', 'running', 'Morning Run', 10000, 3000, 150,"
        " 3.33, 700.4, 120, 3.5999999046325684, 2.4000000953674316, 'Bristol', 1, ?)",
        (pack(activity),),
    )
    db.execute(
        "INSERT INTO activities (id, start_ts, start_local, day, type, name, distance_m, duration_s, has_track, body)"
        " VALUES (222, 1767340800, '2026-01-02 18:00:00', '2026-01-02', 'strength_training', 'Gym', 0, 2400, 0, NULL)"
    )
    details = {
        "splits": {
            "lapDTOs": [
                {"distance": 5000, "duration": 1500, "averageHR": 148},
                {"distance": 5000, "duration": 1500, "averageHR": 152},
            ]
        },
        "details": {
            "metricDescriptors": [
                {"key": "directHeartRate", "metricsIndex": 0},
                {"key": "sumDuration", "metricsIndex": 1},
            ],
            "activityDetailMetrics": [
                {"metrics": [140 + i % 10, i * 10]} for i in range(100)
            ],
        },
        "weather": {
            "temp": 55,
            "apparentTemp": 55,
            "dewPoint": 54,
            "relativeHumidity": 94,
            "windSpeed": 10,
            "windDirectionCompassPoint": "sw",
            "weatherTypeDTO": {"desc": "Mist"},
            "ignored": 1,
        },
    }
    db.execute("INSERT INTO activity_details VALUES (111, 0, ?)", (pack(details),))
    sets = {
        "sets": {
            "exerciseSets": [
                {
                    "setType": "ACTIVE",
                    "repetitionCount": 8,
                    "weight": 60000,
                    "exercises": [{"name": "BARBELL_SQUAT"}],
                },
                {"setType": "REST"},
            ]
        }
    }
    db.execute("INSERT INTO activity_details VALUES (222, 0, ?)", (pack(sets),))
    db.execute(
        "INSERT INTO tracks VALUES (111, 0, ?)",
        (json.dumps([[51.45 + i / 1000, -2.58, 10] for i in range(100)]),),
    )
    db.execute(
        "INSERT INTO intraday VALUES ('hr', '2026-01-01', ?)",
        (json.dumps([[0, 55], [5, 54], [725, 90]]),),
    )
    night = {
        "start": 1767222000,
        "end": 1767250800,
        "offset_min": 0,
        "stages": [[0, 30, "light"], [30, 90, "deep"]],
        "restless": 3,
        # About every minute, as Garmin sends them
        "hr": [[m, 50 + m % 4] for m in range(480)],
        "spo2": [[m, 95] for m in range(480)],
    }
    db.execute(
        "INSERT INTO intraday VALUES ('sleep', '2026-01-01', ?)", (json.dumps(night),)
    )
    db.execute(
        "INSERT INTO events VALUES ('weight', '1', 1767254400, '2026-01-01', ?)",
        (json.dumps({"weight": 76800}),),
    )
    db.execute(
        "INSERT INTO snapshots VALUES ('gear', 0, ?)",
        (pack([{"displayName": "Shoes"}]),),
    )
    zones = [
        {
            "sport": "DEFAULT",
            "zone1Floor": 100,
            "zone2Floor": 120,
            "zone3Floor": 140,
            "zone4Floor": 160,
            "zone5Floor": 175,
            "maxHeartRateUsed": 190,
        },
        {
            "sport": "RUNNING",
            "zone1Floor": 104,
            "zone2Floor": 124,
            "zone3Floor": 144,
            "zone4Floor": 164,
            "zone5Floor": 178,
            "maxHeartRateUsed": 192,
        },
    ]
    db.execute(
        "INSERT INTO snapshots VALUES ('heart_rate_zones', 0, ?)", (pack(zones),)
    )
    db.execute(
        "INSERT INTO raw VALUES ('sleep', '2026-01-01_2026-01-28', 0, ?)",
        (pack([{"calendarDate": "2026-01-01"}]),),
    )
    db.execute(
        "INSERT INTO progress VALUES ('sleep', '2025-01-01', 1, ?, NULL, 10)",
        (int(time.time()) - 600,),
    )
    db.execute("INSERT INTO coverage VALUES ('sleep', '2026-01-02')")
    db.commit()
    db.close()
    return path


def fit_zip() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "111_ACTIVITY.fit",
            (HERE / "files" / "activity-small-fenix2-run.fit").read_bytes(),
        )
    return buffer.getvalue()


class FakeGarmin(BaseHTTPRequestHandler):
    """Garmin's Personal API, as far as this server uses it."""

    requests: list[Any] = []
    key = "good-key"
    files = {111: fit_zip()}
    rate_limited = False

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _send(
        self, status: int, body: bytes = b"", ctype: str = "application/json"
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        FakeGarmin.requests.append(
            ("POST", self.path, self.headers.get("Authorization"))
        )
        if (
            self.path.endswith("/personal-api-key/token")
            and self.headers.get("Authorization") == f"ApiKey {self.key}"
        ):
            payload = json.dumps({"exp": int(time.time()) + 86400}).encode()
            import base64

            token = (
                "e30." + base64.urlsafe_b64encode(payload).decode().rstrip("=") + ".sig"
            )
            return self._send(200, token.encode(), "text/plain")
        return self._send(401)

    def do_GET(self) -> None:
        FakeGarmin.requests.append(
            ("GET", self.path, self.headers.get("Authorization"))
        )
        if not (self.headers.get("Authorization") or "").startswith("Bearer e30."):
            return self._send(403, b"{}")
        if FakeGarmin.rate_limited:
            return self._send(429)
        match = re.fullmatch(r"/download-service/files/activity/(\d+)", self.path)
        if match:
            content = FakeGarmin.files.get(int(match.group(1)))
            return (
                self._send(200, content, "application/zip")
                if content
                else self._send(404)
            )
        return self._send(404)


@pytest.fixture
def garmin_api() -> Iterator[str]:
    FakeGarmin.requests = []
    FakeGarmin.rate_limited = False
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeGarmin)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


@pytest.fixture
def tools(db_path: Path, tmp_path: Path, garmin_api: str) -> Tools:
    db = GarminDB(db_path)
    api = PersonalApi("good-key", tmp_path / "mcp" / "token.json", garmin_api)
    return Tools(db, FitStore(tmp_path / "mcp", api, db))
