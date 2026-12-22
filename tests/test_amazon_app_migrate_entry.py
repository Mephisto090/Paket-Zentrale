"""Beispieltests für ``async_migrate_entry`` (Aufgabe 9.3).

Requirements: 12.1, 12.2, 12.6
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from custom_components.paket_zentrale import async_migrate_entry


class _FakeConfigEntries:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def async_update_entry(self, entry, *, data=None, minor_version=None, **kwargs):
        self.calls.append({"data": data, "minor_version": minor_version})
        if data is not None:
            entry.data = data
        if minor_version is not None:
            entry.minor_version = minor_version


def _run(entry):
    config_entries = _FakeConfigEntries()
    hass = SimpleNamespace(config_entries=config_entries)
    result = asyncio.run(async_migrate_entry(hass, entry))
    return result, config_entries


def _entry(data, *, version=1, minor_version=1):
    return SimpleNamespace(data=data, version=version, minor_version=minor_version)


def test_legacy_amazon_with_credentials_gets_web_legacy():
    original = {"provider": "amazon", "username": "a@b.de", "password": "pw", "token": "t"}
    entry = _entry(dict(original))
    result, ce = _run(entry)
    assert result is True
    assert entry.minor_version == 2
    assert entry.data["auth_method"] == "web_legacy"
    for key, value in original.items():
        assert entry.data[key] == value
    assert len(ce.calls) == 1


def test_legacy_amazon_with_token_only_gets_browser():
    entry = _entry({"provider": "amazon", "token": "cookie-blob"})
    result, _ = _run(entry)
    assert result is True
    assert entry.minor_version == 2
    assert entry.data["auth_method"] == "browser_cookies"
    assert entry.data["token"] == "cookie-blob"


def test_already_migrated_entry_is_untouched():
    data = {"provider": "amazon", "auth_method": "app", "amazon_app": {"x": 1}}
    entry = _entry(dict(data), minor_version=2)
    result, ce = _run(entry)
    assert result is True
    assert ce.calls == []
    assert entry.data == data
    assert entry.minor_version == 2


def test_existing_auth_method_is_kept_during_migration():
    entry = _entry({"provider": "amazon", "auth_method": "app", "username": "u", "password": "p"})
    result, _ = _run(entry)
    assert result is True
    assert entry.data["auth_method"] == "app"
    assert entry.minor_version == 2


def test_dhl_entry_only_gets_minor_version():
    data = {"provider": "dhl", "username": "u", "password": "p"}
    entry = _entry(dict(data))
    result, ce = _run(entry)
    assert result is True
    assert entry.minor_version == 2
    assert entry.data == data
    assert "auth_method" not in entry.data
    assert ce.calls[0]["minor_version"] == 2


def test_newer_major_version_is_left_unchanged_and_returns_false():
    data = {"provider": "amazon", "token": "t"}
    entry = _entry(dict(data), version=2, minor_version=1)
    result, ce = _run(entry)
    assert result is False
    assert ce.calls == []
    assert entry.data == data
    assert entry.minor_version == 1
