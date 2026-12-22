"""Beispieltests für den Update-Listener (Aufgabe 11.2).

Requirements: 4.4
"""

from __future__ import annotations

import asyncio
import copy
from types import SimpleNamespace

from custom_components.paket_zentrale import (
    _FINGERPRINTS_KEY,
    _async_update_listener,
    _reload_fingerprint,
)


class _FakeConfigEntries:
    def __init__(self) -> None:
        self.reloads: list[str] = []

    async def async_reload(self, entry_id):
        self.reloads.append(entry_id)


def _app_block():
    return {
        "registrations": {"de": {"device_serial": "serial-1", "access_token": "a1"}},
        "shops": {"de": {"enabled": True}},
        "cookies": {"de": "c1"},
    }


def _entry():
    return SimpleNamespace(
        entry_id="e1",
        data={
            "provider": "amazon",
            "auth_method": "app",
            "username": "a@b.de",
            "password": "pw",
            "amazon_app": _app_block(),
        },
        options={"poll_interval": 15},
    )


def _setup():
    entry = _entry()
    ce = _FakeConfigEntries()
    hass = SimpleNamespace(
        config_entries=ce,
        data={_FINGERPRINTS_KEY: {entry.entry_id: _reload_fingerprint(entry)}},
    )
    return hass, entry, ce


def _fire(hass, entry):
    asyncio.run(_async_update_listener(hass, entry))


def test_token_and_cookie_rotation_does_not_reload():
    hass, entry, ce = _setup()
    entry.data = copy.deepcopy(entry.data)
    app = entry.data["amazon_app"]
    app["registrations"]["de"]["access_token"] = "a2"
    app["cookies"]["de"] = "c2"
    _fire(hass, entry)
    assert ce.reloads == []


def test_options_change_reloads():
    hass, entry, ce = _setup()
    entry.options = {"poll_interval": 30}
    _fire(hass, entry)
    assert ce.reloads == ["e1"]


def test_shops_change_reloads():
    hass, entry, ce = _setup()
    entry.data = copy.deepcopy(entry.data)
    entry.data["amazon_app"]["shops"]["fr"] = {"enabled": True}
    _fire(hass, entry)
    assert ce.reloads == ["e1"]


def test_credentials_change_reloads():
    hass, entry, ce = _setup()
    entry.data = {**entry.data, "password": "other"}
    _fire(hass, entry)
    assert ce.reloads == ["e1"]


def test_auth_method_change_reloads():
    hass, entry, ce = _setup()
    entry.data = {**entry.data, "auth_method": "web_legacy"}
    _fire(hass, entry)
    assert ce.reloads == ["e1"]


def test_new_registration_reloads():
    hass, entry, ce = _setup()
    entry.data = copy.deepcopy(entry.data)
    entry.data["amazon_app"]["registrations"]["de"]["device_serial"] = "serial-2"
    _fire(hass, entry)
    assert ce.reloads == ["e1"]


def test_reload_updates_fingerprint_so_second_call_is_noop():
    hass, entry, ce = _setup()
    entry.options = {"poll_interval": 30}
    _fire(hass, entry)
    _fire(hass, entry)
    assert ce.reloads == ["e1"]
