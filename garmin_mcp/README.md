# Home Assistant App: My Garmin Connect

_cyberjunky's Garmin Connect app (your whole Garmin history, kept at home), plus a read-only MCP server for AI assistants._

![Supports amd64 Architecture][amd64-shield]

- Upstream app: [cyberjunky/home-assistant-apps — app-garminconnect](https://github.com/cyberjunky/home-assistant-apps/tree/main/app-garminconnect) (MIT), built from source without changes.
- Added: an MCP server that reads the app's database and fetches activity FIT files from Garmin's official Personal API.
- Added: extras the app doesn't collect (training load balance, running tolerance, stamina, FTP and power-to-weight history, detected movement, the workout calendar and training plan, paired sensors), fetched read-only with the app's sign-in, and Home Assistant entities over MQTT for what Home Assistant lacks.

See the Documentation tab for setup and the tools.

[amd64-shield]: https://img.shields.io/badge/amd64-yes-green.svg
