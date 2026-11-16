"""Pure helper tests: wire time format (incl. DST) and off-peak extraction."""

from __future__ import annotations

from datetime import UTC, datetime

from homeassistant.core import HomeAssistant

from custom_components.fuel_stats.util import off_peak_window, wire_date, wire_datetime

from .conftest import SCHEMAS


async def test_wire_datetime_is_naive_local(hass: HomeAssistant) -> None:
    await hass.config.async_set_time_zone("Pacific/Auckland")
    # NZDT (UTC+13): 10:05 UTC -> 23:05 local
    assert (
        wire_datetime(datetime(2026, 11, 17, 10, 5, tzinfo=UTC))
        == "2026-11-17 23:05:00"
    )
    # Local date follows the local wall clock, not UTC
    assert wire_date(datetime(2026, 11, 17, 11, 30, tzinfo=UTC)) == "2026-11-18"
    # NZST (UTC+12) in winter
    assert (
        wire_datetime(datetime(2026, 7, 1, 11, 0, tzinfo=UTC)) == "2026-07-01 23:00:00"
    )


async def test_wire_datetime_naive_input_taken_as_local(hass: HomeAssistant) -> None:
    await hass.config.async_set_time_zone("Pacific/Auckland")
    assert wire_datetime(datetime(2026, 11, 17, 23, 5)) == "2026-11-17 23:05:00"


async def test_wire_datetime_across_dst_change(hass: HomeAssistant) -> None:
    await hass.config.async_set_time_zone("Pacific/Auckland")
    # DST ends 2026-04-05 03:00 NZDT -> 02:00 NZST. 13:30 UTC on Apr 4 = 02:30 NZDT
    assert (
        wire_datetime(datetime(2026, 4, 4, 13, 30, tzinfo=UTC)) == "2026-04-05 02:30:00"
    )
    # 14:30 UTC = 02:30 NZST (the repeated hour)
    assert (
        wire_datetime(datetime(2026, 4, 4, 14, 30, tzinfo=UTC)) == "2026-04-05 02:30:00"
    )


def test_off_peak_tagged_period_crossing_midnight() -> None:
    assert off_peak_window(SCHEMAS["plan-home"], 3) == ("23:00", "07:00")


def test_off_peak_untagged_uses_cheapest_period() -> None:
    schema = {
        "periods": [
            {k: v for k, v in p.items() if k != "periodType"}
            for p in SCHEMAS["plan-home"]["periods"]
        ]
    }
    assert off_peak_window(schema, 1) == ("23:00", "07:00")


def test_off_peak_none_for_flat_or_missing_plans() -> None:
    assert off_peak_window(SCHEMAS["plan-flat"], 1) is None
    assert off_peak_window(None, 1) is None
    assert off_peak_window({"periods": []}, 1) is None


def test_off_peak_respects_day_of_week() -> None:
    schema = {
        "periods": [
            {
                "startTime": "21:00",
                "endTime": "07:00",
                "periodType": "off_peak",
                "dayOfWeek": [6, 7],
                "price": 0.1,
            },
            {
                "startTime": "23:00",
                "endTime": "07:00",
                "periodType": "off_peak",
                "dayOfWeek": [1, 2, 3, 4, 5],
                "price": 0.15,
            },
        ]
    }
    assert off_peak_window(schema, 6) == ("21:00", "07:00")
    assert off_peak_window(schema, 2) == ("23:00", "07:00")
