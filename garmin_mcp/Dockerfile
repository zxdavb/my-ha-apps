# https://developers.home-assistant.io/docs/apps/configuration#app-dockerfile
# cyberjunky's Garmin Connect app, built from source unchanged, plus a read-only MCP server.
ARG BUILD_FROM=ghcr.io/home-assistant/base:3.23
FROM ${BUILD_FROM}

# Upstream: cyberjunky/home-assistant-apps, folder app-garminconnect, at this commit.
# Bumped by .github/workflows/upstream-update-garmin-mcp.yaml
ARG GARMIN_CONNECT_REF=50518e9de3d020da41c9ed2107bd6c419470bf06

ENV LANG=C.UTF-8
# Time for the Garmin Connect app to close its connections cleanly on shutdown (as upstream)
ENV S6_SERVICES_GRACETIME=8000

RUN apk add --no-cache python3 py3-pip tzdata git \
    && mkdir /tmp/upstream \
    && cd /tmp/upstream \
    && git init -q \
    && git fetch -q --depth 1 https://github.com/cyberjunky/home-assistant-apps.git "${GARMIN_CONNECT_REF}" \
    && git checkout -q FETCH_HEAD \
    && cd app-garminconnect \
    && pip3 install --no-cache-dir --break-system-packages -r requirements.txt \
    && cp -r rootfs/. / \
    && mkdir -p /app \
    && cp -r src /app/src \
    && chmod +x /etc/s6-overlay/s6-rc.d/garmin/run /etc/s6-overlay/s6-rc.d/garmin/finish \
    && cd / \
    && rm -rf /tmp/upstream \
    && apk del git

# The MCP server
COPY mcp/requirements.txt /tmp/mcp-requirements.txt
RUN pip3 install --no-cache-dir --break-system-packages -r /tmp/mcp-requirements.txt \
    && rm /tmp/mcp-requirements.txt
COPY mcp/garmin_mcp_server /opt/garmin_mcp/garmin_mcp_server
COPY rootfs /

# The Garmin Connect app shows its version from this file
COPY config.yaml /app/config.yaml

WORKDIR /app
SHELL ["/bin/bash", "-o", "pipefail", "-c"]

LABEL \
    org.opencontainers.image.title="Home Assistant App: My Garmin Connect" \
    org.opencontainers.image.description="cyberjunky's Garmin Connect app plus a read-only MCP server." \
    org.opencontainers.image.source="https://github.com/zxdavb/my-ha-apps" \
    org.opencontainers.image.licenses="MIT"
