"""Event entity for shipment status changes."""
from __future__ import annotations

from homeassistant.components.event import EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    DOMAIN,
    NAME,
    STATUS_DELIVERED,
    STATUS_IN_TRANSIT,
    STATUS_ORDERED,
    STATUS_OUT_FOR_DELIVERY,
    STATUS_PREPARING,
    STATUS_PROBLEM,
    STATUS_RETURNED,
    STATUS_RETURNING,
    STATUS_UNKNOWN,
)
from .coordinator import PaketZentraleCoordinator

EVENT_TYPES = [
    STATUS_ORDERED,
    STATUS_PREPARING,
    STATUS_IN_TRANSIT,
    STATUS_OUT_FOR_DELIVERY,
    STATUS_DELIVERED,
    STATUS_PROBLEM,
    STATUS_RETURNING,
    STATUS_RETURNED,
    STATUS_UNKNOWN,
]


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities
) -> None:
    coordinator: PaketZentraleCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([_ShipmentEvent(coordinator, entry)])


class _ShipmentEvent(CoordinatorEntity[PaketZentraleCoordinator], EventEntity):
    """Fires once per shipment status change."""

    _attr_has_entity_name = True
    _attr_translation_key = "shipment_event"
    _attr_icon = "mdi:package-variant-closed"
    _attr_event_types = EVENT_TYPES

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

    @property
    def unique_id(self) -> str:
        return f"{self._entry.entry_id}_shipment_event"

    @callback
    def _handle_coordinator_update(self) -> None:
        for change in self.coordinator.status_changes:
            data = {k: v for k, v in change.items() if k != "event_type"}
            event_type = change["event_type"]
            if event_type not in EVENT_TYPES:
                event_type = STATUS_UNKNOWN
            self._trigger_event(event_type, data)
        super()._handle_coordinator_update()
