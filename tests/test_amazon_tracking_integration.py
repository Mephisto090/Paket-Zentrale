"""Integrationstests der Tracking-Probe (amazon-tracking-stops-diagnostics, Task 4.7).

``AmazonClient`` + ``AppAuthAdapter`` laufen gegen ``FakeHttp``. Alle Daten sind
erfunden, es gibt keinen Netzwerkzugriff.

**Validates: Requirements 1.1, 1.2, 1.3, 2.4, 2.5, 2.6, 4.7, 4.9, 5.14, 7.3, 7.4, 8.5**
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import re

from custom_components.parcel_hub.providers.amazon.app_models import (
    AppRegistration,
    AppState,
    CookieRecord,
    ShopCookies,
)
from custom_components.parcel_hub.providers.amazon.app_session import AppAuthAdapter
from custom_components.parcel_hub.providers.amazon.auth import AmazonAuth, AmazonSession
from custom_components.parcel_hub.providers.amazon.client import AmazonClient
from custom_components.parcel_hub.providers.amazon.diagnostics_log import EVENTS, LoginTrace
from fakes import FakeHttp, FakeResponse

STORE = "www.amazon.de"
EVENT = "amazon_tracking_structure"
TRACK_PATH = "/gp/your-account/ship-track"
ORDERS_MARK = "/gp/css/order-history"


def _card(n: int, status: str = "Zustellung heute", href: str | None = None) -> str:
    href = href if href is not None else f"{TRACK_PATH}?orderId=302-{n:07d}-{n:07d}"
    return (
        f'<div class="order-card" data-order-id="302-{n:07d}-{n:07d}">'
        f"<span>{status}</span>"
        f'<a href="{href}">Lieferung verfolgen</a></div>'
    )


def _page(*cards: str) -> str:
    return "<html><body>" + "".join(cards) + "</body></html>"


TRACK_PAGE = (
    '<html><body><div class="map-canvas a-row">Noch 3 Stopps</div>'
    '<script>var x = {"stopsAway": 3, "other": 1};</script></body></html>'
)


def _state() -> AppState:
    reg = AppRegistration(
        device_serial="SERIAL0123456789ABCDEF",
        device_name="Parcel Hub",
        refresh_token="Atnr|refresh-secret-token",
    )
    shop = ShopCookies(
        registration="amazon.de",
        cookies=(CookieRecord("session-id", "stored", ".amazon.de", expires=None),),
    )
    return AppState(registrations={"amazon.de": reg}, shops={"amazon.de": shop})


class Env:
    """Client + Adapter + FakeHttp mit Routing nach Bestell- und Tracking-URL."""

    def __init__(self, orders: str, tracking, *, debug: bool = True) -> None:
        self.orders = orders
        self.tracking = tracking  # Callable[[str, dict], FakeResponse | BaseException]
        self.adapter = AppAuthAdapter(_state(), ["amazon.de"], LoginTrace(strict=True))
        self.adapter.debug = debug
        self.client = AmazonClient(self.adapter, [STORE], "konto")
        self.http: FakeHttp | None = None

    def _handler(self, method: str, url: str, kwargs: dict):
        if ORDERS_MARK in url:
            return FakeResponse(body=self.orders)
        return self.tracking(url, kwargs)

    def run(self, cycles: int = 1):
        async def go():
            self.http = FakeHttp(self._handler)  # CookieJar braucht eine laufende Event-Loop
            result = []
            for _ in range(cycles):
                self.adapter.begin_cycle()
                result = await self.client.async_fetch(self.http)
            return result

        return asyncio.run(go())

    def tracking_requests(self) -> list[tuple[str, str, dict]]:
        return [r for r in self.http.requests if r[0] == "GET" and ORDERS_MARK not in r[1]]


def _lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if f"event={EVENT}" in r.getMessage()]


def _ok(url: str, kwargs: dict) -> FakeResponse:
    return FakeResponse(body=TRACK_PAGE)


def _parcels(env: Env):
    return [dataclasses.asdict(p) for p in env.run()]


# ---------------------------------------------------------------- Auslösung
def test_debug_on_probe_writes_structure_line(caplog):
    caplog.set_level(logging.DEBUG)
    env = Env(_page(_card(1)), _ok)
    env.run()

    (method, url, kwargs), = env.tracking_requests()
    assert method == "GET"
    assert url.startswith(f"https://{STORE}{TRACK_PATH}")
    assert kwargs["allow_redirects"] is False  # 4.5: manuelles Folgen
    assert kwargs["headers"] == env.adapter._headers(f"https://{STORE}")  # 4.8
    (line,) = _lines(caplog)
    assert f"step={EVENTS[EVENT].step:02d}" in line and EVENTS[EVENT].step == 97
    for expected in (
        f"store=amazon.de",
        "card_status=out_for_delivery",
        "tracking_url_source=link",
        "http_class=2xx",
        "auth_state=authenticated",
        "has_stops_text=true",
        "stops_number_present=true",
        "has_map_marker=true",
        "script_json_keys=stopsAway",
    ):
        assert expected in line, expected
    assert "http" not in line.replace("http_class", "") and "?" not in line
    assert not re.search(r"\d{3,}", line.split("cid=")[0] + line.split("status=", 1)[1])


def test_debug_off_sends_no_tracking_request(caplog):
    caplog.set_level(logging.DEBUG)
    env = Env(_page(_card(1)), _ok, debug=False)
    env.run()
    assert env.tracking_requests() == []
    assert _lines(caplog) == []


def test_legacy_path_sends_no_tracking_request(caplog):
    caplog.set_level(logging.DEBUG)
    auth = AmazonAuth(AmazonSession({"session-id": "alt"}), "u@example.invalid", "pw-test", debug=True)
    client = AmazonClient(auth, [STORE], "konto")
    holder = {}

    async def go():
        holder["http"] = FakeHttp(lambda m, u, k: FakeResponse(body=_page(_card(1))))
        await client.async_fetch(holder["http"])

    asyncio.run(go())
    assert [r for r in holder["http"].requests if ORDERS_MARK not in r[1]] == []
    assert _lines(caplog) == []


def test_login_page_for_orders_means_no_probe(caplog):
    caplog.set_level(logging.DEBUG)
    login = '<form name="signIn" action="https://www.amazon.de/ap/signin"><input name="email"></form>'
    env = Env(login, _ok)
    try:
        env.run()
    except Exception:  # noqa: BLE001 - Anmeldeseite führt zu Provider-Fehler, nicht Thema des Tests
        pass
    assert env.tracking_requests() == []
    assert _lines(caplog) == []


# ---------------------------------------------------------------- Zielprüfung
def test_foreign_host_link_is_not_fetched(caplog):
    caplog.set_level(logging.DEBUG)
    env = Env(_page(_card(1, href="https://evil.example/gp/your-account/ship-track")), _ok)
    env.run()
    assert env.tracking_requests() == []
    (line,) = _lines(caplog)  # 2.4: Zeile mit source=none, kein Request
    assert "tracking_url_source=none" in line and "http_class=-" in line


def test_foreign_host_redirect_is_blocked(caplog):
    caplog.set_level(logging.DEBUG)

    def tracking(url, kwargs):
        return FakeResponseWithHeaders(302, headers={"Location": "https://evil.example/x"})

    env = Env(_page(_card(1)), tracking)
    env.run()
    assert len(env.tracking_requests()) == 1
    (line,) = _lines(caplog)
    assert "http_class=redirect_blocked" in line


# ---------------------------------------------------------------- Fehler ändern nichts
class FakeResponseWithHeaders(FakeResponse):
    def __init__(self, status: int, headers: dict[str, str]) -> None:
        super().__init__(status=status, body="")
        self.headers = headers


def _failing(kind: str):
    def tracking(url, kwargs):
        if kind == "exception":
            return RuntimeError("boom-secret-text")
        if kind == "timeout":
            return TimeoutError()
        return FakeResponse(status=int(kind), body="<html>fehler</html>")

    return tracking


def test_probe_errors_leave_parcels_and_state_unchanged(caplog):
    caplog.set_level(logging.DEBUG)
    orders = _page(_card(1), _card(2, status="Unterwegs"))
    baseline = Env(orders, _ok, debug=False)
    expected = _parcels(baseline)
    expected_state = baseline.adapter.state.to_dict()

    for kind in ("exception", "timeout", "401", "403", "429", "500"):
        caplog.clear()
        env = Env(orders, _failing(kind))
        assert _parcels(env) == expected, kind
        assert env.client.store_errors == {}, kind
        assert env.adapter.auth_stage == baseline.adapter.auth_stage, kind
        assert env.adapter._rate_limited is False, kind
        assert env.adapter.state.to_dict() == expected_state, kind
        assert env.adapter.dirty is False, kind
        assert "boom-secret-text" not in caplog.text, kind
        assert len(_lines(caplog)) >= 1, kind


def test_429_stops_further_cards_in_cycle(caplog):
    caplog.set_level(logging.DEBUG)
    env = Env(_page(_card(1), _card(2)), _failing("429"))
    env.run()
    assert len(env.tracking_requests()) == 1


def test_debug_on_does_not_change_parcels_or_registry_state():
    orders = _page(_card(1), _card(2, status="Unterwegs"))
    off = Env(orders, _ok, debug=False)
    on = Env(orders, _ok)
    assert _parcels(on) == _parcels(off)
    assert on.adapter.state.to_dict() == off.adapter.state.to_dict()
    assert on.adapter.dirty is False
    # Tracking-URL wird nirgends im Parcel abgelegt (Sensorattribute bleiben gleich).
    assert all("ship-track" not in repr(p) for p in _parcels(on))


def test_tracking_cookies_are_not_adopted():
    def tracking(url, kwargs):
        return FakeResponse(body=TRACK_PAGE, set_cookies={"session-id": "tracking-cookie", "extra": "x"})

    env = Env(_page(_card(1)), tracking)
    env.run()
    assert "tracking-cookie" not in repr(env.adapter.state.to_dict())
    assert env.adapter.session.cookies == {"session-id": "stored"}
    assert env.adapter.dirty is False


# ---------------------------------------------------------------- Begrenzung
def test_same_url_is_fetched_once_per_cycle(caplog):
    caplog.set_level(logging.DEBUG)
    same = f"{TRACK_PATH}?orderId=SAME"
    env = Env(_page(_card(1, href=same), _card(2, href=same)), _ok)
    env.run()
    assert len(env.tracking_requests()) == 1
    assert len(_lines(caplog)) == 1


def test_counter_resets_with_new_cycle(caplog):
    caplog.set_level(logging.DEBUG)
    env = Env(_page(_card(1), _card(2), _card(3)), _ok)
    env.run(cycles=1)
    assert len(env.tracking_requests()) == 2  # 2.1: höchstens 2 je Zyklus
    caplog.clear()
    env.run(cycles=2)  # neuer Lauf: zwei Zyklen, begin_cycle setzt Zähler und Dubletten zurück
    assert len(env.tracking_requests()) == 4  # 2.6: je Zyklus wieder 2
    assert len(_lines(caplog)) == 4


# ---------------------------------------------------------------- Seiteninhalt
def test_login_page_as_tracking_page_reports_login_required(caplog):
    caplog.set_level(logging.DEBUG)
    login = '<form name="signIn" action="https://www.amazon.de/ap/signin"><input name="email"></form>'
    env = Env(_page(_card(1)), lambda url, kwargs: FakeResponse(body=login))
    env.run()
    (line,) = _lines(caplog)
    assert "auth_state=login_required" in line
    assert "has_stops_text=false" in line  # 5.13


def test_page_over_one_million_chars_is_truncated(caplog):
    caplog.set_level(logging.DEBUG)
    filler = "<p>x</p>" * 130_000  # > 1.000.000 Zeichen
    assert len(filler) > 1_000_000
    late = "<html><body>" + filler + "<p>Noch 3 Stopps</p></body></html>"
    env = Env(_page(_card(1)), lambda url, kwargs: FakeResponse(body=late))
    env.run()
    (line,) = _lines(caplog)
    assert "http_class=2xx" in line
    assert "has_stops_text=false" in line and "stops_number_present=false" in line

    caplog.clear()
    early = "<html><body><p>Noch 3 Stopps</p>" + filler + "</body></html>"
    env = Env(_page(_card(1)), lambda url, kwargs: FakeResponse(body=early))
    env.run()
    (line,) = _lines(caplog)
    assert "has_stops_text=true" in line


def test_timeout_is_reported_and_total_timeout_is_ten_seconds(caplog):
    from custom_components.parcel_hub.providers.amazon import app_session

    assert app_session.TRACKING_TIMEOUT_SECONDS == 10  # 4.7
    caplog.set_level(logging.DEBUG)
    env = Env(_page(_card(1)), _failing("timeout"))
    env.run()
    (line,) = _lines(caplog)
    assert "http_class=timeout" in line


