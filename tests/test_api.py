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
TOKEN = "fst_test-token"


def _client(hass: HomeAssistant) -> FuelStatsClient:
    return FuelStatsClient(async_get_clientsession(hass), f"{URL}/", TOKEN)


async def test_requests_send_the_api_token(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(f"{URL}/api/me", json={"data": {"id": "user-1"}})
    assert await _client(hass).async_get_me() == {"id": "user-1"}
    assert aioclient_mock.call_count == 1  # no login round trip
    _, _, _, headers = aioclient_mock.mock_calls[0]
    assert headers["Authorization"] == f"Bearer {TOKEN}"


async def test_invalid_token(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(f"{URL}/api/me", status=401, json={"error": "Invalid API token"})
    with pytest.raises(FuelStatsAuthError):
        await _client(hass).async_get_me()


async def test_rejected_token_is_not_retried(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(f"{URL}/api/me", status=401, json={"error": "Invalid API token"})
    client = _client(hass)
    with pytest.raises(FuelStatsAuthError):
        await client.async_get_me()
    with pytest.raises(FuelStatsAuthError):
        await client.async_get_me()
    # The web app throttles failed token attempts; a rejected token stays rejected.
    assert aioclient_mock.call_count == 1
    assert client.token_invalid


async def test_forbidden_for_tokens_is_not_an_auth_error(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(
        f"{URL}/api/me", status=403, json={"error": "Not allowed with an API token"}
    )
    client = _client(hass)
    with pytest.raises(FuelStatsApiError):
        await client.async_get_me()
    assert not client.token_invalid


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
    aioclient_mock.post(
        f"{URL}/api/fuel-entries", status=status, json={"error": "nope"}
    )
    with pytest.raises(error):
        await _client(hass).async_create_entry({"odometer": 1})


async def test_network_error_is_retryable(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(f"{URL}/api/me", exc=TimeoutError())
    with pytest.raises(FuelStatsConnectionError):
        await _client(hass).async_get_me()


async def test_cars_are_paginated(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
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


async def test_unexpected_body_is_retryable(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(f"{URL}/api/me", text="<html>proxy error</html>")
    with pytest.raises(FuelStatsConnectionError):
        await _client(hass).async_get_me()
