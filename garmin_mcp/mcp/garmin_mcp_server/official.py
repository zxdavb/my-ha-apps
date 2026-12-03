"""Garmin's official Connect Personal API (read-only), used only for what garmin.db does not hold.

Auth (developer.garmin.com/gc-developer-program/personal/personal-api): the personal API key is
exchanged for an access token (POST .../personal-api-key/token with "Authorization: ApiKey <key>",
answer: the JWT as plain text, valid 24 h, no refresh token). Data calls send "Authorization:
Bearer <token>". The token is cached on disk so restarts don't ask for a new one each time.

This never uses the unofficial login that the Garmin Connect app (the collector) uses.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

import requests

logger = logging.getLogger(__name__)

BASE_URL = "https://personal.connectapi.garmin.com"
TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"
ACTIVITY_FILE_PATH = "/download-service/files/activity/{activity_id}"
TIMEOUT_S = 60
# Ask for a new token when the current one has less than this left
TOKEN_MARGIN_S = 3600


class NotConfigured(RuntimeError):
    pass


class ApiError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _jwt_expiry(token: str) -> float | None:
    try:
        payload = token.split(".")[1]
        claims = json.loads(
            base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        )
        return float(claims["exp"])
    except (IndexError, KeyError, ValueError, TypeError):
        return None


class PersonalApi:
    def __init__(self, api_key: str | None, token_file: Path, base_url: str = BASE_URL):
        self.api_key = (api_key or "").strip() or None
        self.token_file = Path(token_file)
        self.base_url = base_url.rstrip("/")
        self._session = requests.Session()
        self._lock = threading.Lock()
        self._token: str | None = None
        self._expires = 0.0
        self.last_error: str | None = None
        self.requests = 0

    @property
    def configured(self) -> bool:
        return self.api_key is not None

    # Token -------------------------------------------------------------

    def _load_cached(self) -> None:
        try:
            data = json.loads(self.token_file.read_text())
            self._token, self._expires = data["token"], float(data["expires"])
        except (OSError, ValueError, KeyError, TypeError):
            self._token, self._expires = None, 0.0

    def _save_cached(self) -> None:
        self.token_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.token_file.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"token": self._token, "expires": self._expires}, f)
        tmp.replace(self.token_file)

    def token(self, force: bool = False) -> str:
        if not self.configured:
            raise NotConfigured(
                "No Garmin Personal API key is set (app option mcp.personal_api_key)."
            )
        with self._lock:
            if self._token is None and not force:
                self._load_cached()
            if (
                not force
                and self._token
                and self._expires - time.time() > TOKEN_MARGIN_S
            ):
                return self._token
            response = self._session.post(
                self.base_url + TOKEN_PATH,
                headers={"Authorization": f"ApiKey {self.api_key}", "Accept": "*/*"},
                timeout=TIMEOUT_S,
            )
            self.requests += 1
            if response.status_code != 200:
                self.last_error = f"token request failed: HTTP {response.status_code}"
                hint = (
                    " The key may be expired, deleted or pasted incompletely."
                    if response.status_code == 401
                    else ""
                )
                raise ApiError(
                    response.status_code,
                    f"Garmin refused the Personal API key (HTTP {response.status_code}).{hint}",
                )
            token = response.text.strip().strip('"')
            self._token = token
            self._expires = _jwt_expiry(token) or time.time() + 23 * 3600
            self._save_cached()
            self.last_error = None
            return token

    # Data --------------------------------------------------------------

    def get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        accept: str = "application/json",
    ) -> requests.Response:
        for attempt in (1, 2):
            token = self.token(force=attempt == 2)
            response = self._session.get(
                self.base_url + path,
                params=params,
                headers={"Authorization": f"Bearer {token}", "Accept": accept},
                timeout=TIMEOUT_S,
            )
            self.requests += 1
            if response.status_code == 401 and attempt == 1:
                continue  # token revoked or expired early: get a new one once
            if response.status_code != 200:
                self.last_error = f"GET {path}: HTTP {response.status_code}"
                raise ApiError(
                    response.status_code,
                    f"Garmin Personal API answered HTTP {response.status_code} for {path}",
                )
            self.last_error = None
            return response
        raise AssertionError("unreachable")

    def download_activity_file(self, activity_id: int) -> bytes:
        """The original activity file as Garmin serves it (normally a ZIP holding a .fit)."""
        return self.get(
            ACTIVITY_FILE_PATH.format(activity_id=int(activity_id)), accept="*/*"
        ).content
