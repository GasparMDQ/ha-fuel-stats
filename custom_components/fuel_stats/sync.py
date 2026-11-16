"""Session sync manager: idempotent create/update with a persistent retry queue.

Each Home Assistant charging session is identified by a caller-supplied session_id. The
local store remembers which web app entry a session became, so retries and corrections
update that entry instead of creating duplicates (the web app has no idempotency key).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .api import (
    FuelStatsApiError,
    FuelStatsAuthError,
    FuelStatsClient,
    FuelStatsConnectionError,
)
from .const import (
    DOMAIN,
    EVENT_SESSION_SYNCED,
    EVENT_SYNC_PROBLEM,
    MATCH_SCAN_LIMIT,
    PROBLEM_AFTER,
    RETRY_CHECK_INTERVAL,
    RETRY_DELAYS,
    RETRY_MAX_PER_PASS,
    STORAGE_VERSION,
    STORE_RETENTION,
)
from .util import wire_date, wire_datetime

_LOGGER = logging.getLogger(__name__)

STATE_PENDING = "pending"
STATE_SYNCED = "synced"
STATE_FAILED = "failed"

SESSION_FIELDS = ("charge_start", "charge_end", "kwh", "odometer", "location")


def signal_sync_updated(entry_id: str) -> str:
    return f"{DOMAIN}_{entry_id}_sync_updated"


@dataclass(frozen=True)
class Profile:
    """A charging profile (config subentry) resolved for a request."""

    subentry_id: str
    name: str
    car_id: str
    energy_schema_id: str
    location: str


class _Retryable(Exception):
    """Internal: the attempt should be retried later (wraps the cause)."""


class SessionSyncManager:
    def __init__(
        self,
        hass: HomeAssistant,
        entry_id: str,
        client: FuelStatsClient,
        on_auth_failed: Callable[[], None],
    ) -> None:
        self.hass = hass
        self._entry_id = entry_id
        self._client = client
        self._on_auth_failed = on_auth_failed
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}"
        )
        self._sessions: dict[str, dict[str, Any]] = {}
        self._lock = asyncio.Lock()
        self._unsub: Callable[[], None] | None = None
        self._pass_running = False
        self._closed = False

    # --- lifecycle --------------------------------------------------------------------

    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        self._sessions = data.get("sessions", {})
        self._purge_old()

    @callback
    def async_start(self) -> None:
        self._unsub = async_track_time_interval(
            self.hass, self._async_retry_due, RETRY_CHECK_INTERVAL
        )

    async def async_stop(self) -> None:
        """Stop the timer and wait for an in-flight attempt; nothing runs afterwards."""
        self._closed = True
        if self._unsub:
            self._unsub()
            self._unsub = None
        async with self._lock:
            pass  # wait for any running attempt to finish (and save)

    # --- queries used by sensors ----------------------------------------------------

    def _of_profile(self, subentry_id: str) -> list[dict[str, Any]]:
        return [r for r in self._sessions.values() if r["profile_id"] == subentry_id]

    def pending_count(self, subentry_id: str) -> int:
        return sum(
            1 for r in self._of_profile(subentry_id) if r["state"] == STATE_PENDING
        )

    def failed_count(self, subentry_id: str) -> int:
        return sum(
            1 for r in self._of_profile(subentry_id) if r["state"] == STATE_FAILED
        )

    def last_sync(self, subentry_id: str) -> dict[str, Any] | None:
        recs = [r for r in self._of_profile(subentry_id) if r.get("synced_at")]
        return max(recs, key=lambda r: r["synced_at"]) if recs else None

    def last_error(self, subentry_id: str) -> str | None:
        recs = [
            r
            for r in self._of_profile(subentry_id)
            if r["state"] != STATE_SYNCED and r.get("last_error")
        ]
        if not recs:
            return None
        return max(recs, key=lambda r: r.get("last_attempt") or "")["last_error"]

    def has_session(self, session_id: str) -> bool:
        return session_id in self._sessions

    # --- public API (services) --------------------------------------------------------

    async def async_create(
        self, profile: Profile, session_id: str, fields: dict[str, Any]
    ) -> dict[str, Any]:
        missing = [
            key
            for key in ("charge_start", "charge_end", "kwh", "odometer")
            if fields.get(key) is None
        ]
        if missing:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="missing_fields",
                translation_placeholders={"fields": ", ".join(missing)},
            )
        async with self._lock:
            self._ensure_open()
            rec = self._sessions.get(session_id)
            if rec and rec["profile_id"] != profile.subentry_id:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="session_other_profile",
                    translation_placeholders={"session_id": session_id},
                )
            rec = self._upsert(profile, session_id, fields)
            await self._async_save()  # persisted before any network I/O
            return await self._async_attempt_reported(
                session_id, rec, raise_rejected=True
            )

    async def async_update(
        self,
        profile_lookup: Callable[[str], Profile | None],
        session_id: str,
        fields: dict[str, Any],
    ) -> dict[str, Any]:
        async with self._lock:
            self._ensure_open()
            rec = self._sessions.get(session_id)
            if rec is None:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="unknown_session",
                    translation_placeholders={"session_id": session_id},
                )
            profile = profile_lookup(rec["profile_id"])
            if profile is None:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="profile_removed",
                    translation_placeholders={"session_id": session_id},
                )
            rec = self._upsert(profile, session_id, fields)
            await self._async_save()
            return await self._async_attempt_reported(
                session_id, rec, raise_rejected=True
            )

    def _ensure_open(self) -> None:
        if self._closed:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="reloading"
            )

    # --- record handling --------------------------------------------------------------

    def _upsert(
        self, profile: Profile, session_id: str, fields: dict[str, Any]
    ) -> dict[str, Any]:
        now = dt_util.utcnow().isoformat()
        rec = self._sessions.setdefault(
            session_id,
            {
                "profile_id": profile.subentry_id,
                "entry_id": None,
                "fields": {},
                "sent_starts": [],
                "state": STATE_PENDING,
                "attempts": 0,
                "first_attempt": now,
                "next_attempt": now,
                "last_attempt": None,
                "last_error": None,
                "problem_reported": False,
                "synced_at": None,
            },
        )
        rec.setdefault("sent_starts", [])
        rec["car_id"] = profile.car_id
        rec["energy_schema_id"] = profile.energy_schema_id
        stored = rec["fields"]
        for key in SESSION_FIELDS:
            value = fields.get(key)
            if value is None:
                continue
            stored[key] = value.isoformat() if isinstance(value, datetime) else value
        stored.setdefault("location", profile.location)
        if rec["state"] != STATE_PENDING:
            # A correction re-opens the session; reset the retry bookkeeping.
            rec["state"] = STATE_PENDING
            rec["attempts"] = 0
            rec["first_attempt"] = now
            rec["problem_reported"] = False
        rec["next_attempt"] = now
        return rec

    def _payload(self, rec: dict[str, Any], *, full: bool) -> dict[str, Any]:
        fields = rec["fields"]
        start = datetime.fromisoformat(fields["charge_start"])
        end = datetime.fromisoformat(fields["charge_end"])
        payload: dict[str, Any] = {
            "date": wire_date(start),
            "odometer": int(fields["odometer"]),
            "kwh": float(fields["kwh"]),
            "priceType": "schema",
            "energySchemaId": rec["energy_schema_id"],
            "chargeStart": wire_datetime(start),
            "chargeEnd": wire_datetime(end),
            "powerHoursUsed": 0,
            "location": fields.get("location"),
        }
        if full:
            payload["car_id"] = rec["car_id"]
            payload["type"] = "electric"
        return payload

    async def _async_find_existing(
        self, session_id: str, rec: dict[str, Any], payload: dict[str, Any]
    ) -> tuple[str, str] | None:
        """Entry to reuse: one we may already have created, or a manual partial entry."""
        claimed = {
            other["entry_id"]
            for sid, other in self._sessions.items()
            if sid != session_id and other.get("entry_id")
        }
        entries = await self._client.async_list_entries(
            rec["car_id"], limit=MATCH_SCAN_LIMIT
        )
        candidates = [e for e in entries if e.get("id") and e["id"] not in claimed]
        # Any start we ever POSTed without a confirmed id (lost response) or the current one.
        starts = {payload["chargeStart"], *rec["sent_starts"]}
        for entry in candidates:
            if entry.get("chargeStart") in starts:
                return entry["id"], "updated"
        partials = [
            e
            for e in candidates
            if not e.get("isComplete") and e.get("date") == payload["date"]
        ]
        if not partials:
            return None

        def distance(entry: dict[str, Any]) -> float:
            if not entry.get("chargeStart"):
                return float("inf")
            other = datetime.fromisoformat(entry["chargeStart"])
            mine = datetime.fromisoformat(payload["chargeStart"])
            return abs((other - mine).total_seconds())

        best = min(partials, key=distance)  # list order (newest first) breaks ties
        return best["id"], "completed_manual"

    # --- attempts ---------------------------------------------------------------------

    async def _async_send(
        self, session_id: str, rec: dict[str, Any]
    ) -> tuple[str, dict]:
        """One sync attempt. Returns (operation, response). Raises on failure."""
        if rec["entry_id"]:
            try:
                resp = await self._client.async_update_entry(
                    rec["entry_id"], self._payload(rec, full=False)
                )
                return "updated", resp
            except FuelStatsApiError as err:
                if err.status != 404:
                    raise
                # Deleted in the web app: forget the link and send it again below.
                _LOGGER.info(
                    "Entry %s for session %s is gone; resending",
                    rec["entry_id"],
                    session_id,
                )
                rec["entry_id"] = None

        payload = self._payload(rec, full=True)
        found = await self._async_find_existing(session_id, rec, payload)
        if found:
            entry_id, operation = found
            resp = await self._client.async_update_entry(
                entry_id, self._payload(rec, full=False)
            )
            rec["entry_id"] = entry_id
            return operation, resp

        if payload["chargeStart"] not in rec["sent_starts"]:
            rec["sent_starts"].append(payload["chargeStart"])
            await self._async_save()
        resp = await self._client.async_create_entry(payload)
        entry_id = ((resp or {}).get("data") or {}).get("id")
        if not entry_id:
            # Can't link it: keep pending; the next attempt finds it by chargeStart.
            raise _Retryable("create response had no entry id")
        rec["entry_id"] = entry_id
        return "created", resp

    async def _async_attempt_reported(
        self, session_id: str, rec: dict[str, Any], *, raise_rejected: bool
    ) -> dict[str, Any]:
        """Run one attempt and record its outcome (caller holds the lock)."""
        rec["last_attempt"] = dt_util.utcnow().isoformat()
        try:
            operation, resp = await self._async_send(session_id, rec)
        except FuelStatsAuthError as err:
            self._on_auth_failed()
            return await self._async_mark_retry(session_id, rec, err)
        except (FuelStatsConnectionError, _Retryable) as err:
            return await self._async_mark_retry(session_id, rec, err)
        except FuelStatsApiError as err:
            await self._async_mark_failed(session_id, rec, err)
            if raise_rejected:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="rejected",
                    translation_placeholders={"error": str(err)},
                ) from err
            return {
                "entry_id": rec["entry_id"],
                "operation": "failed",
                "error": str(err),
            }
        except Exception as err:  # noqa: BLE001 - never let one bad record stall the queue
            _LOGGER.exception("Unexpected error syncing session %s", session_id)
            return await self._async_mark_retry(session_id, rec, err)

        rec["state"] = STATE_SYNCED
        rec["last_error"] = None
        rec["sent_starts"] = []
        rec["synced_at"] = dt_util.utcnow().isoformat()
        await self._async_save()
        result: dict[str, Any] = {"entry_id": rec["entry_id"], "operation": operation}
        if isinstance(resp, dict) and resp.get("warning"):
            result["warning"] = resp["warning"]
        self.hass.bus.async_fire(
            EVENT_SESSION_SYNCED,
            {"session_id": session_id, "profile": rec["profile_id"], **result},
        )
        return result

    async def _async_mark_retry(
        self, session_id: str, rec: dict[str, Any], err: Exception
    ) -> dict[str, Any]:
        rec["attempts"] += 1
        delay = RETRY_DELAYS[min(rec["attempts"] - 1, len(RETRY_DELAYS) - 1)]
        rec["next_attempt"] = (dt_util.utcnow() + timedelta(seconds=delay)).isoformat()
        rec["last_error"] = str(err)
        _LOGGER.warning(
            "Session %s not synced yet (attempt %s): %s",
            session_id,
            rec["attempts"],
            err,
        )
        self._maybe_report_problem(session_id, rec, "unreachable")
        await self._async_save()
        return {"entry_id": rec["entry_id"], "operation": "queued", "error": str(err)}

    async def _async_mark_failed(
        self, session_id: str, rec: dict[str, Any], err: FuelStatsApiError
    ) -> None:
        rec["state"] = STATE_FAILED
        rec["last_error"] = str(err)
        _LOGGER.error("Session %s rejected by fuel-stats: %s", session_id, err)
        self._report_problem(session_id, rec, "rejected")
        await self._async_save()

    def _maybe_report_problem(
        self,
        session_id: str,
        rec: dict[str, Any],
        reason: str,
        now: datetime | None = None,
    ) -> None:
        now = now or dt_util.utcnow()
        first = datetime.fromisoformat(rec["first_attempt"])
        if not rec["problem_reported"] and now - first >= PROBLEM_AFTER:
            self._report_problem(session_id, rec, reason)

    def _report_problem(
        self, session_id: str, rec: dict[str, Any], reason: str
    ) -> None:
        rec["problem_reported"] = True
        self.hass.bus.async_fire(
            EVENT_SYNC_PROBLEM,
            {
                "session_id": session_id,
                "profile": rec["profile_id"],
                "reason": reason,
                "error": rec["last_error"],
                "since": rec["first_attempt"],
            },
        )

    async def _async_retry_due(self, now: datetime | None = None) -> None:
        """Retry due sessions; stop at the first unreachable/auth failure."""
        if self._pass_running or self._closed:
            return
        self._pass_running = True
        try:
            now = now or dt_util.utcnow()
            due: list[str] = []
            changed = False
            for session_id, rec in self._sessions.items():
                if rec["state"] != STATE_PENDING:
                    continue
                if datetime.fromisoformat(rec["next_attempt"]) <= now:
                    due.append(session_id)
                elif not rec["problem_reported"]:
                    # Not due yet, but report on time if it has been pending too long.
                    self._maybe_report_problem(session_id, rec, "unreachable", now)
                    changed = changed or rec["problem_reported"]
            if changed:
                async with self._lock:
                    await self._async_save()

            for session_id in due[:RETRY_MAX_PER_PASS]:
                async with self._lock:  # one attempt at a time; services interleave
                    rec = self._sessions.get(session_id)
                    if self._closed or rec is None or rec["state"] != STATE_PENDING:
                        continue
                    result = await self._async_attempt_reported(
                        session_id, rec, raise_rejected=False
                    )
                if result["operation"] == "queued":
                    break  # web app unreachable/auth broken: leave the rest for later
        finally:
            self._pass_running = False

    def _purge_old(self) -> None:
        cutoff = dt_util.utcnow() - STORE_RETENTION
        for session_id in [
            sid
            for sid, rec in self._sessions.items()
            if rec["state"] in (STATE_SYNCED, STATE_FAILED)
            and datetime.fromisoformat(rec.get("synced_at") or rec["first_attempt"])
            < cutoff
        ]:
            del self._sessions[session_id]

    async def _async_save(self) -> None:
        if self._closed and not self._lock.locked():
            return
        await self._store.async_save({"sessions": self._sessions})
        async_dispatcher_send(self.hass, signal_sync_updated(self._entry_id))
