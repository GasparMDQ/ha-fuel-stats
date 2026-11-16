"""Actions end to end: create/update/de-dup/manual partials/retry queue/events."""

from __future__ import annotations

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)

from custom_components.fuel_stats.api import FuelStatsApiError
from custom_components.fuel_stats.const import (
    DOMAIN,
    EVENT_SESSION_SYNCED,
    EVENT_SYNC_PROBLEM,
)

from .conftest import PROFILE_ID, api_of, unreachable

SESSION = {
    "session_id": "ev-1",
    "charge_start": "2026-11-17T23:02:00+13:00",
    "charge_end": "2026-11-18T05:41:00+13:00",
    "kwh": 28.4,
    "odometer": 45300,
}


def _device_id(hass: HomeAssistant) -> str:
    entity = er.async_get(hass).async_get("sensor.nissan_leaf_home_plan_last_odometer")
    assert entity is not None and entity.device_id
    device = dr.async_get(hass).async_get(entity.device_id)
    assert (DOMAIN, PROFILE_ID) in device.identifiers
    return device.id


async def _create(hass: HomeAssistant, **overrides):
    return await hass.services.async_call(
        DOMAIN,
        "create_charge_session",
        {"profile": _device_id(hass), **SESSION, **overrides},
        blocking=True,
        return_response=True,
    )


async def test_create_sends_naive_local_payload(
    hass: HomeAssistant, setup_entry: MockConfigEntry
) -> None:
    synced = async_capture_events(hass, EVENT_SESSION_SYNCED)
    result = await _create(hass)
    assert result == {"entry_id": "entry-1", "operation": "created"}
    kind, payload = api_of(setup_entry).calls[0]
    assert kind == "create"
    assert payload == {
        "car_id": "car-leaf",
        "type": "electric",
        "date": "2026-11-17",
        "odometer": 45300,
        "kwh": 28.4,
        "priceType": "schema",
        "energySchemaId": "plan-home",
        "chargeStart": "2026-11-17 23:02:00",
        "chargeEnd": "2026-11-18 05:41:00",
        "powerHoursUsed": 0,
        "location": "Home",
    }
    assert len(synced) == 1
    assert synced[0].data["session_id"] == "ev-1"


async def test_resending_same_session_updates_instead_of_duplicating(
    hass: HomeAssistant, setup_entry: MockConfigEntry
) -> None:
    await _create(hass)
    result = await _create(hass, odometer=45301)
    assert result["operation"] == "updated"
    api = api_of(setup_entry)
    assert len(api.entries) == 1
    assert api.entries[0]["odometer"] == 45301
    assert "car_id" not in api.calls[-1][2]  # PATCH never sends car/type


async def test_update_action_corrects_odometer(
    hass: HomeAssistant, setup_entry: MockConfigEntry
) -> None:
    await _create(hass)
    result = await hass.services.async_call(
        DOMAIN,
        "update_charge_session",
        {"session_id": "ev-1", "odometer": 45299},
        blocking=True,
        return_response=True,
    )
    assert result == {"entry_id": "entry-1", "operation": "updated"}
    assert api_of(setup_entry).entries[0]["odometer"] == 45299


async def test_update_unknown_session_is_rejected(
    hass: HomeAssistant, setup_entry: MockConfigEntry
) -> None:
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "update_charge_session",
            {"session_id": "nope", "odometer": 1},
            blocking=True,
            return_response=True,
        )


async def test_manual_partial_entry_is_completed(
    hass: HomeAssistant, setup_entry: MockConfigEntry
) -> None:
    api = api_of(setup_entry)
    api.entries.append(
        {
            "id": "manual-1",
            "car_id": "car-leaf",
            "date": "2026-11-17",
            "odometer": 45300,
            "type": "electric",
            "isComplete": False,
        }
    )
    result = await _create(hass)
    assert result == {"entry_id": "manual-1", "operation": "completed_manual"}
    assert len(api.entries) == 1
    assert api.entries[0]["isComplete"] is True
    assert api.entries[0]["chargeStart"] == "2026-11-17 23:02:00"


async def test_partial_on_other_day_is_not_used(
    hass: HomeAssistant, setup_entry: MockConfigEntry
) -> None:
    api = api_of(setup_entry)
    api.entries.append(
        {
            "id": "manual-1",
            "car_id": "car-leaf",
            "date": "2026-11-10",
            "isComplete": False,
        }
    )
    result = await _create(hass)
    assert result["operation"] == "created"
    assert len(api.entries) == 2


async def test_lost_create_is_matched_by_charge_start(
    hass: HomeAssistant, setup_entry: MockConfigEntry
) -> None:
    """A create that reached the server but was never recorded locally is reused."""
    api = api_of(setup_entry)
    api.entries.append(
        {
            "id": "entry-9",
            "car_id": "car-leaf",
            "date": "2026-11-17",
            "odometer": 45300,
            "kwh": 28.4,
            "chargeStart": "2026-11-17 23:02:00",
            "chargeEnd": "2026-11-18 05:41:00",
            "isComplete": True,
        }
    )
    result = await _create(hass)
    assert result == {"entry_id": "entry-9", "operation": "updated"}
    assert len(api.entries) == 1


