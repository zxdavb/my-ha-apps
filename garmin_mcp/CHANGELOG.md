# Changelog

## 0.1.0-ha1

- First release. Wraps Taxuspt/garmin_mcp at commit a2ca5fcac345, built with garminconnect 0.3.21 instead of upstream's pinned 0.3.2.
- Read-only by default: only tools in upstream's own read-only registry are registered (108 tools), optionally narrowed to an upstream tool profile.
- On-disk response cache for Garmin read calls: FIT downloads are kept permanently, per-activity data for 30 days, settled days (3+ days old) for 90 days, everything else for 5 minutes. All configurable.
- Login by pasting `garmin_tokens.json` from `garmin-mcp-auth`. Only rewritten when the pasted value changes, so refreshed tokens survive restarts. A new login empties the cache. Old garth tokens are rejected with an explanation.
- Optional bearer token on the HTTP endpoint. Host port 8010.
