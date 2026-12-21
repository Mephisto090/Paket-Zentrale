"""Connectivity entities for Paket-Zentrale."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, NAME
from .coordinator import PaketZentraleCoordinator


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities
) -> None:
    coordinator: PaketZentraleCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([_AuthenticationSensor(coordinator, entry)])


class _AuthenticationSensor(
    CoordinatorEntity[PaketZentraleCoordinator], BinarySensorEntity
):
    _attr_has_entity_name = True
    _attr_translation_key = "authentication"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:account-check"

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
        return f"{self._entry.entry_id}_authentication"

    @property
    def is_on(self) -> bool:
        return (
            self.coordinator.last_update_success_time is not None
            and self.coordinator.provider_error is None
        )
