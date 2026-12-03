"""The MCP server: tools over HTTP (streamable-http, stateless), behind an optional bearer token."""

from __future__ import annotations

import functools
import hmac
import json
import logging
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal

import anyio
from mcp.server.fastmcp import FastMCP
from mcp.types import TextContent, ToolAnnotations
from pydantic import Field
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from .extras import Collector, ExtraStore
from .fitstore import FitStore
from .official import PersonalApi
from .publish import MqttPublisher, Sources, build_entities
from .store import GarminDB
from .tools import Tools
from .unofficial import TOKEN_FILE, ConnectApi

logger = logging.getLogger("garmin_mcp")

READ_ONLY = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, openWorldHint=False
)
# Fetches from Garmin (once) and keeps the file, but changes nothing at Garmin
FETCHES = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True)

INSTRUCTIONS = """\
Garmin Connect data for one person, from a local copy of their whole history (kept by the Garmin
Connect Home Assistant app) plus activity FIT files fetched on demand from Garmin's official API,
plus extras this server fetches itself (training load balance, running tolerance, stamina, FTP and
power-to-weight history, detected movement, the workout calendar and training plan, paired sensors).
Read-only. Start with get_status (how fresh the data is) or list_metrics (what daily values exist).
Daily values are per calendar day; sleep values belong to the night ending on that day. Times are
local. Prefer get_daily_series with week/month buckets for long periods. Use query_sql for anything
the other tools don't cover (describe_database shows the tables).
"""


