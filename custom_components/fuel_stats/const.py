"""Constants for the Fuel Stats integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "fuel_stats"

# Config subentry type: one car + energy plan combination.
SUBENTRY_TYPE_PROFILE: Final = "charging_profile"

CONF_CAR_ID: Final = "car_id"
CONF_ENERGY_SCHEMA_ID: Final = "energy_schema_id"
CONF_LOCATION: Final = "location"
DEFAULT_LOCATION: Final = "Home"

UPDATE_INTERVAL: Final = timedelta(minutes=30)

# Access tokens live 30 min; refresh this long before they expire.
TOKEN_REFRESH_MARGIN: Final = 300
REQUEST_TIMEOUT: Final = 30

# Retry delays (seconds) for sessions that could not be synced; the last value repeats.
RETRY_DELAYS: Final = (60, 120, 300, 900, 1800)
RETRY_CHECK_INTERVAL: Final = timedelta(seconds=60)
# Cap per retry pass (the web app allows 30 creates/min per IP).
RETRY_MAX_PER_PASS: Final = 10
# A session still unsynced this long after its first attempt raises a problem event.
PROBLEM_AFTER: Final = timedelta(hours=1)
# Synced sessions older than this are dropped from local storage.
STORE_RETENTION: Final = timedelta(days=90)

STORAGE_VERSION: Final = 1

# How many recent webapp entries are scanned to match an existing/manual entry.
MATCH_SCAN_LIMIT: Final = 50

EVENT_SYNC_PROBLEM: Final = "fuel_stats_sync_problem"
EVENT_SESSION_SYNCED: Final = "fuel_stats_session_synced"

SERVICE_CREATE_SESSION: Final = "create_charge_session"
SERVICE_UPDATE_SESSION: Final = "update_charge_session"
SERVICE_GET_LAST_ODOMETER: Final = "get_last_odometer"

ATTR_PROFILE: Final = "profile"
ATTR_SESSION_ID: Final = "session_id"
ATTR_CHARGE_START: Final = "charge_start"
ATTR_CHARGE_END: Final = "charge_end"
ATTR_KWH: Final = "kwh"
ATTR_ODOMETER: Final = "odometer"
ATTR_LOCATION: Final = "location"

# Webapp wire format for naive local datetimes.
WIRE_DATETIME_FORMAT: Final = "%Y-%m-%d %H:%M:%S"
WIRE_DATE_FORMAT: Final = "%Y-%m-%d"
