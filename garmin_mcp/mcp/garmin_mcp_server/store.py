"""Read-only access to cyberjunky's Garmin Connect database (/data/garmin.db).

The database is written by the Garmin Connect app in the same container (WAL mode). Every
connection here is opened read-only (`mode=ro`) with `query_only` on, so nothing in this server
can change it. Layout: see src/database.py in cyberjunky/home-assistant-apps (app-garminconnect).

The MCP server's own database (mcp.db: FIT index and the extras, see extras.py) is attached
read-only as schema `extra`, so the SQL tool can read both.
"""

from __future__ import annotations

import json
import sqlite3
import time
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any


class DatabaseMissing(RuntimeError):
    pass


def unpack(blob: bytes | None) -> Any:
    """The app keeps Garmin's answers as zlib-compressed JSON."""
    return json.loads(zlib.decompress(blob)) if blob else None


def _unpack_sql(blob: bytes | None) -> str | None:
    """SQL function unpack(blob) -> JSON text, so raw answers can be read with json_extract()."""
    if blob is None:
        return None
    try:
        return zlib.decompress(blob).decode()
    except (zlib.error, TypeError, UnicodeDecodeError):
        return None


# Only reading: what the SQL tool's statements may do (see sqlite3 authorizer action codes)
_ALLOWED_ACTIONS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION}
if hasattr(sqlite3, "SQLITE_RECURSIVE"):
    _ALLOWED_ACTIONS.add(sqlite3.SQLITE_RECURSIVE)


def _authorizer(action: int, arg1: Any, arg2: Any, db_name: Any, source: Any) -> int:
    if action in _ALLOWED_ACTIONS:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_PRAGMA and arg1 in (
        "table_info",
        "table_list",
        "index_list",
    ):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


class GarminDB:
    def __init__(self, path: Path, extra_path: Path | None = None):
        self.path = Path(path)
        # The MCP server's own database (/data/mcp/mcp.db), attached read-only as schema `extra`
        self.extra_path = Path(extra_path) if extra_path else None

    @property
    def has_extra(self) -> bool:
        return self.extra_path is not None and self.extra_path.exists()

    def daily_source(self) -> str:
        """SQL for every daily value: the app's, plus the extras' (their metric names never overlap)."""
        if self.has_extra:
            return (
                "(SELECT metric, day, value FROM main.daily UNION ALL"
                " SELECT metric, day, value FROM extra.extra_daily)"
            )
        return "daily"

    @contextmanager
    def connect(
        self, sql_tool: bool = False, timeout_s: float = 10.0
    ) -> Iterator[sqlite3.Connection]:
        if not self.path.exists():
            raise DatabaseMissing(
                f"{self.path} does not exist yet: sign in to Garmin in the app's dashboard and let the first update run."
            )
        db = sqlite3.connect(
            f"file:{self.path}?mode=ro", uri=True, timeout=30, check_same_thread=False
        )
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only = ON")
            db.create_function("unpack", 1, _unpack_sql, deterministic=True)
            if self.has_extra:
                db.execute(
                    "ATTACH DATABASE ? AS extra", (f"file:{self.extra_path}?mode=ro",)
                )
            if sql_tool:
                deadline = time.monotonic() + timeout_s
                db.set_authorizer(_authorizer)
                db.set_progress_handler(
                    lambda: 1 if time.monotonic() > deadline else 0, 10_000
                )
            yield db
        finally:
            db.close()

    def query(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        with self.connect() as db:
            return [dict(r) for r in db.execute(sql, params).fetchall()]

    def one(self, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def scalar(self, sql: str, params: tuple[Any, ...] = ()) -> Any:
        with self.connect() as db:
            row = db.execute(sql, params).fetchone()
            return row[0] if row else None

    def run_select(self, sql: str, max_rows: int, timeout_s: float) -> dict[str, Any]:
        """One read-only statement from the SQL tool, capped in rows and time."""
        with self.connect(sql_tool=True, timeout_s=timeout_s) as db:
            try:
                cursor = db.execute(sql)
            except sqlite3.OperationalError as e:
                if "interrupted" in str(e):
                    raise TimeoutError(f"query took longer than {timeout_s:g}s") from e
                raise
            columns = [d[0] for d in cursor.description or []]
            rows: list[list[Any]] = []
            truncated = False
            try:
                for row in cursor:
                    if len(rows) >= max_rows:
                        truncated = True
                        break
                    rows.append([_cell(v) for v in row])
            except sqlite3.OperationalError as e:
                if "interrupted" in str(e):
                    raise TimeoutError(f"query took longer than {timeout_s:g}s") from e
                raise
        return {
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
            "truncated": truncated,
        }


def _cell(value: Any) -> Any:
    if isinstance(value, bytes):
        return f"<blob {len(value)} bytes; use unpack(column) to read it as JSON>"
    return value
