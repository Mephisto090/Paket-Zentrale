"""Number entities for Paket-Zentrale."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import UnitOfTime
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL, DOMAIN
from .coordinator import PaketZentraleCoordinator


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities
) -> None:
    """Create the polling interval control."""
    coordinator: PaketZentraleCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([_PollingIntervalNumber(coordinator, entry)])


class _PollingIntervalNumber(
    CoordinatorEntity[PaketZentraleCoordinator], NumberEntity
):
    """Control the provider polling interval in minutes."""

    _attr_has_entity_name = True
    _attr_translation_key = "poll_interval"
    _attr_icon = "mdi:timer-refresh-outline"
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_min_value = 5
    _attr_native_max_value = 1440
    _attr_native_step = 5
    _attr_mode = NumberMode.BOX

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
        return f"{self._entry.entry_id}_poll_interval"

    @property
    def native_value(self) -> float:
        return float(
            self._entry.options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL)
        )

    async def async_set_native_value(self, value: float) -> None:
        """Persist and apply a new polling interval."""
        minutes = self.coordinator.set_poll_interval(round(value))
        options = dict(self._entry.options)
        options[CONF_POLL_INTERVAL] = minutes
        self.hass.config_entries.async_update_entry(self._entry, options=options)
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()
