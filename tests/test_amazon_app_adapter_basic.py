"""Example tests for ``AppAuthAdapter`` (Task 4.1).

Covers Properties 11 (cookies per shop, matching domain only) and 12 (at most
one exchange per shop and cycle). Uses ``FakeHttp`` (no network access).
"""

from __future__ import annotations

import asyncio

from custom_components.paket_zentrale.providers.amazon.app_errors import AppAuthFailure, Reason
from custom_components.paket_zentrale.providers.amazon.app_models import (
    AppRegistration,
    AppState,
    CookieRecord,
    ShopCookies,
)
from custom_components.paket_zentrale.providers.amazon.app_session import AppAuthAdapter
from custom_components.paket_zentrale.providers.amazon.auth import AmazonSession
from custom_components.paket_zentrale.providers.amazon.diagnostics_log import LoginTrace
from fakes import FakeHttp, FakeResponse

REFRESH = "Atnr|refresh-secret-token"


def _state() -> AppState:
    reg = AppRegistration(
        device_serial="SERIAL0123456789ABCDEF",
        device_name="Paket-Zentrale",
        refresh_token=REFRESH,
    )
    return AppState(registrations={"amazon.de": reg})


def _exchange_ok(url: str) -> FakeResponse:
    domain = ".amazon.fr" if "amazon.fr" in url else ".amazon.de"
    cookies = {
        domain: [{"Name": "session-id", "Value": f'"sid-{domain}"', "Path": "/", "Secure": True}],
        ".evil.example": [{"Name": "foreign", "Value": "x-foreign-value", "Path": "/"}],
    }
    return FakeResponse(200, json_data={"response": {"tokens": {"cookies": cookies}}})


def _adapter(stores=("amazon.de",), state=None) -> AppAuthAdapter:
    return AppAuthAdapter(state or _state(), list(stores), LoginTrace(strict=True))


def test_exchange_stores_only_matching_cookies_per_shop():
    async def run():
        http = FakeHttp(lambda method, url, kw: _exchange_ok(url))
        adapter = _adapter(("amazon.de", "amazon.fr"))
        adapter.begin_cycle()
        de = await adapter.async_ensure_session(http, "amazon.de")
        fr = await adapter.async_ensure_session(http, "amazon.fr")
        return adapter, de, fr, http

    adapter, de, fr, http = asyncio.run(run())
    assert de.cookies == {"session-id": "sid-.amazon.de"}
    assert fr.cookies == {"session-id": "sid-.amazon.fr"}
    shops = adapter.state.shops
    assert [c.domain for c in shops["amazon.de"].cookies] == [".amazon.de"]
    assert [c.domain for c in shops["amazon.fr"].cookies] == [".amazon.fr"]
    assert len(http.posts()) == 2


def test_valid_cookies_are_reused_without_request():
    state = _state()
    state.shops["amazon.de"] = ShopCookies(
        registration="amazon.de",
        cookies=(CookieRecord("session-id", "stored", ".amazon.de", expires=None),),
    )

    async def run():
        http = FakeHttp(lambda *a: _exchange_ok("amazon.de"))
        adapter = _adapter(state=state)
        adapter.begin_cycle()
        session = await adapter.async_ensure_session(http, "amazon.de")
        return adapter, session, http

    adapter, session, http = asyncio.run(run())
    assert session.cookies == {"session-id": "stored"}
    assert http.requests == []
    assert adapter.dirty is False


def test_expiring_cookies_trigger_one_exchange():
    state = _state()
    state.shops["amazon.de"] = ShopCookies(
        registration="amazon.de",
        cookies=(CookieRecord("session-id", "old", ".amazon.de", expires=1.0),),
    )

    async def run():
        http = FakeHttp(lambda method, url, kw: _exchange_ok(url))
        adapter = _adapter(state=state)
        adapter.begin_cycle()
        session = await adapter.async_ensure_session(http, "amazon.de")
        return session, http

    session, http = asyncio.run(run())
    assert session.cookies == {"session-id": "sid-.amazon.de"}
    assert len(http.posts()) == 1


def test_second_exchange_in_same_cycle_is_insufficient_then_next_cycle_allows():
    async def run():
        http = FakeHttp(lambda method, url, kw: _exchange_ok(url))
        adapter = _adapter()
        adapter.begin_cycle()
        await adapter.async_ensure_session(http, "amazon.de")
        adapter.session = AmazonSession({})  # AmazonClient does this on a login page
        error = None
        try:
            await adapter.async_ensure_session(http, "amazon.de")
        except AppAuthFailure as err:
            error = err
        posts_after_cycle = len(http.posts())
        adapter.begin_cycle()
        adapter.session = AmazonSession({})
        await adapter.async_ensure_session(http, "amazon.de")
        return error, posts_after_cycle, len(http.posts())

    error, posts_after_cycle, posts_total = asyncio.run(run())
    assert error is not None and error.reason is Reason.EXCHANGE_INSUFFICIENT
    assert posts_after_cycle == 1
    assert posts_total == 2


def test_state_and_dirty_follow_rotated_cookies():
    async def run():
        http = FakeHttp(lambda method, url, kw: _exchange_ok(url))
        adapter = _adapter()
        assert adapter.dirty is False
        adapter.begin_cycle()
        session = await adapter.async_ensure_session(http, "amazon.de")
        assert adapter.dirty is True
        adapter.mark_clean()
        assert adapter.dirty is False
        session.merge(AmazonSession({"session-id": "rotated"}))
        return adapter

    adapter = asyncio.run(run())
    assert adapter.dirty is True
    assert adapter.state.shops["amazon.de"].cookies[0].value == "rotated"


def test_rejection_in_two_consecutive_cycles_is_permanent():
    async def run():
        http = FakeHttp(lambda method, url, kw: FakeResponse(403, json_data={}))
        adapter = _adapter()
        reasons = []
        for _ in range(2):
            adapter.begin_cycle()
            try:
                await adapter.async_ensure_session(http, "amazon.de")
            except AppAuthFailure as err:
                reasons.append(err.reason)
        return reasons

    reasons = asyncio.run(run())
    assert reasons == [Reason.UNAVAILABLE, Reason.TOKEN_REJECTED]


def test_trace_orders_writes_step_95_line(caplog):
    import logging

    from custom_components.paket_zentrale.providers.amazon.diagnostics_log import LOGGER

    caplog.set_level(logging.DEBUG, logger=LOGGER.name)
    adapter = _adapter()
    adapter.trace_orders("amazon.de", None, "<html></html>", None, 3)
    assert any("event=amazon_orders_fetch" in r.getMessage() for r in caplog.records)
