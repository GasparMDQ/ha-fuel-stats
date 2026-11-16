"""Actions: create/update charge sessions and read the last odometer."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, device_registry as dr
import voluptuous as vol

from .api import FuelStatsError
from .const import (
    ATTR_CHARGE_END,
    ATTR_CHARGE_START,
    ATTR_KWH,
    ATTR_LOCATION,
    ATTR_ODOMETER,
    ATTR_PROFILE,
    ATTR_SESSION_ID,
    CONF_CAR_ID,
    CONF_ENERGY_SCHEMA_ID,
    CONF_LOCATION,
    DEFAULT_LOCATION,
    DOMAIN,
    SERVICE_CREATE_SESSION,
    SERVICE_GET_LAST_ODOMETER,
    SERVICE_UPDATE_SESSION,
    SUBENTRY_TYPE_PROFILE,
)
from .sync import Profile

if TYPE_CHECKING:
    from . import FuelStatsConfigEntry

_KWH = vol.All(vol.Coerce(float), vol.Range(min=0, min_included=False))
_ODOMETER = vol.All(vol.Coerce(int), vol.Range(min=0))

CREATE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_PROFILE): cv.string,
        vol.Required(ATTR_SESSION_ID): cv.string,
        vol.Required(ATTR_CHARGE_START): cv.datetime,
        vol.Required(ATTR_CHARGE_END): cv.datetime,
        vol.Required(ATTR_KWH): _KWH,
        vol.Required(ATTR_ODOMETER): _ODOMETER,
        vol.Optional(ATTR_LOCATION): cv.string,
    }
)
UPDATE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_SESSION_ID): cv.string,
        vol.Optional(ATTR_CHARGE_START): cv.datetime,
        vol.Optional(ATTR_CHARGE_END): cv.datetime,
        vol.Optional(ATTR_KWH): _KWH,
        vol.Optional(ATTR_ODOMETER): _ODOMETER,
        vol.Optional(ATTR_LOCATION): cv.string,
    }
)
ODOMETER_SCHEMA = vol.Schema({vol.Required(ATTR_PROFILE): cv.string})


def _loaded_entries(hass: HomeAssistant) -> list[FuelStatsConfigEntry]:
    return [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.state is ConfigEntryState.LOADED
    ]


def _profile_from_subentry(
    entry: FuelStatsConfigEntry, subentry_id: str
) -> Profile | None:
    subentry = entry.subentries.get(subentry_id)
    if subentry is None or subentry.subentry_type != SUBENTRY_TYPE_PROFILE:
        return None
    return Profile(
        subentry_id=subentry_id,
        name=subentry.title,
        car_id=subentry.data[CONF_CAR_ID],
        energy_schema_id=subentry.data[CONF_ENERGY_SCHEMA_ID],
        location=subentry.data.get(CONF_LOCATION) or DEFAULT_LOCATION,
    )


@callback
def _resolve_profile(
    hass: HomeAssistant, device_id: str
) -> tuple[FuelStatsConfigEntry, Profile]:
    device = dr.async_get(hass).async_get(device_id)
    if device is not None:
        subentry_ids = {
            ident for domain, ident in device.identifiers if domain == DOMAIN
        }
        for entry in _loaded_entries(hass):
            for subentry_id in subentry_ids:
                profile = _profile_from_subentry(entry, subentry_id)
                if profile is not None:
                    return entry, profile
    raise ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key="unknown_profile",
        translation_placeholders={"profile": device_id},
    )


def _session_fields(call: ServiceCall) -> dict[str, Any]:
    return {
        "charge_start": call.data.get(ATTR_CHARGE_START),
        "charge_end": call.data.get(ATTR_CHARGE_END),
        "kwh": call.data.get(ATTR_KWH),
        "odometer": call.data.get(ATTR_ODOMETER),
        "location": call.data.get(ATTR_LOCATION),
    }


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    async def create_session(call: ServiceCall) -> ServiceResponse:
        entry, profile = _resolve_profile(hass, call.data[ATTR_PROFILE])
        return await entry.runtime_data.sync.async_create(
            profile, call.data[ATTR_SESSION_ID], _session_fields(call)
        )

    async def update_session(call: ServiceCall) -> ServiceResponse:
        session_id = call.data[ATTR_SESSION_ID]
        for entry in _loaded_entries(hass):
            sync = entry.runtime_data.sync
            if sync.has_session(session_id):
                return await sync.async_update(
                    lambda sid, e=entry: _profile_from_subentry(e, sid),
                    session_id,
                    _session_fields(call),
                )
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="unknown_session",
            translation_placeholders={"session_id": session_id},
        )

    async def get_last_odometer(call: ServiceCall) -> ServiceResponse:
        entry, profile = _resolve_profile(hass, call.data[ATTR_PROFILE])
        try:
            car = await entry.runtime_data.client.async_get_car(profile.car_id)
        except FuelStatsError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="cannot_read_odometer",
                translation_placeholders={"error": str(err)},
            ) from err
        return {"odometer": car.get("latestOdometer"), "car_id": profile.car_id}

    hass.services.async_register(
        DOMAIN,
        SERVICE_CREATE_SESSION,
        create_session,
        schema=CREATE_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_UPDATE_SESSION,
        update_session,
        schema=UPDATE_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_LAST_ODOMETER,
        get_last_odometer,
        schema=ODOMETER_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
