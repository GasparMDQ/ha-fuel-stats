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
from homeassistant.const import CONF_API_TOKEN, CONF_NAME, CONF_URL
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


def _token_selector() -> TextSelector:
    return TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


class FuelStatsConfigFlow(ConfigFlow, domain=DOMAIN):
    # v2: API token instead of email/password (see async_migrate_entry).
    VERSION = 2

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        return {SUBENTRY_TYPE_PROFILE: ChargingProfileSubentryFlow}

    async def _async_validate(
        self, url: str, token: str
    ) -> tuple[dict[str, Any] | None, dict[str, str]]:
        errors: dict[str, str] = {}
        if not _valid_url(url):
            return None, {CONF_URL: "invalid_url"}
        client = FuelStatsClient(async_get_clientsession(self.hass), url, token)
        try:
            return await client.async_get_me(), errors
        except FuelStatsAuthError:
            errors["base"] = "invalid_auth"
        except FuelStatsConnectionError:
            errors["base"] = "cannot_connect"
        except FuelStatsError:
            _LOGGER.exception("Unexpected fuel-stats response")
            errors["base"] = "unknown"
        return None, errors

    def _async_save_and_abort(
        self, entry: ConfigEntry, data: dict[str, Any], reason: str
    ) -> ConfigFlowResult:
        """Store new data and get the entry running with it.

        A changed, loaded entry is reloaded once by its update listener. Otherwise
        schedule the reload here: an entry whose setup failed (no token after the v1
        migration) has no listener, and re-entering the same token after a rejection
        changes nothing but must still rebuild the client.
        """
        has_listener = bool(entry.update_listeners)
        changed = self.hass.config_entries.async_update_entry(entry, data=data)
        if not (changed and has_listener):
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return self.async_abort(reason=reason)

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            url = _normalize_url(user_input[CONF_URL])
            token = user_input[CONF_API_TOKEN].strip()
            me, errors = await self._async_validate(url, token)
            if me is not None:
                await self.async_set_unique_id(str(me["id"]))
                self._abort_if_unique_id_configured()
                account = me.get("email") or str(me["id"])
                return self.async_create_entry(
                    title=f"{account} @ {urlparse(url).netloc}",
                    data={CONF_URL: url, CONF_API_TOKEN: token},
                )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required(CONF_URL): TextSelector(
                            TextSelectorConfig(type=TextSelectorType.URL)
                        ),
                        vol.Required(CONF_API_TOKEN): _token_selector(),
                    }
                ),
                {CONF_URL: user_input[CONF_URL]} if user_input else None,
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
            token = user_input[CONF_API_TOKEN].strip()
            me, errors = await self._async_validate(entry.data[CONF_URL], token)
            if me is not None:
                await self.async_set_unique_id(str(me["id"]))
                self._abort_if_unique_id_mismatch(reason="wrong_account")
                return self._async_save_and_abort(
                    entry,
                    {CONF_URL: entry.data[CONF_URL], CONF_API_TOKEN: token},
                    "reauth_successful",
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_API_TOKEN): _token_selector()}),
            description_placeholders={"url": entry.data[CONF_URL]},
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the URL; optionally replace the token at the same time."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            url = _normalize_url(user_input[CONF_URL])
            token = (user_input.get(CONF_API_TOKEN) or "").strip() or entry.data.get(
                CONF_API_TOKEN, ""
            )
            me, errors = await self._async_validate(url, token)
            if me is not None:
                await self.async_set_unique_id(str(me["id"]))
                self._abort_if_unique_id_mismatch(reason="wrong_account")
                return self._async_save_and_abort(
                    entry,
                    {CONF_URL: url, CONF_API_TOKEN: token},
                    "reconfigure_successful",
                )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_URL, default=entry.data[CONF_URL]): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.URL)
                    ),
                    vol.Optional(CONF_API_TOKEN): _token_selector(),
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
