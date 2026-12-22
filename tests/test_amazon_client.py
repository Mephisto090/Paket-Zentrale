"""Bug-Condition-Exploration: Amazon-Abruf und Config-Flow (Task 1).

Kodiert das ERWARTETE Verhalten (A6 bis A10); auf unfixed Code müssen die Tests
fehlschlagen.

**Validates: Requirements 1.4, 1.5, 1.6, 1.7, 2.4, 2.5, 2.6, 2.7**
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import patch

import pytest
from aiohttp import ClientConnectionError
from hypothesis import HealthCheck, given, settings, strategies as st

from custom_components.paket_zentrale.config_flow import PaketZentraleConfigFlow
from custom_components.paket_zentrale.const import (
    CONF_AMAZON_STORES,
    CONF_AMAZON_TOTP_SECRET,
    CONF_PASSWORD,
    CONF_USERNAME,
)
from custom_components.paket_zentrale.providers.amazon.auth import AmazonAuth, AmazonSession
from custom_components.paket_zentrale.providers.amazon.client import AmazonClient
from custom_components.paket_zentrale.providers.base import ProviderAuthError, ProviderUnavailable
from fakes import ORDER_PAGE, FakeHttp, FakeResponse

PBT = settings(max_examples=12, deadline=None, suppress_health_check=[HealthCheck.too_slow])
TOKEN = st.from_regex(r"[A-Za-z0-9]{6,16}", fullmatch=True)


def _client(cookies: dict[str, str] | None = None) -> tuple[AmazonAuth, AmazonClient]:
    auth = AmazonAuth(AmazonSession(cookies or {"session-id": "alt"}), "u@example.invalid", "pw-test")
    return auth, AmazonClient(auth, ["www.amazon.de"], "konto")


def _fetch(handler, cookies=None):
    holder: dict = {}

    async def run():
        auth, client = _client(cookies)
        http = FakeHttp(handler)
        holder["auth"], holder["http"] = auth, http
        return await client.async_fetch(http)

    result = asyncio.run(run())
    return result, holder["auth"], holder["http"]


# ---------------------------------------------------------------- A7 (1.6 / 2.6)
@PBT
@given(token=TOKEN)
def test_fetch_sends_browser_user_agent(token):
    def handler(method, url, kwargs):
        return FakeResponse(body=ORDER_PAGE, set_cookies={"session-token": token})

    _, _, http = _fetch(handler)
    get_headers = [kw["headers"] for m, _u, kw in http.requests if m == "GET"][0]
    assert "Mozilla" in get_headers.get("User-Agent", "")


# ---------------------------------------------------------------- A8 (1.7 / 2.7)
@PBT
@given(token=TOKEN)
def test_rotated_cookies_are_taken_into_session_data(token):
    def handler(method, url, kwargs):
        return FakeResponse(body=ORDER_PAGE, set_cookies={"session-token": token})

    _, auth, _ = _fetch(handler)
    assert token in json.dumps(auth.session.as_dict())


# ---------------------------------------------------------------- A4 (1.4 / 2.4)
@PBT
@given(error=st.sampled_from([ClientConnectionError("down"), TimeoutError()]))
def test_fetch_network_errors_become_provider_unavailable(error):
    with pytest.raises(ProviderUnavailable):
        _fetch(lambda method, url, kwargs: error)


# ---------------------------------------------------------------- A9/A10 (1.5 / 2.5)
_SCENARIOS = [
    ("captcha_required", ProviderUnavailable("captcha"), "amazon_captcha_required"),
    ("provider_unavailable", ProviderUnavailable("HTTP 503"), "amazon_unavailable"),
    ("login_rejected", ProviderAuthError("rejected"), "amazon_credentials_rejected"),
    ("credentials_submitted", ClientConnectionError("down"), "amazon_unavailable"),
]


@PBT
@given(scenario=st.sampled_from(_SCENARIOS), user=st.from_regex(r"[a-z]{3,8}@example\.invalid", fullmatch=True))
def test_config_flow_shows_concrete_cause_and_retry_form(scenario, user):
    stage, error, expected_key = scenario

    async def failing_login(self, http, store, otp=None):
        self.auth_stage = stage
        raise error

    async def run():
        flow = PaketZentraleConfigFlow()
        flow._provider = "amazon"
        flow._amazon_data = {CONF_USERNAME: user, CONF_PASSWORD: "pw-test", CONF_AMAZON_STORES: "amazon.de"}
        with patch.object(AmazonAuth, "async_ensure_session", failing_login):
            return await flow._async_amazon_login()

    result = asyncio.run(run())
    assert result["errors"]["base"] == expected_key
    fields = {str(key) for key in result["data_schema"].schema}
    assert {CONF_USERNAME, CONF_PASSWORD} <= fields


@pytest.mark.parametrize(
    ("stage", "expected_key"),
    [("unknown_page", "amazon_unknown_page"), ("otp_rejected", "amazon_otp_rejected")],
)
def test_config_flow_with_totp_secret_shows_cause_not_manual_otp(stage, expected_key):
    async def failing_login(self, http, store, otp=None):
        self.auth_stage = stage
        raise ProviderAuthError("Amazon returned an unrecognized page after OTP")

    async def run():
        flow = PaketZentraleConfigFlow()
        flow._provider = "amazon"
        flow._amazon_data = {
            CONF_USERNAME: "u@example.invalid",
            CONF_PASSWORD: "pw-test",
            CONF_AMAZON_STORES: "amazon.de",
            CONF_AMAZON_TOTP_SECRET: "JBSWY3DPEHPK3PXP",
        }
        with patch.object(AmazonAuth, "async_ensure_session", failing_login):
            return await flow._async_amazon_login()

    result = asyncio.run(run())
    assert result["step_id"] == "credentials"
    assert result["errors"]["base"] == expected_key
