# Home Assistant App: My Garmin Connect

This app is [cyberjunky's Garmin Connect app](https://github.com/cyberjunky/home-assistant-apps/tree/main/app-garminconnect), built from source with no changes to its code, plus a **read-only MCP server** so an AI assistant can use your Garmin history, plus **extras** the Garmin Connect app doesn't collect, which are also published to Home Assistant as entities.

The Garmin Connect app downloads your whole Garmin history into a database on your Home Assistant and keeps it up to date. Its dashboard is the **Garmin** panel in the sidebar, and its own documentation is in [its repository](https://github.com/cyberjunky/home-assistant-apps/blob/main/app-garminconnect/DOCS.md).

## How it fits together

```text
Garmin Connect app (cyberjunky, unchanged)    MCP server (this app's addition)
  dashboard, sign-in, collector                 port 8020, /mcp
  unofficial Garmin API ──▶ /data/garmin.db ◀── reads only
  sign-in: /data/garmin/garmin_tokens.json ◀─── reads only, for the extras
                                                extras ──▶ /data/mcp/mcp.db ──▶ MQTT ──▶ Home Assistant entities
                                                FIT files: Garmin's official Personal API
                                                ──▶ /data/mcp/fit (kept; not in backups)
```

- **Most questions are answered from the database.** The MCP server never writes to it, and never uses the Garmin Connect app's login.
- **Activity FIT files are not in the database.** The MCP server downloads each one once from Garmin's **official Personal API** and keeps it. A background task also works through all your activities slowly, so eventually every file is kept.
- **Extras are fetched with the Garmin Connect app's sign-in, read-only.** See [Extras](#extras).
- **Anything else is reported as not available.**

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
5. **Home Assistant entities, optional:** install the **Mosquitto broker** app and the MQTT integration (Home Assistant offers it once the broker runs). This app finds the broker by itself; the entities appear under the device **Garmin Connect (MCP)**.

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
| `get_snapshot` | Personal records, gear, devices, lifetime totals, goals, zones, workouts; and the extras' now values (training load balance, scheduled workouts with steps, training plan, plan adherence, paired sensors, stamina, running tolerance, power-to-weight) |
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
| `mcp.extras` | `true` | Fetch the [extras](#extras). |
| `mcp.extras_interval_minutes` | `60` | How often recent extras are fetched. |
| `mcp.extras_history_days` | `365` | How far back the extras' history goes, filled in one request a minute. `0`: no history. |
| `mcp.mqtt` | `true` | Publish [Home Assistant entities](#home-assistant-entities) over MQTT. |
| `mcp.debug_logging` | `false` | More detail in the log. |

## Extras

The Garmin Connect app doesn't collect everything Garmin has. The MCP server fetches these too:

| Extra | Where it shows |
|---|---|
| Training load balance: low aerobic, high aerobic and anaerobic load over 4 weeks, each with Garmin's target range, and its verdict | metrics `load_low_aerobic` (and `_min`/`_max`), ...; snapshot `training_load_balance` |
| Optimal range of the chronic load | metrics `load_chronic_min`, `load_chronic_max` |
| Running tolerance | metrics `running_tolerance.<field>`; snapshot `running_tolerance` |
| Stamina (running) | metrics `stamina.<field>`; snapshot `stamina` |
| FTP history, running and cycling | metrics `ftp_running.<field>`, `ftp_cycling.<field>` |
| Power-to-weight history, every sport, and the latest FTP per sport | metrics `ptw_<sport>.<field>`; snapshot `power_to_weight` |
| Movement the watch detected on its own | metrics `moves_detected`, `moves_detected_min` |
| Workout calendar, Garmin Coach sessions included, with steps and targets of today's and the next workout | snapshot `scheduled_workouts` |
| How many planned workouts of the last 4 weeks were done | snapshot `plan_adherence` |
| The training plan's detail: week, days left, phase | snapshot `training_plan` |
| The planned workout the latest activity followed | snapshot `last_workout_followed` |
| Paired sensors (heart-rate straps, ...) and their batteries | snapshot `paired_sensors` |
| The watch's last sync | snapshot `last_sync` |

**The sign-in is only ever read.** The extras use the Garmin Connect app's saved sign-in (`/data/garmin/garmin_tokens.json`) and only make GET requests. The MCP server never renews the sign-in and never writes that file: renewing it would use up the token the app relies on. When the token is due for renewal, the extras wait until the app has renewed it (it does so about 15 minutes before it expires). Requests are at least 3 seconds apart; after a Garmin rate limit (HTTP 429) the extras wait an hour.

Recent data is fetched every hour; history is filled in backwards one request a minute, up to a year. `get_status` → `extras` shows each data set's last fetch and error.

**Some of these answers are not documented** by Garmin or by python-garminconnect: running tolerance, stamina, the FTP and power-to-weight history, detected movement. Each answer is kept as Garmin sent it (`extra.extra_raw`), and every number in it is stored under Garmin's own field name, so nothing is lost while the meaning is learnt.

## Home Assistant entities

With the Mosquitto broker app running, the app publishes these entities (MQTT discovery) under one device, **Garmin Connect (MCP)**. Values are sent every 5 minutes, and at once when the extras have new data. Entity IDs start with `sensor.garmin_` / `binary_sensor.garmin_`.

Only what Home Assistant can't get another way is published. Values the Garmin Connect integration already has, as a state or an attribute, are left to it: training load balance, acute and chronic load, lactate threshold heart rate, FTP and power-to-weight, today's and the next workout, the goal race, sensor batteries, the last sync. Template sensors over the integration's entities give you those (all of it is still in the MCP server's extras).

1. **Training load:** over 7 days and over 4 weeks, from the activities (by training effect in its attributes).
2. **Running:** running tolerance, stamina potential, race predictions (5K, 10K, half, marathon), VO2 max to a tenth (the integration rounds it), lactate threshold pace (the integration has only the speed), running economy.
3. **Cycling and swimming:** cycling ability, critical swim speed (when Garmin has them).
4. **Plan:** training plan (week, phase, days left), planned workouts done (4 weeks), last workout followed.
5. **The app's health** (diagnostic): problem (on when something needs attention; the problems are in its attributes), last update from Garmin, newest daily data, newest activity, extras state, activities without a FIT file.
6. **Detected movement:** today and yesterday.

Times (race predictions, lactate threshold pace) are sent in seconds with a whole-number display precision: change the display unit to minutes or hours in the entity's settings, and Home Assistant converts it. An entity that is no longer published is removed from Home Assistant. Entities you don't want can be disabled in Home Assistant.

## Data and backups

- `/data/garmin.db`: the Garmin Connect app's database. It is included in Home Assistant backups.
- `/data/mcp/mcp.db`: the FIT store's index and the extras. It is small and included in backups.
- `/data/mcp/fit/`: the FIT files. They are excluded from backups because each can be fetched again. Expect roughly 0.1–1 MB per activity.

## Notes

- Not affiliated with Garmin. The Garmin Connect app uses the same services as Garmin's own apps, through python-garminconnect. The Personal API is Garmin's official API for your own data, and its key is for your own use.
- **Not tested against a real account yet:** the Personal API's FIT download (`/download-service/files/activity/{id}`). It comes from a community client; check `get_status` → `activity_files` after setting the key.
- Only one Garmin account per app.
- **Lactate threshold pace** reads Garmin's stored speed as tens of m/s. This is inferred, not documented: taken as m/s, a stored 0.3556 would be a pace of 47 min/km, which can't be right next to race predictions of about 4:20 /km; as tens of m/s it is 4:41 /km. The entity's attributes show Garmin's raw value.
