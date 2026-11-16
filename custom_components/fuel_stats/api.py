"""Async client for the fuel-stats web app API."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import aiohttp

from .const import REQUEST_TIMEOUT, TOKEN_REFRESH_MARGIN

_LOGGER = logging.getLogger(__name__)


class FuelStatsError(Exception):
    """Base error for the fuel-stats API."""


class FuelStatsAuthError(FuelStatsError):
    """Credentials were rejected."""


class FuelStatsConnectionError(FuelStatsError):
    """The web app could not be reached or answered with a server error (retryable)."""


class FuelStatsRateLimitError(FuelStatsConnectionError):
    """The web app rate-limited the request (retryable)."""


class FuelStatsApiError(FuelStatsError):
    """The web app rejected the request (not retryable as-is)."""

    def __init__(self, status: int, message: str, details: Any = None) -> None:
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.message = message
        self.details = details


class FuelStatsClient:
    """Minimal client covering what the integration needs.

    Auth: POST /api/login returns a 30-minute JWT and a refresh token that rotates on every
    use. The client refreshes shortly before expiry and falls back to a fresh login with the
    stored credentials. Token values are never logged.
    """

    def __init__(
        self, session: aiohttp.ClientSession, url: str, email: str, password: str
    ) -> None:
        self._session = session
        self._base = url.rstrip("/")
        self._email = email
        self._password = password
        self._token: str | None = None
        self._refresh_token: str | None = None
        self._expires_at = 0.0
        self._auth_lock = asyncio.Lock()
        # Set once a login with the stored credentials is rejected. Further calls fail
        # without touching the network, so retries can't hit the login throttle. A
        # reauth rebuilds the client.
        self.credentials_invalid = False

    @property
    def base_url(self) -> str:
        return self._base

    # --- auth -----------------------------------------------------------------------

    async def async_login(self) -> None:
        """Log in with email/password and store the tokens."""
        if self.credentials_invalid:
            raise FuelStatsAuthError("Stored credentials were rejected")
        try:
            data = await self._raw_request(
                "POST",
                "/api/login",
                json={"email": self._email, "password": self._password},
                auth_endpoint=True,
            )
        except FuelStatsAuthError:
            self.credentials_invalid = True
            raise
        self._store_tokens(data)

    async def _async_refresh(self) -> None:
        data = await self._raw_request(
            "POST",
            "/api/refresh",
            json={"refresh_token": self._refresh_token},
            auth_endpoint=True,
        )
        self._store_tokens(data)

    def _store_tokens(self, data: Any) -> None:
        token = data.get("token") if isinstance(data, dict) else None
        if not token:
            raise FuelStatsAuthError("Login response did not contain a token")
        self._token = token
        self._refresh_token = data.get("refresh_token")
        expires_in = int(data.get("expires_in") or 1800)
        self._expires_at = time.monotonic() + expires_in

    async def _async_ensure_token(self, force: bool = False) -> None:
        async with self._auth_lock:
            if (
                not force
                and self._token
                and time.monotonic() < self._expires_at - TOKEN_REFRESH_MARGIN
            ):
                return
            if self._refresh_token:
                try:
                    await self._async_refresh()
                    return
                except FuelStatsAuthError:
                    _LOGGER.debug("Refresh token rejected; logging in again")
                    self._refresh_token = None
            await self.async_login()

    # --- transport --------------------------------------------------------------------

    async def _raw_request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: dict[str, Any] | None = None,
        token: str | None = None,
        auth_endpoint: bool = False,
    ) -> Any:
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            async with self._session.request(
                method,
                f"{self._base}{path}",
                json=json,
                params=params,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT),
            ) as resp:
                try:
                    body = await resp.json(content_type=None)
                except (aiohttp.ContentTypeError, ValueError):
                    body = None
                status = resp.status
        except (aiohttp.ClientError, TimeoutError) as err:
            raise FuelStatsConnectionError(f"Cannot reach {self._base}: {err}") from err

        if status < 400:
            return body

        message = ""
        details = None
        if isinstance(body, dict):
            message = str(body.get("error") or body.get("message") or "")
            details = body.get("details") or body.get("errors")
        if status == 401 or (auth_endpoint and status in (400, 403)):
            raise FuelStatsAuthError(message or "Unauthorized")
        if status == 429:
            raise FuelStatsRateLimitError(message or "Rate limited")
        if status >= 500:
            raise FuelStatsConnectionError(f"Server error {status}: {message}")
        raise FuelStatsApiError(status, message or "Request rejected", details)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        await self._async_ensure_token()
        try:
            return await self._raw_request(
                method, path, json=json, params=params, token=self._token
            )
        except FuelStatsAuthError:
            # Token may have been revoked server-side: get a new one once and retry.
            await self._async_ensure_token(force=True)
            return await self._raw_request(
                method, path, json=json, params=params, token=self._token
            )

    # --- endpoints --------------------------------------------------------------------

    def _data(self, body: Any, kind: type = dict) -> Any:
        """Return body["data"] or raise a retryable error for an unexpected shape."""
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, kind):
            # e.g. an HTML page from a reverse proxy, or an API change
            raise FuelStatsConnectionError(f"Unexpected response from {self._base}")
        return data

    async def async_get_me(self) -> dict[str, Any]:
        return self._data(await self._request("GET", "/api/me"))

    async def async_get_cars(self) -> list[dict[str, Any]]:
        cars: list[dict[str, Any]] = []
        page = 1
        while True:
            body = await self._request(
                "GET", "/api/cars", params={"page": page, "limit": 100}
            )
            cars.extend(self._data(body, list))
            pages = int((body.get("meta") or {}).get("pages") or 1)
            if page >= pages:
                return cars
            page += 1

    async def async_get_car(self, car_id: str) -> dict[str, Any]:
        return self._data(await self._request("GET", f"/api/cars/{car_id}"))

    async def async_get_car_energy_schemas(self, car_id: str) -> list[dict[str, Any]]:
        body = await self._request("GET", f"/api/cars/{car_id}/energy-schemas")
        return self._data(body, list)

    async def async_get_energy_schema(self, schema_id: str) -> dict[str, Any]:
        return self._data(
            await self._request("GET", f"/api/energy-schemas/{schema_id}")
        )

    async def async_list_entries(
        self, car_id: str, *, limit: int = 50, status: str | None = None
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"car_id": car_id, "type": "electric", "limit": limit}
        if status:
            params["status"] = status
        body = await self._request("GET", "/api/fuel-entries", params=params)
        return self._data(body, list)

    async def async_create_entry(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._request("POST", "/api/fuel-entries", json=payload)

    async def async_update_entry(
        self, entry_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        return await self._request(
            "PATCH", f"/api/fuel-entries/{entry_id}", json=payload
        )
