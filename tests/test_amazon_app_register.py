"""Example tests for register, refresh, cookie exchange and deregister (Task 3.7).

Uses ``FakeHttp``/``FakeResponse`` from ``tests/fakes.py`` (no network access).
``FakeHttp`` needs a running event loop (CookieJar), so it is created inside
the ``async def run()`` helpers.

Covers Properties 1 (no secret in any log line), 3 (event names, steps,
exactly one WARNING per failed step) and 9 (classification, transient
failures leave the stored registration unchanged).
"""

from __future__ import annotations

import asyncio
import logging
import re

import pytest

from custom_components.paket_zentrale.providers.amazon.app_auth import (
    API_BASE_URL,
    REQUEST_TIMEOUT,
    AppAuthClient,
)
from custom_components.paket_zentrale.providers.amazon.app_errors import AppAuthFailure, Reason
from custom_components.paket_zentrale.providers.amazon.app_models import AppRegistration
from custom_components.paket_zentrale.providers.amazon.diagnostics_log import (
    EVENTS,
    LOGGER,
    LoginTrace,
)
from fakes import FakeHttp, FakeResponse

CODE = "authcode-secret-value"
VERIFIER = "verifier-secret-value"
SERIAL = "SERIAL0123456789ABCDEF"
REFRESH = "Atnr|refresh-secret-token"
ACCESS = "Atna|access-secret-token"
NEW_REFRESH = "Atnr|rotated-refresh-secret"
COOKIE_VALUE = "cookie-secret-value-1"

REGISTER_OK = {
    "response": {
        "success": {
            "tokens": {
                "bearer": {"access_token": ACCESS, "refresh_token": REFRESH, "expires_in": "3600"},
                "mac_dms": {"adp_token": "adp-secret-token", "device_private_key": "key-secret-value"},
                "website_cookies": [
                    {"Name": "session-id", "Value": '"' + COOKIE_VALUE + '"'},
                ],
                "store_authentication_cookie": {"cookie": "store-auth-secret"},
            },
        }
    }
}


def _reg() -> AppRegistration:
    return AppRegistration(
        device_serial=SERIAL, device_name="Paket-Zentrale", refresh_token=REFRESH,
        access_token=ACCESS, access_expires_at=1.0, registered_at=1.0,
    )


def _run(handler, op, caplog, *, store="amazon.de"):
    """Run ``op(client)`` against FakeHttp; return (result|exception, http, trace)."""
    caplog.set_level(logging.DEBUG, logger=LOGGER.name)
    trace = LoginTrace(strict=True)
    holder = {}

    async def run():
        http = FakeHttp(handler)
        holder["http"] = http
        client = AppAuthClient(http, store, trace)
        try:
            return await op(client)
        except AppAuthFailure as err:
            return err

    result = asyncio.run(run())
    return result, holder["http"], trace


def _lines(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == LOGGER.name]


def _assert_no_secrets(caplog, *secrets: str) -> None:
    for record in _lines(caplog):
        message = record.getMessage()
        for secret in secrets:
            assert secret not in message
        assert not re.search(r"\d{3,}", message)


def _assert_structure(caplog, trace) -> None:
    """Property 3: known event, matching step, one correlation id."""
    for record in _lines(caplog):
        message = record.getMessage()
        event = re.search(r"event=(\w+)", message).group(1)
        step = int(re.search(r"step=(\d+)", message).group(1))
        assert EVENTS[event].step == step
        assert f"cid={trace.cid}" in message


