"""Example tests for adapter and coordinator behaviour of the app login (Task 10.3).

Runs the real ``PaketZentraleCoordinator._async_update_data`` and
``_persist_provider_session`` against a real ``AmazonProvider`` with ``FakeHttp``
(no network access). Parts of the coordinator that are not under test
(registry, Home Assistant core) are replaced by small stand-ins.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from aiohttp import ClientConnectionError
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.paket_zentrale.const import CONF_AMAZON_APP, DOMAIN
from custom_components.paket_zentrale.coordinator import PaketZentraleCoordinator
from custom_components.paket_zentrale.providers.amazon.app_models import (
    AppRegistration,
    AppState,
)
from custom_components.paket_zentrale.providers.amazon.provider import AmazonProvider
from fakes import ORDER_PAGE, FakeHttp, FakeResponse

REFRESH = "Atnr|refresh-secret-token"


def _app_data(stores: str = "amazon.de") -> dict:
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
        "provider": "amazon",
        "auth_method": "app",
        CONF_AMAZON_APP: state.to_dict(),
        "amazon_stores": stores,
        "account_name": "Test",
    }


def _exchange_ok(url: str) -> FakeResponse:
    domain = ".amazon.fr" if "amazon.fr" in url else ".amazon.de"
    cookies = {domain: [{"Name": "session-id", "Value": "sid-value", "Path": "/", "Secure": True}]}
    return FakeResponse(200, json_data={"response": {"tokens": {"cookies": cookies}}})


class _Registry:
    """Minimal stand-in for ``ParcelRegistry``."""

    def __init__(self) -> None:
        self.parcels: list = []

    async def async_load(self) -> None:
        return None

    async def async_save(self) -> None:
        return None

    def merge(self, parcels) -> None:
        self.parcels = list(parcels)

    def archive_due(self) -> None:
        return None

    def snapshot(self) -> dict:
        return {}

    def all(self) -> list:
        return [{"status": p.status} for p in self.parcels]

    def active(self) -> list:
        return self.all()

    def visible(self) -> list:
        return self.all()


class _ProviderWithFakeHttp:
    """Hands ``FakeHttp`` to the real provider instead of the aiohttp session."""

    def __init__(self, provider: AmazonProvider, handler) -> None:
        self._provider = provider
        self.handler = handler
        self.http: FakeHttp | None = None

    def __getattr__(self, name: str):
        return getattr(self._provider, name)

    def timeout(self):
        return None

    async def async_fetch(self, _session):
        if self.http is None:
            self.http = FakeHttp(self.handler)
        return await self._provider.async_fetch(self.http)

    def posts(self) -> list:
        return self.http.posts() if self.http else []

    def requests(self) -> list:
        return self.http.requests if self.http else []


class _Harness:
    """Coordinator stand-in around a real provider and a recording config entry."""

    def __init__(self, data: dict, handler) -> None:
        self.entry = SimpleNamespace(entry_id="entry1", data=dict(data))
        self.updates = 0

        def update_entry(target, data):
            target.data = data
            self.updates += 1

        self.provider = _ProviderWithFakeHttp(
            AmazonProvider(None, None, None, dict(self.entry.data)), handler
        )
        fake = SimpleNamespace(
            entry=self.entry,
            provider=self.provider,
            provider_name="amazon",
            hass=SimpleNamespace(
                data={},
                config_entries=SimpleNamespace(async_update_entry=update_entry),
            ),
            registry=_Registry(),
            status_changes=[],
            provider_error=None,
            authentication_required=False,
            provider_auth_stage="idle",
            last_update_success_time=None,
            provider_status_counts={},
            registry_status_counts={},
            registry_active_count=0,
            registry_visible_count=0,
            _first_update_done=False,
            debug_logging=False,
        )
        fake._debug = lambda *a, **k: None
        fake._capture_provider_auth_stage = lambda: PaketZentraleCoordinator._capture_provider_auth_stage(fake)
        fake._persist_provider_session = lambda: PaketZentraleCoordinator._persist_provider_session(fake)
        fake._detect_status_changes = lambda prev: []
        self.fake = fake

    def update(self):
        return asyncio.run(PaketZentraleCoordinator._async_update_data(self.fake))


def _ok_handler(method: str, url: str, kwargs: dict) -> FakeResponse:
    if method == "POST":
        return _exchange_ok(url)
    return FakeResponse(200, body=ORDER_PAGE)


def test_cookies_are_exchanged_only_when_needed_and_persisted():
    harness = _Harness(_app_data(), _ok_handler)
    harness.update()
    assert len(harness.provider.posts()) == 1
    stored = harness.entry.data[CONF_AMAZON_APP]
    assert stored["shops"]["amazon.de"]["cookies"][0]["name"] == "session-id"
    assert harness.updates == 1

    # Second cycle: cookies valid, no exchange, no change, no write.
    harness.update()
    assert len(harness.provider.posts()) == 1
    assert harness.updates == 1


def test_rotated_refresh_token_is_persisted():
    harness = _Harness(_app_data(), _ok_handler)
    harness.update()

    payload = {"access_token": "at", "expires_in": 3600, "refresh_token": "Atnr|rotated-token"}

    async def rotate():
        http = FakeHttp(lambda m, u, k: FakeResponse(200, json_data=payload))
        await harness.provider._provider._adapter.async_refresh_access_token(http, "amazon.de")

    asyncio.run(rotate())
    harness.update()
    stored = AppState.from_dict(harness.entry.data[CONF_AMAZON_APP])
    assert stored.registrations["amazon.de"].refresh_token == "Atnr|rotated-token"
    assert harness.updates == 2


def test_restart_reuses_stored_cookies_without_password_login():
    first = _Harness(_app_data(), _ok_handler)
    first.update()

    # "Restart": new provider built from the persisted entry data.
    restarted = _Harness(first.entry.data, _ok_handler)
    parcels = restarted.update()
    assert len(parcels) == 1
    assert restarted.provider.posts() == []
    assert all("/ap/signin" not in url for _m, url, _k in restarted.provider.requests())
    assert restarted.updates == 0


def test_rate_limit_stops_the_cycle_without_reauth():
    def handler(method, url, kwargs):
        if method == "POST":
            return FakeResponse(429, json_data={})
        return FakeResponse(200, body=ORDER_PAGE)

    harness = _Harness(_app_data("amazon.de,amazon.fr"), handler)
    with pytest.raises(UpdateFailed):
        harness.update()
    # The second shop is not even tried.
    assert len(harness.provider.requests()) == 1
    assert harness.fake.authentication_required is False


def test_failing_shop_does_not_stop_other_shops():
    def handler(method, url, kwargs):
        if method == "POST":
            if "amazon.fr" in url:
                return FakeResponse(503, json_data={})
            return _exchange_ok(url)
        return FakeResponse(200, body=ORDER_PAGE)

    harness = _Harness(_app_data("amazon.de,amazon.fr"), handler)
    parcels = harness.update()
    assert len(parcels) == 1
    assert list(harness.provider.store_errors) == ["www.amazon.fr"]
    assert harness.fake.authentication_required is False
    assert CONF_AMAZON_APP in harness.entry.data
    assert harness.entry.data[CONF_AMAZON_APP]["shops"].get("amazon.de")


def test_token_rejected_in_two_cycles_requests_reauth():
    harness = _Harness(_app_data(), lambda m, u, k: FakeResponse(403, json_data={}))
    with pytest.raises(UpdateFailed):
        harness.update()
    assert harness.fake.authentication_required is False
    with pytest.raises(ConfigEntryAuthFailed):
        harness.update()
    assert harness.fake.authentication_required is True


@pytest.mark.parametrize("status", [500, 502, 503])
def test_transient_server_errors_never_trigger_reauth(status):
    harness = _Harness(_app_data(), lambda m, u, k: FakeResponse(status, json_data={}))
    before = dict(harness.entry.data)
    for _ in range(3):
        with pytest.raises(UpdateFailed):
            harness.update()
    assert harness.fake.authentication_required is False
    assert harness.entry.data == before
    assert harness.updates == 0


def test_network_error_never_triggers_reauth():
    def handler(method, url, kwargs):
        if method == "POST":
            return ClientConnectionError("boom")
        return FakeResponse(200, body=ORDER_PAGE)

    harness = _Harness(_app_data(), handler)
    for _ in range(3):
        with pytest.raises(UpdateFailed):
            harness.update()
    assert harness.fake.authentication_required is False


def test_order_page_rejection_is_transient_and_keeps_data():
    def handler(method, url, kwargs):
        if method == "POST":
            return _exchange_ok(url)
        return FakeResponse(403, body="")

    harness = _Harness(_app_data(), handler)
    for _ in range(2):
        with pytest.raises(UpdateFailed):
            harness.update()
    assert harness.fake.authentication_required is False


def test_trace_is_registered_for_diagnostics():
    harness = _Harness(_app_data(), _ok_handler)
    harness.update()
    assert harness.fake.hass.data[DOMAIN]["amazon_trace"]["entry1"] is not None
