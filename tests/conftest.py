"""Shared fixtures: an in-memory fake of the fuel-stats API and a configured entry."""

from __future__ import annotations

import copy
from typing import Any
from unittest.mock import patch

from homeassistant.config_entries import ConfigSubentryData
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, CONF_URL
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.fuel_stats.api import (
    FuelStatsApiError,
    FuelStatsAuthError,
    FuelStatsConnectionError,
)
from custom_components.fuel_stats.const import (
    CONF_CAR_ID,
    CONF_ENERGY_SCHEMA_ID,
    CONF_LOCATION,
    DOMAIN,
    SUBENTRY_TYPE_PROFILE,
)

URL = "https://fuel.example.com"
PROFILE_ID = "profile-leaf-home"

CARS = [
    {
        "id": "car-leaf",
        "name": "Leaf",
        "displayName": "Nissan Leaf",
        "type": "electric",
        "latestOdometer": 45210,
        "defaultEnergySchema": {"id": "plan-home", "name": "Home plan"},
    },
    {"id": "car-petrol", "name": "Corolla", "displayName": "Corolla", "type": "petrol"},
]

SCHEMAS = {
    "plan-home": {
        "id": "plan-home",
        "name": "Home plan",
        "powerHoursPerDay": 0,
        "disabled": False,
        "periods": [
            {
                "name": "Night",
                "dayOfWeek": [1, 2, 3, 4, 5, 6, 7],
                "startTime": "23:00",
                "endTime": "07:00",
                "periodType": "off_peak",
                "price": 0.15,
            },
            {
                "name": "Day",
                "dayOfWeek": [1, 2, 3, 4, 5, 6, 7],
                "startTime": "07:00",
                "endTime": "23:00",
                "periodType": "peak",
                "price": 0.31,
            },
        ],
    },
    "plan-flat": {
        "id": "plan-flat",
        "name": "Flat",
        "powerHoursPerDay": 0,
        "disabled": False,
        "periods": [
            {"name": "All day", "startTime": "00:00", "endTime": "00:00", "price": 0.25}
        ],
    },
}


class FakeFuelStats:
    """Behaves like FuelStatsClient against an in-memory web app."""

    instances: list[FakeFuelStats] = []

    def __init__(self, session: Any, url: str, email: str, password: str) -> None:
        self.base_url = url.rstrip("/")
        self.email = email
        self.password = password
        self.cars = copy.deepcopy(CARS)
        self.schemas = copy.deepcopy(SCHEMAS)
        self.entries: list[dict[str, Any]] = []
        self.fail_with: Exception | None = None
        self.valid_password = "secret"
        self.calls: list[tuple[str, Any]] = []
        self.omit_create_id = False
        FakeFuelStats.instances.append(self)

    def _check(self) -> None:
        if self.fail_with is not None:
            raise self.fail_with

    async def async_login(self) -> None:
        self._check()
        if self.password != self.valid_password:
            raise FuelStatsAuthError("bad credentials")

    async def async_get_me(self) -> dict[str, Any]:
        self._check()
        return {"id": "user-1", "email": self.email}

    async def async_get_cars(self) -> list[dict[str, Any]]:
        self._check()
        return copy.deepcopy(self.cars)

    async def async_get_car(self, car_id: str) -> dict[str, Any]:
        self._check()
        return copy.deepcopy(next(c for c in self.cars if c["id"] == car_id))

    async def async_get_car_energy_schemas(self, car_id: str) -> list[dict[str, Any]]:
        self._check()
        # Like the real endpoint: names get a suffix and periods lose periodType.
        return [
            {
                "id": s["id"],
                "name": f"{s['name']} (Owner)",
                "powerHoursPerDay": s["powerHoursPerDay"],
                "periods": [
                    {k: v for k, v in p.items() if k != "periodType"}
                    for p in s["periods"]
                ],
            }
            for s in self.schemas.values()
        ]

    async def async_get_energy_schema(self, schema_id: str) -> dict[str, Any]:
        self._check()
        if schema_id not in self.schemas:
            raise FuelStatsApiError(404, "Energy schema not found")
        return copy.deepcopy(self.schemas[schema_id])

    async def async_list_entries(
        self, car_id: str, *, limit: int = 50, status: str | None = None
    ) -> list[dict[str, Any]]:
        self._check()
        rows = [e for e in self.entries if e["car_id"] == car_id]
        rows.sort(key=lambda e: e["date"], reverse=True)
        return [self._public(e) for e in rows[:limit]]

    def _public(self, entry: dict[str, Any]) -> dict[str, Any]:
        out = {k: v for k, v in entry.items() if k != "car_id"}
        out["car"] = {"id": entry["car_id"]}
        return out

    def _complete(self, entry: dict[str, Any]) -> None:
        entry["isComplete"] = all(
            entry.get(k) is not None
            for k in ("odometer", "kwh", "chargeStart", "chargeEnd")
        )

    async def async_create_entry(self, payload: dict[str, Any]) -> dict[str, Any]:
        self._check()
        self.calls.append(("create", copy.deepcopy(payload)))
        if payload.get("odometer") is None:
            raise FuelStatsApiError(
                400, "car_id, date, odometer, and type are required"
            )
        entry = {k: v for k, v in payload.items() if k not in ("type",)}
        entry["id"] = f"entry-{len(self.entries) + 1}"
        entry["type"] = "electric"
        self._complete(entry)
        self.entries.append(entry)
        if self.omit_create_id:
            self.omit_create_id = False
            return {"message": "created"}
        return {"message": "created", "data": self._public(entry)}

    async def async_update_entry(
        self, entry_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        self._check()
        self.calls.append(("update", entry_id, copy.deepcopy(payload)))
        entry = next((e for e in self.entries if e["id"] == entry_id), None)
        if entry is None:
            raise FuelStatsApiError(404, "Fuel entry not found")
        entry.update({k: v for k, v in payload.items() if v is not None})
        self._complete(entry)
        return {"message": "updated", "data": self._public(entry)}


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Load custom_components/ in every test."""


@pytest.fixture
def fake_api():
    """Patch the client everywhere and return the factory list of instances."""
    FakeFuelStats.instances = []
    with (
        patch("custom_components.fuel_stats.FuelStatsClient", FakeFuelStats),
        patch(
            "custom_components.fuel_stats.config_flow.FuelStatsClient", FakeFuelStats
        ),
    ):
        yield FakeFuelStats


@pytest.fixture
def config_entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="me@example.com @ fuel.example.com",
        unique_id="user-1",
        data={CONF_URL: URL, CONF_EMAIL: "me@example.com", CONF_PASSWORD: "secret"},
        subentries_data=[
            ConfigSubentryData(
                data={
                    CONF_CAR_ID: "car-leaf",
                    CONF_ENERGY_SCHEMA_ID: "plan-home",
                    CONF_LOCATION: "Home",
                },
                subentry_id=PROFILE_ID,
                subentry_type=SUBENTRY_TYPE_PROFILE,
                title="Nissan Leaf – Home plan",
                unique_id="car-leaf|plan-home",
            )
        ],
    )


@pytest.fixture
async def setup_entry(
    hass: HomeAssistant, fake_api, config_entry: MockConfigEntry
) -> MockConfigEntry:
    await hass.config.async_set_time_zone("Pacific/Auckland")
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


def api_of(entry: MockConfigEntry) -> FakeFuelStats:
    return entry.runtime_data.client


def unreachable() -> FuelStatsConnectionError:
    return FuelStatsConnectionError("connection refused")
