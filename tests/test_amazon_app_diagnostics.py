"""Property test for the Amazon app diagnostics (task 12.2)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from custom_components.paket_zentrale.const import DOMAIN
from custom_components.paket_zentrale.diagnostics import async_get_config_entry_diagnostics
from custom_components.paket_zentrale.providers.amazon.app_models import (
    AppRegistration,
    AppState,
    CookieRecord,
    ShopCookies,
)
from custom_components.paket_zentrale.providers.amazon.diagnostics_log import LoginTrace

_UPPER = st.text(alphabet="ABCDEFGHIJKLMNOPQRSTUVWXYZ", min_size=10, max_size=24)
_LOWER = st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=8, max_size=20)
_times = st.floats(min_value=1.0, max_value=4e9, allow_nan=False, allow_infinity=False)
_STORES = ["amazon.de", "amazon.com", "amazon.co.uk", "amazon.fr"]


@st.composite
def _scenarios(draw):
    """Entry data with distinct secrets, plus the number of trace events."""
    stores = draw(st.lists(st.sampled_from(_STORES), min_size=1, max_size=3, unique=True))
    secrets: list[str] = []

    def secret(prefix: str) -> str:
        value = prefix + draw(_UPPER)
        secrets.append(value)
        return value

    registrations = {}
    shops = {}
    for store in stores:
        registrations[store] = AppRegistration(
            device_serial=secret("QZXSERIAL"),
            device_name="Paket-Zentrale",
            refresh_token=secret("Atnr|QZXREFRESH"),
            access_token=secret("Atna|QZXACCESS"),
            access_expires_at=draw(_times),
            registered_at=draw(_times),
            last_token_refresh_ok=draw(st.one_of(st.none(), _times)),
        )
        cookies = tuple(
            CookieRecord(
                draw(st.sampled_from(["session-id", "at-acbde", "ubid-acbde"])),
                secret("QZXCOOKIE"),
                "." + store,
                expires=draw(st.one_of(st.none(), _times)),
            )
            for _ in range(draw(st.integers(min_value=0, max_value=4)))
        )
        shops[store] = ShopCookies(
            registration=store,
            obtained_at=draw(_times),
            variant=draw(st.sampled_from(["A", "B"])),
            cookies=cookies,
        )
    data = {
        "provider": "amazon",
        "auth_method": "app",
        "account_name": "Konto",
        "username": "qzx" + draw(_LOWER) + "@example.org",
        "password": secret("QZXPASSWORT"),
        "totp_secret": secret("QZXTOTP"),
        "token": secret("QZXTOKEN"),
        "amazon_app": AppState(registrations=registrations, shops=shops).to_dict(),
    }
    secrets.append(data["username"])
    return data, secrets, stores, draw(st.integers(min_value=0, max_value=80)), draw(st.booleans())


def _run(hass, entry) -> dict:
    return asyncio.run(async_get_config_entry_diagnostics(hass, entry))


# Feature: amazon-app-login, Property 5: Diagnose enthält keine Geheimnisse
# **Validates: Requirements 8.3, 17.11, 17.12**
@settings(
    max_examples=100,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)
@given(_scenarios())
def test_diagnostics_contain_no_secrets(scenario):
    data, secrets, stores, n_events, with_failure = scenario
    trace = LoginTrace()
    for secret in secrets:
        trace.register_secret(secret)
    for _ in range(n_events):
        trace.event(
            "amazon_login_start", profile="alexa_ios", stores=len(stores),
            has_totp=True, flow="user",
        )
    if with_failure:
        trace.failure("amazon_login_password_submit", f"fail {secrets[0]} {data['username']}")
    hass = SimpleNamespace(data={DOMAIN: {"amazon_trace": {"e1": trace}}})
    entry = SimpleNamespace(entry_id="e1", title="Amazon", data=data)

    result = _run(hass, entry)
    text = json.dumps(result)

    for secret in secrets:
        assert secret not in text

    section = result["amazon_app"]
    assert set(section["registrations"]) == set(stores)
    for store in stores:
        stored = data["amazon_app"]["registrations"][store]
        reg = section["registrations"][store]
        assert reg["has_refresh_token"] is True and reg["has_access_token"] is True
        assert reg["access_expires_at"] == stored["access_expires_at"]
        shop = section["shops"][store]
        assert shop["cookie_count"] == len(data["amazon_app"]["shops"][store]["cookies"])

    expected = min(n_events + (1 if with_failure else 0), 50)
    assert len(result["login_history"]) == expected