def test_register_success_sends_profile_and_logs_events_60_and_70(caplog):
    handler = lambda m, u, k: FakeResponse(json_data=REGISTER_OK)  # noqa: E731
    result, http, trace = _run(
        handler, lambda c: c.register(CODE, VERIFIER, SERIAL, "Paket-Zentrale"), caplog,
    )

    assert isinstance(result, AppRegistration)
    assert result.refresh_token == REFRESH and result.access_token == ACCESS
    assert result.device_serial == SERIAL and result.device_name == "Paket-Zentrale"
    assert result.access_expires_at > result.registered_at > 0

    assert len(http.requests) == 1
    method, url, kwargs = http.requests[0]
    assert (method, url) == ("POST", f"{API_BASE_URL}/auth/register")
    assert kwargs["timeout"] is REQUEST_TIMEOUT
    assert kwargs["allow_redirects"] is False
    body = kwargs["json"]
    assert body["auth_data"]["authorization_code"] == CODE
    assert body["auth_data"]["code_algorithm"] == "SHA-256"
    assert body["registration_data"]["device_name"] == "Paket-Zentrale"
    assert body["registration_data"]["device_serial"] == SERIAL
    assert body["cookies"]["domain"] == ".amazon.de"
    assert "bearer" in body["requested_token_type"]

    assert trace.trail() == "60:ok,70:ok"
    messages = [r.getMessage() for r in _lines(caplog)]
    assert any("token_keys=bearer,mac_dms,website_cookies,store_authentication_cookie" in m for m in messages)
    assert not [r for r in _lines(caplog) if r.levelno >= logging.WARNING]
    _assert_structure(caplog, trace)
    _assert_no_secrets(
        caplog, CODE, VERIFIER, SERIAL, REFRESH, ACCESS, COOKIE_VALUE,
        "adp-secret-token", "key-secret-value", "store-auth-secret",
    )


@pytest.mark.parametrize(
    ("response", "reason"),
    [
        (FakeResponse(status=400, json_data={"response": {"error": {"message": "bad code"}}}),
         Reason.REGISTRATION_FAILED),
        (FakeResponse(json_data={"response": {"success": {"tokens": {"bearer": {}}}}}),
         Reason.REGISTRATION_FAILED),
        (FakeResponse(status=302), Reason.REGISTRATION_FAILED),
        (FakeResponse(status=503), Reason.UNAVAILABLE),
        (FakeResponse(status=429), Reason.RATE_LIMITED),
        (TimeoutError(), Reason.UNAVAILABLE),
    ],
)
def test_register_failures_map_reason_and_warn_once(caplog, response, reason):
    result, http, trace = _run(
        lambda m, u, k: response,
        lambda c: c.register(CODE, VERIFIER, SERIAL, "Paket-Zentrale"), caplog,
    )

    assert isinstance(result, AppAuthFailure)
    assert result.reason is reason and result.step == 60
    assert len(http.requests) == 1  # no retry
    warnings = [r for r in _lines(caplog) if r.levelno >= logging.WARNING]
    assert len(warnings) == 1
    text = warnings[0].getMessage()
    assert f"reason={reason.value}" in text and "error_key=" in text and "step=60" in text
    _assert_structure(caplog, trace)
    _assert_no_secrets(caplog, CODE, VERIFIER, SERIAL)


def test_refresh_with_rotation_replaces_token_and_logs_only_the_fact(caplog):
    handler = lambda m, u, k: FakeResponse(  # noqa: E731
        json_data={"access_token": "Atna|new-access-secret", "expires_in": 3600,
                   "refresh_token": NEW_REFRESH})
    reg = _reg()
    result, http, trace = _run(handler, lambda c: c.refresh_access_token(reg), caplog)

    assert result.refresh_token == NEW_REFRESH
    assert result.access_token == "Atna|new-access-secret"
    assert result.last_token_refresh_ok and result.access_expires_at > result.last_token_refresh_ok
    assert reg.refresh_token == REFRESH  # input untouched
    method, url, kwargs = http.requests[0]
    assert url == f"{API_BASE_URL}/auth/token"
    assert kwargs["data"]["source_token"] == REFRESH
    assert kwargs["data"]["requested_token_type"] == "access_token"
    assert kwargs["timeout"] is REQUEST_TIMEOUT and kwargs["allow_redirects"] is False
    assert trace.trail() == "80:ok"
    assert any("rotated_refresh=true" in r.getMessage() for r in _lines(caplog))
    _assert_structure(caplog, trace)
    _assert_no_secrets(caplog, REFRESH, NEW_REFRESH, ACCESS, "new-access-secret")


