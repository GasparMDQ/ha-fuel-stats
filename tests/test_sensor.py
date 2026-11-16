"""Entities created per charging profile."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.fuel_stats.const import DOMAIN

from .conftest import PROFILE_ID, unreachable


async def test_profile_entities(
    hass: HomeAssistant, setup_entry: MockConfigEntry
) -> None:
    assert setup_entry.state is ConfigEntryState.LOADED
    entity = er.async_get(hass).async_get("sensor.nissan_leaf_home_plan_last_odometer")
    device = dr.async_get(hass).async_get(entity.device_id)
    assert (DOMAIN, PROFILE_ID) in device.identifiers
    assert device.name == "Nissan Leaf – Home plan"

    odometer = hass.states.get("sensor.nissan_leaf_home_plan_last_odometer")
    assert odometer.state == "45210"
    assert odometer.attributes["unit_of_measurement"] == "km"
    assert (
        hass.states.get("sensor.nissan_leaf_home_plan_off_peak_start").state == "23:00"
    )
    assert hass.states.get("sensor.nissan_leaf_home_plan_off_peak_end").state == "07:00"
    assert hass.states.get("sensor.nissan_leaf_home_plan_pending_sessions").state == "0"
    assert hass.states.get("sensor.nissan_leaf_home_plan_last_sync").state == "unknown"


async def test_setup_continues_when_unreachable(
    hass: HomeAssistant, fake_api, config_entry: MockConfigEntry
) -> None:
    """Web app down at startup: entry loads, entities unavailable, queue still works."""
    original = fake_api.async_get_cars

    async def failing(self):
        raise unreachable()

    fake_api.async_get_cars = failing
    try:
        config_entry.add_to_hass(hass)
        await hass.config.async_set_time_zone("Pacific/Auckland")
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        assert config_entry.state is ConfigEntryState.LOADED
        state = hass.states.get("sensor.nissan_leaf_home_plan_last_odometer")
        assert state.state == "unavailable"
        assert (
            hass.states.get("sensor.nissan_leaf_home_plan_pending_sessions").state
            == "0"
        )
    finally:
        fake_api.async_get_cars = original


async def test_setup_bad_credentials_starts_reauth(
    hass: HomeAssistant, fake_api, config_entry: MockConfigEntry
) -> None:
    from custom_components.fuel_stats.api import FuelStatsAuthError

    original = fake_api.async_get_cars

    async def failing(self):
        raise FuelStatsAuthError("revoked")

    fake_api.async_get_cars = failing
    try:
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        assert config_entry.state is ConfigEntryState.LOADED
        flows = hass.config_entries.flow.async_progress()
        assert any(f["context"]["source"] == "reauth" for f in flows)
    finally:
        fake_api.async_get_cars = original