def build(tools: Tools, host: str, port: int) -> FastMCP:
    mcp = FastMCP(
        "Garmin Connect",
        instructions=INSTRUCTIONS,
        host=host,
        port=port,
        stateless_http=True,
        json_response=True,
    )

    def tool(
        annotations: ToolAnnotations = READ_ONLY,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
            @functools.wraps(fn)
            async def run(*args: Any, **kwargs: Any) -> TextContent:
                result = await anyio.to_thread.run_sync(
                    functools.partial(fn, *args, **kwargs)
                )
                # Compact JSON: FastMCP would indent it, which about doubles the size of every answer
                return TextContent(
                    type="text",
                    text=json.dumps(
                        result, separators=(",", ":"), ensure_ascii=False, default=str
                    ),
                )

            return mcp.tool(annotations=annotations, structured_output=False)(run)

        return decorator

    @tool()
    def get_status() -> dict[str, Any]:
        """How fresh the data is: last update from Garmin, each data set's coverage and errors, database size,
        and the state of the activity-file store and the official API."""
        return tools.get_status()

    @tool()
    def describe_database() -> dict[str, Any]:
        """Tables and columns of the database, with notes, plus the stored intraday kinds, event kinds and
        snapshot names. Read this before writing SQL for query_sql."""
        return tools.describe_database()

    @tool()
    def list_metrics() -> list[Any]:
        """Every daily metric stored, with its meaning, unit, number of days and first/last day."""
        return tools.list_metrics()

    @tool()
    def get_daily_series(
        metrics: Annotated[
            list[str],
            Field(
                description="Metric names from list_metrics, e.g. ['hr_resting', 'hrv_night']"
            ),
        ],
        start: Annotated[str, Field(description="First day, YYYY-MM-DD")],
        end: Annotated[
            str | None, Field(description="Last day, YYYY-MM-DD (default today)")
        ] = None,
        bucket: Annotated[
            Literal["day", "week", "month", "year"],
            Field(description="Group by period"),
        ] = "day",
        stat: Annotated[
            Literal["avg", "sum", "min", "max", "count"],
            Field(description="How to combine days in a bucket"),
        ] = "avg",
    ) -> dict[str, Any]:
        """Daily values of one or more metrics over a period, optionally per week (Monday start), month or year."""
        return tools.get_daily_series(metrics, start, end, bucket, stat)

    @tool()
    def get_day(day: Annotated[str, Field(description="YYYY-MM-DD")]) -> dict[str, Any]:
        """Everything stored for one day: all daily metrics, its activities, events (weigh-ins, ...) and which
        intraday curves exist."""
        return tools.get_day(day)

    @tool()
    def get_intraday(
        kind: Annotated[
            Literal["hr", "stress", "bb", "resp", "steps", "sleep"],
            Field(
                description="hr, stress, bb (Body Battery), resp (respiration), steps, or sleep (the night)"
            ),
        ],
        day: Annotated[
            str, Field(description="YYYY-MM-DD; for sleep, the day the night ended")
        ],
        interval_min: Annotated[
            int | None,
            Field(
                ge=1,
                le=240,
                description=(
                    "Average readings over this many minutes. Default: as stored for day curves (5 min; steps 15 min),"
                    " 5 for the readings through a night (stored about every minute; 1 gives them all)."
                ),
            ),
        ] = None,
    ) -> dict[str, Any]:
        """Readings through one day (local time), or one night's sleep stages and readings."""
        return tools.get_intraday(kind, day, interval_min)

    @tool()
    def search_activities(
        start: Annotated[str | None, Field(description="From day, YYYY-MM-DD")] = None,
        end: Annotated[str | None, Field(description="To day, YYYY-MM-DD")] = None,
        activity_type: Annotated[
            str | None,
            Field(description="Garmin type key, e.g. running, cycling, lap_swimming"),
        ] = None,
        text: Annotated[
            str | None, Field(description="Text in the activity name or location")
        ] = None,
        min_distance_km: float | None = None,
        min_duration_min: float | None = None,
        order: Literal["newest", "oldest", "longest", "farthest", "hardest"] = "newest",
        limit: Annotated[int, Field(ge=1, le=500)] = 50,
    ) -> dict[str, Any]:
        """Find activities. Returns a summary row per activity (distance km, duration min, heart rate, load,
        training effect) and the activity types in the database."""
        return tools.search_activities(
            start,
            end,
            activity_type,
            text,
            min_distance_km,
            min_duration_min,
            order,
            limit,
        )

    @tool()
    def get_activity(
        activity_id: int,
        include_samples: Annotated[
            bool,
            Field(
                description="Add thinned per-second channels (HR, speed, power, ...)"
            ),
        ] = False,
        max_samples: Annotated[int, Field(ge=10, le=2000)] = 300,
    ) -> dict[str, Any]:
        """One activity: summary, minutes in each heart-rate zone (with bpm ranges), laps, strength sets,
        weather (°C, km/h), optionally samples through it."""
        return tools.get_activity(activity_id, include_samples, max_samples)

    @tool()
    def get_activity_track(
        activity_id: int, max_points: Annotated[int, Field(ge=10, le=5000)] = 500
    ) -> dict[str, Any]:
        """The GPS track of an activity as [latitude, longitude] points, thinned."""
        return tools.get_activity_track(activity_id, max_points)

    @tool(FETCHES)
    def get_activity_fit(
        activity_id: int,
        include_records: Annotated[
            bool, Field(description="Add the per-second records, thinned")
        ] = False,
        max_records: Annotated[int, Field(ge=10, le=5000)] = 500,
        record_fields: Annotated[
            list[str] | None,
            Field(description="Only these record fields, e.g. ['heart_rate', 'power']"),
        ] = None,
        include_laps: Annotated[
            bool, Field(description="Every lap field, not just the main ones")
        ] = False,
        include_events: Annotated[
            bool,
            Field(
                description="List the file's events (timer start/stop, ...), not just count them"
            ),
        ] = False,
    ) -> dict[str, Any]:
        """The activity's original FIT file: sessions, laps (main fields), device, the fields it recorded,
        optionally records. Values are plain numbers with their units listed once under `units`.
        Downloaded once from Garmin's official API, then kept."""
        return tools.get_activity_fit(
            activity_id,
            include_records,
            max_records,
            record_fields,
            include_laps,
            include_events,
        )

    @tool()
    def list_events(
        kind: Annotated[
            str,
            Field(
                description="An event kind, e.g. weight, blood_pressure, badge, ecg (see describe_database)"
            ),
        ],
        start: str | None = None,
        end: str | None = None,
        limit: Annotated[int, Field(ge=1, le=1000)] = 100,
    ) -> dict[str, Any]:
        """Dated records of one kind, newest first: weigh-ins, blood pressure, badges, ECGs, glucose, races, ..."""
        return tools.list_events(kind, start, end, limit)

    @tool()
    def get_snapshot(
        name: Annotated[
            str,
            Field(
                description=(
                    "e.g. personal_records, gear, devices, lifetime; or one of the extras: training_load_balance,"
                    " scheduled_workouts, training_plan, plan_adherence, paired_sensors, stamina, running_tolerance,"
                    " power_to_weight (describe_database lists them all)"
                )
            ),
        ],
    ) -> Any:
        """Things that only exist as 'now': personal records, gear, devices, lifetime totals, goals, zones, workouts;
        and the extras' now values: training load balance, upcoming and recent scheduled workouts (with steps),
        the training plan, how many planned workouts were done, paired sensors and their batteries."""
        return tools.get_snapshot(name)

    @tool()
    def query_sql(
        sql: Annotated[
            str,
            Field(
                description="One SELECT statement (SQLite). unpack(col) reads compressed JSON columns."
            ),
        ],
        max_rows: Annotated[int, Field(ge=1, le=2000)] = 200,
    ) -> dict[str, Any]:
        """Run one read-only SQL query on the database (see describe_database). Anything but reading is refused."""
        return tools.query_sql(sql, max_rows)

    return mcp


class BearerGate:
    """Requires "Authorization: Bearer <token>" on every request except /healthz."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self.token = token.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope.get("path") != "/healthz":
            header = dict(scope.get("headers") or []).get(b"authorization", b"")
            scheme, _, value = header.partition(b" ")
            if scheme.lower() != b"bearer" or not hmac.compare_digest(
                value.strip(), self.token
            ):
                await send(
                    {
                        "type": "http.response.start",
                        "status": 401,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"www-authenticate", b"Bearer"),
                        ],
                    }
                )
                await send(
                    {"type": "http.response.body", "body": b'{"error":"unauthorized"}'}
                )
                return
        await self.app(scope, receive, send)


def main() -> None:
    logging.basicConfig(
        level=logging.DEBUG
        if os.getenv("GARMIN_MCP_DEBUG") == "true"
        else logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    for noisy in ("urllib3", "httpx", "mcp.server.lowlevel.server"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    data_dir = Path(os.getenv("GARMIN_DATA_DIR", "/data"))
    store_dir = Path(os.getenv("GARMIN_MCP_STORE", str(data_dir / "mcp")))
    port = int(os.getenv("GARMIN_MCP_PORT", "8020"))
    token = os.getenv("GARMIN_MCP_HTTP_TOKEN", "").strip()

    store_dir.mkdir(parents=True, exist_ok=True)
    extras = ExtraStore(store_dir / "mcp.db")
    db = GarminDB(data_dir / "garmin.db", store_dir / "mcp.db")
    api = PersonalApi(
        os.getenv("GARMIN_PERSONAL_API_KEY"),
        store_dir / "personal_api_token.json",
        os.getenv("GARMIN_PERSONAL_API_URL")
        or "https://personal.connectapi.garmin.com",
    )
    fits = FitStore(store_dir, api, db)

    stop = threading.Event()
    collector = None
    if os.getenv("GARMIN_MCP_EXTRAS", "true") == "true":
        collector = Collector(
            ConnectApi(Path(os.getenv("GARMIN_TOKEN_FILE", str(TOKEN_FILE)))),
            extras,
            db,
            interval_s=60 * float(os.getenv("GARMIN_MCP_EXTRAS_MINUTES", "60")),
            history_days=int(os.getenv("GARMIN_MCP_EXTRAS_HISTORY_DAYS", "365")),
        )
        threading.Thread(
            target=collector.run_forever, args=(stop,), name="extras", daemon=True
        ).start()
    publisher = None
    if os.getenv("GARMIN_MCP_MQTT", "true") == "true" and os.getenv("MQTT_HOST"):
        publisher = MqttPublisher(
            os.environ["MQTT_HOST"],
            int(os.getenv("MQTT_PORT", "1883")),
            os.getenv("MQTT_USER"),
            os.getenv("MQTT_PASSWORD"),
            os.getenv("GARMIN_MCP_VERSION", ""),
            announced=extras.current("mqtt_entities") or {},
        )
        publisher.start()
        threading.Thread(
            target=publish_forever,
            args=(publisher, extras, db, fits, api, collector, stop),
            name="mqtt",
            daemon=True,
        ).start()
    elif os.getenv("GARMIN_MCP_MQTT", "true") == "true":
        logger.warning(
            "No MQTT broker found (install the Mosquitto broker app): Home Assistant entities are off."
        )
    mcp = build(Tools(db, fits, extras, collector, publisher), "0.0.0.0", port)

    interval = float(os.getenv("GARMIN_MCP_FIT_BACKFILL_SECONDS", "120"))
    if api.configured and os.getenv("GARMIN_MCP_FIT_BACKFILL", "true") == "true":
        threading.Thread(
            target=fits.backfill_forever,
            args=(interval, stop),
            name="fit-backfill",
            daemon=True,
        ).start()
    elif not api.configured:
        fits.backfill_note = "off: no Personal API key"
        logger.warning("No Personal API key: activity FIT files are not available.")
    else:
        fits.backfill_note = "off (app option)"

    async def healthz(_request: Request) -> PlainTextResponse:
        return PlainTextResponse("ok")

    mcp.custom_route("/healthz", methods=["GET"])(healthz)

    app: ASGIApp = mcp.streamable_http_app()
    if token:
        app = BearerGate(app, token)
    else:
        logger.warning(
            "mcp.http_token is empty: anyone who can reach port %s can read this Garmin data.",
            port,
        )

    import uvicorn

    logger.info("Garmin MCP serving on 0.0.0.0:%s/mcp (database %s)", port, db.path)
    try:
        uvicorn.run(app, host="0.0.0.0", port=port, log_level="warning")
    finally:
        stop.set()
        if publisher:
            publisher.stop()


PUBLISH_EVERY_S = 300


def health(
    fits: FitStore, api: PersonalApi, collector: Collector | None
) -> dict[str, Any]:
    """What the Home Assistant health entities show, besides the databases' own state."""
    problems = []
    if api.configured and api.last_error:
        problems.append(f"Personal API: {api.last_error}")
    if collector and collector.note.startswith("paused"):
        problems.append(f"Extras: {collector.note}")
    backlog = None
    if api.configured:
        stats = fits.stats()
        if stats.get("activities_in_database") is not None:
            backlog = max(
                0,
                stats["activities_in_database"]
                - stats["kept"]["files"]
                - stats["no_file_at_garmin"],
            )
    return {
        "problems": problems,
        "fit_backlog": backlog,
        "extras": collector.status() if collector else {"state": "off"},
    }


def publish_forever(
    publisher: MqttPublisher,
    extras: ExtraStore,
    db: GarminDB,
    fits: FitStore,
    api: PersonalApi,
    collector: Collector | None,
    stop: threading.Event,
) -> None:
    """Sends the entities every 5 minutes, and at once when the extras have new data."""
    sources = Sources(db, extras)
    while not stop.is_set():
        if not publisher.connected.wait(30):
            continue  # not connected (yet): paho reconnects by itself
        try:
            if publisher.publish(build_entities(sources, health(fits, api, collector))):
                extras.put_current("mqtt_entities", publisher.announced)
        except Exception:  # keep publishing on the next round
            logger.exception("Publishing to MQTT failed")
        if collector:
            collector.changed.wait(PUBLISH_EVERY_S)
            collector.changed.clear()
        else:
            stop.wait(PUBLISH_EVERY_S)