def test_refresh_without_rotation_keeps_refresh_token(caplog):
    handler = lambda m, u, k: FakeResponse(json_data={"access_token": "Atna|other-access"})  # noqa: E731
    result, _http, _trace = _run(handler, lambda c: c.refresh_access_token(_reg()), caplog)

    assert result.refresh_token == REFRESH
    assert any("rotated_refresh=false" in r.getMessage() for r in _lines(caplog))


@pytest.mark.parametrize(
    ("response", "reason", "status"),
    [
        (FakeResponse(status=500), Reason.UNAVAILABLE, 500),
        (FakeResponse(status=429), Reason.RATE_LIMITED, 429),
        (FakeResponse(status=403, json_data={"error": "forbidden"}), Reason.UNAVAILABLE, 403),
        (FakeResponse(status=200, body="<html></html>"), Reason.UNKNOWN_PAGE, 200),
        (TimeoutError(), Reason.UNAVAILABLE, None),
    ],
)
def test_refresh_failures_are_transient_single_attempt_and_leave_state(caplog, response, reason, status):
    reg = _reg()
    before = reg.to_dict()
    result, http, _trace = _run(lambda m, u, k: response, lambda c: c.refresh_access_token(reg), caplog)

    assert isinstance(result, AppAuthFailure)
    assert result.reason is reason and result.http_status == status
    assert result.permanent is False  # escalation is up to RejectionTracker
    assert len(http.requests) == 1
    assert reg.to_dict() == before
    assert len([r for r in _lines(caplog) if r.levelno >= logging.WARNING]) == 1


EXCHANGE_OK = {
    "response": {
        "tokens": {
            "cookies": {
                ".amazon.de": [
                    {"Name": "session-id", "Value": '"sid-secret-value"', "Path": "/",
                     "Secure": True, "Expires": "Wed, 01 Jan 2031 00:00:00 GMT"},
                    {"Name": "session-token", "Value": "stoken-secret-value", "Path": "/",
                     "Secure": "true", "Expires": 1999999999},
                ],
                ".amazon.com": [{"Name": "foreign", "Value": "foreign-secret-value"}],
            }
        }
    }
}


def test_exchange_cookies_variant_a_keeps_only_shop_domain_cookies(caplog):
    handler = lambda m, u, k: FakeResponse(json_data=EXCHANGE_OK)  # noqa: E731
    result, http, trace = _run(handler, lambda c: c.exchange_cookies(_reg(), "amazon.de"), caplog)

    assert [c.name for c in result.cookies] == ["session-id", "session-token"]
    assert result.cookies[0].value == "sid-secret-value"  # quotes removed
    assert all(c.domain == ".amazon.de" for c in result.cookies)
    assert result.cookies[0].expires and result.cookies[1].expires == 1999999999.0
    assert result.variant == "A" and result.registration == "amazon.de"

    method, url, kwargs = http.requests[0]
    assert (method, url) == ("POST", "https://www.amazon.de/ap/exchangetoken/cookies")
    form = kwargs["data"]
    assert form["source_token"] == REFRESH and form["domain"] == ".amazon.de"
    assert form["requested_token_type"] == "auth_cookies"
    assert form["source_token_type"] == "refresh_token"
    assert kwargs["timeout"] is REQUEST_TIMEOUT and kwargs["allow_redirects"] is False

    assert trace.trail() == "90:ok"
    messages = " ".join(r.getMessage() for r in _lines(caplog))
    assert "cookie_names=session-id,session-token" in messages
    assert "cookie_count=2" in messages and "variant=A" in messages
    _assert_structure(caplog, trace)
    _assert_no_secrets(
        caplog, REFRESH, "sid-secret-value", "stoken-secret-value", "foreign-secret-value",
    )


