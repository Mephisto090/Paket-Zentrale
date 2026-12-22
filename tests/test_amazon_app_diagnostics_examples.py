"""Example tests for the Amazon app section of the diagnostics (task 12.1)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from custom_components.paket_zentrale.const import DOMAIN
from custom_components.paket_zentrale.diagnostics import async_get_config_entry_diagnostics
from custom_components.paket_zentrale.providers.amazon.app_models import (
    AppRegistration,
    AppState,
    CookieRecord,
    ShopCookies,
)
from custom_components.paket_zentrale.providers.amazon.diagnostics_log import LoginTrace

REFRESH = "Atnr|REFRESH-SECRET-1234"
ACCESS = "Atna|ACCESS-SECRET-5678"
COOKIE_VALUE = "COOKIE-SECRET-9999"


def _state() -> dict:
    state = AppState(
        registrations={
            "amazon.de": AppRegistration(
                device_serial="SERIALSECRET0001",
                device_name="Paket-Zentrale",
                refresh_token=REFRESH,
                access_token=ACCESS,
                access_expires_at=2000.0,
                registered_at=1000.0,
                last_token_refresh_ok=1500.0,
            )
        },
        shops={
            "amazon.de": ShopCookies(
                registration="amazon.de",
                obtained_at=1600.0,
                cookies=(
                    CookieRecord("session-id", COOKIE_VALUE, ".amazon.de", expires=5000.0),
                    CookieRecord("at-acbde", COOKIE_VALUE, ".amazon.de", expires=3000.0),
                ),
            )
        },
    )
    return state.to_dict()


def _run(hass, entry) -> dict:
    return asyncio.run(async_get_config_entry_diagnostics(hass, entry))


def _entry(data: dict):
    return SimpleNamespace(entry_id="e1", title="Amazon", data=data)


def test_amazon_app_section_has_no_values():
    trace = LoginTrace()
    trace.event("amazon_login_start", profile="alexa_ios", stores=1, has_totp=False, flow="user")
    hass = SimpleNamespace(data={DOMAIN: {"amazon_trace": {"e1": trace}}})
    entry = _entry(
        {
            "provider": "amazon",
            "auth_method": "app",
            "password": "PASSWORT-GEHEIM",
            "amazon_app": _state(),
        }
    )
    result = _run(hass, entry)
    text = json.dumps(result)
    for secret in (REFRESH, ACCESS, COOKIE_VALUE, "SERIALSECRET0001", "PASSWORT-GEHEIM"):
        assert secret not in text
    section = result["amazon_app"]
    reg = section["registrations"]["amazon.de"]
    assert reg["has_refresh_token"] is True and reg["has_access_token"] is True
    assert reg["access_expires_at"] == 2000.0
    shop = section["shops"]["amazon.de"]
    assert shop["cookie_count"] == 2 and shop["cookie_min_expires"] == 3000.0
    assert [h["step"] for h in result["login_history"]] == [10]


def test_history_is_capped_at_50():
    trace = LoginTrace()
    for _ in range(80):
        trace.event("amazon_login_start", profile="alexa_ios", stores=1, has_totp=False, flow="user")
    hass = SimpleNamespace(data={DOMAIN: {"amazon_trace": {"e1": trace}}})
    result = _run(hass, _entry({"provider": "amazon", "amazon_app": _state()}))
    assert len(result["login_history"]) == 50


def test_legacy_entry_has_no_amazon_section():
    hass = SimpleNamespace(data={})
    result = _run(hass, _entry({"provider": "amazon", "token": "x"}))
    assert "amazon_app" not in result and "login_history" not in result


def test_unreadable_state_reports_flag_only():
    hass = SimpleNamespace(data={})
    result = _run(hass, _entry({"provider": "amazon", "amazon_app": {"version": 99}}))
    assert result["amazon_app"] == {"state_readable": False}
