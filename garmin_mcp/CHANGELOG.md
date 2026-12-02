# Changelog

## 0.1.3-ha1

- First release. Garmin Connect app 0.1.3 (cyberjunky/home-assistant-apps at commit 50518e9de3d0), built from source unchanged, with every data set on by default except nutrition, menstrual and golf.
- Adds a read-only MCP server on port 8020 (`/mcp`, with a bearer token created on first start) with 13 tools over the app's database: status and freshness, metrics, daily series by day/week/month/year, one day, intraday curves and sleep, activity search and detail, GPS tracks, events, snapshots, and read-only SQL.
- Activity FIT files are fetched once from Garmin's official Personal API, kept in `/data/mcp/fit` (excluded from backups), and backfilled slowly in the background.
