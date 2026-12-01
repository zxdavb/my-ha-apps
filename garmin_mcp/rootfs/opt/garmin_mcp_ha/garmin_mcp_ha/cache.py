"""On-disk response cache for read calls made by garminconnect.Garmin.

The upstream MCP server calls ``garminconnect.Garmin`` methods for every tool
call. Most of what it asks for never changes once it exists (an activity's
FIT file, its splits; a day's sleep or HRV once that day has settled), so
asking Garmin again is wasted round-trips and wasted rate-limit budget.

This module wraps the class's read methods (``get_*``, ``download_*``,
``count_*``, ``search_*``) with a SQLite cache keyed on the method name and
its bound arguments. How long an entry lives is decided per call:

* ``download_activity`` (the original FIT/zip, GPX, TCX, ...): permanent.
  The file recorded by the device does not change.
* Other calls keyed on an ``activity_id``: ``activity_ttl_days``.
  Mostly fixed, but a user can rename an activity or change its gear.
* Calls whose date arguments are all at least ``settle_days`` in the past:
  ``history_ttl_days``. Garmin can still revise the most recent days
  (late watch sync, sleep re-scored), so only older days are treated as
  history.
* Everything else (today, recent days, lists, profile): ``recent_ttl_seconds``.
  Absorbs repeated calls inside one conversation without serving stale data.

Exceptions are never cached. Empty results (``None``, ``{}``, ``[]``, ``b""``)
only get ``recent_ttl_seconds``, since "no data yet" and "no data" look the
same.
"""

from __future__ import annotations

import datetime as dt
import enum
import functools
import hashlib
import inspect
import json
import logging
import os
import pickle
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable

_LOGGER = logging.getLogger("garmin_mcp_ha.cache")

READ_PREFIXES = ("get_", "download_", "count_", "search_")

# Read-named methods whose result must never be served from cache.
NEVER_CACHE = frozenset(
    {
        # Login/session state rather than Garmin data.
        "get_login_state",
    }
)

# Content that is fixed once recorded.
PERMANENT_METHODS = frozenset({"download_activity"})

# Argument names that carry a calendar date for at least one method.
# ``start``/``end`` are ints (paging offsets) for some methods, so values are
# only treated as dates when they parse as one.
DATE_PARAMS = frozenset(
    {
        "cdate",
        "start",
        "end",
        "startdate",
        "enddate",
        "fordate",
        "requested_date",
        "current_date",
        "date",
        "start_date",
        "end_date",
    }
)

FOREVER = -1.0
_SECONDS_PER_DAY = 86400.0


@dataclass(frozen=True)
class CachePolicy:
    settle_days: int = 3
    history_ttl_days: float = 90.0
    activity_ttl_days: float = 30.0
    recent_ttl_seconds: float = 300.0

    def ttl_for(self, method: str, args: dict[str, Any], today: dt.date) -> float:
        """Seconds to keep this call's result; 0 = do not cache, FOREVER = keep."""
        if method in PERMANENT_METHODS:
            return FOREVER
        if args.get("activity_id") not in (None, ""):
            return self.activity_ttl_days * _SECONDS_PER_DAY
        dates = [d for d in (_as_date(args.get(name)) for name in DATE_PARAMS) if d]
        if dates and max(dates) <= today - dt.timedelta(days=self.settle_days):
            return self.history_ttl_days * _SECONDS_PER_DAY
        return self.recent_ttl_seconds


def _as_date(value: Any) -> dt.date | None:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    if isinstance(value, str) and len(value) >= 10:
        try:
            return dt.date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _is_empty(value: Any) -> bool:
    return value is None or (hasattr(value, "__len__") and len(value) == 0)


