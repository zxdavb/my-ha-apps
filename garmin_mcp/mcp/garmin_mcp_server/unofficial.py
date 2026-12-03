"""Garmin Connect's own (unofficial) API, read-only, with the Garmin Connect app's saved sign-in.

The Garmin Connect app (the collector) signs in with python-garminconnect and keeps the tokens in
/data/garmin/garmin_tokens.json, renewing them itself about 15 minutes before they expire and
writing the new ones back to that file. This module only ever READS that file:

- the token text is loaded into a client that has no file path, so the library never writes it;
- renewing the sign-in is switched off. Renewing it here would use up the refresh token the app
  relies on, and could sign the app out. When the token is about to expire, or Garmin refuses it,
  requests wait until the app has renewed it (`TokenNotReady`);
- the file is read again whenever it changes, so the renewed token is picked up.

Only GET requests are made, through python-garminconnect's transport (the same headers as the app).
"""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

TOKEN_FILE = Path(os.getenv("GARMIN_TOKEN_FILE", "/data/garmin/garmin_tokens.json"))
# Seconds between two requests, so these extras never add a burst to the app's own requests
MIN_GAP_S = 3.0


class TokenNotReady(RuntimeError):
    """No usable sign-in right now: not signed in, or the token is being renewed by the app."""


class RateLimited(RuntimeError):
    """Garmin asked to slow down (HTTP 429)."""


class ConnectError(RuntimeError):
    def __init__(self, status: int | None, message: str):
        super().__init__(message)
        self.status = status


def _read_only_client_class() -> type[Any]:
    from garminconnect.client import Client

    class ReadOnlyClient(Client):
        """python-garminconnect's client that can neither renew the sign-in nor write the token file."""

        def _refresh_session(self) -> None:
            raise TokenNotReady(
                "the Garmin sign-in is due for renewal; waiting for the Garmin Connect app to renew it"
            )

        def dump(self, path: str) -> None:
            raise RuntimeError(
                "the MCP server never writes the Garmin Connect app's token file"
            )

    return ReadOnlyClient


class ConnectApi:
    def __init__(
        self,
        token_file: Path = TOKEN_FILE,
        min_gap_s: float = MIN_GAP_S,
        client_class: Any = None,
    ):
        self.token_file = Path(token_file)
        self.min_gap_s = min_gap_s
        self._client_class = client_class
        self._client: Any = None
        self._mtime: float | None = None
        self._lock = threading.Lock()
        self._last_request = 0.0
        self.requests = 0
        self.last_error: str | None = None

    @property
    def signed_in(self) -> bool:
        return self.token_file.is_file()

    def _load(self) -> Any:
        try:
            mtime = self.token_file.stat().st_mtime
        except OSError as e:
            self._client, self._mtime = None, None
            raise TokenNotReady(
                "not signed in: sign in to Garmin in the app's dashboard (Garmin in the sidebar)"
            ) from e
        if self._client is None or mtime != self._mtime:
            client_class = self._client_class or _read_only_client_class()
            client = client_class()
            client.loads(self.token_file.read_text(encoding="utf-8"))
            if not client.is_authenticated:
                raise TokenNotReady(
                    "the Garmin Connect app's token file holds no sign-in"
                )
            self._client, self._mtime = client, mtime
        if self._client._token_expires_soon():
            raise TokenNotReady(
                "the Garmin sign-in is due for renewal; waiting for the Garmin Connect app to renew it"
            )
        return self._client

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        """One GET request; None when Garmin has nothing there (404)."""
        from garminconnect import (
            GarminConnectAuthenticationError,
            GarminConnectConnectionError,
            GarminConnectNotFoundError,
            GarminConnectTooManyRequestsError,
        )

        with self._lock:
            client = self._load()
            wait = self._last_request + self.min_gap_s - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last_request = time.monotonic()
            self.requests += 1
            try:
                answer = client.connectapi(path, params=params)
            except GarminConnectNotFoundError:
                self.last_error = None
                return None
            except GarminConnectTooManyRequestsError as e:
                self.last_error = "Garmin asked to slow down (HTTP 429)"
                raise RateLimited(self.last_error) from e
            except GarminConnectAuthenticationError as e:
                self.last_error = "Garmin refused the sign-in"
                raise TokenNotReady(self.last_error) from e
            except GarminConnectConnectionError as e:
                status = getattr(getattr(e, "response", None), "status_code", None)
                if status == 429:
                    self.last_error = "Garmin asked to slow down (HTTP 429)"
                    raise RateLimited(self.last_error) from e
                self.last_error = f"GET {path}: {e}"
                raise ConnectError(status, self.last_error) from e
            except TokenNotReady as e:
                self.last_error = str(e)
                raise
            self.last_error = None
            return answer
