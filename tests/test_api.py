"""HTTP client tests against a mocked web server (token handling and error mapping)."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.fuel_stats.api import (
    FuelStatsApiError,
    FuelStatsAuthError,
    FuelStatsClient,
    FuelStatsConnectionError,
    FuelStatsRateLimitError,
)

URL = "https://fuel.example.com"
LOGIN = {
    "token": "jwt-1",
    "refresh_token": "r-1",
    "token_type": "Bearer",
    "expires_in": 1800,
}


def _client(hass: HomeAssistant) -> FuelStatsClient:
    return FuelStatsClient(
        async_get_clientsession(hass), f"{URL}/", "me@example.com", "secret"
    )


async def test_login_then_bearer_request(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.post(f"{URL}/api/login", json=LOGIN)
    aioclient_mock.get(f"{URL}/api/me", json={"data": {"id": "user-1"}})
    client = _client(hass)
    assert await client.async_get_me() == {"id": "user-1"}
    _, _, body, headers = aioclient_mock.mock_calls[0]
    assert body == {"email": "me@example.com", "password": "secret"}
    _, _, _, headers = aioclient_mock.mock_calls[1]
    assert headers["Authorization"] == "Bearer jwt-1"


async def test_expiring_token_is_refreshed_with_rotation(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.post(f"{URL}/api/login", json={**LOGIN, "expires_in": 10})
    aioclient_mock.post(
        f"{URL}/api/refresh",
        json={"token": "jwt-2", "refresh_token": "r-2", "expires_in": 1800},
    )
    aioclient_mock.get(f"{URL}/api/me", json={"data": {"id": "user-1"}})
    client = _client(hass)
    await client.async_login()
    # expires_in 10s is inside the refresh margin, so the next call refreshes first
    await client.async_get_me()
    refresh_call = aioclient_mock.mock_calls[1]
    assert str(refresh_call[1]).endswith("/api/refresh")
    assert refresh_call[2] == {"refresh_token": "r-1"}
    assert aioclient_mock.mock_calls[2][3]["Authorization"] == "Bearer jwt-2"


async def test_rejected_refresh_falls_back_to_login(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.post(f"{URL}/api/login", json={**LOGIN, "expires_in": 10})
    aioclient_mock.post(f"{URL}/api/refresh", status=401, json={"error": "revoked"})
    aioclient_mock.get(f"{URL}/api/me", json={"data": {"id": "user-1"}})
    client = _client(hass)
    await client.async_login()
    await client.async_get_me()
    paths = [str(call[1]) for call in aioclient_mock.mock_calls]
    assert paths[1].endswith("/api/refresh")
    assert paths[2].endswith("/api/login")


async def test_bad_credentials(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.post(
        f"{URL}/api/login", status=401, json={"error": "Invalid credentials."}
    )
    with pytest.raises(FuelStatsAuthError):
        await _client(hass).async_login()


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (429, FuelStatsRateLimitError),
        (500, FuelStatsConnectionError),
        (503, FuelStatsConnectionError),
        (400, FuelStatsApiError),
        (404, FuelStatsApiError),
    ],
)
async def test_error_mapping(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, status: int, error: type
) -> None:
    aioclient_mock.post(f"{URL}/api/login", json=LOGIN)
    aioclient_mock.post(
        f"{URL}/api/fuel-entries", status=status, json={"error": "nope"}
    )
    with pytest.raises(error):
        await _client(hass).async_create_entry({"odometer": 1})


async def test_network_error_is_retryable(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.post(f"{URL}/api/login", exc=TimeoutError())
    with pytest.raises(FuelStatsConnectionError):
        await _client(hass).async_login()


async def test_cars_are_paginated(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.post(f"{URL}/api/login", json=LOGIN)
    aioclient_mock.get(
        f"{URL}/api/cars?page=1&limit=100",
        json={"data": [{"id": "a"}], "meta": {"page": 1, "pages": 2}},
    )
    aioclient_mock.get(
        f"{URL}/api/cars?page=2&limit=100",
        json={"data": [{"id": "b"}], "meta": {"page": 2, "pages": 2}},
    )
    cars = await _client(hass).async_get_cars()
    assert [c["id"] for c in cars] == ["a", "b"]


async def test_rejected_credentials_are_not_retried(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.post(
        f"{URL}/api/login", status=401, json={"error": "Invalid credentials."}
    )
    client = _client(hass)
    with pytest.raises(FuelStatsAuthError):
        await client.async_get_me()
    with pytest.raises(FuelStatsAuthError):
        await client.async_get_me()
    assert aioclient_mock.call_count == 1  # no second login attempt


async def test_unexpected_body_is_retryable(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.post(f"{URL}/api/login", json=LOGIN)
    aioclient_mock.get(f"{URL}/api/me", text="<html>proxy error</html>")
    with pytest.raises(FuelStatsConnectionError):
        await _client(hass).async_get_me()
