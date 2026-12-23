"""DHL-Token-Rotation darf keinen Reload des Eintrags auslösen."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from custom_components.parcel_hub import (
    _FINGERPRINTS_KEY,
    _async_update_listener,
    _reload_fingerprint,
)


class _FakeConfigEntries:
    def __init__(self) -> None:
        self.reloads: list[str] = []

    async def async_reload(self, entry_id):
        self.reloads.append(entry_id)


def _setup():
    entry = SimpleNamespace(
        entry_id="d1",
        data={"provider": "dhl", "token": '{"refresh_token": "r1"}', "dhl_login_code": None},
        options={},
    )
    ce = _FakeConfigEntries()
    hass = SimpleNamespace(
        config_entries=ce,
        data={_FINGERPRINTS_KEY: {entry.entry_id: _reload_fingerprint(entry)}},
    )
    return hass, entry, ce


def test_dhl_token_rotation_does_not_reload():
    hass, entry, ce = _setup()
    entry.data = {**entry.data, "token": '{"refresh_token": "r2"}'}
    asyncio.run(_async_update_listener(hass, entry))
    assert ce.reloads == []


def test_dhl_login_code_change_reloads():
    hass, entry, ce = _setup()
    entry.data = {**entry.data, "dhl_login_code": "dhllogin://x?code=1"}
    asyncio.run(_async_update_listener(hass, entry))
    assert ce.reloads == ["d1"]
