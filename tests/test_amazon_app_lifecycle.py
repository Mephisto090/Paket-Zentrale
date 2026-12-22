"""Example tests for the ``AppAuthAdapter`` lifecycle (Task 10.1)."""

from __future__ import annotations

import asyncio

import pytest

from custom_components.paket_zentrale.providers.amazon.app_errors import AppAuthFailure, Reason
from custom_components.paket_zentrale.providers.amazon.app_models import (
    AppRegistration,
    AppState,
    CookieRecord,
    ShopCookies,
)
from custom_components.paket_zentrale.providers.amazon.app_session import AppAuthAdapter
from custom_components.paket_zentrale.providers.amazon.diagnostics_log import LoginTrace
from fakes import FakeHttp, FakeResponse

NOW = 1_800_000_000.0


def _state(expires: float | None = None, with_cookie: bool = False) -> AppState:
    reg = AppRegistration(device_serial="SERIAL", device_name="Paket-Zentrale", refresh_token="rt-old")
    shops = {}
    if with_cookie:
        shops["amazon.de"] = ShopCookies(
            registration="amazon.de",
            cookies=(CookieRecord(name="session-id", value="old", domain=".amazon.de", expires=expires),),
        )
    return AppState(registrations={"amazon.de": reg}, shops=shops)


def _exchange_ok(method, url, kw):
    cookies = {".amazon.de": [{"Name": "session-id", "Value": "new", "Path": "/", "Secure": True}]}
    return FakeResponse(200, json_data={"response": {"tokens": {"cookies": cookies}}})


def _adapter(state: AppState) -> AppAuthAdapter:
    adapter = AppAuthAdapter(state, ["amazon.de"], LoginTrace(strict=True))
    adapter._now = lambda: NOW
    return adapter


def test_valid_cookies_are_reused_and_state_stays_clean():
    async def go():
        http = FakeHttp(_exchange_ok)
        adapter = _adapter(_state(expires=NOW + 7200, with_cookie=True))
        await adapter.async_ensure_session(http, "www.amazon.de")
        assert http.posts() == []
        assert adapter.dirty is False

    asyncio.run(go())


def test_cookies_expiring_within_an_hour_are_exchanged():
    async def go():
        http = FakeHttp(_exchange_ok)
        adapter = _adapter(_state(expires=NOW + 600, with_cookie=True))
        session = await adapter.async_ensure_session(http, "amazon.de")
        assert len(http.posts()) == 1
        assert session.cookies["session-id"] == "new"
        assert adapter.dirty is True

    asyncio.run(go())


def test_rate_limit_stops_the_cycle_until_next_cycle():
    async def go():
        responses = {"code": 429}
        http = FakeHttp(lambda m, u, k: FakeResponse(responses["code"], json_data={}))
        adapter = _adapter(_state())
        adapter.begin_cycle()
        with pytest.raises(AppAuthFailure) as first:
            await adapter.async_ensure_session(http, "amazon.de")
        assert first.value.reason is Reason.RATE_LIMITED
        with pytest.raises(AppAuthFailure) as second:
            await adapter.async_ensure_session(http, "amazon.fr")
        assert second.value.reason is Reason.RATE_LIMITED
        assert len(http.requests) == 1

        adapter.begin_cycle()
        responses["code"] = 200
        http.handler = _exchange_ok
        await adapter.async_ensure_session(http, "amazon.de")
        assert len(http.requests) == 2

    asyncio.run(go())


def test_refresh_rotation_is_adopted_and_marks_dirty():
    async def go():
        payload = {"access_token": "at-new", "expires_in": 3600, "refresh_token": "rt-new"}
        http = FakeHttp(lambda m, u, k: FakeResponse(200, json_data=payload))
        adapter = _adapter(_state())
        await adapter.async_refresh_access_token(http, "amazon.de")
        assert adapter.state.registrations["amazon.de"].refresh_token == "rt-new"
        assert adapter.dirty is True

    asyncio.run(go())


def test_refresh_without_rotation_keeps_refresh_token():
    async def go():
        http = FakeHttp(
            lambda m, u, k: FakeResponse(200, json_data={"access_token": "at", "expires_in": 3600})
        )
        adapter = _adapter(_state())
        await adapter.async_refresh_access_token(http, "amazon.de")
        assert adapter.state.registrations["amazon.de"].refresh_token == "rt-old"

    asyncio.run(go())


def test_rejection_on_two_consecutive_cycles_is_permanent():
    async def go():
        http = FakeHttp(lambda m, u, k: FakeResponse(403, json_data={}))
        adapter = _adapter(_state())
        adapter.begin_cycle()
        with pytest.raises(AppAuthFailure) as first:
            await adapter.async_ensure_session(http, "amazon.de")
        assert first.value.reason is not Reason.TOKEN_REJECTED
        adapter.begin_cycle()
        with pytest.raises(AppAuthFailure) as second:
            await adapter.async_ensure_session(http, "amazon.de")
        assert second.value.reason is Reason.TOKEN_REJECTED

    asyncio.run(go())


def test_invalid_token_code_is_permanent_immediately():
    async def go():
        http = FakeHttp(
            lambda m, u, k: FakeResponse(
                400, json_data={"response": {"error": {"code": "InvalidToken"}}}
            )
        )
        adapter = _adapter(_state())
        adapter.begin_cycle()
        with pytest.raises(AppAuthFailure) as err:
            await adapter.async_ensure_session(http, "amazon.de")
        assert err.value.reason is Reason.TOKEN_REJECTED

    asyncio.run(go())
