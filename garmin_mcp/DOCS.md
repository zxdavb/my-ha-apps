# Home Assistant App: Garmin MCP

## What this app does

Runs the upstream [Taxuspt/garmin_mcp](https://github.com/Taxuspt/garmin_mcp) server, which talks to Garmin Connect live through [python-garminconnect](https://github.com/cyberjunky/python-garminconnect), and adds two things:

- **Read-only by default.** Only tools that upstream itself marks read-only are registered (108 of ~155). Nothing can change your Garmin account, and no tool writes files to disk.
- **An on-disk response cache** in `/data/cache`, so data that does not change (FIT files, old days) is fetched from Garmin once.

It uses garminconnect 0.3.21, which logs in with Garmin's current (post-March 2026) mobile SSO and DI OAuth tokens. Old garth `oauth1_token.json` files do not work.

## Required setup: log in once, elsewhere

The app is headless and cannot answer Garmin's MFA prompt, so it never takes your password. Log in once on any computer with Python and [uv](https://docs.astral.sh/uv/):

```bash
# Upstream pins an older garminconnect; override it to the version this app uses.
echo "garminconnect==0.3.21" > /tmp/garminconnect-override.txt
uvx --python 3.12 --overrides /tmp/garminconnect-override.txt \
    --from git+https://github.com/Taxuspt/garmin_mcp garmin-mcp-auth \
    --token-path ~/.garminconnect-ha
```

Enter your email, password and MFA code when asked. Then copy the whole contents of `~/.garminconnect-ha/garmin_tokens.json` into the app's **garmin.tokens_json** option and start the app.

The token file contains a refresh token that gives ongoing access to your Garmin account. Treat it like a password, and delete the local copy once it is pasted in if you don't need it.

The server refreshes its access token itself and saves it to `/data/garminconnect`. The pasted value is only written again when you change it, so a restart does not roll back to an older token. You only need to repeat the login if Garmin revokes the refresh token, for example after a password change.

## Connecting a client

- URL: `http://<home-assistant-host>:8010/mcp` (container port 8000, mapped to host port 8010 by default; change it under **Network**).
- Set **mcp.http_token** and send `Authorization: Bearer <token>` from the client. Without a token, anyone who can reach the port can read your Garmin data.
- `/healthz` (process up) and `/readyz` (Garmin login succeeded) stay open without the token.

## Options

| Option | Default | What it does |
|---|---|---|
| `garmin.tokens_json` | empty | Contents of `garmin_tokens.json`. A changed value also empties the cache. |
| `mcp.host` | `0.0.0.0` | Bind address inside the container. |
| `mcp.http_token` | empty | Shared bearer token. Strongly recommended. |
| `mcp.stateless_http` | `true` | No MCP sessions, so no "Session not found" errors after idle periods. |
| `tools.read_only` | `true` | Only read-only tools. Off enables tools that create, change or delete Garmin data. |
| `tools.profile` | `all` | Narrow the tool list to `minimal`, `health`, `activities`, `training`, `workouts` or `nutrition`, combined with read-only. Fewer tools leave the assistant more room in its context window. |
| `cache.enabled` | `true` | Use the response cache. |
| `cache.max_mb` | `1024` | Size cap. Least-recently-used entries are removed above it. |
| `cache.settle_days` | `3` | Dates at least this many days old count as history. |
| `cache.history_ttl_days` | `90` | How long settled dates are kept. |
| `cache.activity_ttl_days` | `30` | How long per-activity data (splits, laps, zones, weather) is kept. |
| `cache.recent_ttl_seconds` | `300` | How long everything else is kept. `0` disables this tier. |
| `cache.clear_on_start` | `false` | Empty the cache at start. Turn it off again afterwards. |
| `advanced.debug_logging` | `false` | Log every cache hit and miss with its arguments. |

## How the cache decides

Every Garmin read call (`get_*`, `download_*`, `count_*`, `search_*` on `garminconnect.Garmin`) is keyed on its name and arguments:

1. **FIT/GPX/TCX downloads** (`download_activity`): kept until the size cap evicts them. The file recorded by the watch does not change.
2. **Anything else for one activity** (`activity_id`): `activity_ttl_days`. Mostly fixed, but you can rename an activity or change its gear.
3. **Date-based calls where every date is at least `settle_days` old**: `history_ttl_days`. Garmin can still revise recent days (late watch sync, sleep re-scored), so those are not treated as history.
4. **Everything else** (today, recent days, activity lists, profile, ranges that reach into recent days): `recent_ttl_seconds`.

Errors are never cached. Empty results only get `recent_ttl_seconds`, because "no data yet" looks the same as "no data".

Known limits:

- A change you make in Garmin Connect to an old day or activity (an edited activity name, a deleted activity) can be served stale for up to the TTL. Use `cache.clear_on_start` if that matters.
- Upstream tools that call Garmin's API directly instead of through a `garminconnect.Garmin` method are not cached.
- "Today" uses the container's time zone (Home Assistant's).

## Notes

- Upstream pins `garminconnect==0.3.2`; this app builds it with 0.3.21 (the October 2026 sign-in fix). The upstream unit tests pass with 0.3.21 apart from two that expect the old error class for HTTP 401/429; the user-facing messages are correct.
- Only one Garmin account per app instance.
