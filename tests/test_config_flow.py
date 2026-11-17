"""Config flow, reauth, reconfigure and the charging-profile subentry flow."""

from __future__ import annotations

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_USER,
    ConfigEntryState,
    ConfigSubentryFlow,
)
from homeassistant.const import (
    CONF_API_TOKEN,
    CONF_EMAIL,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_URL,
)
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

from .conftest import TOKEN, URL, unreachable


async def _start(hass: HomeAssistant):
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )


async def test_user_flow_creates_entry(hass: HomeAssistant, fake_api) -> None:
    result = await _start(hass)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: f"{URL}/", CONF_API_TOKEN: f"  {TOKEN} "}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "me@example.com @ fuel.example.com"
    assert result["data"] == {CONF_URL: URL, CONF_API_TOKEN: TOKEN}
    assert result["result"].unique_id == "user-1"
    assert result["result"].version == 2


async def test_user_flow_errors(hass: HomeAssistant, fake_api) -> None:
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: "fuel.example.com", CONF_API_TOKEN: TOKEN}
    )
    assert result["errors"] == {CONF_URL: "invalid_url"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: URL, CONF_API_TOKEN: "fst_wrong"}
    )
    assert result["errors"] == {"base": "invalid_auth"}


async def test_user_flow_cannot_connect(hass: HomeAssistant, fake_api) -> None:
    original = fake_api.async_get_me

    async def failing(self):
        raise unreachable()

    fake_api.async_get_me = failing
    try:
        result = await _start(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_URL: URL, CONF_API_TOKEN: TOKEN}
        )
        assert result["errors"] == {"base": "cannot_connect"}
    finally:
        fake_api.async_get_me = original


async def test_duplicate_account_aborts(
    hass: HomeAssistant, fake_api, config_entry: MockConfigEntry
) -> None:
    config_entry.add_to_hass(hass)
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: URL, CONF_API_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth_replaces_token(
    hass: HomeAssistant, setup_entry: MockConfigEntry
) -> None:
    result = await setup_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_TOKEN: "fst_wrong"}
    )
    assert result["errors"] == {"base": "invalid_auth"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert setup_entry.data == {CONF_URL: URL, CONF_API_TOKEN: TOKEN}


async def test_reauth_with_same_token_reloads(
    hass: HomeAssistant, setup_entry: MockConfigEntry
) -> None:
    old_client = setup_entry.runtime_data.client
    result = await setup_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_TOKEN: TOKEN}
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert setup_entry.state is ConfigEntryState.LOADED
    assert setup_entry.runtime_data.client is not old_client


async def test_reconfigure_changes_url(
    hass: HomeAssistant, setup_entry: MockConfigEntry
) -> None:
    result = await setup_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: f"{URL}/"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert setup_entry.data == {CONF_URL: URL, CONF_API_TOKEN: TOKEN}


async def test_reconfigure_with_new_token(
    hass: HomeAssistant, setup_entry: MockConfigEntry
) -> None:
    result = await setup_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: URL, CONF_API_TOKEN: "fst_wrong"}
    )
    assert result["errors"] == {"base": "invalid_auth"}
    assert setup_entry.data[CONF_API_TOKEN] == TOKEN


async def test_v1_entry_drops_password_and_asks_for_token(
    hass: HomeAssistant, fake_api, config_entry: MockConfigEntry
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=config_entry.title,
        unique_id=config_entry.unique_id,
        version=1,
        data={CONF_URL: URL, CONF_EMAIL: "me@example.com", CONF_PASSWORD: "secret"},
    )
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.version == 2
    assert entry.data == {CONF_URL: URL}
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == [SOURCE_REAUTH]

    result = await hass.config_entries.flow.async_configure(
        flows[0]["flow_id"], {CONF_API_TOKEN: TOKEN}
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert entry.data == {CONF_URL: URL, CONF_API_TOKEN: TOKEN}
    assert entry.state is ConfigEntryState.LOADED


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
        version=2,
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
    assert subentry.title == "Nissan Leaf – Home plan"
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