def _normalise(value: Any) -> Any:
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    if isinstance(value, (list, tuple, set, frozenset)):
        items = [_normalise(v) for v in value]
        return sorted(items, key=repr) if isinstance(value, (set, frozenset)) else items
    if isinstance(value, dict):
        return {str(k): _normalise(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, enum.Enum):
        return _normalise(value.value)  # e.g. Garmin.ActivityDownloadFormat.ORIGINAL
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return repr(value)


class ResponseCache:
    """Thread-safe SQLite store of pickled return values."""

    def __init__(self, path: str, max_bytes: int, policy: CachePolicy,
                 clock: Callable[[], float] = time.time,
                 today: Callable[[], dt.date] = dt.date.today) -> None:
        self.path = path
        self.max_bytes = max_bytes
        self.policy = policy
        self._clock = clock
        self._today = today
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute(
                "CREATE TABLE IF NOT EXISTS entries ("
                " key TEXT PRIMARY KEY,"
                " method TEXT NOT NULL,"
                " value BLOB NOT NULL,"
                " size INTEGER NOT NULL,"
                " created REAL NOT NULL,"
                " expires REAL NOT NULL,"   # -1 = never
                " accessed REAL NOT NULL)"
            )
            db.execute("CREATE INDEX IF NOT EXISTS entries_accessed ON entries(accessed)")
        os.chmod(path, 0o600)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=30, isolation_level=None)

    @staticmethod
    def make_key(method: str, args: dict[str, Any]) -> str:
        blob = json.dumps([method, _normalise(args)], sort_keys=True, default=repr)
        return hashlib.sha256(blob.encode()).hexdigest()

    def get(self, key: str) -> tuple[bool, Any]:
        now = self._clock()
        with self._lock, self._connect() as db:
            row = db.execute(
                "SELECT value, expires FROM entries WHERE key = ?", (key,)
            ).fetchone()
            if row is None:
                return False, None
            value, expires = row
            if expires != FOREVER and expires <= now:
                db.execute("DELETE FROM entries WHERE key = ?", (key,))
                return False, None
            db.execute("UPDATE entries SET accessed = ? WHERE key = ?", (now, key))
        try:
            return True, pickle.loads(value)
        except Exception:  # noqa: BLE001 - corrupt/old entry: treat as a miss
            _LOGGER.warning("Dropping unreadable cache entry %s", key[:12])
            self.delete(key)
            return False, None

    def put(self, key: str, method: str, value: Any, ttl: float) -> None:
        if ttl == 0:
            return
        now = self._clock()
        blob = pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL)
        if len(blob) > self.max_bytes:
            return
        expires = FOREVER if ttl == FOREVER else now + ttl
        with self._lock, self._connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO entries VALUES (?, ?, ?, ?, ?, ?, ?)",
                (key, method, blob, len(blob), now, expires, now),
            )
            self._evict(db, now)

    def delete(self, key: str) -> None:
        with self._lock, self._connect() as db:
            db.execute("DELETE FROM entries WHERE key = ?", (key,))

    def clear(self) -> None:
        with self._lock, self._connect() as db:
            db.execute("DELETE FROM entries")
            db.execute("VACUUM")

    def _evict(self, db: sqlite3.Connection, now: float) -> None:
        db.execute("DELETE FROM entries WHERE expires != ? AND expires <= ?", (FOREVER, now))
        (total,) = db.execute("SELECT COALESCE(SUM(size), 0) FROM entries").fetchone()
        if total <= self.max_bytes:
            return
        excess = total - self.max_bytes
        freed = 0
        doomed = []
        for key, size in db.execute("SELECT key, size FROM entries ORDER BY accessed"):
            doomed.append((key,))
            freed += size
            if freed >= excess:
                break
        db.executemany("DELETE FROM entries WHERE key = ?", doomed)

    def stats(self) -> dict[str, Any]:
        with self._lock, self._connect() as db:
            count, size = db.execute(
                "SELECT COUNT(*), COALESCE(SUM(size), 0) FROM entries"
            ).fetchone()
        return {"entries": count, "bytes": size, "hits": self.hits, "misses": self.misses}

    # -- wrapping -----------------------------------------------------------

    def wrap(self, name: str, func: Callable) -> Callable:
        signature = inspect.signature(func)

        @functools.wraps(func)
        def cached(self_obj, *args, **kwargs):
            try:
                bound = signature.bind(self_obj, *args, **kwargs)
                bound.apply_defaults()
            except TypeError:
                return func(self_obj, *args, **kwargs)  # let the library raise
            call_args = dict(list(bound.arguments.items())[1:])  # drop self
            key = self.make_key(name, call_args)
            try:
                found, value = self.get(key)
            except sqlite3.Error as exc:
                _LOGGER.warning("Cache read failed (%s); calling Garmin", exc)
                found, value = False, None
            if found:
                self.hits += 1
                _LOGGER.debug("cache hit  %s %s", name, call_args)
                return value
            self.misses += 1
            value = func(self_obj, *args, **kwargs)
            ttl = self.policy.ttl_for(name, call_args, self._today())
            if _is_empty(value) and ttl != 0:
                # "No data yet" and "no data" look the same: keep it briefly.
                recent = self.policy.recent_ttl_seconds
                ttl = recent if ttl == FOREVER else min(ttl, recent)
            try:
                self.put(key, name, value, ttl)
            except Exception as exc:  # noqa: BLE001 - unpicklable result, disk full, ...
                _LOGGER.warning("Cache write for %s skipped: %s", name, exc)
            _LOGGER.debug("cache miss %s %s (ttl %s)", name, call_args, ttl)
            return value

        cached.__garmin_mcp_ha_cached__ = True
        return cached


def cacheable_methods(cls: type) -> Iterable[str]:
    for name in dir(cls):
        if not name.startswith(READ_PREFIXES) or name in NEVER_CACHE:
            continue
        attr = getattr(cls, name, None)
        if inspect.isfunction(attr):
            yield name


def install(cls: type, cache: ResponseCache) -> list[str]:
    """Replace ``cls``'s read methods with caching wrappers. Idempotent."""
    wrapped = []
    for name in cacheable_methods(cls):
        func = getattr(cls, name)
        if getattr(func, "__garmin_mcp_ha_cached__", False):
            continue
        setattr(cls, name, cache.wrap(name, func))
        wrapped.append(name)
    return wrapped
