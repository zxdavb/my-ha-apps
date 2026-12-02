# Changelog

## 0.1.3-ha2

- Every Garmin Connect data set is now on by default except nutrition, menstrual and golf (`health_monitor`, `performance` and `planning` were off). This applies to new installs; on an existing install, turn them on in the Configuration tab.
- The MCP server's bearer token is created on first start if `mcp.http_token` is empty, and saved in the app's options (Configuration tab, eye icon). Clear it and restart the app for a new one. DOCS has commands to make your own.

## 0.1.3-ha1

- First release. Garmin Connect app 0.1.3 (cyberjunky/home-assistant-apps at commit 50518e9de3d0), built from source unchanged, with `sleep_detail` and `intraday_more` on by default.
- Adds a read-only MCP server on port 8020 (`/mcp`, optional bearer token) with 13 tools over the app's database: status and freshness, metrics, daily series by day/week/month/year, one day, intraday curves and sleep, activity search and detail, GPS tracks, events, snapshots, and read-only SQL.
- Activity FIT files are fetched once from Garmin's official Personal API, kept in `/data/mcp/fit` (excluded from backups), and backfilled slowly in the background.
