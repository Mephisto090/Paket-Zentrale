"""Property test for ``AppAuthAdapter`` (Task 4.3).

Uses ``FakeHttp`` (no network access).
"""

from __future__ import annotations

import asyncio

from hypothesis import given, settings
from hypothesis import strategies as st

from custom_components.paket_zentrale.providers.amazon.app_errors import AppAuthFailure, Reason
from custom_components.paket_zentrale.providers.amazon.app_models import (
    AppRegistration,
    AppState,
)
from custom_components.paket_zentrale.providers.amazon.app_session import AppAuthAdapter
from custom_components.paket_zentrale.providers.amazon.auth import AmazonSession
from custom_components.paket_zentrale.providers.amazon.diagnostics_log import LoginTrace
from fakes import FakeHttp, FakeResponse

REFRESH = "Atnr|refresh-secret-token"
SHOPS = ["amazon.de", "amazon.fr", "amazon.it"]

# One step = (shop, response status of the exchange, login page afterwards).
_step = st.tuples(
    st.sampled_from(SHOPS),
    st.sampled_from([200, 200, 500, 429, 403]),
    st.booleans(),
)
_cycles = st.lists(st.lists(_step, min_size=0, max_size=8), min_size=1, max_size=4)


def _state() -> AppState:
    reg = AppRegistration(
        device_serial="SERIAL0123456789ABCDEF",
        device_name="Paket-Zentrale",
        refresh_token=REFRESH,
    )
    return AppState(registrations={"amazon.de": reg})


def _ok(url: str) -> FakeResponse:
    domain = next((f".{s}" for s in SHOPS if s in url), ".amazon.de")
    cookies = {domain: [{"Name": "session-id", "Value": '"sid"', "Path": "/", "Secure": True}]}
    return FakeResponse(200, json_data={"response": {"tokens": {"cookies": cookies}}})


# Feature: amazon-app-login, Property 11: Höchstens ein Cookie-Tausch je Shop und Zyklus
# Validates: Requirements 4.1, 4.3, 4.6, 16.4
@settings(max_examples=100, deadline=None)
@given(cycles=_cycles)
def test_at_most_one_exchange_per_shop_and_cycle(cycles):
    async def run():
        status = {"value": 200}

        def handler(method, url, kw):
            if status["value"] == 200:
                return _ok(url)
            return FakeResponse(status["value"], json_data={})

        http = FakeHttp(handler)
        adapter = AppAuthAdapter(_state(), list(SHOPS), LoginTrace(strict=True))
        valid = dict.fromkeys(SHOPS, False)  # model: usable cookies stored
        for cycle in cycles:
            adapter.begin_cycle()
            exchanged: set[str] = set()
            limited = False  # 429 seen: no further request in this cycle (16.3)
            for shop, code, login_page in cycle:
                status["value"] = code
                before = len(http.posts())
                error = None
                try:
                    await adapter.async_ensure_session(http, shop)
                except AppAuthFailure as err:
                    error = err
                new_posts = len(http.posts()) - before

                if limited:
                    assert new_posts == 0
                    assert error is not None and error.reason is Reason.RATE_LIMITED
                    continue
                if error is not None and error.reason is Reason.RATE_LIMITED:
                    limited = True
                    exchanged.add(shop)
                    valid[shop] = False
                    continue
                if valid[shop]:
                    assert new_posts == 0 and error is None
                elif shop in exchanged:
                    assert new_posts == 0
                    assert error is not None and error.reason is Reason.EXCHANGE_INSUFFICIENT
                else:
                    assert new_posts == 1
                    exchanged.add(shop)
                    valid[shop] = error is None
                    if error is not None:
                        assert error.reason is not Reason.EXCHANGE_INSUFFICIENT

                if error is None and login_page:
                    adapter.session = AmazonSession({})  # order page showed login
                    valid[shop] = False
            # Never more than one exchange per shop in a cycle (checked per step above).
            assert len(exchanged) <= len(SHOPS)

    asyncio.run(run())
