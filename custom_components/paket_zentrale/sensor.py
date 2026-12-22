"""Sensors for Paket-Zentrale."""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import (
    ACTIVE_STATUSES,
    ATTR_ACCOUNT,
    ATTR_DESCRIPTION,
    ATTR_DELIVERY_WINDOW,
    ATTR_ESTIMATED_DELIVERY,
    ATTR_HISTORY,
    ATTR_LAST_SUCCESS,
    ATTR_LOCATION,
    ATTR_ORDER_NUMBER,
    ATTR_PICKUP_LOCATION,
    ATTR_PROVIDER,
    ATTR_RETURN_STATUS,
    ATTR_SOURCE_ID,
    ATTR_STATUS_TEXT,
    ATTR_STATUS_TIME,
    ATTR_TRACKING_NUMBER,
    DOMAIN,
    NAME,
    STATUS_DELIVERED,
    STATUS_OUT_FOR_DELIVERY,
    STATUS_PROBLEM,
    STATUS_RETURNED,
    STATUS_RETURNING,
)
from .coordinator import PaketZentraleCoordinator


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities
) -> None:
    """Create one overview entity plus technical diagnostics per account."""
    coordinator: PaketZentraleCoordinator = hass.data[DOMAIN][entry.entry_id]

    entities: list[SensorEntity] = [
        _ActiveShipmentsSensor(coordinator, entry),
        _ActiveCountSensor(coordinator, entry),
        _NextDeliverySensor(coordinator, entry),
        _ReturnShipmentsSensor(coordinator, entry),
        _ArchivedShipmentsSensor(coordinator, entry),
        _StatusSummarySensor(coordinator, entry),
        _ConnectionStatusSensor(coordinator, entry),
        _CountSensor(coordinator, entry, "delivered_shipments", STATUS_DELIVERED),
        _CountSensor(
            coordinator,
            entry,
            "out_for_delivery_shipments",
            STATUS_OUT_FOR_DELIVERY,
        ),
        _CountSensor(coordinator, entry, "problem_shipments", STATUS_PROBLEM),
        _LastSyncSensor(coordinator, entry),
        _ProviderErrorSensor(coordinator, entry),
    ]

    # Remove legacy per-shipment entities created by older versions. The
    # overview sensor now contains the complete shipment list as an attribute.
    entity_registry = er.async_get(hass)
    legacy_prefix = f"{entry.entry_id}_shipment_"
    for entity in list(entity_registry.entities.values()):
        if (
            entity.config_entry_id == entry.entry_id
            and entity.unique_id.startswith(legacy_prefix)
        ):
            entity_registry.async_remove(entity.entity_id)

    async_add_entities(entities)


class _Base(CoordinatorEntity[PaketZentraleCoordinator], SensorEntity):
    _attr_has_entity_name = True

    def __init__(
        self, coordinator: PaketZentraleCoordinator, entry: ConfigEntry
    ) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer=NAME,
        )


class _ActiveShipmentsSensor(_Base):
    _attr_translation_key = "active_shipments"
    _attr_icon = "mdi:package-variant-closed"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def unique_id(self) -> str:
        return f"{self._entry.entry_id}_summary"

    @property
    def native_value(self) -> int:
        return len(self.coordinator.data or [])

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        counts = Counter(
            parcel.get("status", "unknown")
            for parcel in self.coordinator.data or []
        )
        shipments = []
        for parcel in self.coordinator.data or []:
            shipments.append(
                {
                    key: parcel.get(key)
                    for key in (
                        "identity",
                        "provider",
                        "provider_id",
                        "tracking_number",
                        "order_number",
                        "description",
                        "status",
                        "status_text",
                        "location",
                        "status_time",
                        "estimated_delivery",
                        "delivery_window",
                        "pickup_location",
                        "pickup_code",
                        "return_status",
                        "history",
                        "account",
                    )
                    if parcel.get(key) is not None
                }
            )
        return {
            "status_counts": dict(counts),
            "shipments": shipments,
            ATTR_LAST_SUCCESS: self.coordinator.last_update_success_time,
            "provider_error": self.coordinator.provider_error,
            "auth_stage": self.coordinator.provider_auth_stage,
        }


