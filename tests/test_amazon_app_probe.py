"""Example tests for the remaining ``app_auth.py`` steps after removal of the probe mode (Task 15.1).

Covers the start cookies ``frc``/``map-md`` (R7), cookie exchange variant A (step 90),
the order page fetch (step 95) and the cleanup deregistration (step 98).
Uses ``FakeHttp``/``FakeResponse`` from ``tests/fakes.py`` (no network access).
``FakeHttp`` owns an ``aiohttp.CookieJar`` and is therefore built inside the event loop.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging

import pytest

from custom_components.paket_zentrale.providers.amazon.app_auth import (
    AppAuthClient,
)
from custom_components.paket_zentrale.providers.amazon.app_errors import AppAuthFailure
from custom_components.paket_zentrale.providers.amazon.app_models import (
    AppRegistration,
    CookieRecord,
    ShopCookies,
)
from custom_components.paket_zentrale.providers.amazon.client import ORDER_HISTORY
from custom_components.paket_zentrale.providers.amazon.diagnostics_log import LOGGER, LoginTrace
from fakes import ORDER_PAGE, FakeHttp, FakeResponse

REFRESH = "Atnr|refresh-secret-token"
ACCESS = "Atna|access-secret-token"
SERIAL = "SERIAL0123456789ABCDEF"

LOGIN_REQUIRED_PAGE = (
    '<form id="signIn" action="/ap/signin"><input type="password" name="password"></form>'
)


def _reg() -> AppRegistration:
    return AppRegistration(
        device_serial=SERIAL, device_name="Paket-Zentrale", refresh_token=REFRESH,
        access_token=ACCESS, access_expires_at=1.0, registered_at=1.0,
    )


def _lines(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == LOGGER.name]


def _run(op, handler, *, store: str = "amazon.de"):
    """Build ``FakeHttp``/``AppAuthClient`` inside the event loop and run ``op(client)``.

    Returns ``(result, client, http)``.
    """
    holder: dict[str, object] = {}

    async def run():
        http = FakeHttp(handler)
        holder["http"] = http
        client = AppAuthClient(http, store, LoginTrace(strict=True))
        holder["client"] = client
        return await op(client)

    result = asyncio.run(run())
    return result, holder["client"], holder["http"]


# --- R7: start cookies frc/map-md -------------------------------------------


def test_start_login_sends_frc_and_map_md_start_cookies(caplog):
    """R7: frc (313 random bytes) and map-md (base64 JSON) go out with step 20."""
    caplog.set_level(logging.DEBUG, logger=LOGGER.name)

    captcha_page = '<img alt="CAPTCHA" src="x">'

    def handler(method, url, kwargs):
        if method == "GET":
            return FakeResponse(body=captcha_page, url=url)
        raise AssertionError("unexpected POST")

    async def op(client):
        with pytest.raises(AppAuthFailure) as exc_info:
            await client.start_login(
                "user@example.invalid", "geheim-nur-test-12345", None, "Paket-Zentrale",
            )
        return exc_info.value

    _result, _client_obj, http = _run(op, handler)

    method, url, kwargs = http.requests[0]
    assert method == "GET"
    cookie_header = kwargs["headers"]["Cookie"]
    cookies = dict(part.split("=", 1) for part in cookie_header.split("; "))
    assert set(cookies) == {"frc", "map-md"}

    frc_raw = base64.b64decode(cookies["frc"] + "==")
    assert len(frc_raw) == 313
    assert "=" not in cookies["frc"]

    map_md_raw = base64.b64decode(cookies["map-md"] + "==")
    payload = json.loads(map_md_raw)
    assert "app_identifier" in payload
    assert "device_registration_data" in payload

    for record in _lines(caplog):
        assert cookies["frc"] not in record.getMessage()
        assert cookies["map-md"] not in record.getMessage()


# --- Step 90: cookie exchange variant A ---------------------------------------


EXCHANGE_OK = {
    "response": {
        "tokens": {
            "cookies": {
                ".amazon.de": [{"Name": "session-id", "Value": '"sid-secret-value"'}],
            }
        }
    }
}


def test_exchange_cookies_variant_a_posts_to_www_host_without_secret_in_log(caplog):
    caplog.set_level(logging.DEBUG, logger=LOGGER.name)

    async def op(client):
        return await client.exchange_cookies(_reg(), "amazon.de")

    result, client_obj, http = _run(op, lambda m, u, k: FakeResponse(json_data=EXCHANGE_OK))

    assert [c.name for c in result.cookies] == ["session-id"]
    assert result.variant == "A"
    method, url, kwargs = http.requests[0]
    assert (method, url) == ("POST", "https://www.amazon.de/ap/exchangetoken/cookies")
    assert kwargs["data"]["requested_token_type"] == "auth_cookies"
    assert client_obj.trace.trail() == "90:ok"
    for record in _lines(caplog):
        assert "sid-secret-value" not in record.getMessage()
        assert REFRESH not in record.getMessage()


def test_exchange_cookies_rejects_other_variants():
    async def op(client):
        with pytest.raises(ValueError):
            await client.exchange_cookies(_reg(), "amazon.de", variant="B")

    _run(op, lambda m, u, k: FakeResponse())


# --- Step 95: order page -------------------------------------------------------


def _cookies() -> ShopCookies:
    return ShopCookies(
        registration="amazon.de",
        cookies=(CookieRecord(name="session-id", value="sid", domain=".amazon.de"),),
    )


def test_fetch_orders_detects_authenticated_page():
    async def op(client):
        return await client.fetch_orders(_cookies(), "amazon.de")

    (html, ok), client_obj, http = _run(op, lambda m, u, k: FakeResponse(body=ORDER_PAGE, url=u))

    assert ok is True
    assert "js-yo-main-content" in html
    method, url, _kwargs = http.requests[-1]
    assert url == f"https://www.amazon.de{ORDER_HISTORY}"
    assert client_obj.trace.trail() == "95:ok"


def test_fetch_orders_login_required_page_is_not_ok():
    async def op(client):
        return await client.fetch_orders(_cookies(), "amazon.de")

    (_html, ok), client_obj, _http = _run(
        op, lambda m, u, k: FakeResponse(body=LOGIN_REQUIRED_PAGE, url=u),
    )

    assert ok is False
    assert client_obj.trace.trail() == "95:ok"  # the HTTP step itself succeeded


# --- Step 98: cleanup deregistration on failure -------------------------------




def test_cleanup_registration_never_raises_on_failure():
    async def op(client):
        await client.cleanup_registration(_reg())  # must not raise

    _result, client_obj, http = _run(
        op, lambda m, u, k: FakeResponse(status=401, json_data={"error": "x"}),
    )

    assert len(http.requests) == 1
    assert client_obj.trace.trail() == "98:fail"


def test_cleanup_registration_success_logs_purpose_cleanup(caplog):
    caplog.set_level(logging.DEBUG, logger=LOGGER.name)

    async def op(client):
        await client.cleanup_registration(_reg())

    _run(op, lambda m, u, k: FakeResponse(json_data={}))

    messages = " ".join(r.getMessage() for r in _lines(caplog))
    assert "purpose=cleanup" in messages


