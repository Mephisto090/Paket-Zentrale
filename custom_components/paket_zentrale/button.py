"""Button entities for Paket-Zentrale."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import PaketZentraleCoordinator


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities
) -> None:
    """Create the manual update button."""
    coordinator: PaketZentraleCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([_UpdateNowButton(coordinator, entry)])


class _UpdateNowButton(
    CoordinatorEntity[PaketZentraleCoordinator], ButtonEntity
):
    """Trigger an immediate provider synchronization."""

    _attr_has_entity_name = True
    _attr_translation_key = "update_now"
    _attr_icon = "mdi:refresh"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self, coordinator: PaketZentraleCoordinator, entry: ConfigEntry
    ) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="Paket-Zentrale",
        )

    @property
    def unique_id(self) -> str:
        return f"{self._entry.entry_id}_update_now"

    async def async_press(self) -> None:
        """Synchronize this account immediately."""
        await self.coordinator.async_request_refresh()
