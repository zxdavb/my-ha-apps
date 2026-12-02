# Home Assistant App: My Garmin Connect

This app is [cyberjunky's Garmin Connect app](https://github.com/cyberjunky/home-assistant-apps/tree/main/app-garminconnect), built from source with no changes to its code, plus a **read-only MCP server** so an AI assistant can use your Garmin history.

The Garmin Connect app downloads your whole Garmin history into a database on your Home Assistant and keeps it up to date. Its dashboard is the **Garmin** panel in the sidebar, and its own documentation is in [its repository](https://github.com/cyberjunky/home-assistant-apps/blob/main/app-garminconnect/DOCS.md).

## How it fits together

```text
Garmin Connect app (cyberjunky, unchanged)    MCP server (this app's addition)
  dashboard, sign-in, collector                 port 8020, /mcp
  unofficial Garmin API ──▶ /data/garmin.db ◀── reads only
                                                FIT files: Garmin's official Personal API
                                                ──▶ /data/mcp/fit (kept; not in backups)
```

- **Most questions are answered from the database.** The MCP server never writes to it, and never uses the Garmin Connect app's login.
- **Activity FIT files are not in the database.** The MCP server downloads each one once from Garmin's **official Personal API** and keeps it. A background task also works through all your activities slowly, so eventually every file is kept.
- **Anything else the database doesn't hold is reported as not available.** There is no fallback to Garmin's unofficial API.

## Setup

1. **Sign in:** start the app, open **Garmin** in the sidebar and sign in. MFA is supported. The history import then runs in the background, newest first. A long history takes hours to days to complete.
2. **Bearer token (`mcp.http_token`):** nothing to do. On first start the app creates a random token and saves it here. To see it, open the **Configuration** tab and click the eye icon next to `http_token`. To use your own, paste a long random value; to replace it, clear the field and restart the app. To make one yourself:

   ```bash
   openssl rand -base64 32 | tr '+/' '-_' | tr -d '='
   # or
   python3 -c "import secrets; print(secrets.token_urlsafe(32))"
   ```
3. **Personal API key (`mcp.personal_api_key`), optional:** paste your Garmin Connect Personal API key, from Garmin Connect → Settings → Personal API Key. It is only used to fetch FIT files; without it everything else still works. Keys last 30–365 days, and Garmin emails about a week before yours expires.
4. **Connect your AI client** to `http://<home-assistant-host>:8020/mcp`, sending `Authorization: Bearer <your token>`.

## Tools

| Tool | What it gives |
|---|---|
| `get_status` | How fresh the data is, each data set's coverage and errors, and the FIT store |
| `list_metrics` | Every daily metric stored, with meaning, unit and date range |
| `get_daily_series` | One or more metrics over a period, per day, week, month or year |
| `get_day` | Everything for one day: metrics, activities, events, which curves exist |
| `get_intraday` | Heart rate, stress, Body Battery, respiration or steps through a day; one night's sleep stages and readings (averaged over 5 minutes unless `interval_min` says otherwise) |
| `search_activities` | Find activities by date, type, text, distance, duration; sort by newest, longest, farthest or hardest |
| `get_activity` | One activity: summary, minutes in each heart-rate zone with its bpm range, laps, strength sets, weather (°C, km/h), optional samples |
| `get_activity_track` | GPS track points |
| `get_activity_fit` | The original FIT file: sessions, laps (main fields; `include_laps` for all), device, recorded fields, optional records; events only with `include_events`. Units are listed once. Fetched once, then kept |
| `list_events` | Weigh-ins, blood pressure, badges, ECGs and other dated records |
| `get_snapshot` | Personal records, gear, devices, lifetime totals, goals, zones, workouts |
| `describe_database` | Tables, columns and notes, for SQL |
| `query_sql` | One read-only SQL query; `unpack(column)` reads the compressed JSON columns |

Every tool is read-only. The SQL tool only lets a query read: anything else is refused by SQLite itself. Queries are also limited in rows and time.

## Options

The Garmin Connect app's own options (update interval, history, data sets, log level) are as upstream, except that every data set is on by default here, because the MCP tools can use them all. The exceptions are `nutrition`, `menstrual` and `golf`, which only some people use. A data set Garmin has nothing for simply stays empty.

| Option | Default | |
|---|---|---|
| `mcp.http_token` | created on first start | Bearer token for the MCP endpoint. Cleared, a new one is created at the next start. |
| `mcp.personal_api_key` | empty | Garmin Personal API key, for FIT files. |
| `mcp.fit_backfill` | `true` | Download every activity's FIT file in the background. |
| `mcp.fit_backfill_interval_seconds` | `120` | One file per this many seconds. After a Garmin rate limit (HTTP 429) the backfill waits an hour; if the key is refused, it waits 6 hours. |
| `mcp.debug_logging` | `false` | More detail in the log. |

## Data and backups

- `/data/garmin.db`: the Garmin Connect app's database. It is included in Home Assistant backups.
- `/data/mcp/mcp.db`: the FIT store's index. It is small and included in backups.
- `/data/mcp/fit/`: the FIT files. They are excluded from backups because each can be fetched again. Expect roughly 0.1–1 MB per activity.

## Notes

- Not affiliated with Garmin. The Garmin Connect app uses the same services as Garmin's own apps, through python-garminconnect. The Personal API is Garmin's official API for your own data, and its key is for your own use.
- **Not tested against a real account yet:** the Personal API's FIT download (`/download-service/files/activity/{id}`). It comes from a community client; check `get_status` → `activity_files` after setting the key.
- Only one Garmin account per app.
