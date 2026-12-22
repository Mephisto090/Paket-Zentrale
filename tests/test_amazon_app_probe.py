"""Example tests for the Phase-0 probe steps in ``app_auth.py`` (Task 5.1).

Covers P0-7 (cookie-exchange variant B, step 91; cookies from the register
response, step 92), P0-8 (alternative order URL, step 96), P0-9 (invalid-token
probe, step 97), P0-10 (cleanup deregistration, step 98) and the start cookies
``frc``/``map-md`` (R7). Uses ``FakeHttp``/``FakeResponse`` from
``tests/fakes.py`` (no network access), the same pattern as
``test_amazon_app_register.py`` and ``test_amazon_app_login_flow.py``.

``FakeHttp`` owns an ``aiohttp.CookieJar``, which requires a running event
loop, so it is always constructed inside the ``async def run()`` helper
(``_run``) of each test, mirroring the other Task 3.x/3.7 test files.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging

import pytest

from custom_components.paket_zentrale.providers.amazon.app_auth import (
    API_BASE_URL,
    PROBE_ORDER_HISTORY_URL,
    AppAuthClient,
    ProbeResult,
    run_probe,
)
from custom_components.paket_zentrale.providers.amazon.app_errors import AppAuthFailure, Reason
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


def _run(op, handler, *, probe: bool = True, store: str = "amazon.de"):
    """Build ``FakeHttp``/``AppAuthClient`` inside the event loop and run ``op(client)``.

    Returns ``(result, client, http)``.
    """
    holder: dict[str, object] = {}

    async def run():
        http = FakeHttp(handler)
        holder["http"] = http
        client = AppAuthClient(http, store, LoginTrace(strict=True), probe=probe)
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


# --- Probe gating: steps 91/92/96/97 only run in PROBE_MODE ------------------


def test_probe_methods_refuse_to_run_when_probe_is_disabled():
    async def op(client):
        with pytest.raises(AppAuthFailure) as exc_a:
            await client.probe_exchange_cookies_variant_b(_reg(), "amazon.de")
        with pytest.raises(AppAuthFailure) as exc_b:
            client.probe_cookies_from_register_response({}, "amazon.de")
        with pytest.raises(AppAuthFailure) as exc_c:
            await client.probe_invalid_token("amazon.de")
        return exc_a.value, exc_b.value, exc_c.value

    (exc_a, exc_b, exc_c), _client_obj, _http = _run(
        op, lambda m, u, k: FakeResponse(), probe=False,
    )
    assert {exc_a.reason, exc_b.reason, exc_c.reason} == {Reason.UNKNOWN_ERROR}


def test_fetch_orders_alt_url_refuses_to_run_when_probe_is_disabled():
    """The regular order URL (step 95) is unaffected; only the probe URL (96) is gated."""
    cookies = ShopCookies(
        registration="amazon.de", cookies=(CookieRecord(name="x", value="y", domain=".amazon.de"),),
    )

    async def op(client):
        with pytest.raises(AppAuthFailure) as exc_info:
            await client.fetch_orders(cookies, "amazon.de", path=PROBE_ORDER_HISTORY_URL)
        return exc_info.value

    exc, _client_obj, _http = _run(
        op, lambda m, u, k: FakeResponse(body=ORDER_PAGE, url=u), probe=False,
    )
    assert exc.reason is Reason.UNKNOWN_ERROR


# --- P0-7: cookie-exchange variant B (step 91, R19) --------------------------


EXCHANGE_OK = {
    "response": {
        "tokens": {
            "cookies": {
                ".amazon.de": [{"Name": "session-id", "Value": '"sid-secret-value"'}],
            }
        }
    }
}


def test_probe_exchange_cookies_variant_b_posts_to_auth_token_with_www_domain(caplog):
    """R19: variant B targets api.amazon.com/auth/token with domain=www.amazon.<tld>."""
    caplog.set_level(logging.DEBUG, logger=LOGGER.name)

    async def op(client):
        return await client.probe_exchange_cookies_variant_b(_reg(), "amazon.de")

    result, client_obj, http = _run(op, lambda m, u, k: FakeResponse(json_data=EXCHANGE_OK))

    assert [c.name for c in result.cookies] == ["session-id"]
    assert result.variant == "B"
    method, url, kwargs = http.requests[0]
    assert (method, url) == ("POST", f"{API_BASE_URL}/auth/token")
    assert kwargs["data"]["domain"] == "www.amazon.de"
    assert kwargs["data"]["requested_token_type"] == "auth_cookies"
    assert client_obj.trace.trail() == "91:ok"
    messages = " ".join(r.getMessage() for r in _lines(caplog))
    assert "variant=B" in messages
    for record in _lines(caplog):
        assert "sid-secret-value" not in record.getMessage()
        assert REFRESH not in record.getMessage()


def test_probe_exchange_cookies_variant_b_insufficient_raises_with_step_91():
    payload = {"response": {"tokens": {"cookies": {".amazon.com": [{"Name": "x", "Value": "foreign-only"}]}}}}

    async def op(client):
        with pytest.raises(AppAuthFailure) as exc_info:
            await client.probe_exchange_cookies_variant_b(_reg(), "amazon.de")
        return exc_info.value

    exc, _client_obj, _http = _run(op, lambda m, u, k: FakeResponse(json_data=payload))

    assert exc.reason is Reason.EXCHANGE_INSUFFICIENT
    assert exc.step == 91


# --- P0-7: cookies from the register response (step 92, R16/R20) -------------


REGISTER_PAYLOAD = {
    "response": {
        "success": {
            "tokens": {
                "website_cookies": [{"Name": "session-id", "Value": '"sid-secret-value"'}],
                "store_authentication_cookie": {"cookie": "store-auth-secret"},
            },
        }
    }
}


def test_probe_cookies_from_register_response_adds_session_token_and_lc_acbit(caplog):
    """R16/R20: website_cookies plus session-token (store_authentication_cookie) and lc-acbit."""
    caplog.set_level(logging.DEBUG, logger=LOGGER.name)

    async def op(client):
        return client.probe_cookies_from_register_response(REGISTER_PAYLOAD, "amazon.de")

    result, client_obj, _http = _run(op, lambda m, u, k: FakeResponse())

    names = {c.name for c in result.cookies}
    assert names == {"session-id", "session-token", "lc-acbit"}
    assert result.variant == "C"
    lc = next(c for c in result.cookies if c.name == "lc-acbit")
    assert lc.value == "de-DE"
    assert client_obj.trace.trail() == "92:ok"
    for record in _lines(caplog):
        assert "sid-secret-value" not in record.getMessage()
        assert "store-auth-secret" not in record.getMessage()


def test_probe_cookies_from_register_response_handles_missing_tokens():
    async def op(client):
        return client.probe_cookies_from_register_response({}, "amazon.de")

    result, _client_obj, _http = _run(op, lambda m, u, k: FakeResponse())

    assert [c.name for c in result.cookies] == ["lc-acbit"]


# --- P0-8: regular vs. alternative order URL (steps 95/96) -------------------


def test_fetch_orders_regular_url_detects_authenticated_page():
    async def op(client):
        cookies = client.probe_cookies_from_register_response({}, "amazon.de")
        return await client.fetch_orders(cookies, "amazon.de")

    (html, ok), client_obj, http = _run(op, lambda m, u, k: FakeResponse(body=ORDER_PAGE, url=u))

    assert ok is True
    assert "js-yo-main-content" in html
    method, url, _kwargs = http.requests[-1]
    assert url == f"https://www.amazon.de{ORDER_HISTORY}"
    assert client_obj.trace.trail() == "92:ok,95:ok"


def test_fetch_orders_alt_url_in_probe_mode():
    async def op(client):
        cookies = client.probe_cookies_from_register_response({}, "amazon.de")
        return await client.fetch_orders(cookies, "amazon.de", path=PROBE_ORDER_HISTORY_URL)

    (html, ok), client_obj, http = _run(op, lambda m, u, k: FakeResponse(body=ORDER_PAGE, url=u))

    assert ok is True
    method, url, _kwargs = http.requests[-1]
    assert url == f"https://www.amazon.de{PROBE_ORDER_HISTORY_URL}"
    assert client_obj.trace.trail() == "92:ok,96:ok"


def test_fetch_orders_login_required_page_is_not_ok():
    async def op(client):
        cookies = client.probe_cookies_from_register_response({}, "amazon.de")
        return await client.fetch_orders(cookies, "amazon.de")

    (html, ok), client_obj, _http = _run(op, lambda m, u, k: FakeResponse(body=LOGIN_REQUIRED_PAGE, url=u))

    assert ok is False
    assert client_obj.trace.trail() == "92:ok,95:ok"  # the HTTP step itself succeeded


# --- P0-9: invalid-token probe (step 97) -------------------------------------


def test_probe_invalid_token_never_raises_and_logs_status_and_error_code(caplog):
    caplog.set_level(logging.DEBUG, logger=LOGGER.name)
    response = FakeResponse(status=400, json_data={"error": "invalid_grant"})

    async def op(client):
        await client.probe_invalid_token("amazon.de", target="exchange")

    _result, _client_obj, http = _run(op, lambda m, u, k: response)

    assert len(http.requests) == 1
    messages = " ".join(r.getMessage() for r in _lines(caplog))
    assert "target=exchange" in messages
    assert "error_codes=invalid_grant" in messages
    assert not [r for r in _lines(caplog) if r.levelno >= logging.WARNING]


def test_probe_invalid_token_refresh_target_posts_to_auth_token():
    async def op(client):
        await client.probe_invalid_token("amazon.de", target="refresh")

    _result, _client_obj, http = _run(
        op, lambda m, u, k: FakeResponse(status=401, json_data={"error": "invalid_token"}),
    )

    method, url, kwargs = http.requests[0]
    assert (method, url) == ("POST", f"{API_BASE_URL}/auth/token")
    assert kwargs["data"]["requested_token_type"] == "access_token"
    assert REFRESH not in str(kwargs["data"])


def test_probe_invalid_token_network_error_is_swallowed():
    async def op(client):
        await client.probe_invalid_token("amazon.de")  # must not raise

    _run(op, lambda m, u, k: TimeoutError())


# --- P0-10: cleanup deregistration on failure --------------------------------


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


# --- run_probe orchestration (P0-7 to P0-10) ---------------------------------


def _probe_handler_all_variants_fail_orders(method, url, kwargs):
    """Every cookie exchange succeeds at the HTTP level, but no order page is
    ever authenticated -- the probe must then clean up (P0-10)."""
    if method == "GET":
        return FakeResponse(body=LOGIN_REQUIRED_PAGE, url=url)
    if "exchangetoken" in url or url.endswith("/auth/token"):
        return FakeResponse(json_data=EXCHANGE_OK)
    if url.endswith("/auth/deregister"):
        return FakeResponse(json_data={})
    raise AssertionError(f"unexpected request {method} {url}")


def test_run_probe_cleans_up_registration_when_no_combination_authenticates():
    async def op(client):
        return await run_probe(client, REGISTER_PAYLOAD, _reg(), ["amazon.de"])

    results, _client_obj, http = _run(op, _probe_handler_all_variants_fail_orders)

    assert isinstance(results["amazon.de"], ProbeResult)
    assert results["amazon.de"].ok is False
    assert results["amazon.de"].winner is None
    assert any(c.variant == "A" for c in results["amazon.de"].combinations)
    assert any(c.path == PROBE_ORDER_HISTORY_URL for c in results["amazon.de"].combinations)
    deregister_calls = [r for r in http.requests if r[1].endswith("/auth/deregister")]
    assert len(deregister_calls) == 1


def test_run_probe_keeps_registration_when_one_combination_authenticates():
    def handler(method, url, kwargs):
        if method == "GET":
            return FakeResponse(body=ORDER_PAGE, url=url)
        if "exchangetoken" in url or url.endswith("/auth/token"):
            return FakeResponse(json_data=EXCHANGE_OK)
        raise AssertionError(f"unexpected request {method} {url}")

    async def op(client):
        return await run_probe(client, REGISTER_PAYLOAD, _reg(), ["amazon.de"])

    results, _client_obj, http = _run(op, handler)

    assert results["amazon.de"].ok is True
    assert results["amazon.de"].winner is not None
    deregister_calls = [r for r in http.requests if r[1].endswith("/auth/deregister")]
    assert not deregister_calls


def test_run_probe_refuses_to_run_when_probe_is_disabled():
    async def op(client):
        with pytest.raises(AppAuthFailure) as exc_info:
            await run_probe(client, {}, _reg(), ["amazon.de"])
        return exc_info.value

    exc, _client_obj, _http = _run(op, lambda m, u, k: FakeResponse(), probe=False)
    assert exc.reason is Reason.UNKNOWN_ERROR