class _ActiveCountSensor(_Base):
    _attr_translation_key = "active_shipments_count"
    _attr_icon = "mdi:package-variant"

    @property
    def unique_id(self) -> str:
        return f"{self._entry.entry_id}_active_count"

    @property
    def native_value(self) -> int:
        return len(self.coordinator.registry.active())


class _NextDeliverySensor(_Base):
    """Earliest expected delivery among all active shipments."""

    _attr_translation_key = "next_delivery"
    _attr_icon = "mdi:truck-delivery-outline"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def unique_id(self) -> str:
        return f"{self._entry.entry_id}_next_delivery"

    def _next(self) -> tuple[datetime, dict] | None:
        start_of_today = dt_util.start_of_local_day()
        candidates: list[tuple[datetime, dict]] = []
        for parcel in self.coordinator.registry.active():
            raw = parcel.get("estimated_delivery")
            parsed = dt_util.parse_datetime(raw) if raw else None
            if parsed is None:
                continue
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt_util.DEFAULT_TIME_ZONE)
            if parsed >= start_of_today:
                candidates.append((parsed, parcel))
        return min(candidates, key=lambda item: item[0]) if candidates else None

    @property
    def native_value(self) -> datetime | None:
        result = self._next()
        return result[0] if result else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        result = self._next()
        if not result:
            return {}
        parcel = result[1]
        return {
            ATTR_PROVIDER: parcel.get("provider"),
            ATTR_DESCRIPTION: parcel.get("description"),
            ATTR_TRACKING_NUMBER: parcel.get("tracking_number"),
            ATTR_STATUS_TEXT: parcel.get("status_text"),
            ATTR_DELIVERY_WINDOW: parcel.get("delivery_window"),
        }


class _ReturnShipmentsSensor(_Base):
    _attr_translation_key = "return_shipments"
    _attr_icon = "mdi:keyboard-return"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def unique_id(self) -> str:
        return f"{self._entry.entry_id}_return_shipments"

    @property
    def native_value(self) -> int:
        return sum(
            1
            for parcel in self.coordinator.registry.all()
            if not parcel.get("archived", False)
            and (
                parcel.get("status") in {STATUS_RETURNING, STATUS_RETURNED}
                or parcel.get("return_status") not in (None, "")
            )
        )


class _ArchivedShipmentsSensor(_Base):
    _attr_translation_key = "archived_shipments"
    _attr_icon = "mdi:archive"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def unique_id(self) -> str:
        return f"{self._entry.entry_id}_archived_shipments"

    @property
    def native_value(self) -> int:
        return sum(
            1 for parcel in self.coordinator.registry.all()
            if parcel.get("archived", False)
        )


class _StatusSummarySensor(_Base):
    _attr_translation_key = "status_summary"
    _attr_icon = "mdi:chart-box-outline"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def unique_id(self) -> str:
        return f"{self._entry.entry_id}_status_summary"

    @property
    def native_value(self) -> int:
        return len(self.coordinator.registry.visible())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        visible = self.coordinator.registry.visible()
        counts = Counter(parcel.get("status", "unknown") for parcel in visible)
        return {
            "status_counts": dict(counts),
            "active_count": len(self.coordinator.registry.active()),
            "return_count": sum(
                1
                for parcel in visible
                if parcel.get("status") in {STATUS_RETURNING, STATUS_RETURNED}
                or parcel.get("return_status") not in (None, "")
            ),
            "archived_count": sum(
                1 for parcel in self.coordinator.registry.all()
                if parcel.get("archived", False)
            ),
        }


