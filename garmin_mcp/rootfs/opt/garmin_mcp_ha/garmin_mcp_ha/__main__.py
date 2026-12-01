"""Home Assistant launcher for the upstream garmin_mcp server.

Applies two things the upstream server does not offer as single switches,
then hands over to ``garmin_mcp.main()`` unchanged:

1. Read-only: the tool allowlist is set to upstream's own READ_ONLY_TOOLS
   registry (optionally narrowed to a tool profile), so no tool that can
   write to Garmin, or to local disk, is ever registered.
2. Caching: garminconnect.Garmin's read methods are wrapped with an on-disk
   cache (see cache.py) before the server creates its client.

Environment (set by the s6 run script from the app options):
  GARMIN_MCP_HA_READ_ONLY            true|false (default true)
  GARMIN_MCP_HA_TOOL_PROFILE         upstream profile name(s), or "all"
  GARMIN_MCP_HA_CACHE_ENABLED        true|false (default true)
  GARMIN_MCP_HA_CACHE_PATH           SQLite file (default /data/cache/garmin.sqlite3)
  GARMIN_MCP_HA_CACHE_MAX_MB         size cap, least-recently-used evicted
  GARMIN_MCP_HA_CACHE_SETTLE_DAYS    days before a date counts as history
  GARMIN_MCP_HA_CACHE_HISTORY_DAYS   TTL for settled dates
  GARMIN_MCP_HA_CACHE_ACTIVITY_DAYS  TTL for per-activity calls
  GARMIN_MCP_HA_CACHE_RECENT_SECONDS TTL for everything else
  GARMIN_MCP_HA_CACHE_CLEAR          true to empty the cache at startup
"""

from __future__ import annotations

import logging
import os
import sys

_TRUE = ("1", "true", "yes", "on")


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in _TRUE


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    try:
        return float(raw) if raw else default
    except ValueError:
        logging.getLogger(__name__).warning("Ignoring invalid %s=%r", name, raw)
        return default


def _apply_tool_selection(log: logging.Logger) -> None:
    from garmin_mcp.tool_annotations import READ_ONLY_TOOLS
    from garmin_mcp.tool_profiles import resolve_tool_profile

    profile_name = os.getenv("GARMIN_MCP_HA_TOOL_PROFILE", "").strip().lower() or "all"
    profile = resolve_tool_profile(profile_name)  # None = every tool; raises on typos
    read_only = _env_bool("GARMIN_MCP_HA_READ_ONLY", True)

    # Upstream combines a profile with an allowlist as a union, so the
    # intersection is computed here and passed as a plain allowlist.
    for var in ("GARMIN_TOOL_PROFILE", "GARMIN_ENABLED_TOOLS", "GARMIN_DISABLED_TOOLS"):
        os.environ.pop(var, None)

    if read_only:
        allowed = set(READ_ONLY_TOOLS) if profile is None else set(READ_ONLY_TOOLS) & set(profile)
        if not allowed:
            raise SystemExit(f"Tool profile {profile_name!r} has no read-only tools.")
        os.environ["GARMIN_ENABLED_TOOLS"] = ",".join(sorted(allowed))
        log.info("Read-only: %d tool(s) enabled (profile %s).", len(allowed), profile_name)
    elif profile is not None:
        os.environ["GARMIN_TOOL_PROFILE"] = profile_name
        log.warning("Read-only is OFF: tools that change your Garmin account are enabled.")
    else:
        log.warning("Read-only is OFF: all tools, including ones that change your Garmin account, are enabled.")


def _install_cache(log: logging.Logger) -> None:
    if not _env_bool("GARMIN_MCP_HA_CACHE_ENABLED", True):
        log.info("Response cache disabled.")
        return

    import garminconnect

    from garmin_mcp_ha.cache import CachePolicy, ResponseCache, install

    policy = CachePolicy(
        settle_days=int(_env_float("GARMIN_MCP_HA_CACHE_SETTLE_DAYS", 3)),
        history_ttl_days=_env_float("GARMIN_MCP_HA_CACHE_HISTORY_DAYS", 90),
        activity_ttl_days=_env_float("GARMIN_MCP_HA_CACHE_ACTIVITY_DAYS", 30),
        recent_ttl_seconds=_env_float("GARMIN_MCP_HA_CACHE_RECENT_SECONDS", 300),
    )
    path = os.getenv("GARMIN_MCP_HA_CACHE_PATH", "/data/cache/garmin.sqlite3")
    max_bytes = int(_env_float("GARMIN_MCP_HA_CACHE_MAX_MB", 1024) * 1024 * 1024)
    cache = ResponseCache(path, max_bytes, policy)
    if _env_bool("GARMIN_MCP_HA_CACHE_CLEAR", False):
        cache.clear()
        log.info("Response cache cleared at startup.")
    wrapped = install(garminconnect.Garmin, cache)
    stats = cache.stats()
    log.info(
        "Response cache at %s: %d entries, %.1f MB (cap %.0f MB); %d Garmin read methods wrapped.",
        path, stats["entries"], stats["bytes"] / 1048576, max_bytes / 1048576, len(wrapped),
    )


def main() -> None:
    debug = _env_bool("GARMIN_MCP_HA_DEBUG", False)
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    if debug:
        logging.getLogger("garmin_mcp_ha").setLevel(logging.DEBUG)
    log = logging.getLogger("garmin_mcp_ha")

    _apply_tool_selection(log)
    _install_cache(log)

    import garmin_mcp

    garmin_mcp.main()


if __name__ == "__main__":
    main()
