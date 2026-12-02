# Changelog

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