class _ConnectionStatusSensor(_Base):
    _attr_translation_key = "connection_status"
    _attr_icon = "mdi:lan-connect"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def unique_id(self) -> str:
        return f"{self._entry.entry_id}_connection_status"

    @property
    def native_value(self) -> str:
        if self.coordinator.authentication_required:
            return "reauth_required"
        if self.coordinator.provider_error:
            return "error"
        if self.coordinator.last_update_success_time:
            return "connected"
        return "unknown"


class _CountSensor(_Base):
    _attr_icon = "mdi:package-variant"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        coordinator: PaketZentraleCoordinator,
        entry: ConfigEntry,
        translation_key: str,
        status: str,
    ) -> None:
        super().__init__(coordinator, entry)
        self._attr_translation_key = translation_key
        self._status = status

    @property
    def unique_id(self) -> str:
        return f"{self._entry.entry_id}_{self._status}_shipments"

    @property
    def native_value(self) -> int:
        return sum(
            1
            for parcel in self.coordinator.registry.all()
            if parcel.get("status") == self._status
            and not parcel.get("archived", False)
        )


class _LastSyncSensor(_Base):
    _attr_translation_key = "last_successful_sync"
    _attr_icon = "mdi:clock-check-outline"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def unique_id(self) -> str:
        return f"{self._entry.entry_id}_last_successful_sync"

    @property
    def native_value(self) -> str:
        return self.coordinator.last_update_success_time or "unknown"


class _ProviderErrorSensor(_Base):
    _attr_translation_key = "provider_error"
    _attr_icon = "mdi:alert-circle-outline"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def unique_id(self) -> str:
        return f"{self._entry.entry_id}_provider_error"

    @property
    def native_value(self) -> str:
        return self.coordinator.provider_error or "OK"


class _ParcelSensor(_Base):
    _attr_translation_key = "shipment"
    _attr_icon = "mdi:package-variant"

    def __init__(
        self,
        coordinator: PaketZentraleCoordinator,
        entry: ConfigEntry,
        identity: str,
    ) -> None:
        super().__init__(coordinator, entry)
        self._identity = identity

    @property
    def _parcel(self) -> dict:
        return next(
            (
                item
                for item in self.coordinator.data or []
                if item.get("identity") == self._identity
            ),
            {},
        )

    @property
    def unique_id(self) -> str:
        safe_identity = self._identity.replace(":", "_").lower()
        return f"{self._entry.entry_id}_shipment_{safe_identity}"

    @property
    def name(self) -> str:
        parcel = self._parcel
        return (
            parcel.get("description")
            or parcel.get("tracking_number")
            or self._identity
        )

    @property
    def available(self) -> bool:
        parcel = self._parcel
        return bool(parcel) and not parcel.get("archived", False) and (
            parcel.get("status") in ACTIVE_STATUSES
        )

    @property
    def native_value(self) -> str:
        return self._parcel.get("status_text", "Unknown")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        parcel = self._parcel
        return {
            ATTR_PROVIDER: parcel.get("provider"),
            ATTR_SOURCE_ID: parcel.get("provider_id"),
            ATTR_TRACKING_NUMBER: parcel.get("tracking_number"),
            ATTR_ORDER_NUMBER: parcel.get("order_number"),
            ATTR_DESCRIPTION: parcel.get("description"),
            ATTR_STATUS_TEXT: parcel.get("status_text"),
            ATTR_LOCATION: parcel.get("location"),
            ATTR_STATUS_TIME: parcel.get("status_time"),
            ATTR_ESTIMATED_DELIVERY: parcel.get("estimated_delivery"),
            ATTR_DELIVERY_WINDOW: parcel.get("delivery_window"),
            ATTR_PICKUP_LOCATION: parcel.get("pickup_location"),
            ATTR_RETURN_STATUS: parcel.get("return_status"),
            ATTR_ACCOUNT: parcel.get("account"),
            ATTR_HISTORY: parcel.get("history", []),
        }
