"""Parcel Hub Home Assistant integration."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Mapping

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import (
    CONF_AMAZON_APP,
    CONF_AMAZON_OTP,
    CONF_AUTH_METHOD,
    CONF_TOKEN,
    DOMAIN,
    PLATFORMS,
)

_LOGGER = logging.getLogger(__name__)
from .providers.amazon.app_models import AUTH_METHOD_APP

async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate config entries (version 1, minor 1 -> 2)."""
    if entry.version > 1:
        # Written by a newer, incompatible major version: do not touch it.
        return False
    if entry.minor_version < 2:
        data = dict(entry.data)
        if data.get("provider") == "amazon":
            from .providers.amazon.app_models import migrate_legacy_data

            data = migrate_legacy_data(data)
        hass.config_entries.async_update_entry(entry, data=data, minor_version=2)
    return True


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up the integration."""
    hass.data.setdefault(DOMAIN, {})
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up one provider account."""
    from .coordinator import ParcelHubCoordinator

    coordinator = ParcelHubCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    hass.data.setdefault(_FINGERPRINTS_KEY, {})[entry.entry_id] = _reload_fingerprint(entry)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    if not hass.services.has_service(DOMAIN, "sync"):
        hass.services.async_register(DOMAIN, "sync", _async_sync)
    return True


async def _async_sync(call) -> None:
    """Refresh all configured provider accounts."""
    for coordinator in call.hass.data.get(DOMAIN, {}).values():
        await coordinator.async_request_refresh()


_FINGERPRINTS_KEY = f"{DOMAIN}_reload_fingerprints"


def _reload_fingerprint(entry: ConfigEntry) -> str:
    """Describe the entry state that requires a reload when it changes.

    Rotating tokens and cookies in ``amazon_app`` are ignored. Of that block only
    the registered devices (replaced registration) and the shops count.
    """
    ignored = {CONF_AMAZON_APP, CONF_AMAZON_OTP}
    if entry.data.get("provider") == "dhl":
        # DHL rotiert Access- und Refresh-Token bei jedem Abruf; das darf keinen
        # Reload (und damit einen doppelten Abruf) auslösen.
        ignored.add(CONF_TOKEN)
    data = {
        key: value for key, value in entry.data.items() if key not in ignored
    }
    app = entry.data.get(CONF_AMAZON_APP)
    if isinstance(app, Mapping):
        registrations = app.get("registrations")
        shops = app.get("shops")
        data[CONF_AMAZON_APP] = {
            "registrations": {
                store: reg.get("device_serial") if isinstance(reg, Mapping) else None
                for store, reg in (registrations or {}).items()
            }
            if isinstance(registrations, Mapping)
            else None,
            "shops": sorted(shops) if isinstance(shops, Mapping) else None,
        }
    return json.dumps(
        {"data": data, "options": dict(entry.options)}, sort_keys=True, default=str
    )


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload only on relevant changes, not on token/cookie rotation."""
    fingerprints = hass.data.setdefault(_FINGERPRINTS_KEY, {})
    fingerprint = _reload_fingerprint(entry)
    if fingerprints.get(entry.entry_id) == fingerprint:
        return
    fingerprints[entry.entry_id] = fingerprint
    await hass.config_entries.async_reload(entry.entry_id)


class _DebugOnlyLogger:
    """Logger facade that writes every record at DEBUG.

    Removing an entry is not an operational error, so a failed deregistration
    (including a failed token refresh) must never produce a WARNING.
    """

    def __init__(self, logger: logging.Logger) -> None:
        self._logger = logger

    def log(self, level: int, msg: str, *args: object) -> None:
        self._logger.log(logging.DEBUG, msg, *args)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Best-effort deregistration of the Amazon app device (never raises).

    Only entries with ``auth_method == "app"`` and a stored registration are
    handled. Any failure is logged at DEBUG (step 98) and does not block the
    removal; the entry and its secrets are deleted by Home Assistant afterwards.
    """
    if entry.data.get(CONF_AUTH_METHOD) != AUTH_METHOD_APP:
        return
    try:
        from .providers.amazon.app_auth import AppAuthClient
        from .providers.amazon.app_errors import AppAuthFailure
        from .providers.amazon.app_models import AppState
        from .providers.amazon.diagnostics_log import LOGGER as _AMAZON_LOGGER
        from .providers.amazon.diagnostics_log import LoginTrace

        state = AppState.from_dict(entry.data.get(CONF_AMAZON_APP))
        if state is None or not state.registrations:
            return
        trace = LoginTrace(logger=_DebugOnlyLogger(_AMAZON_LOGGER))  # type: ignore[arg-type]
        async with asyncio.timeout(10):
            timeout = aiohttp.ClientTimeout(total=10, connect=10, sock_read=10)
            async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as http:
                for store, reg in state.registrations.items():
                    client = AppAuthClient(http, store, trace)
                    try:
                        if not reg.access_token or reg.access_expires_at <= time.time() + 60:
                            reg = await client.refresh_access_token(reg)
                        await client.deregister(reg, purpose="remove")
                    except AppAuthFailure:
                        continue
    except Exception as err:  # noqa: BLE001 - removal must never be blocked
        _LOGGER.debug(
            "amazon step=98 event=amazon_deregister status=fail reason=%s",
            type(err).__name__,
        )


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload one provider account."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        hass.data[DOMAIN].pop(entry.entry_id, None)
        hass.data.get(_FINGERPRINTS_KEY, {}).pop(entry.entry_id, None)
    if not hass.data.get(DOMAIN):
        hass.services.async_remove(DOMAIN, "sync")
    return unloaded
