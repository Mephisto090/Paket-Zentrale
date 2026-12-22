"""Example tests for the app-login wiring in ``AmazonProvider``/``AmazonClient`` (Task 4.2).

Uses ``FakeHttp`` (no network access).
"""
from __future__ import annotations

import asyncio

import pytest

from custom_components.paket_zentrale.providers.amazon.app_models import (
    AppRegistration,
    AppState,
)
from custom_components.paket_zentrale.providers.amazon.provider import AmazonProvider
from custom_components.paket_zentrale.providers.base import ProviderAuthError, ProviderUnavailable
from fakes import ORDER_PAGE, FakeHttp, FakeResponse

REFRESH = "Atnr|refresh-secret-token"


def _config(stores: str = "amazon.de") -> dict:
    state = AppState(
        registrations={
            "amazon.de": AppRegistration(
                device_serial="SERIAL0123456789ABCDEF",
                device_name="Paket-Zentrale",
                refresh_token=REFRESH,
            )
        }
    )
    return {
        "auth_method": "app",
        "amazon_app": state.to_dict(),
        "amazon_stores": stores,
        "account_name": "Test",
    }


def _exchange_ok(url: str) -> FakeResponse:
    domain = ".amazon.fr" if "amazon.fr" in url else ".amazon.de"
    cookies = {domain: [{"Name": "session-id", "Value": "sid-value", "Path": "/", "Secure": True}]}
    return FakeResponse(200, json_data={"response": {"tokens": {"cookies": cookies}}})


def _handler(fail_fr: int | None = None, fail_all: int | None = None):
    def handler(method: str, url: str, kwargs: dict) -> FakeResponse:
        if method == "POST":
            if fail_all is not None or (fail_fr is not None and "amazon.fr" in url):
                return FakeResponse(fail_all or fail_fr, json_data={})
            return _exchange_ok(url)
        return FakeResponse(200, body=ORDER_PAGE)

    return handler


class _Http:
    """Lazy FakeHttp: the CookieJar needs a running loop, so build it inside it."""

    def __init__(self, handler) -> None:
        self.handler = handler
        self.http: FakeHttp | None = None

    @property
    def requests(self) -> list:
        return self.http.requests if self.http else []

    def posts(self) -> list:
        return self.http.posts() if self.http else []


def _fetch(provider: AmazonProvider, http: _Http) -> list:
    async def run():
        if http.http is None:
            http.http = FakeHttp(http.handler)
        return await provider.async_fetch(http.http)

    return asyncio.run(run())


def test_app_method_uses_adapter_and_exposes_state():
    provider = AmazonProvider(None, None, None, _config())
    http = _Http(_handler())
    parcels = _fetch(provider, http)
    assert len(parcels) == 1
    assert provider.session_data == {}
    state = provider.app_state
    assert state is not None
    assert state["shops"]["amazon.de"]["cookies"][0]["name"] == "session-id"
    assert provider.store_errors == {}
    # Step 95 hook wrote into the trace.
    assert any(item.event == "amazon_orders_fetch" for item in provider._trace.history)


def test_adapter_is_kept_across_cycles():
    provider = AmazonProvider(None, None, None, _config())
    http = _Http(_handler())
    _fetch(provider, http)
    first = provider._adapter
    _fetch(provider, http)
    assert provider._adapter is first
    # Cookies are valid in cycle two: only one exchange POST in total.
    assert len(http.posts()) == 1


def test_two_cycle_rule_survives_between_cycles():
    provider = AmazonProvider(None, None, None, _config())
    http = _Http(_handler(fail_all=403))
    with pytest.raises(ProviderUnavailable):
        _fetch(provider, http)
    with pytest.raises(ProviderAuthError):
        _fetch(provider, http)


def test_store_error_is_isolated_per_shop():
    provider = AmazonProvider(None, None, None, _config("amazon.de,amazon.fr"))
    http = _Http(_handler(fail_fr=503))
    parcels = _fetch(provider, http)
    assert len(parcels) == 1
    assert list(provider.store_errors) == ["www.amazon.fr"]


def test_all_shops_failing_raises():
    provider = AmazonProvider(None, None, None, _config("amazon.de,amazon.fr"))
    http = _Http(_handler(fail_all=503))
    with pytest.raises(ProviderUnavailable):
        _fetch(provider, http)
    assert set(provider.store_errors) == {"www.amazon.de", "www.amazon.fr"}


def test_missing_app_block_requests_reauth():
    config = _config()
    config.pop("amazon_app")
    provider = AmazonProvider(None, None, None, config)
    with pytest.raises(ProviderAuthError):
        _fetch(provider, _Http(_handler()))


def test_legacy_without_cookies_does_not_log_in_silently():
    config = {"amazon_stores": "amazon.de", "username": "a@b.de", "password": "pw-secret-1"}
    provider = AmazonProvider("a@b.de", "pw-secret-1", None, config)
    http = _Http(_handler())
    with pytest.raises(ProviderAuthError):
        _fetch(provider, http)
    assert http.requests == []
