"""Sensors per charging profile."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import EntityCategory, UnitOfLength
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import FuelStatsConfigEntry
from .const import CONF_CAR_ID, CONF_ENERGY_SCHEMA_ID, DOMAIN, SUBENTRY_TYPE_PROFILE
from .coordinator import FuelStatsCoordinator, FuelStatsData
from .sync import SessionSyncManager, signal_sync_updated
from .util import off_peak_window


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FuelStatsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    runtime = entry.runtime_data
    for subentry in entry.subentries.values():
        if subentry.subentry_type != SUBENTRY_TYPE_PROFILE:
            continue
        async_add_entities(
            [
                LastOdometerSensor(runtime.coordinator, subentry),
                OffPeakSensor(runtime.coordinator, subentry, "start"),
                OffPeakSensor(runtime.coordinator, subentry, "end"),
                PendingSessionsSensor(runtime.coordinator, subentry, runtime.sync),
                LastSyncSensor(runtime.coordinator, subentry, runtime.sync),
            ],
            config_subentry_id=subentry.subentry_id,
        )


class ProfileEntity(CoordinatorEntity[FuelStatsCoordinator]):
    _attr_has_entity_name = True

    def __init__(
        self, coordinator: FuelStatsCoordinator, subentry: ConfigSubentry, key: str
    ) -> None:
        super().__init__(coordinator)
        self._subentry = subentry
        self._car_id: str = subentry.data[CONF_CAR_ID]
        self._schema_id: str = subentry.data[CONF_ENERGY_SCHEMA_ID]
        self._attr_translation_key = key
        self._attr_unique_id = f"{subentry.subentry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, subentry.subentry_id)},
            name=subentry.title,
            manufacturer="fuel-stats",
            model="Charging profile",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=coordinator.client.base_url,
        )

    @property
    def _data(self) -> FuelStatsData:
        # None until the web app has answered once (setup doesn't wait for it).
        return self.coordinator.data or FuelStatsData()

    @property
    def _car(self) -> dict[str, Any] | None:
        return self._data.cars.get(self._car_id)


class LastOdometerSensor(ProfileEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.DISTANCE
    _attr_native_unit_of_measurement = UnitOfLength.KILOMETERS
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_suggested_display_precision = 0

    def __init__(
        self, coordinator: FuelStatsCoordinator, subentry: ConfigSubentry
    ) -> None:
        super().__init__(coordinator, subentry, "last_odometer")

    @property
    def native_value(self) -> int | None:
        car = self._car
        return car.get("latestOdometer") if car else None


class OffPeakSensor(ProfileEntity, SensorEntity):
    def __init__(
        self, coordinator: FuelStatsCoordinator, subentry: ConfigSubentry, edge: str
    ) -> None:
        super().__init__(coordinator, subentry, f"off_peak_{edge}")
        self._index = 0 if edge == "start" else 1

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        # The window can depend on the weekday: re-evaluate right after midnight.
        self.async_on_remove(
            async_track_time_change(
                self.hass, self._handle_day_change, hour=0, minute=0, second=5
            )
        )

    @callback
    def _handle_day_change(self, _now: Any) -> None:
        self.async_write_ha_state()

    @property
    def native_value(self) -> str | None:
        window = off_peak_window(
            self._data.schemas.get(self._schema_id),
            dt_util.now().isoweekday(),
        )
        return window[self._index] if window else None


class _SyncEntity(ProfileEntity):
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        coordinator: FuelStatsCoordinator,
        subentry: ConfigSubentry,
        key: str,
        sync: SessionSyncManager,
    ) -> None:
        super().__init__(coordinator, subentry, key)
        self._sync = sync

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                signal_sync_updated(self.coordinator.config_entry.entry_id),
                self._handle_sync_update,
            )
        )

    @callback
    def _handle_sync_update(self) -> None:
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        # Local queue state stays meaningful while the web app is unreachable.
        return True


class PendingSessionsSensor(_SyncEntity, SensorEntity):
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator: FuelStatsCoordinator,
        subentry: ConfigSubentry,
        sync: SessionSyncManager,
    ) -> None:
        super().__init__(coordinator, subentry, "pending_sessions", sync)

    @property
    def native_value(self) -> int:
        return self._sync.pending_count(self._subentry.subentry_id)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "rejected": self._sync.failed_count(self._subentry.subentry_id),
            "last_error": self._sync.last_error(self._subentry.subentry_id),
        }


class LastSyncSensor(_SyncEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(
        self,
        coordinator: FuelStatsCoordinator,
        subentry: ConfigSubentry,
        sync: SessionSyncManager,
    ) -> None:
        super().__init__(coordinator, subentry, "last_sync", sync)

    @property
    def native_value(self) -> datetime | None:
        rec = self._sync.last_sync(self._subentry.subentry_id)
        return datetime.fromisoformat(rec["synced_at"]) if rec else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        rec = self._sync.last_sync(self._subentry.subentry_id)
        return {"entry_id": rec["entry_id"] if rec else None}
