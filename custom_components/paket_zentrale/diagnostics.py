"""Redacted diagnostics for Paket-Zentrale."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_AMAZON_APP, CONF_AUTH_METHOD, CONF_PASSWORD, CONF_TOKEN, DOMAIN
from .providers.amazon.app_models import AppState
from .providers.amazon.diagnostics_log import HISTORY_SIZE, mask_text

TRACE_KEY = "amazon_trace"


def _num(value: Any) -> float | None:
    """Numbers only (no bool); everything else becomes ``None``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def _amazon_app_section(raw: Any) -> dict[str, Any]:
    """Whitelist view of the stored app state: presence flags, times, counts. No values."""
    state = AppState.from_dict(raw)
    if state is None:
        return {"state_readable": False}
    registrations: dict[str, Any] = {}
    for store, reg in state.registrations.items():
        registrations[store] = {
            "has_refresh_token": bool(reg.refresh_token),
            "has_access_token": bool(reg.access_token),
            "access_expires_at": _num(reg.access_expires_at),
            "registered_at": _num(reg.registered_at),
            "last_token_refresh_ok": _num(reg.last_token_refresh_ok),
        }
    shops: dict[str, Any] = {}
    for store, shop in state.shops.items():
        expiries = [
            c.expires for c in shop.cookies if _num(c.expires) is not None
        ]
        shops[store] = {
            "registration": shop.registration,
            "variant": shop.variant,
            "obtained_at": _num(shop.obtained_at),
            "cookie_count": len(shop.cookies),
            "cookie_min_expires": min(expiries) if expiries else None,
        }
    return {
        "state_readable": True,
        "version": state.version,
        "registrations": registrations,
        "shops": shops,
    }


def _trace_history(hass: HomeAssistant, entry: ConfigEntry, coordinator: Any) -> list[dict[str, Any]]:
    """Last login events (at most 50): event, step, status, time, masked reason. No values."""
    traces = hass.data.get(DOMAIN, {}).get(TRACE_KEY, {})
    trace = traces.get(entry.entry_id) if isinstance(traces, Mapping) else None
    if trace is None:
        trace = getattr(getattr(coordinator, "provider", None), "_trace", None)
    items = list(getattr(trace, "history", None) or [])[-HISTORY_SIZE:]
    return [
        {
            "event": str(item.event),
            "step": item.step,
            "status": str(item.status),
            "at": item.at,
            "reason": mask_text(item.reason) if item.reason else None,
        }
        for item in items
    ]


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    result: dict[str, Any] = {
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
    if entry.data.get("provider") == "amazon":
        auth_method = entry.data.get(CONF_AUTH_METHOD)
        result["entry"]["auth_method"] = auth_method if isinstance(auth_method, str) else None
        history = _trace_history(hass, entry, coordinator)
        raw_app = entry.data.get(CONF_AMAZON_APP)
        if raw_app is not None or history:
            section = _amazon_app_section(raw_app) if raw_app is not None else {}
            if history:
                last = history[-1]
                section["last_state"] = last["status"]
                section["last_failure_reason"] = next(
                    (h["reason"] for h in reversed(history) if h["status"] == "fail"), None
                )
            result["amazon_app"] = section
            result["login_history"] = history
    return result
