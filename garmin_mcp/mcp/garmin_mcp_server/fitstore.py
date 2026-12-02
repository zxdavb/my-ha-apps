"""Activity files (FIT), fetched once from the official Personal API and kept on disk.

Files live in <dir>/fit/<activity id>.<ext> (normally .fit), with an index in <dir>/mcp.db
recording what was fetched, what Garmin had no file for, and errors. A background thread works
through every activity in garmin.db, newest first, slowly, so eventually all files are kept.
The fit folder is excluded from Home Assistant backups (config.yaml backup_exclude): every file
can be fetched again.
"""

from __future__ import annotations

import datetime as dt
import io
import logging
import sqlite3
import threading
import time
import zipfile
from pathlib import Path
from typing import Any

from .official import ApiError, NotConfigured, PersonalApi
from .store import GarminDB

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS fit_files (
    activity_id INTEGER PRIMARY KEY,
    status TEXT NOT NULL,          -- ok | none (Garmin has no file) | error
    filename TEXT,
    bytes INTEGER,
    fetched_at INTEGER NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 1,
    error TEXT
);
"""
# Errors are tried again after this long; "none" (404) is final.
RETRY_ERROR_S = 24 * 3600
# After Garmin rate-limits (429) or refuses the key (401/403), the backfill waits this long.
BACKOFF_RATE_LIMIT_S = 3600
BACKOFF_AUTH_S = 6 * 3600


def extract(payload: bytes, activity_id: int) -> tuple[str, bytes]:
    """(filename, content) from Garmin's download: a ZIP holding one file, or the file itself."""
    if payload[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            names = [n for n in archive.namelist() if not n.endswith("/")]
            if not names:
                raise ValueError("empty ZIP from Garmin")
            name = next((n for n in names if n.lower().endswith(".fit")), names[0])
            suffix = Path(name).suffix.lower() or ".bin"
            return f"{activity_id}{suffix}", archive.read(name)
    if len(payload) >= 12 and payload[8:12] == b".FIT":
        return f"{activity_id}.fit", payload
    return f"{activity_id}.bin", payload


class FitStore:
    def __init__(self, directory: Path, api: PersonalApi, garmin_db: GarminDB):
        self.dir = Path(directory)
        self.files = self.dir / "fit"
        self.files.mkdir(parents=True, exist_ok=True)
        self.index_path = self.dir / "mcp.db"
        self.api = api
        self.garmin_db = garmin_db
        self._lock = threading.Lock()
        self._fetch_lock = threading.Lock()
        self.backfill_paused_until = 0.0
        self.backfill_note = ""
        with self._index() as db:
            db.executescript(SCHEMA)

    def _index(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.index_path, timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        return db

    def entry(self, activity_id: int) -> dict | None:
        with self._index() as db:
            row = db.execute("SELECT * FROM fit_files WHERE activity_id = ?", (int(activity_id),)).fetchone()
        return dict(row) if row else None

    def _record(self, activity_id: int, status: str, filename: str | None = None, size: int | None = None,
                error: str | None = None) -> None:
        with self._lock, self._index() as db:
            db.execute(
                "INSERT INTO fit_files VALUES (?, ?, ?, ?, ?, 1, ?) ON CONFLICT(activity_id) DO UPDATE SET"
                " status = excluded.status, filename = excluded.filename, bytes = excluded.bytes,"
                " fetched_at = excluded.fetched_at, attempts = attempts + 1, error = excluded.error",
                (int(activity_id), status, filename, size, int(time.time()), error),
            )

    def path(self, activity_id: int) -> Path | None:
        entry = self.entry(activity_id)
        if entry and entry["status"] == "ok" and entry["filename"]:
            path = self.files / entry["filename"]
            if path.exists():
                return path
        return None

    def get(self, activity_id: int) -> Path:
        """The activity's file, downloading it once if it isn't kept yet."""
        existing = self.path(activity_id)
        if existing:
            return existing
        with self._fetch_lock:
            existing = self.path(activity_id)
            if existing:
                return existing
            return self._download(activity_id)

    def _download(self, activity_id: int) -> Path:
        try:
            payload = self.api.download_activity_file(activity_id)
            filename, content = extract(payload, activity_id)
        except ApiError as e:
            if e.status == 404:
                self._record(activity_id, "none", error="Garmin has no file for this activity (HTTP 404)")
            else:
                self._record(activity_id, "error", error=str(e))
            raise
        except (zipfile.BadZipFile, ValueError) as e:
            self._record(activity_id, "error", error=f"unreadable download: {e}")
            raise
        target = self.files / filename
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_bytes(content)
        tmp.replace(target)
        self._record(activity_id, "ok", filename, len(content))
        return target

    # Background backfill -------------------------------------------------

    def stats(self) -> dict:
        with self._index() as db:
            by_status = {r[0]: {"files": r[1], "bytes": r[2] or 0}
                         for r in db.execute("SELECT status, COUNT(*), SUM(bytes) FROM fit_files GROUP BY status")}
        try:
            activities = self.garmin_db.scalar("SELECT COUNT(*) FROM activities") or 0
        except Exception:  # noqa: BLE001 - the app's database may not exist yet
            activities = None
        return {
            "kept": by_status.get("ok", {"files": 0, "bytes": 0}),
            "no_file_at_garmin": by_status.get("none", {}).get("files", 0),
            "errors": by_status.get("error", {}).get("files", 0),
            "activities_in_database": activities,
            "backfill": self.backfill_note,
        }

    def _next_missing(self) -> int | None:
        """Newest activity with no file kept and no recent attempt."""
        with self._index() as db:
            done = {r[0] for r in db.execute(
                "SELECT activity_id FROM fit_files WHERE status IN ('ok', 'none') OR (status = 'error' AND fetched_at > ?)",
                (int(time.time()) - RETRY_ERROR_S,),
            )}
        for row in self.garmin_db.query("SELECT id FROM activities ORDER BY start_ts DESC"):
            if row["id"] not in done:
                return row["id"]
        return None

    def backfill_forever(self, interval_s: float, stop: threading.Event) -> None:
        logger.info("FIT backfill started: one activity file every %ss", interval_s)
        while not stop.wait(interval_s):
            if time.time() < self.backfill_paused_until:
                continue
            try:
                activity_id = self._next_missing()
            except Exception as e:  # noqa: BLE001 - garmin.db missing or busy: try later
                self.backfill_note = f"waiting for the Garmin Connect database ({e})"
                continue
            if activity_id is None:
                self.backfill_note = "complete: every activity's file is kept or Garmin has none"
                continue
            try:
                self.get(activity_id)
                self.backfill_note = f"running; last fetched activity {activity_id}"
            except NotConfigured:
                self.backfill_note = "off: no Personal API key"
                return
            except ApiError as e:
                if e.status == 429:
                    self.backfill_paused_until = time.time() + BACKOFF_RATE_LIMIT_S
                    self.backfill_note = "paused for an hour: Garmin rate limit (HTTP 429)"
                elif e.status in (401, 403):
                    self.backfill_paused_until = time.time() + BACKOFF_AUTH_S
                    self.backfill_note = f"paused for 6 hours: Garmin refused access (HTTP {e.status})"
                else:
                    self.backfill_note = f"activity {activity_id}: {e}"
                logger.warning("FIT backfill: %s", self.backfill_note)
            except Exception as e:  # noqa: BLE001 - network trouble: carry on next turn
                self.backfill_note = f"activity {activity_id}: {e}"
                logger.warning("FIT backfill: %s", self.backfill_note)


# FIT reading -----------------------------------------------------------------

_SKIP_FIELDS = ("unknown_",)


def _clean(value: Any) -> Any:
    if isinstance(value, dt.datetime):
        return value.isoformat() + ("" if value.tzinfo else "Z")
    if isinstance(value, (bytes, bytearray)):
        return None
    if isinstance(value, tuple):
        return [_clean(v) for v in value]
    if isinstance(value, float):
        return round(value, 4)
    return value


def _message_dict(message) -> dict:
    out = {}
    for field in message:
        if field.name.startswith(_SKIP_FIELDS) or field.value is None:
            continue
        value = _clean(field.value)
        if value is None:
            continue
        out[field.name] = value if not field.units else {"value": value, "unit": field.units}
    return out


def summarize(path: Path, include_records: bool = False, max_records: int = 500,
              record_fields: list[str] | None = None) -> dict:
    """What a FIT file holds: sessions, laps, device, the fields recorded, optionally thinned records."""
    from fitparse import FitFile

    if path.suffix.lower() != ".fit":
        return {"file": path.name, "bytes": path.stat().st_size,
                "note": f"Garmin's original file is {path.suffix} (not FIT); it was kept but is not parsed here."}
    fit = FitFile(str(path))
    result: dict[str, Any] = {"file": path.name, "bytes": path.stat().st_size}
    for name in ("file_id", "device_info", "sport", "session", "lap", "hrv", "event", "workout", "zones_target",
                 "user_profile", "time_in_zone"):
        messages = [_message_dict(m) for m in fit.get_messages(name)]
        if not messages:
            continue
        if name == "device_info":
            messages = [m for m in messages if m.get("manufacturer") or m.get("product_name")][:10]
        if name == "event":
            messages = messages[:100]
        if name == "hrv":
            # Beat-to-beat intervals: give the count, not thousands of numbers
            result["hrv_beat_intervals"] = sum(len(m.get("time", {}).get("value", []) if isinstance(m.get("time"), dict)
                                                    else m.get("time") or []) for m in messages)
            continue
        result[name if name not in ("session", "lap") else name + "s"] = messages
    records = list(fit.get_messages("record"))
    fields = sorted({f.name for r in records[:200] for f in r if f.value is not None and not f.name.startswith("unknown_")})
    result["records"] = {"count": len(records), "fields": fields}
    if include_records and records:
        step = max(1, -(-len(records) // max_records))
        wanted = set(record_fields) if record_fields else None
        sampled = []
        for record in records[::step]:
            row = {}
            for field in record:
                if field.value is None or field.name.startswith("unknown_"):
                    continue
                if wanted and field.name not in wanted and field.name != "timestamp":
                    continue
                row[field.name] = _clean(field.value)
            sampled.append(row)
        result["records"]["every_nth"] = step
        result["records"]["rows"] = sampled
    return result