def test_exchange_uses_requested_shop_host_from_other_home_client(caplog):
    payload = {"response": {"tokens": {"cookies": {".amazon.fr": [{"Name": "a-cookie", "Value": "fr-secret-v"}]}}}}
    result, http, _trace = _run(
        lambda m, u, k: FakeResponse(json_data=payload),
        lambda c: c.exchange_cookies(_reg(), "amazon.fr"), caplog,
    )

    assert http.requests[0][1] == "https://www.amazon.fr/ap/exchangetoken/cookies"
    assert [c.name for c in result.cookies] == ["a-cookie"]


@pytest.mark.parametrize(
    ("response", "reason"),
    [
        (FakeResponse(json_data={"response": {"tokens": {"cookies": {
            ".amazon.com": [{"Name": "x", "Value": "foreign-only-value"}]}}}}),
         Reason.EXCHANGE_INSUFFICIENT),
        (FakeResponse(json_data={"response": {"tokens": {}}}), Reason.UNKNOWN_PAGE),
        (FakeResponse(status=302), Reason.UNAVAILABLE),
        (FakeResponse(status=401, json_data={"error": "invalid_token"}), Reason.UNAVAILABLE),
        (FakeResponse(status=503), Reason.UNAVAILABLE),
        (FakeResponse(status=429), Reason.RATE_LIMITED),
    ],
)
def test_exchange_failures_single_attempt_one_warning(caplog, response, reason):
    result, http, trace = _run(
        lambda m, u, k: response, lambda c: c.exchange_cookies(_reg(), "amazon.de"), caplog,
    )

    assert isinstance(result, AppAuthFailure) and result.reason is reason
    assert result.step == 90
    assert len(http.requests) == 1  # no redirect followed, no retry
    assert len([r for r in _lines(caplog) if r.levelno >= logging.WARNING]) == 1
    _assert_structure(caplog, trace)
    _assert_no_secrets(caplog, REFRESH, "foreign-only-value")


def test_exchange_rejects_unsupported_variant_and_unknown_store(caplog):
    async def run():
        client = AppAuthClient(FakeHttp(lambda m, u, k: FakeResponse()), "amazon.de", LoginTrace())
        with pytest.raises(ValueError):
            await client.exchange_cookies(_reg(), "amazon.de", variant="B")
        with pytest.raises(ValueError):
            await client.exchange_cookies(_reg(), "amazon.example")

    asyncio.run(run())


def test_deregister_sends_access_token_header_and_logs_event_98(caplog):
    result, http, trace = _run(
        lambda m, u, k: FakeResponse(json_data={}), lambda c: c.deregister(_reg()), caplog,
    )

    assert result is None
    method, url, kwargs = http.requests[0]
    assert (method, url) == ("POST", f"{API_BASE_URL}/auth/deregister")
    assert kwargs["headers"]["x-amz-access-token"] == ACCESS
    assert kwargs["json"] == {"deregister_all_existing_accounts": False}
    assert kwargs["timeout"] is REQUEST_TIMEOUT and kwargs["allow_redirects"] is False
    assert trace.trail() == "98:ok"
    _assert_no_secrets(caplog, ACCESS)


def test_deregister_failure_raises_and_logs_debug_only(caplog):
    result, http, trace = _run(
        lambda m, u, k: FakeResponse(status=401, json_data={"error": "x"}),
        lambda c: c.deregister(_reg(), purpose="cleanup"), caplog,
    )

    assert isinstance(result, AppAuthFailure) and result.step == 98
    assert len(http.requests) == 1
    assert trace.trail() == "98:fail"
    assert not [r for r in _lines(caplog) if r.levelno >= logging.WARNING]
    assert any("purpose=cleanup" in r.getMessage() for r in _lines(caplog))
    _assert_no_secrets(caplog, ACCESS)