async def test_unreachable_webapp_queues_and_retries(
    hass: HomeAssistant, setup_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    api = api_of(setup_entry)
    api.fail_with = unreachable()
    result = await _create(hass)
    assert result["operation"] == "queued"
    assert hass.states.get("sensor.nissan_leaf_home_plan_pending_sessions").state == "1"

    api.fail_with = None
    freezer.tick(timedelta(seconds=90))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(api.entries) == 1
    assert hass.states.get("sensor.nissan_leaf_home_plan_pending_sessions").state == "0"


async def test_problem_event_after_an_hour_unsynced(
    hass: HomeAssistant, setup_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    problems = async_capture_events(hass, EVENT_SYNC_PROBLEM)
    api = api_of(setup_entry)
    api.fail_with = unreachable()
    await _create(hass)
    assert problems == []
    for _ in range(70):  # 70 minutes, one retry check per minute
        freezer.tick(timedelta(minutes=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert len(problems) == 1
    assert problems[0].data["reason"] == "unreachable"
    assert problems[0].data["session_id"] == "ev-1"
    # Reported once only
    for _ in range(30):
        freezer.tick(timedelta(minutes=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert len(problems) == 1


async def test_rejected_session_raises_and_reports(
    hass: HomeAssistant, setup_entry: MockConfigEntry
) -> None:
    problems = async_capture_events(hass, EVENT_SYNC_PROBLEM)
    api_of(setup_entry).fail_with = FuelStatsApiError(400, "Validation failed")
    with pytest.raises(HomeAssistantError):
        await _create(hass)
    assert len(problems) == 1
    assert problems[0].data["reason"] == "rejected"


async def test_queue_survives_restart(
    hass: HomeAssistant, setup_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    api_of(setup_entry).fail_with = unreachable()
    await _create(hass)
    assert await hass.config_entries.async_reload(setup_entry.entry_id)
    await hass.async_block_till_done()
    # New client instance after reload; the queued session is retried with it
    freezer.tick(timedelta(minutes=3))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(api_of(setup_entry).entries) == 1


async def test_get_last_odometer(
    hass: HomeAssistant, setup_entry: MockConfigEntry
) -> None:
    api_of(setup_entry).cars[0]["latestOdometer"] = 45555  # live read, not the cache
    result = await hass.services.async_call(
        DOMAIN,
        "get_last_odometer",
        {"profile": _device_id(hass)},
        blocking=True,
        return_response=True,
    )
    assert result == {"odometer": 45555, "car_id": "car-leaf"}


async def test_unknown_profile_is_rejected(
    hass: HomeAssistant, setup_entry: MockConfigEntry
) -> None:
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "get_last_odometer",
            {"profile": "not-a-device"},
            blocking=True,
            return_response=True,
        )


async def test_auth_failure_queues_and_starts_reauth(
    hass: HomeAssistant, setup_entry: MockConfigEntry
) -> None:
    from custom_components.fuel_stats.api import FuelStatsAuthError

    api_of(setup_entry).fail_with = FuelStatsAuthError("revoked")
    result = await _create(hass)
    await hass.async_block_till_done()
    assert result["operation"] == "queued"
    flows = hass.config_entries.flow.async_progress()
    assert any(f["context"]["source"] == "reauth" for f in flows)


async def test_retry_pass_stops_at_first_unreachable(
    hass: HomeAssistant, setup_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    api = api_of(setup_entry)
    api.fail_with = unreachable()
    for n in range(5):
        await _create(
            hass, session_id=f"ev-{n}", charge_start=f"2026-11-1{n}T23:00:00+13:00"
        )
    attempts_before = len(api.calls)
    calls = {"n": 0}
    original = api.async_list_entries

    async def counting(*args, **kwargs):
        calls["n"] += 1
        return await original(*args, **kwargs)

    api.async_list_entries = counting
    freezer.tick(timedelta(minutes=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert calls["n"] == 1  # stopped after the first failure, not 5 requests
    assert len(api.calls) == attempts_before


async def test_entry_deleted_in_webapp_is_recreated(
    hass: HomeAssistant, setup_entry: MockConfigEntry
) -> None:
    await _create(hass)
    api = api_of(setup_entry)
    api.entries.clear()  # deleted in the web app
    result = await hass.services.async_call(
        DOMAIN,
        "update_charge_session",
        {"session_id": "ev-1", "odometer": 45305},
        blocking=True,
        return_response=True,
    )
    assert result["operation"] == "created"
    assert len(api.entries) == 1
    assert api.entries[0]["odometer"] == 45305


async def test_create_without_id_is_linked_on_retry(
    hass: HomeAssistant, setup_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    api = api_of(setup_entry)
    api.omit_create_id = True
    result = await _create(hass)
    assert result["operation"] == "queued"
    assert len(api.entries) == 1  # it did reach the server
    freezer.tick(timedelta(minutes=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(api.entries) == 1  # matched by chargeStart, no duplicate
    assert hass.states.get("sensor.nissan_leaf_home_plan_pending_sessions").state == "0"


async def test_corrected_start_after_lost_create_does_not_duplicate(
    hass: HomeAssistant, setup_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    api = api_of(setup_entry)
    api.omit_create_id = True
    await _create(hass)  # reached the server, id lost
    await hass.services.async_call(
        DOMAIN,
        "update_charge_session",
        {"session_id": "ev-1", "charge_start": "2026-11-17T23:10:00+13:00"},
        blocking=True,
        return_response=True,
    )
    assert len(api.entries) == 1
    assert api.entries[0]["chargeStart"] == "2026-11-17 23:10:00"


async def test_rejected_session_counts_as_rejected_not_pending(
    hass: HomeAssistant, setup_entry: MockConfigEntry
) -> None:
    api_of(setup_entry).fail_with = FuelStatsApiError(400, "Validation failed")
    with pytest.raises(HomeAssistantError):
        await _create(hass)
    state = hass.states.get("sensor.nissan_leaf_home_plan_pending_sessions")
    assert state.state == "0"
    assert state.attributes["rejected"] == 1
