"""Pure helpers (no Home Assistant state), kept separate for easy testing."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.util import dt as dt_util

from .const import WIRE_DATE_FORMAT, WIRE_DATETIME_FORMAT


def to_local(value: datetime) -> datetime:
    """Return an aware datetime in HA's time zone (naive input is taken as local)."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt_util.get_default_time_zone())
    return dt_util.as_local(value)


def wire_datetime(value: datetime) -> str:
    """Format for the web app: naive local wall-clock time, no offset (its contract)."""
    return to_local(value).strftime(WIRE_DATETIME_FORMAT)


def wire_date(value: datetime) -> str:
    return to_local(value).strftime(WIRE_DATE_FORMAT)


def off_peak_window(
    schema: dict[str, Any] | None, weekday: int
) -> tuple[str, str] | None:
    """Return (start, end) "HH:MM" of the off-peak period that applies on `weekday`.

    weekday is ISO (1 = Monday). Periods tagged periodType == "off_peak" win. When no
    period carries a type (the car-scoped schema listing omits it), the cheapest timed
    period of a multi-period plan is assumed to be off-peak. Single-period plans have
    no off-peak window.
    """
    if not schema:
        return None
    periods = [
        p
        for p in schema.get("periods") or []
        if p.get("startTime") and p.get("endTime")
    ]
    if not periods:
        return None

    def applies(period: dict[str, Any]) -> bool:
        days = period.get("dayOfWeek") or [1, 2, 3, 4, 5, 6, 7]
        return weekday in days

    tagged = [p for p in periods if p.get("periodType") == "off_peak"]
    if tagged:
        candidates = [p for p in tagged if applies(p)] or tagged
    elif any(p.get("periodType") for p in periods) or len(periods) < 2:
        return None
    else:
        today = [p for p in periods if applies(p)] or periods
        cheapest = min(float(p.get("price") or 0) for p in today)
        candidates = [p for p in today if float(p.get("price") or 0) == cheapest]
    chosen = candidates[0]
    return chosen["startTime"], chosen["endTime"]
