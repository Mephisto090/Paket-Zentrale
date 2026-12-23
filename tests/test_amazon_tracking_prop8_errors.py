"""Property 8 der Spec amazon-tracking-stops-diagnostics: Fehler der Probe ändern nichts.

# Feature: amazon-tracking-stops-diagnostics, Property 8: Fehler der Probe ändern nichts

**Validates: Requirements 4.5, 4.6, 7.1, 7.2, 7.3, 7.4, 7.5**

Verglichen wird ein Abruf mit ausgeschaltetem Debug (keine Probe) mit einem Abruf
mit Debug und fehlerhafter Tracking-Probe: Parcels, ``store_errors``, ``auth_stage``,
``app_state.to_dict()`` und der Inhalt des Cookie-Jars müssen gleich sein.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from http.cookies import SimpleCookie

from aiohttp import ClientError
from hypothesis import given, settings
from hypothesis import strategies as st
from yarl import URL

from custom_components.parcel_hub.providers.amazon.app_models import (
    AppRegistration,
    AppState,
    CookieRecord,
    ShopCookies,
)
from custom_components.parcel_hub.providers.amazon.app_session import AppAuthAdapter
from custom_components.parcel_hub.providers.amazon.client import AmazonClient
from custom_components.parcel_hub.providers.amazon.diagnostics_log import LoginTrace
from fakes import FakeHttp, FakeResponse

STORE = "www.amazon.de"
TRACK_PATH = "/gp/your-account/ship-track"
ERROR_KINDS = [
    "exception", "client_error", "timeout", "401", "403", "429", "500", "503",
    "foreign_redirect", "redirect_loop",
]  # fmt: skip


@dataclass
class _Resp(FakeResponse):
    headers: dict = field(default_factory=dict)


def _order_page(n_cards: int) -> str:
    cards = "".join(
        f'<div class="order-card" data-order-id="302-{i:07d}-{i:07d}" orderID="302-{i:07d}-{i:07d}">'
        f"<span>Bestellnummer 302-{i:07d}-{i:07d}</span><span>Zustellung heute</span>"
        f'<a href="{TRACK_PATH}?orderId={i}">Lieferung verfolgen</a></div>'
        for i in range(1, n_cards + 1)
    )
    return f'<html><body><div id="js-yo-main-content">{cards}</div></body></html>'


def _state() -> AppState:
    reg = AppRegistration(device_serial="SERIAL", device_name="Parcel Hub", refresh_token="rt")
    shop = ShopCookies(
        registration="amazon.de",
        cookies=(
            CookieRecord("session-id", "sid-old", ".amazon.de", expires=4_000_000_000.0),
            CookieRecord("ubid-acbde", "ubid-old", ".amazon.de", expires=4_000_000_000.0),
        ),
    )
    return AppState(registrations={"amazon.de": reg}, shops={"amazon.de": shop})


def _jar_content(jar) -> dict:
    return {(m["domain"], m["path"], m.key): m.value for m in jar}


def _tracking_response(kind: str, set_cookies: dict[str, str]):
    if kind == "exception":
        return RuntimeError("boom")
    if kind == "client_error":
        return ClientError("boom")
    if kind == "timeout":
        return TimeoutError()
    if kind in {"401", "403", "429", "500", "503"}:
        return _Resp(int(kind), body="", set_cookies=set_cookies)
    if kind == "foreign_redirect":
        return _Resp(302, headers={"Location": "https://evil.example/x"}, set_cookies=set_cookies)
    return _Resp(302, headers={"Location": f"{TRACK_PATH}?loop=1"}, set_cookies=set_cookies)


def _run(kind: str, n_cards: int, cookies: bool, debug: bool) -> dict:
    page = _order_page(n_cards)

    async def go() -> dict:
        def handler(method, url, kwargs):
            if TRACK_PATH not in url:
                return FakeResponse(200, body=page)
            if cookies:
                # Set-Cookie der Probe-Antwort: neuer Cookie, überschriebener und
                # zusätzlich ein Cookie mit Domain-Attribut (gleicher Schlüssel wie im Jar).
                jar = SimpleCookie()
                jar["session-id"] = "sid-probe"
                jar["session-id"]["domain"] = ".amazon.de"
                jar["session-id"]["path"] = "/"
                http.cookie_jar.update_cookies(jar, URL(url))
            return _tracking_response(kind, {"probe-new": "x"} if cookies else {})

        http = FakeHttp(handler)
        adapter = AppAuthAdapter(_state(), ["amazon.de"], LoginTrace(strict=True))
        adapter.debug = debug
        adapter.begin_cycle()
        client = AmazonClient(adapter, [STORE], "konto")
        parcels = await client.async_fetch(http)
        return {
            "parcels": parcels,
            "store_errors": dict(client.store_errors),
            "auth_stage": adapter.auth_stage,
            "state": adapter.state.to_dict(),
            "dirty": adapter.dirty,
            "jar": _jar_content(http.cookie_jar),
            "tracking_requests": [r for r in http.requests if TRACK_PATH in r[1]],
            "all_hosts": {URL(r[1]).host for r in http.requests},
        }

    return asyncio.run(go())


# Feature: amazon-tracking-stops-diagnostics, Property 8: Fehler der Probe ändern nichts
# **Validates: Requirements 4.5, 4.6, 7.1, 7.2, 7.3, 7.4, 7.5**
@settings(max_examples=100, deadline=None)
@given(
    kind=st.sampled_from(ERROR_KINDS),
    n_cards=st.integers(min_value=1, max_value=3),
    cookies=st.booleans(),
)
def test_property_8_probe_errors_change_nothing(kind: str, n_cards: int, cookies: bool) -> None:
    baseline = _run(kind, n_cards, cookies, debug=False)
    probed = _run(kind, n_cards, cookies, debug=True)

    # Die Probe lief wirklich (nicht vakuös), das Basislauf-Setup nicht.
    assert baseline["tracking_requests"] == []
    assert probed["tracking_requests"], "Probe hat keinen Request gesendet"
    assert probed["all_hosts"] == {"www.amazon.de"}

    assert baseline["parcels"], "Testseite liefert keine Parcels"
    assert probed["parcels"] == baseline["parcels"]
    assert probed["store_errors"] == baseline["store_errors"] == {}
    assert probed["auth_stage"] == baseline["auth_stage"]
    assert probed["state"] == baseline["state"]
    assert probed["dirty"] == baseline["dirty"]
    # Cookie-Jar enthält nach der Probe dieselben Cookies wie davor.
    assert probed["jar"] == baseline["jar"]
