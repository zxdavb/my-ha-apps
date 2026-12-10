# Home Assistant App: Google MCP (read-only)

## What this app does

Runs the upstream [Google Workspace MCP server](https://github.com/taylorwilsdon/google_workspace_mcp) inside Home Assistant as an app.

This is a second instance of the **My Google Workspace MCP** app, for *spoke* accounts. The *hub* account stays on the main app, which can be read-write. By default this one exposes only Gmail, read-only, on host port 8001. Add `calendar` or `tasks` to `tool_selection.workspace_mcp_tools` to expose more, or turn off `tool_selection.workspace_mcp_read_only` to make it read-write.

## Required setup

1. Create OAuth credentials in Google Cloud.
2. Put the Client ID in `google_oauth_client_id`.
3. Optionally add `google_oauth_client_secret` for confidential clients.

At minimum you usually need:

- `google_oauth_client_id`
- `transport` set to `streamable-http` (default)

## Important options

- `workspace_external_url`: must differ from the main app's, and route to host port 8001.
- `server.workspace_mcp_transport`: `streamable-http` is recommended.
- `server.workspace_mcp_session_idle_timeout`: Seconds before an idle HTTP session is closed (default `3660`).
- `tool_selection.workspace_mcp_tools`: Comma-separated services to expose.
- `tool_selection.workspace_mcp_tool_tier`: `core`, `extended`, or `complete`.
- `oauth21.mcp_enable_oauth21`: Enable OAuth 2.1 mode.
- `oauth21.workspace_mcp_oauth_proxy_storage_backend`: `disk` for persistent single-server state.
- `oauth21.workspace_mcp_oauth_proxy_disk_directory`: Directory used when OAuth proxy storage backend is `disk`.
- `workspace_external_url`: Public URL for reverse proxy deployments.

## Notes

- Credential files persist in `/data/google_workspace_credentials` by default.
- By default local file reads are restricted to `/share` via `allowed_file_dirs`.
- Upstream docs and behavior are maintained by the upstream project.
- To use several Google accounts (multi-user mode), see [MULTI_USER.md](https://github.com/zxdavb/my-ha-apps/blob/main/google_mcp_ro/MULTI_USER.md).
