# https://developers.home-assistant.io/docs/apps/configuration#app-dockerfile
ARG BUILD_FROM=ghcr.io/home-assistant/base:3.23
FROM ${BUILD_FROM}

# Upstream MCP server (commit) and the garminconnect release it runs on.
# Upstream pins garminconnect==0.3.2; 0.3.20+ carries Garmin's Oct 2026
# mobile sign-in fix, so the pin is overridden here.
ARG GARMIN_MCP_REF=a2ca5fcac34524b83814fe2fcf3d479f8a75983f
ARG GARMINCONNECT_VERSION=0.3.21

RUN apk add --no-cache python3 py3-pip git tzdata \
    && python3 -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir --upgrade pip \
    && mkdir /tmp/garmin_mcp \
    && cd /tmp/garmin_mcp \
    && git init -q \
    && git fetch -q --depth 1 https://github.com/Taxuspt/garmin_mcp.git "${GARMIN_MCP_REF}" \
    && git checkout -q FETCH_HEAD \
    && sed -i -E "s/\"garminconnect==[^\"]+\"/\"garminconnect==${GARMINCONNECT_VERSION}\"/" pyproject.toml \
    && grep -q "\"garminconnect==${GARMINCONNECT_VERSION}\"" pyproject.toml \
    && /opt/venv/bin/pip install --no-cache-dir /tmp/garmin_mcp \
    && cd / \
    && rm -rf /tmp/garmin_mcp \
    && apk del git

ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONPATH="/opt/garmin_mcp_ha" \
    PYTHONUNBUFFERED=1

COPY rootfs /

LABEL \
    org.opencontainers.image.title="Home Assistant App: Garmin MCP" \
    org.opencontainers.image.description="Read-only Garmin Connect MCP server with a response cache." \
    org.opencontainers.image.source="https://github.com/Taxuspt/garmin_mcp" \
    org.opencontainers.image.licenses="MIT"
