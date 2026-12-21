"""Redacted diagnostics for Paket-Zentrale."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_PASSWORD, CONF_TOKEN, DOMAIN


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    return {
        "entry": {
            "entry_id": entry.entry_id,
            "title": entry.title,
            "provider": entry.data.get("provider"),
            "account_name": entry.data.get("account_name"),
            "has_username": bool(entry.data.get("username")),
            "has_password": bool(entry.data.get(CONF_PASSWORD)),
            "has_token": bool(entry.data.get(CONF_TOKEN)),
        },
        "coordinator": {
            "last_update_success": coordinator.last_update_success if coordinator else None,
            "last_exception": type(coordinator.last_exception).__name__
            if coordinator and coordinator.last_exception
            else None,
            "parcel_count": len(coordinator.data or []) if coordinator else 0,
            "provider_status_counts": getattr(
                coordinator, "provider_status_counts", {}
            ) if coordinator else {},
            "registry_status_counts": getattr(
                coordinator, "registry_status_counts", {}
            ) if coordinator else {},
            "registry_active_count": getattr(
                coordinator, "registry_active_count", 0
            ) if coordinator else 0,
            "registry_visible_count": getattr(
                coordinator, "registry_visible_count", 0
            ) if coordinator else 0,
            "provider_response_shape": getattr(
                getattr(coordinator, "provider", None), "last_response_shape", {}
            ) if coordinator else {},
            "provider_debug_info": getattr(
                getattr(coordinator, "provider", None), "debug_info", {}
            ) if coordinator else {},
        },
    }
