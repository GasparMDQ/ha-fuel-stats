"""The Fuel Stats integration: push EV charging sessions to a fuel-stats web app."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, CONF_URL, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import FuelStatsClient
from .const import DOMAIN
from .coordinator import FuelStatsCoordinator
from .services import async_setup_services
from .sync import SessionSyncManager

PLATFORMS: list[Platform] = [Platform.SENSOR]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


@dataclass
class FuelStatsRuntimeData:
    client: FuelStatsClient
    coordinator: FuelStatsCoordinator
    sync: SessionSyncManager


type FuelStatsConfigEntry = ConfigEntry[FuelStatsRuntimeData]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the integration's actions once, independent of entries."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: FuelStatsConfigEntry) -> bool:
    client = FuelStatsClient(
        async_get_clientsession(hass),
        entry.data[CONF_URL],
        entry.data[CONF_EMAIL],
        entry.data[CONF_PASSWORD],
    )
    coordinator = FuelStatsCoordinator(hass, entry, client)

    @callback
    def _auth_failed() -> None:
        entry.async_start_reauth(hass)

    # The queue must work even when the web app is down at startup: load and start it
    # before (and independently of) the first data refresh.
    sync = SessionSyncManager(hass, entry.entry_id, client, _auth_failed)
    await sync.async_load()
    sync.async_start()

    entry.runtime_data = FuelStatsRuntimeData(client, coordinator, sync)
    # Non-raising: entities stay unavailable until the web app answers; a rejected
    # login starts the reauth flow.
    await coordinator.async_refresh()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Subentries (profiles) and credential/URL changes -> reload once.
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def _async_reload(hass: HomeAssistant, entry: FuelStatsConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: FuelStatsConfigEntry) -> bool:
    # Finish any in-flight sync before a new instance reads the store.
    await entry.runtime_data.sync.async_stop()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
