# Changelog

## 0.1.3-ha6

- **`get_activity_fit` works with newer watches.** It failed for every activity from watches whose FIT files hold time-of-day values (e.g. a Fenix 9 Pro's sleep and wake times), with "Object of type time is not JSON serializable". These now come as `"23:30:00"`, so sessions, laps, records, events and Connect IQ developer fields (e.g. Advanced R&T Pacer) can be read.

## 0.1.3-ha5

- **Home Assistant entities: only what Home Assistant lacks.** What the Garmin Connect integration already has, as a state or an attribute, is no longer published over MQTT: the training load balance (low/high aerobic, anaerobic, verdict), acute and chronic load and their ratio, lactate threshold heart rate, FTP and power-to-weight, today's and the next workout, the goal race, sensor batteries and the last sync. Template sensors over the integration's entities give you those; all of it is still in the MCP server's extras. VO2 max (to a tenth; the integration rounds it) and the lactate threshold pace (the integration has only the speed) stay. About 20 entities remain, down from about 50; the others are removed from Home Assistant on the first start.
- Discovery sends a suggested display precision (whole numbers for loads, percentages and times). Times stay in seconds: set the display unit to minutes or hours in the entity's settings.

## 0.1.3-ha4

- **Extras**: the MCP server now also fetches what the Garmin Connect app doesn't collect, with the app's own sign-in and read-only: training load balance (low/high aerobic and anaerobic load with Garmin's target ranges, and its verdict), the optimal chronic load range, running tolerance, stamina, FTP and power-to-weight history for every sport, movement the watch detected on its own, the workout calendar (Garmin Coach sessions included, with steps and targets for today's and the next workout), the training plan's detail (week, phase), how many planned workouts were done, which planned workout an activity followed, paired sensors and their batteries, and the watch's last sync. Recent data every hour (`mcp.extras_interval_minutes`); history goes back a year (`mcp.extras_history_days`), one request a minute.
- The sign-in is only ever read: the MCP server never renews it or writes the app's token file. When the token is due for renewal it waits for the app to renew it.
- **Home Assistant entities over MQTT** (`mcp.mqtt`, on by default; needs the Mosquitto broker app): about 50 entities under one device, "Garmin Connect (MCP)": training load, running (tolerance, stamina, race predictions, lactate threshold, FTP and power-to-weight per sport, VO2 max), the plan and workouts, a battery level and low-battery sensor per paired sensor, and the app's health (a problem sensor, last update, FIT backlog).
- The tools read the extras too: their daily values are in `list_metrics`, `get_daily_series` and `get_day`; their now values in `get_snapshot` (e.g. `training_load_balance`, `scheduled_workouts`, `paired_sensors`); `query_sql` reads them as `extra.*`; `get_status` shows their progress and the MQTT connection.
- Several of these answers are not documented by Garmin or python-garminconnect (running tolerance, stamina, the FTP and power-to-weight history, detected movement). Every answer is kept as Garmin sent it and its numbers are stored under Garmin's own field names (e.g. `running_tolerance.<field>`), so nothing is lost; the entities pick their value by field name and may need adjusting once real answers are seen.

## 0.1.3-ha3

- Smaller answers: tools now return compact JSON (the MCP library indented it, which about doubled every answer).
- `get_activity_fit`: no empty values; each field's unit is listed once under `units` instead of with every value; laps show their main fields unless `include_laps`; events are counted unless `include_events`. An 8-lap test file went from 24 KB to 6 KB.
- `get_intraday` for sleep: the readings through the night are averaged over 5 minutes by default (`interval_min`; 1 gives them as stored). A night went from about 70 KB to under 10 KB. `interval_min` works for the day curves too.
- `get_activity`: weather in °C and km/h (Garmin sends °F and mph), with the units in the key names; `hr_zone_minutes` is now `hr_zones`, labelled z1-z5 with each zone's bpm range from your Garmin zone settings.
- Training effect, VO2 max and heart rate are rounded in activity rows (no more 3.5999999046325684).
- `list_metrics` describes the running economy and cycling ability fields; their scale is marked as unconfirmed.

## 0.1.3-ha2

- Every Garmin Connect data set is now on by default except nutrition, menstrual and golf (`health_monitor`, `performance` and `planning` were off). This applies to new installs; on an existing install, turn them on in the Configuration tab.
- The MCP server's bearer token is created on first start if `mcp.http_token` is empty, and saved in the app's options (Configuration tab, eye icon). Clear it and restart the app for a new one. DOCS has commands to make your own.

## 0.1.3-ha1

- First release. Garmin Connect app 0.1.3 (cyberjunky/home-assistant-apps at commit 50518e9de3d0), built from source unchanged, with `sleep_detail` and `intraday_more` on by default.
- Adds a read-only MCP server on port 8020 (`/mcp`, optional bearer token) with 13 tools over the app's database: status and freshness, metrics, daily series by day/week/month/year, one day, intraday curves and sleep, activity search and detail, GPS tracks, events, snapshots, and read-only SQL.
- Activity FIT files are fetched once from Garmin's official Personal API, kept in `/data/mcp/fit` (excluded from backups), and backfilled slowly in the background.
