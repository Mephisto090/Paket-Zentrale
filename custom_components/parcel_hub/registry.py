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
from .models import Parcel, amazon_identity, is_plausible_tracking
from .providers.amazon.parser import _is_ui_text


class ParcelRegistry:
    """Store parcels per Home Assistant config entry."""

    # Defaults (reassigned, never mutated) so instances built via __new__ work.
    last_merge_stats: dict | None = None
    last_cleanup_stats: dict | None = None

    def __init__(self, hass: HomeAssistant, entry_id: str, archive_days: int) -> None:
        self._store = Store(hass, 1, f"{entry_id}.json")
        self._archive_days = max(0, archive_days or DEFAULT_ARCHIVE_DAYS)
        self._parcels: dict[str, dict] = {}

    async def async_load(self) -> None:
        data = await self._store.async_load()
        if isinstance(data, dict):
            self._parcels = data
            self.last_cleanup_stats = self.migrate_amazon()

    async def async_save(self) -> None:
        await self._store.async_save(self._parcels)

    @staticmethod
    def _status_time_key(entry: dict) -> datetime:
        raw = entry.get("status_time")
        try:
            value = datetime.fromisoformat(raw) if raw else None
        except (ValueError, TypeError):
            value = None
        if value is None:
            return datetime.min.replace(tzinfo=timezone.utc)
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value

    def migrate_amazon(self) -> dict:
        """Merge/re-key legacy Amazon entries (idempotent, DHL untouched)."""
        groups: dict[str, list[str]] = {}
        for key, entry in self._parcels.items():
            if isinstance(entry, dict) and entry.get("provider") == "amazon":
                groups.setdefault(str(entry.get("provider_id")), []).append(key)

        stats = {"cleaned": 0, "rekeyed": 0, "merged_groups": 0}
        for keys in groups.values():
            entries = {key: self._parcels[key] for key in keys}
            if len(keys) == 1:
                key = keys[0]
                if key == amazon_identity(entries[key]):
                    continue
            order_source = sorted(
                entries.values(), key=self._status_time_key, reverse=True
            )
            order = next(
                (
                    str(e.get("order_number")).strip()
                    for e in order_source
                    if str(e.get("order_number") or "").strip()
                ),
                None,
            )
            target = amazon_identity(
                {
                    "provider_id": entries[keys[0]].get("provider_id"),
                    "order_number": order,
                }
            )
            if target in entries:
                winner_key = target
                rekeyed = False
            else:
                winner_key = max(keys, key=lambda k: self._status_time_key(entries[k]))
                rekeyed = True
            winner = dict(entries[winner_key])
            for key in keys:
                if key == winner_key:
                    continue
                for field_name in (
                    "description",
                    "estimated_delivery",
                    "delivery_window",
                    "location",
                    "history",
                ):
                    if not winner.get(field_name) and entries[key].get(field_name):
                        winner[field_name] = entries[key][field_name]
                if not winner.get("order_number") and order:
                    winner["order_number"] = order
            # Tracking: keep only plausible numbers, fall back to another entry.
            tracking = winner.get("tracking_number")
            if not is_plausible_tracking(tracking):
                tracking = next(
                    (
                        entries[k].get("tracking_number")
                        for k in keys
                        if is_plausible_tracking(entries[k].get("tracking_number"))
                    ),
                    None,
                )
            winner["tracking_number"] = tracking
            winner["identity"] = target
            if rekeyed:
                winner["legacy"] = True
                stats["rekeyed"] += 1
            stats["cleaned"] += len(keys) if rekeyed else len(keys) - 1
            if len(keys) > 1:
                stats["merged_groups"] += 1
            for key in keys:
                del self._parcels[key]
            self._parcels[target] = winner
        return stats

    def _identity_type_counts(self) -> dict:
        counts = {"tracking": 0, "order": 0, "id": 0}
        for key in self._parcels:
            parts = key.split(":", 2)
            if len(parts) > 1 and parts[1] in counts:
                counts[parts[1]] += 1
        return counts

    def merge(self, parcels: Iterable[Parcel]) -> list[Parcel]:
        result: list[Parcel] = []
        stats = {
            "new": 0,
            "updated": 0,
            "unchanged": 0,
            "duplicates_folded": 0,
            "duplicate_groups": 0,
            "max_group_size": 1,
            "enriched": 0,
        }
        folded_groups: set[str] = set()
        amazon_index: dict[str, set[str]] = {}
        for key, entry in self._parcels.items():
            if isinstance(entry, dict) and entry.get("provider") == "amazon":
                amazon_index.setdefault(str(entry.get("provider_id")), set()).add(key)
        for parcel in parcels:
            identity = parcel.identity
            previous = self._parcels.get(identity)
            if parcel.provider == "amazon":
                # Never keep two Amazon entries with the same provider_id.
                pid = str(parcel.provider_id)
                others = [k for k in amazon_index.get(pid, set()) if k != identity]
                if others:
                    stats["max_group_size"] = max(
                        stats["max_group_size"], len(others) + 1
                    )
                    if previous is None:
                        newest = max(
                            others, key=lambda k: self._status_time_key(self._parcels[k])
                        )
                        previous = self._parcels[newest]
                    for key in others:
                        self._parcels.pop(key, None)
                        amazon_index[pid].discard(key)
                        stats["duplicates_folded"] += 1
                    if pid not in folded_groups:
                        folded_groups.add(pid)
                        stats["duplicate_groups"] += 1
                amazon_index.setdefault(pid, set()).add(identity)
                if previous is not None and previous.get("legacy"):
                    # Unreliable v0.2.1 data: the fresh snapshot replaces it.
                    previous = None
            existing = self._parcels.get(identity)
            snapshot = parcel.as_dict(include_secret=True)
            parcel_dict = dict(snapshot)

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
            elif (
                previous
                and parcel.provider == "amazon"
                and not previous.get("archived", False)
                and previous_status in terminal_statuses
                and parcel.status == previous_status
            ):
                # Terminal Amazon entry, same status: keep the old snapshot but
                # fill fields it lacks from the fresh parse.
                snapshot = dict(previous)
                filled = False
                for field_name in ("description", "status_time", "tracking_number"):
                    fresh = parcel_dict.get(field_name)
                    if not snapshot.get(field_name) and fresh:
                        snapshot[field_name] = fresh
                        filled = True
                    elif (
                        field_name == "description"
                        and fresh
                        and _is_ui_text(snapshot.get(field_name))
                        and not _is_ui_text(fresh)
                    ):
                        # Stored UI text (e.g. a button label) is replaced
                        # by a valid title.
                        snapshot[field_name] = fresh
                        filled = True
                if filled:
                    stats["enriched"] += 1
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
            if (
                previous
                and parcel.provider == "amazon"
                and previous.get("terminal_since")
                and "terminal_since" not in snapshot
                and snapshot.get("status") in terminal_statuses
            ):
                # Internal archive fallback marker must survive a replaced snapshot.
                snapshot["terminal_since"] = previous["terminal_since"]

            if existing is None:
                stats["new"] += 1
            elif existing == snapshot:
                stats["unchanged"] += 1
            else:
                stats["updated"] += 1
            self._parcels[identity] = snapshot
            result.append(parcel)
        stats["identity_types"] = self._identity_type_counts()
        self.last_merge_stats = stats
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
            if (
                status_time is None
                and parcel.get("provider") == "amazon"
            ):
                # Amazon fallback: no delivery time known, so age the entry
                # from the moment the register first saw it as terminal.
                raw_since = parcel.get("terminal_since")
                try:
                    status_time = datetime.fromisoformat(raw_since) if raw_since else None
                except (ValueError, TypeError):
                    status_time = None
                if status_time is None:
                    parcel["terminal_since"] = dt_util.utcnow().isoformat()
                    continue
                if status_time.tzinfo is None:
                    status_time = status_time.replace(tzinfo=timezone.utc)
            if status_time and status_time <= cutoff:
                parcel["archived"] = True
                changed += 1
        return changed
