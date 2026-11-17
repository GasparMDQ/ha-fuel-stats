"""Async client for the fuel-stats web app API."""

from __future__ import annotations

from typing import Any

import aiohttp

from .const import REQUEST_TIMEOUT


class FuelStatsError(Exception):
    """Base error for the fuel-stats API."""


class FuelStatsAuthError(FuelStatsError):
    """The API token was rejected (unknown, revoked, expired or malformed)."""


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

    Auth: a personal access token (``fst_...``) created on the web app's profile page, sent
    as a Bearer token. No login or refresh. The token value is never logged.
    """

    def __init__(self, session: aiohttp.ClientSession, url: str, token: str) -> None:
        self._session = session
        self._base = url.rstrip("/")
        self._token = token
        # Set once the web app rejects the token. Further calls fail without touching the
        # network, so retries can't hit the failed-token throttle (20/min per IP). A
        # reauth rebuilds the client.
        self.token_invalid = False

    @property
    def base_url(self) -> str:
        return self._base

    # --- transport --------------------------------------------------------------------

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        if self.token_invalid:
            raise FuelStatsAuthError("The stored API token was rejected")
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self._token}",
        }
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
        if status == 401:
            self.token_invalid = True
            raise FuelStatsAuthError(message or "Unauthorized")
        if status == 429:
            raise FuelStatsRateLimitError(message or "Rate limited")
        if status >= 500:
            raise FuelStatsConnectionError(f"Server error {status}: {message}")
        raise FuelStatsApiError(status, message or "Request rejected", details)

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
