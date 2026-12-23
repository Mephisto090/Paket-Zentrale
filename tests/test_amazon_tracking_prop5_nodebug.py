"""Property 5: Kein Request ohne Debug oder im Legacy-Pfad.

# Feature: amazon-tracking-stops-diagnostics, Property 5: Kein Request ohne Debug oder im Legacy-Pfad

**Validates: Requirements 1.1, 1.2, 8.5**
"""

from __future__ import annotations

import asyncio
import logging

from hypothesis import given, settings
from hypothesis import strategies as st

from custom_components.parcel_hub.providers.amazon.app_models import (
    AppRegistration,
    AppState,
    CookieRecord,
    ShopCookies,
)
from custom_components.parcel_hub.providers.amazon.app_session import AppAuthAdapter
from custom_components.parcel_hub.providers.amazon.auth import AmazonAuth, AmazonSession
from custom_components.parcel_hub.providers.amazon.client import ORDER_HISTORY, AmazonClient
from custom_components.parcel_hub.providers.amazon.diagnostics_log import LoginTrace
from fakes import FakeHttp, FakeResponse

STORE = "www.amazon.de"
ORDER_URL = f"https://{STORE}{ORDER_HISTORY}"
CARD_TEXT = {
    "out_for_delivery": "Zustellung heute",
    "in_transit": "Unterwegs",
    "preparing": "Wird vorbereitet",
    "delivered": "Zugestellt heute",
}
LINKS = {
    "card_href": '<a class="a-link-normal" href="/gp/your-account/ship-track?orderId={n}">Sendung verfolgen</a>',
    "plain": "",
}


def _page(cards: list[tuple[str, str]]) -> str:
    body = "".join(
        f'<div class="order-card"><span>Bestellnummer 302-{i + 1:07d}-{i + 1:07d}</span>'
        f"<span>{CARD_TEXT[status]}</span>{LINKS[link].format(n=i + 1)}</div>"
        for i, (status, link) in enumerate(cards)
    )
    return f"<html><body>{body}</body></html>"


def _app_state(with_cookies: bool) -> AppState:
    reg = AppRegistration(
        device_serial="SERIAL0123456789ABCDEF", device_name="Parcel Hub", refresh_token="Atnr|x-token"
    )
    state = AppState(registrations={"amazon.de": reg})
    if with_cookies:
        state.shops["amazon.de"] = ShopCookies(
            registration="amazon.de",
            cookies=(CookieRecord("session-id", "stored", ".amazon.de", expires=None),),
        )
    return state


class _Lines(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


def _run(mode: str, debug: bool, page: str, with_cookies: bool):
    def handler(method, url, kwargs):
        if method == "POST":  # Cookie-Austausch (nur App-Login-Pfad)
            cookies = {".amazon.de": [{"Name": "session-id", "Value": "sid", "Path": "/"}]}
            return FakeResponse(200, json_data={"response": {"tokens": {"cookies": cookies}}})
        return FakeResponse(body=page)

    async def run():
        http = FakeHttp(handler)
        if mode == "app":
            auth = AppAuthAdapter(_app_state(with_cookies), ["amazon.de"], LoginTrace())
            auth.begin_cycle()
        else:
            auth = AmazonAuth(AmazonSession({"session-id": "alt"}), "u@example.invalid", "pw-test")
        auth.debug = debug
        await AmazonClient(auth, [STORE], "konto").async_fetch(http)
        return http

    handler_log = _Lines()
    root = logging.getLogger()
    old_level = root.level
    root.addHandler(handler_log)
    root.setLevel(logging.DEBUG)
    try:
        http = asyncio.run(run())
    finally:
        root.removeHandler(handler_log)
        root.setLevel(old_level)
    return http, handler_log.lines


cards_strategy = st.lists(
    st.tuples(st.sampled_from(sorted(CARD_TEXT)), st.sampled_from(sorted(LINKS))), max_size=6
)


# **Validates: Requirements 1.1, 1.2, 8.5**
@settings(max_examples=60, deadline=None)
@given(
    cards=cards_strategy,
    case=st.sampled_from([("app", False), ("legacy", True), ("legacy", False)]),
    with_cookies=st.booleans(),
)
def test_no_tracking_request_without_debug_or_in_legacy_path(cards, case, with_cookies):
    mode, debug = case
    http, lines = _run(mode, debug, _page(cards), with_cookies)

    gets = [url for method, url, _ in http.requests if method == "GET"]
    posts = [url for method, url, _ in http.requests if method == "POST"]
    assert gets == [ORDER_URL]  # nur die Bestellübersicht
    if mode == "legacy":
        assert posts == []
    else:
        assert len(posts) <= 1  # höchstens der Cookie-Austausch
    assert not any("amazon_tracking_structure" in line for line in lines)


def test_control_app_path_with_debug_does_probe():
    """Positivkontrolle: App-Pfad mit Debug und aktiver Karte ruft die Tracking-Seite ab."""
    http, lines = _run("app", True, _page([("in_transit", "card_href")]), True)
    gets = [url for method, url, _ in http.requests if method == "GET"]
    assert len(gets) == 2 and gets[0] == ORDER_URL
    assert any("amazon_tracking_structure" in line for line in lines)
