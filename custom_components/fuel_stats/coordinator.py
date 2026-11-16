"""Polling coordinator: cars (odometer) and the energy plans used by profiles."""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    FuelStatsApiError,
    FuelStatsAuthError,
    FuelStatsClient,
    FuelStatsConnectionError,
)
from .const import (
    CONF_CAR_ID,
    CONF_ENERGY_SCHEMA_ID,
    DOMAIN,
    SUBENTRY_TYPE_PROFILE,
    UPDATE_INTERVAL,
)

if TYPE_CHECKING:
    from . import FuelStatsConfigEntry

_LOGGER = logging.getLogger(__name__)


@dataclass
class FuelStatsData:
    cars: dict[str, dict[str, Any]] = field(default_factory=dict)
    schemas: dict[str, dict[str, Any]] = field(default_factory=dict)


class FuelStatsCoordinator(DataUpdateCoordinator[FuelStatsData]):
    config_entry: FuelStatsConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: FuelStatsConfigEntry,
        client: FuelStatsClient,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self.client = client

    async def _async_update_data(self) -> FuelStatsData:
        try:
            cars = {car["id"]: car for car in await self.client.async_get_cars()}
            schemas: dict[str, dict[str, Any]] = {}
            for subentry in self.config_entry.subentries.values():
                if subentry.subentry_type != SUBENTRY_TYPE_PROFILE:
                    continue
                schema_id = subentry.data[CONF_ENERGY_SCHEMA_ID]
                if schema_id in schemas:
                    continue
                schema = await self._async_fetch_schema(
                    schema_id, subentry.data[CONF_CAR_ID]
                )
                if schema is not None:
                    schemas[schema_id] = schema
        except FuelStatsAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except (FuelStatsConnectionError, FuelStatsApiError) as err:
            raise UpdateFailed(str(err)) from err
        return FuelStatsData(cars=cars, schemas=schemas)

    async def _async_fetch_schema(
        self, schema_id: str, car_id: str
    ) -> dict[str, Any] | None:
        """Full schema (with periodType) when owned; fall back to the car-scoped listing."""
        try:
            return await self.client.async_get_energy_schema(schema_id)
        except FuelStatsApiError as err:
            if err.status not in (403, 404):
                raise
        for schema in await self.client.async_get_car_energy_schemas(car_id):
            if schema.get("id") == schema_id:
                return schema
        _LOGGER.warning("Energy plan %s is no longer available", schema_id)
        return None
