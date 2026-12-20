"""Sensors for Paket-Zentrale."""

from __future__ import annotations

from collections import Counter
from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    ATTR_ACCOUNT,
    ATTR_DESCRIPTION,
    ATTR_ESTIMATED_DELIVERY,
    ATTR_HISTORY,
    ATTR_LOCATION,
    ATTR_ORDER_NUMBER,
    ATTR_PICKUP_LOCATION,
    ATTR_PROVIDER,
    ATTR_RETURN_STATUS,
    ATTR_SOURCE_ID,
    ATTR_STATUS_TEXT,
    ATTR_STATUS_TIME,
    ATTR_TRACKING_NUMBER,
    ATTR_DELIVERY_WINDOW,
    ATTR_LAST_SUCCESS,
    DOMAIN,
    NAME,
)
from .coordinator import PaketZentraleCoordinator


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities
) -> None:
    coordinator: PaketZentraleCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[SensorEntity] = [_SummarySensor(coordinator, entry)]
    known: set[str] = set()

    def add_new_entities() -> None:
        new_entities = []
        for parcel in coordinator.data or []:
            if parcel.get("archived") or parcel["identity"] in known:
                continue
            known.add(parcel["identity"])
            new_entities.append(_ParcelSensor(coordinator, entry, parcel))
        if new_entities:
            async_add_entities(new_entities)

    add_new_entities()
    coordinator.async_add_listener(add_new_entities)
    async_add_entities(entities)


class _Base(CoordinatorEntity[PaketZentraleCoordinator], SensorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer=NAME,
        )


class _SummarySensor(_Base):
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
        counts = Counter(parcel.get("status", "unknown") for parcel in self.coordinator.data or [])
        return {"status_counts": dict(counts), ATTR_LAST_SUCCESS: self.coordinator.last_update_success_time, "provider_error": self.coordinator.provider_error}


class _ParcelSensor(_Base):
    _attr_icon = "mdi:package-variant"

    def __init__(self, coordinator, entry, parcel) -> None:
        super().__init__(coordinator, entry)
        self._identity = parcel["identity"]

    @property
    def _parcel(self) -> dict:
        return next(
            (item for item in self.coordinator.data if item.get("identity") == self._identity),
            {},
        )

    @property
    def unique_id(self) -> str:
        return f"{self._entry.entry_id}_{self._identity.replace(':', '_').lower()}"

    @property
    def name(self) -> str:
        parcel = self._parcel
        return parcel.get("description") or parcel.get("tracking_number") or self._identity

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
