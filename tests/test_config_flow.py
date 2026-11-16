"""Config flow, reauth, reconfigure and the charging-profile subentry flow."""

from __future__ import annotations

from homeassistant.config_entries import SOURCE_USER, ConfigSubentryFlow
from homeassistant.const import CONF_EMAIL, CONF_NAME, CONF_PASSWORD, CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.fuel_stats.const import (
    CONF_CAR_ID,
    CONF_ENERGY_SCHEMA_ID,
    CONF_LOCATION,
    DOMAIN,
    SUBENTRY_TYPE_PROFILE,
)

from .conftest import URL, unreachable


async def _start(hass: HomeAssistant):
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )


async def test_user_flow_creates_entry(hass: HomeAssistant, fake_api) -> None:
    result = await _start(hass)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_URL: f"{URL}/", CONF_EMAIL: "me@example.com", CONF_PASSWORD: "secret"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_URL: URL,
        CONF_EMAIL: "me@example.com",
        CONF_PASSWORD: "secret",
    }
    assert result["result"].unique_id == "user-1"


async def test_user_flow_errors(hass: HomeAssistant, fake_api) -> None:
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_URL: "fuel.example.com",
            CONF_EMAIL: "me@example.com",
            CONF_PASSWORD: "secret",
        },
    )
    assert result["errors"] == {CONF_URL: "invalid_url"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_URL: URL, CONF_EMAIL: "me@example.com", CONF_PASSWORD: "wrong"},
    )
    assert result["errors"] == {"base": "invalid_auth"}


async def test_user_flow_cannot_connect(hass: HomeAssistant, fake_api) -> None:
    original = fake_api.async_login

    async def failing(self):
        raise unreachable()

    fake_api.async_login = failing
    try:
        result = await _start(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_URL: URL, CONF_EMAIL: "me@example.com", CONF_PASSWORD: "secret"},
        )
        assert result["errors"] == {"base": "cannot_connect"}
    finally:
        fake_api.async_login = original


async def test_duplicate_account_aborts(
    hass: HomeAssistant, fake_api, config_entry: MockConfigEntry
) -> None:
    config_entry.add_to_hass(hass)
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_URL: URL, CONF_EMAIL: "me@example.com", CONF_PASSWORD: "secret"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth_updates_password(
    hass: HomeAssistant, setup_entry: MockConfigEntry
) -> None:
    result = await setup_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_EMAIL: "me@example.com", CONF_PASSWORD: "secret"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"


async def test_reconfigure_changes_url(
    hass: HomeAssistant, setup_entry: MockConfigEntry
) -> None:
    result = await setup_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: f"{URL}/"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert setup_entry.data[CONF_URL] == URL


async def test_reconfigure_to_another_url(
    hass: HomeAssistant, setup_entry: MockConfigEntry
) -> None:
    result = await setup_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: "https://fuel.home.example.com/"}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert setup_entry.data[CONF_URL] == "https://fuel.home.example.com"
    assert setup_entry.runtime_data.client.base_url == "https://fuel.home.example.com"


async def test_add_profile_subentry(
    hass: HomeAssistant, fake_api, config_entry: MockConfigEntry
) -> None:
    # Start with an account without profiles
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=config_entry.unique_id,
        data=dict(config_entry.data),
    )
    entry.add_to_hass(hass)
    await hass.config.async_set_time_zone("Pacific/Auckland")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_PROFILE), context={"source": SOURCE_USER}
    )
    assert result["step_id"] == "user"
    # Only electric cars are offered
    options = result["data_schema"].schema[CONF_CAR_ID].config["options"]
    assert [o["value"] for o in options] == ["car-leaf"]

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_CAR_ID: "car-leaf"}
    )
    assert result["step_id"] == "plan"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ENERGY_SCHEMA_ID: "plan-home", CONF_LOCATION: "Home"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    subentry = next(iter(entry.subentries.values()))
    assert subentry.title == "Nissan Leaf – Home plan (Owner)"
    assert subentry.unique_id == "car-leaf|plan-home"
    assert subentry.data == {
        CONF_CAR_ID: "car-leaf",
        CONF_ENERGY_SCHEMA_ID: "plan-home",
        CONF_LOCATION: "Home",
    }

    # The same combination cannot be added twice
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_PROFILE), context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_CAR_ID: "car-leaf"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ENERGY_SCHEMA_ID: "plan-home"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reconfigure_profile(
    hass: HomeAssistant, setup_entry: MockConfigEntry
) -> None:
    subentry_id = next(iter(setup_entry.subentries))
    result = await setup_entry.start_subentry_reconfigure_flow(hass, subentry_id)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_NAME: "Leaf at home", CONF_LOCATION: "Garage"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    subentry = setup_entry.subentries[subentry_id]
    assert subentry.title == "Leaf at home"
    assert subentry.data[CONF_LOCATION] == "Garage"
    assert subentry.data[CONF_ENERGY_SCHEMA_ID] == "plan-home"


def test_subentry_flow_is_registered() -> None:
    from custom_components.fuel_stats.config_flow import FuelStatsConfigFlow

    types = FuelStatsConfigFlow.async_get_supported_subentry_types(None)  # type: ignore[arg-type]
    assert issubclass(types[SUBENTRY_TYPE_PROFILE], ConfigSubentryFlow)
