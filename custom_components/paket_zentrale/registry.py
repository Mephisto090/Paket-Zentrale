"""Persistent package registry and conservative deduplication."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Iterable

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    ACTIVE_STATUSES,
    DEFAULT_ARCHIVE_DAYS,
    STATUS_DELIVERED,
    STATUS_RETURNED,
)
from .models import Parcel


class ParcelRegistry:
    """Store parcels per Home Assistant config entry."""

    def __init__(self, hass: HomeAssistant, entry_id: str, archive_days: int) -> None:
        self._store = Store(hass, 1, f"{entry_id}.json")
        self._archive_days = max(0, archive_days or DEFAULT_ARCHIVE_DAYS)
        self._parcels: dict[str, dict] = {}

    async def async_load(self) -> None:
        data = await self._store.async_load()
        if isinstance(data, dict):
            self._parcels = data

    async def async_save(self) -> None:
        await self._store.async_save(self._parcels)

    def merge(self, parcels: Iterable[Parcel]) -> list[Parcel]:
        result: list[Parcel] = []
        for parcel in parcels:
            previous = self._parcels.get(parcel.identity)
            snapshot = parcel.as_dict(include_secret=True)

            # DHL can keep an old shipment in the account list while returning
            # no detail history. Never let that empty snapshot resurrect an
            # already delivered or returned/archived shipment.
            terminal_statuses = {STATUS_DELIVERED, STATUS_RETURNED}
            previous_status = previous.get("status") if previous else None
            synthetic_history = (
                len(parcel.history) == 1
                and parcel.history[0].timestamp is None
            )
            if (
                previous
                and previous_status in terminal_statuses
                and parcel.provider == "dhl"
                and parcel.status in ACTIVE_STATUSES
                and synthetic_history
            ):
                # Repair records written by the earlier archive heuristic:
                # if DHL currently reports an active shipment again, restore
                # that live state instead of keeping a stale terminal snapshot.
                snapshot = parcel.as_dict(include_secret=True)
            elif (
                previous
                and previous_status in ACTIVE_STATUSES
                and parcel.status in terminal_statuses
                and synthetic_history
            ):
                # An archive marker without a real DHL event is not enough to
                # turn a previously active shipment into a delivered one.
                # Preserve the last trustworthy active snapshot.
                snapshot = dict(previous)
            elif previous and (
                previous.get("archived", False)
                or (
                    previous_status in terminal_statuses
                    and (
                        not parcel.history
                        or parcel.status not in terminal_statuses
                    )
                )
            ):
                snapshot = dict(previous)
            elif previous and previous.get("history") and not parcel.history:
                snapshot["history"] = previous["history"]

            self._parcels[parcel.identity] = snapshot
            result.append(parcel)
        return result

    def active(self) -> list[dict]:
        return [
            parcel
            for parcel in self._parcels.values()
            if parcel.get("status") in ACTIVE_STATUSES
            and not parcel.get("archived", False)
        ]

    def visible(self) -> list[dict]:
        """Return every non-archived shipment for the unified overview."""
        return [
            parcel
            for parcel in self._parcels.values()
            if not parcel.get("archived", False)
        ]

    def snapshot(self) -> dict[str, dict]:
        """Return a shallow copy of the register keyed by identity."""
        return {key: dict(value) for key, value in self._parcels.items()}
    def all(self) -> list[dict]:
        return list(self._parcels.values())

    def archive_due(self) -> int:
        cutoff = dt_util.utcnow() - timedelta(days=self._archive_days)
        changed = 0
        for parcel in self._parcels.values():
            if parcel.get("archived") or parcel.get("status") not in {
                STATUS_DELIVERED,
                STATUS_RETURNED,
            }:
                continue
            raw_time = parcel.get("status_time")
            try:
                status_time = datetime.fromisoformat(raw_time) if raw_time else None
            except ValueError:
                status_time = None
            if status_time and status_time.tzinfo is None:
                status_time = status_time.replace(tzinfo=timezone.utc)
            if status_time and status_time <= cutoff:
                parcel["archived"] = True
                changed += 1
        return changed
