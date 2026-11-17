"""Config flow (account), reauth/reconfigure, and the charging-profile subentry flow."""

from __future__ import annotations

from collections.abc import Mapping
import logging
import re
from typing import Any
from urllib.parse import urlparse

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_EMAIL, CONF_NAME, CONF_PASSWORD, CONF_URL
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
import voluptuous as vol

from .api import (
    FuelStatsAuthError,
    FuelStatsClient,
    FuelStatsConnectionError,
    FuelStatsError,
)
from .const import (
    CONF_CAR_ID,
    CONF_ENERGY_SCHEMA_ID,
    CONF_LOCATION,
    DEFAULT_LOCATION,
    DOMAIN,
    SUBENTRY_TYPE_PROFILE,
)

_LOGGER = logging.getLogger(__name__)


def _normalize_url(url: str) -> str:
    return url.strip().rstrip("/")


def _valid_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


class FuelStatsConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        return {SUBENTRY_TYPE_PROFILE: ChargingProfileSubentryFlow}

    async def _async_validate(
        self, url: str, email: str, password: str
    ) -> tuple[dict[str, Any] | None, dict[str, str]]:
        errors: dict[str, str] = {}
        if not _valid_url(url):
            return None, {CONF_URL: "invalid_url"}
        client = FuelStatsClient(
            async_get_clientsession(self.hass), url, email, password
        )
        try:
            await client.async_login()
            return await client.async_get_me(), errors
        except FuelStatsAuthError:
            errors["base"] = "invalid_auth"
        except FuelStatsConnectionError:
            errors["base"] = "cannot_connect"
        except FuelStatsError:
            _LOGGER.exception("Unexpected fuel-stats response")
            errors["base"] = "unknown"
        return None, errors

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            url = _normalize_url(user_input[CONF_URL])
            me, errors = await self._async_validate(
                url, user_input[CONF_EMAIL], user_input[CONF_PASSWORD]
            )
            if me is not None:
                await self.async_set_unique_id(str(me["id"]))
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"{user_input[CONF_EMAIL]} @ {urlparse(url).netloc}",
                    data={
                        CONF_URL: url,
                        CONF_EMAIL: user_input[CONF_EMAIL],
                        CONF_PASSWORD: user_input[CONF_PASSWORD],
                    },
                )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required(CONF_URL): TextSelector(
                            TextSelectorConfig(type=TextSelectorType.URL)
                        ),
                        vol.Required(CONF_EMAIL): TextSelector(
                            TextSelectorConfig(type=TextSelectorType.EMAIL)
                        ),
                        vol.Required(CONF_PASSWORD): TextSelector(
                            TextSelectorConfig(type=TextSelectorType.PASSWORD)
                        ),
                    }
                ),
                user_input,
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            me, errors = await self._async_validate(
                entry.data[CONF_URL], user_input[CONF_EMAIL], user_input[CONF_PASSWORD]
            )
            if me is not None:
                await self.async_set_unique_id(str(me["id"]))
                self._abort_if_unique_id_mismatch(reason="wrong_account")
                # The update listener reloads the entry once.
                self.hass.config_entries.async_update_entry(
                    entry,
                    data={
                        **entry.data,
                        CONF_EMAIL: user_input[CONF_EMAIL],
                        CONF_PASSWORD: user_input[CONF_PASSWORD],
                    },
                )
                return self.async_abort(reason="reauth_successful")
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_EMAIL, default=entry.data[CONF_EMAIL]
                    ): TextSelector(TextSelectorConfig(type=TextSelectorType.EMAIL)),
                    vol.Required(CONF_PASSWORD): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    ),
                }
            ),
            description_placeholders={"url": entry.data[CONF_URL]},
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            url = _normalize_url(user_input[CONF_URL])
            me, errors = await self._async_validate(
                url, entry.data[CONF_EMAIL], entry.data[CONF_PASSWORD]
            )
            if me is not None:
                await self.async_set_unique_id(str(me["id"]))
                self._abort_if_unique_id_mismatch(reason="wrong_account")
                self.hass.config_entries.async_update_entry(
                    entry, data={**entry.data, CONF_URL: url}
                )
                return self.async_abort(reason="reconfigure_successful")
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_URL, default=entry.data[CONF_URL]): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.URL)
                    )
                }
            ),
            errors=errors,
        )


