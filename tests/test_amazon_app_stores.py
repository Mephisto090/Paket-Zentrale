"""Property test for shop assignment and error isolation (Task 4.4, Property 12).

Uses ``AmazonProvider``/``AmazonClient``/``AppAuthAdapter`` with ``FakeHttp``
(no network access).
"""

from __future__ import annotations

import asyncio
from urllib.parse import urlsplit

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from custom_components.paket_zentrale.providers.amazon.app_models import (
    STORES,
    AppRegistration,
    AppState,
    cookie_domain_matches,
    normalize_stores,
    store_domain,
)
from custom_components.paket_zentrale.providers.amazon.provider import AmazonProvider
from custom_components.paket_zentrale.providers.base import ProviderUnavailable
from fakes import ORDER_PAGE, FakeHttp, FakeResponse

ALL_STORES = list(STORES)
REFRESH = "Atnr|refresh-secret-token"

# Light tests (pure functions): 100 runs. The fetch test runs a full provider
# cycle with an event loop and up to nine shops per example, so it is limited
# to 50 runs to keep the suite fast; the input space (subset x outcome per
# shop) is small and well covered by that many examples.
LIGHT = settings(max_examples=100, deadline=None)
HEAVY = settings(max_examples=50, deadline=None)


def _config(stores: list[str]) -> dict:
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
        "amazon_stores": ",".join(stores),
        "account_name": "Test",
    }


def _exchange_cookies(shop: str) -> dict:
    """Exchange answer for ``shop`` with cookies of mixed domains."""
    own = store_domain(shop)
    other = next(s for s in ALL_STORES if s != shop)
    entry = lambda name, value: {"Name": name, "Value": value, "Path": "/", "Secure": True}  # noqa: E731
    return {
        own: [entry("session-id", f"sid-{shop}"), entry("ubid", f"ubid-{shop}")],
        f"sub.{own.lstrip('.')}": [entry("sub-cookie", f"sub-{shop}")],
        store_domain(other): [entry("session-id", f"other-{other}"), entry("other-only", "x")],
        ".evil.example": [entry("session-id", "evil"), entry("foreign", "y")],
        f"{own.lstrip('.')}.evil.example": [entry("lookalike", "z")],
    }


def _handler(failures: dict[str, int]):
    def handler(method: str, url: str, kwargs: dict) -> FakeResponse:
        if method == "POST":
            shop = (urlsplit(url).hostname or "").removeprefix("www.")
            if shop in failures:
                return FakeResponse(failures[shop], json_data={})
            return FakeResponse(
                200, json_data={"response": {"tokens": {"cookies": _exchange_cookies(shop)}}}
            )
        return FakeResponse(200, body=ORDER_PAGE)

    return handler


def _run(stores: list[str], failures: dict[str, int]) -> tuple[AmazonProvider, list | None]:
    provider = AmazonProvider(None, None, None, _config(stores))

    async def run():
        http = FakeHttp(_handler(failures))
        try:
            return await provider.async_fetch(http)
        except ProviderUnavailable:
            return None

    return provider, asyncio.run(run())


@st.composite
def _scenario(draw):
    stores = draw(st.lists(st.sampled_from(ALL_STORES), min_size=1, max_size=9, unique=True))
    failures = {
        s: draw(st.sampled_from([500, 502, 503]))
        for s in stores
        if draw(st.booleans())
    }
    return stores, failures


# Feature: amazon-app-login, Property 12: Shop-Zuordnung und Fehlerisolierung
# Validates: Requirements 4.2, 13.1, 13.2, 13.3, 13.5
@HEAVY
@given(_scenario())
def test_cookies_match_shop_and_errors_are_isolated(scenario):
    stores, failures = scenario
    provider, parcels = _run(stores, failures)
    ok = [s for s in stores if s not in failures]
    adapter = provider._adapter
    assert adapter is not None
    shops = adapter.state.shops

    # Assignment: only cookies of the shop's own domain are stored.
    for shop, cookies in shops.items():
        assert shop in ok
        assert cookies.cookies, shop
        for record in cookies.cookies:
            assert cookie_domain_matches(record.domain, store_domain(shop)), (shop, record)
        names = {r.name: r.value for r in cookies.cookies}
        assert names["session-id"] == f"sid-{shop}"
        assert not {"other-only", "foreign", "lookalike"} & set(names)

    # Isolation: failed shops leave no cookies, successful ones are unaffected
    # by the failures (same result as in a run where every shop succeeds).
    assert set(shops) == set(ok)
    reference, _parcels = _run(ok, {}) if ok else (None, None)
    for shop in ok:
        assert shops[shop].cookies == reference._adapter.state.shops[shop].cookies

    # Errors are attributed to exactly the failed shops; all failing raises.
    assert set(provider.store_errors) == {f"www.{s}" for s in failures}
    if ok:
        assert parcels is not None and len(parcels) >= 1
    else:
        assert parcels is None


_JUNK = ["", " ", "amazon.com", "foo", "amazon.co.uk", "amazon", "evil.example"]


@st.composite
def _store_text(draw):
    items = draw(
        st.lists(st.one_of(st.sampled_from(ALL_STORES), st.sampled_from(_JUNK)), max_size=12)
    )
    out = []
    for item in items:
        if draw(st.booleans()):
            item = item.upper()
        if draw(st.booleans()):
            item = f"www.{item}"
        out.append(f" {item} " if draw(st.booleans()) else item)
    return ",".join(out)


# Feature: amazon-app-login, Property 12: Shop-Zuordnung und Fehlerisolierung (Normalisierung)
# Validates: Requirements 4.2, 13.1, 13.5
@LIGHT
@given(_store_text())
def test_normalize_stores_is_closed_and_idempotent(text):
    result = normalize_stores(text)
    assert result
    assert set(result) <= set(STORES)
    assert len(result) == len(set(result))
    assert normalize_stores(",".join(result)) == result
    # Unknown input falls back to the default shop, never to something else.
    known = [s for s in result if s in text.lower()]
    if not known:
        assert result == ["amazon.de"]


# Feature: amazon-app-login, Property 12: Shop-Zuordnung und Fehlerisolierung (Provider)
# Validates: Requirements 4.2, 13.1
@LIGHT
@given(
    st.lists(st.sampled_from(ALL_STORES), max_size=9, unique=True),
    st.lists(st.sampled_from(_JUNK), max_size=3),
)
def test_provider_stores_follow_normalization(stores, junk):
    raw = ",".join(s.upper() if i % 2 else f" {s} " for i, s in enumerate(stores + junk))
    provider = AmazonProvider(None, None, None, {"amazon_stores": raw})
    assert provider._stores() == [f"www.{s}" for s in normalize_stores(raw)]