class ChargingProfileSubentryFlow(ConfigSubentryFlow):
    """Add or edit one car + energy plan combination."""

    def __init__(self) -> None:
        self._car_id: str | None = None
        self._car: dict[str, Any] | None = None

    def _client(self) -> FuelStatsClient:
        return self._get_entry().runtime_data.client

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        entry = self._get_entry()
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="entry_not_loaded")
        try:
            cars = [
                car
                for car in await self._client().async_get_cars()
                if car.get("type") == "electric"
            ]
        except FuelStatsError:
            return self.async_abort(reason="cannot_connect")
        if not cars:
            return self.async_abort(reason="no_electric_cars")

        if user_input is not None:
            self._car_id = user_input[CONF_CAR_ID]
            self._car = next((c for c in cars if c["id"] == self._car_id), None)
            if self._car is None:
                return self.async_abort(reason="no_electric_cars")
            return await self.async_step_plan()

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_CAR_ID): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(
                                    value=car["id"],
                                    label=car.get("displayName")
                                    or car.get("name")
                                    or car["id"],
                                )
                                for car in cars
                            ],
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
        )

    async def async_step_plan(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        assert self._car_id is not None and self._car is not None
        try:
            schemas = await self._client().async_get_car_energy_schemas(self._car_id)
        except FuelStatsError:
            return self.async_abort(reason="cannot_connect")
        if not schemas:
            return self.async_abort(reason="no_energy_plans")
        # The car-scoped listing appends " (Owner)" / " (Yours)"; keep it in the
        # dropdown (it tells shared plans apart) but not in the profile name.
        names = {s["id"]: s.get("name") or s["id"] for s in schemas}
        clean = {sid: re.sub(r" \((Owner|Yours)\)$", "", n) for sid, n in names.items()}
        car_label = (
            self._car.get("displayName") or self._car.get("name") or self._car_id
        )

        if user_input is not None:
            schema_id = user_input[CONF_ENERGY_SCHEMA_ID]
            unique_id = f"{self._car_id}|{schema_id}"
            for subentry in self._get_entry().subentries.values():
                if subentry.unique_id == unique_id:
                    return self.async_abort(reason="already_configured")
            title = user_input.get(CONF_NAME) or f"{car_label} – {clean[schema_id]}"
            return self.async_create_entry(
                title=title,
                unique_id=unique_id,
                data={
                    CONF_CAR_ID: self._car_id,
                    CONF_ENERGY_SCHEMA_ID: schema_id,
                    CONF_LOCATION: user_input.get(CONF_LOCATION) or DEFAULT_LOCATION,
                },
            )

        default_schema = (self._car.get("defaultEnergySchema") or {}).get("id")
        if default_schema not in names:
            default_schema = schemas[0]["id"]
        return self.async_show_form(
            step_id="plan",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_ENERGY_SCHEMA_ID, default=default_schema
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(value=sid, label=label)
                                for sid, label in names.items()
                            ],
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    vol.Optional(CONF_NAME): str,
                    vol.Optional(CONF_LOCATION, default=DEFAULT_LOCATION): str,
                }
            ),
            description_placeholders={"car": car_label},
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Edit name and default location (car and plan define the profile)."""
        subentry = self._get_reconfigure_subentry()
        if user_input is not None:
            return self.async_update_and_abort(
                self._get_entry(),
                subentry,
                title=user_input[CONF_NAME],
                data={
                    **subentry.data,
                    CONF_LOCATION: user_input.get(CONF_LOCATION) or DEFAULT_LOCATION,
                },
            )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_NAME, default=subentry.title): str,
                    vol.Optional(
                        CONF_LOCATION,
                        default=subentry.data.get(CONF_LOCATION, DEFAULT_LOCATION),
                    ): str,
                }
            ),
        )
