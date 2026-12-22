"""Preservation-Property-Tests (Task 2, spec amazon-connect-dhl-session-persistence-fix).

Beobachtet auf UNFIXED Code für Eingaben mit NOT isBugCondition. Alle Tests müssen
vor und nach dem Fix bestehen (Property 3 und 4 des Designs). HTTP wird über
`fakes.FakeHttp` simuliert, es gibt keine echten Zugangsdaten und keinen Netzwerkzugriff.

**Validates: Requirements 3.1, 3.2, 3.3, 3.4, 3.5, 3.6, 3.7, 3.8, 3.9, 3.10, 3.11**
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from aiohttp import ClientConnectionError  # noqa: F401  (für Konsistenz der Importe)
from hypothesis import HealthCheck, given, settings, strategies as st
from homeassistant.exceptions import ConfigEntryAuthFailed

from custom_components.paket_zentrale.amazon_flow import generate_totp
from custom_components.paket_zentrale.const import (
    CONF_AMAZON_STORES,
    CONF_PASSWORD,
    CONF_TOKEN,
    CONF_USERNAME,
)
from custom_components.paket_zentrale.coordinator import PaketZentraleCoordinator
from custom_components.paket_zentrale.diagnostics import async_get_config_entry_diagnostics
from custom_components.paket_zentrale.models import Parcel
from custom_components.paket_zentrale.providers.amazon.auth import (
    AmazonAuth,
    AmazonSession,
    _amazon_base_url,
    _masked_value,
    _redact_html,
)
from custom_components.paket_zentrale.providers.amazon.client import AmazonClient
from custom_components.paket_zentrale.providers.amazon.parser import parse_orders
from custom_components.paket_zentrale.providers.amazon.provider import AmazonProvider
from custom_components.paket_zentrale.providers.base import ProviderAuthError, ProviderUnavailable
from custom_components.paket_zentrale.providers.dhl.auth import TOKEN_URL, DHLAuth, DHLSession
from custom_components.paket_zentrale.providers.dhl.parser import parse_shipments
from custom_components.paket_zentrale.providers.dhl.provider import DHLProvider
from custom_components.paket_zentrale.registry import ParcelRegistry
from fakes import ORDER_PAGE, FakeHttp, FakeResponse
from urllib.parse import urlsplit

PBT = settings(max_examples=12, deadline=None, suppress_health_check=[HealthCheck.too_slow])
TOKEN = st.from_regex(r"[A-Za-z0-9]{10,20}", fullmatch=True)
SEGMENT = st.from_regex(r"[a-z]{3,8}", fullmatch=True)
USER = "user@example.invalid"

ALL_STORES = [
    "amazon.de", "amazon.at", "amazon.fr", "amazon.it", "amazon.es",
    "amazon.nl", "amazon.pl", "amazon.se", "amazon.com.be",
]


# ------------------------------------------------------------------ Hilfen
def _login_page(segment: str, tok: str) -> str:
    return (
        f'<html><body><form name="signIn" action="/ap/{segment}" method="post">'
        f'<input type="hidden" name="appActionToken" value="{tok}">'
        '<input type="email" name="email"><input type="password" name="password">'
        "</form></body></html>"
    )


def _is_order_history(url: str) -> bool:
    return urlsplit(url).path == "/gp/css/order-history"


def _mfa_page(segment: str) -> str:
    return (
        f'<form id="auth-mfa-form" action="/ap/{segment}" method="post">'
        '<input type="hidden" name="csrf" value="x">'
        '<input type="text" name="otpCode" id="auth-mfa-otpcode">'
        '<input type="checkbox" name="rememberDevice" value="true"></form>'
    )


# ------------------------------------------------------------------ 3.1
@PBT
@given(segment=SEGMENT, tok=TOKEN, password=TOKEN, cookie=TOKEN)
def test_simple_login_creates_session_and_fetches_orders(segment, tok, password, cookie):
    def handler(method, url, kwargs):
        if method == "POST":
            return FakeResponse(body=ORDER_PAGE, set_cookies={"session-id": cookie})
        if _is_order_history(url):
            return FakeResponse(body=ORDER_PAGE)
        return FakeResponse(body=_login_page(segment, tok))

    async def run():
        auth = AmazonAuth(AmazonSession({}), USER, password)
        http = FakeHttp(handler)
        parcels = await AmazonClient(auth, ["www.amazon.de"], "konto").async_fetch(http)
        return auth, http, parcels

    auth, http, parcels = asyncio.run(run())
    posts = http.posts()
    assert len(posts) == 1
    url, form = posts[0]
    assert urlsplit(url).path == f"/ap/{segment}"
    assert form["appActionToken"] == tok
    assert form["email"] == USER and form["password"] == password
    assert auth.auth_stage == "session_created"
    assert auth.session.cookies  # Sitzung erzeugt
    assert [p.order_number for p in parcels] == ["302-1234567-1234567"]


# ------------------------------------------------------------------ 3.2
_RFC6238_SECRET = "12345678901234567890"
_RFC6238_VECTORS = {59: "287082", 1111111109: "081804", 1111111111: "050471",
                    1234567890: "005924", 2000000000: "279037", 20000000000: "353130"}


def test_totp_matches_rfc6238_vectors():
    secret = base64.b32encode(_RFC6238_SECRET.encode()).decode()
    for timestamp, expected in _RFC6238_VECTORS.items():
        assert generate_totp(secret, timestamp) == expected


@PBT
@given(raw=st.binary(min_size=10, max_size=20), window=st.integers(0, 10**8), offset=st.integers(0, 29))
def test_totp_is_six_digits_and_stable_within_window(raw, window, offset):
    secret = base64.b32encode(raw).decode()
    code = generate_totp(secret, window * 30 + offset)
    assert len(code) == 6 and code.isdigit()
    assert code == generate_totp(secret, window * 30)
    assert code == generate_totp(" ".join(secret.lower()[i:i + 4] for i in range(0, len(secret), 4)), window * 30)


@PBT
@given(raw=st.binary(min_size=10, max_size=20), segment=SEGMENT, cookie=TOKEN)
def test_totp_is_generated_and_sent_automatically_when_secret_configured(raw, segment, cookie):
    secret = base64.b32encode(raw).decode()

    def handler(method, url, kwargs):
        if method == "GET":
            return FakeResponse(body=_login_page("signin", "t"))
        if urlsplit(url).path == "/ap/signin":
            return FakeResponse(body=_mfa_page(segment))
        return FakeResponse(body=ORDER_PAGE, set_cookies={"session-id": cookie})

    async def run():
        auth = AmazonAuth(AmazonSession({}), USER, "pw-test", totp_secret=secret)
        http = FakeHttp(handler)
        before = int(time.time())
        await auth.async_ensure_session(http, "www.amazon.de")
        return auth, http, {generate_totp(secret, before), generate_totp(secret, int(time.time()))}

    auth, http, accepted = asyncio.run(run())
    url, form = http.posts()[-1]
    assert urlsplit(url).path == f"/ap/{segment}"
    assert form["otpCode"] in accepted
    assert auth.auth_stage == "session_created"


# ------------------------------------------------------------------ 3.3
_CAPTCHA_PAGE = (
    '<html><body><div id="captcha-placeholder"></div>'
    '<form action="/errors/validateCaptcha"><input type="text" name="field-keywords"></form>'
    "</body></html>"
)


@PBT
@given(segment=SEGMENT, secret_raw=st.binary(min_size=10, max_size=20))
def test_real_captcha_during_login_is_not_solved_automatically(segment, secret_raw):
    secret = base64.b32encode(secret_raw).decode()

    def handler(method, url, kwargs):
        if method == "GET":
            return FakeResponse(body=_login_page(segment, "t"))
        return FakeResponse(body=_CAPTCHA_PAGE, set_cookies={"session-id": "c"})

    async def run():
        auth = AmazonAuth(AmazonSession({}), USER, "pw-test", totp_secret=secret)
        http = FakeHttp(handler)
        with pytest.raises(ProviderUnavailable):
            await auth.async_ensure_session(http, "www.amazon.de")
        return auth, http

    auth, http = asyncio.run(run())
    assert len(http.posts()) == 1  # keine automatische Lösung / Folge-POSTs
    assert auth.auth_stage == "captcha_required"


@PBT
@given(cookie=TOKEN)
def test_real_captcha_during_fetch_is_provider_unavailable(cookie):
    async def run():
        auth = AmazonAuth(AmazonSession({"session-id": cookie}), USER, "pw-test")
        http = FakeHttp(lambda m, u, k: FakeResponse(body=_CAPTCHA_PAGE))
        with pytest.raises(ProviderUnavailable):
            await AmazonClient(auth, ["www.amazon.de"], None).async_fetch(http)
        return http

    http = asyncio.run(run())
    assert http.posts() == []


# ------------------------------------------------------------------ 3.4 / 3.9
_FIXTURE = '''<div data-order-id="202-1234567-1234567" orderID="202-1234567-1234567">
      <span data-item-title="Kaffeetasse">Kaffeetasse</span>
      <span data-tracking-number="TBA123456789">TBA123456789</span>
      <span data-status="Shipped">Shipped</span>
    </div>'''


def test_parse_orders_fixture_snapshot_is_unchanged():
    (parcel,) = parse_orders(_FIXTURE, "www.amazon.de", "konto")
    assert (parcel.provider_id, parcel.order_number, parcel.tracking_number) == (
        "www.amazon.de:202-1234567-1234567", "202-1234567-1234567", "TBA123456789")
    assert (parcel.status, parcel.account, parcel.raw) == ("in_transit", "konto", {})


@PBT
@given(
    ids=st.lists(st.from_regex(r"[0-9]{3}-[0-9]{7}-[0-9]{7}", fullmatch=True), min_size=1, max_size=4, unique=True),
    store=st.sampled_from(["www." + s for s in ALL_STORES]),
)
def test_parse_orders_yields_one_parcel_per_order_id(ids, store):
    html = "".join(f'<div orderID="{i}"></div>' for i in ids)
    parcels = parse_orders(html, store, "konto")
    assert [p.order_number for p in parcels] == ids
    assert [p.provider_id for p in parcels] == [f"{store}:{i}" for i in ids]
    assert all(p.provider == "amazon" and p.raw == {} for p in parcels)
    assert [p.as_dict() for p in parcels] == [p.as_dict() for p in parse_orders(html, store, "konto")]


_DHL_STATUS = {
    "Die Sendung wurde zugestellt": "delivered",
    "Die Sendung ist in Zustellung": "out_for_delivery",
    "Die Sendung ist unterwegs": "in_transit",
    "Sendung verzögert": "problem",
}


@PBT
@given(
    numbers=st.lists(st.from_regex(r"[0-9]{20}", fullmatch=True), min_size=1, max_size=4, unique=True),
    text=st.sampled_from(sorted(_DHL_STATUS)),
)
def test_dhl_parse_shipments_keeps_number_and_status(numbers, text):
    payload = {"sendungen": [
        {"id": f"id-{n}", "sendungsnummer": n, "sendungsinfo": {"status": text}, "events": []}
        for n in numbers
    ]}
    parcels = parse_shipments(payload, "konto")
    assert [p.tracking_number for p in parcels] == numbers
    assert {p.status for p in parcels} == {_DHL_STATUS[text]}


def _registry() -> ParcelRegistry:
    registry = ParcelRegistry.__new__(ParcelRegistry)
    registry._parcels = {}
    registry._archive_days = 30
    return registry


@PBT
@given(order=st.from_regex(r"[0-9]{3}-[0-9]{7}-[0-9]{7}", fullmatch=True))
def test_registry_merge_is_idempotent_and_keeps_archived_snapshot(order):
    registry = _registry()
    parcel = Parcel("amazon", f"www.amazon.de:{order}", order_number=order, status="in_transit")
    registry.merge([parcel])
    registry.merge([parcel])
    assert len(registry.all()) == 1 and registry.visible()[0]["status"] == "in_transit"
    registry._parcels[parcel.identity]["archived"] = True
    registry.merge([parcel])
    assert registry.visible() == [] and registry.all()[0]["archived"] is True


# ------------------------------------------------------------------ 3.5
@PBT
@given(
    marker=st.sampled_from(["password", "passwd", "otpCode", "csrf", "session-id", "email", "token", "secret"]),
    value=TOKEN,
)
def test_masked_value_hides_sensitive_form_values(marker, value):
    assert _masked_value(marker, value) == "********"
    assert _masked_value(marker.upper(), value) == "********"
    assert _masked_value("rememberMe_flag_x", "true") == "true"


@PBT
@given(local=st.from_regex(r"[a-z]{4,10}", fullmatch=True), secret=TOKEN)
def test_redact_html_removes_emails_and_secret_params(local, secret):
    html = (
        f'<p>{local}@example.invalid</p><a href="/x?token={secret}&a=b">l</a>'
        f'<input name="password" value="{secret}">'
        f"<script>var s='{secret}'</script>"
    )
    redacted = _redact_html(html)
    assert f"{local}@example.invalid" not in redacted
    assert secret not in redacted


@PBT
@given(raw=st.binary(min_size=10, max_size=20), password=TOKEN, cookie=TOKEN, segment=SEGMENT)
def test_debug_logs_never_contain_credentials_otp_or_cookies(raw, password, cookie, segment):
    secret = base64.b32encode(raw).decode()

    def handler(method, url, kwargs):
        if method == "GET":
            return FakeResponse(body=_login_page("signin", "t"))
        if urlsplit(url).path == "/ap/signin":
            return FakeResponse(body=_mfa_page(segment))
        return FakeResponse(body=ORDER_PAGE, set_cookies={"session-id": cookie})

    records: list[str] = []

    class Collect(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    root = logging.getLogger()
    handler_ = Collect(logging.DEBUG)
    old_level = root.level
    root.addHandler(handler_)
    root.setLevel(logging.DEBUG)
    try:
        async def run():
            auth = AmazonAuth(AmazonSession({}), USER, password, totp_secret=secret, debug=True)
            http = FakeHttp(handler)
            before = int(time.time())
            await auth.async_ensure_session(http, "www.amazon.de")
            return {generate_totp(secret, before), generate_totp(secret, int(time.time()))}

        codes = asyncio.run(run())
    finally:
        root.removeHandler(handler_)
        root.setLevel(old_level)
    text = "\n".join(records)
    assert records  # Debug-Logging war aktiv
    for forbidden in (password, cookie, USER, secret, *codes):
        assert forbidden not in text


@PBT
@given(password=TOKEN, token=TOKEN, username=TOKEN)
def test_diagnostics_do_not_expose_secrets(password, token, username):
    entry = SimpleNamespace(
        entry_id="e1", title="Amazon",
        data={"provider": "amazon", "account_name": "konto", CONF_USERNAME: username,
              CONF_PASSWORD: password, CONF_TOKEN: json.dumps({"cookies": {"session-id": token}})},
    )
    hass = SimpleNamespace(data={})
    result = asyncio.run(async_get_config_entry_diagnostics(hass, entry))
    dumped = json.dumps(result, default=str)
    for secret in (password, token, username):
        assert secret not in dumped
    assert result["entry"]["has_password"] is True and result["entry"]["has_token"] is True


# ------------------------------------------------------------------ 3.6
@PBT
@given(selection=st.lists(st.sampled_from(ALL_STORES), min_size=1, max_size=9, unique=True), upper=st.booleans())
def test_all_supported_stores_form_valid_base_urls(selection, upper):
    joined = " , ".join(s.upper() if upper else s for s in selection)
    provider = AmazonProvider(None, None, None, {CONF_AMAZON_STORES: joined})
    stores = provider._stores()
    assert stores == [f"www.{s}" for s in selection]
    for store in stores:
        base = _amazon_base_url(store)
        parts = urlsplit(base)
        assert parts.scheme == "https" and parts.hostname == store and parts.path == ""


# ------------------------------------------------------------------ DHL-Hilfen
def _dhl_entry_data(**extra) -> dict:
    return {"provider": "dhl", "dhl_client_id": "client-test", **extra}


def _dhl_coordinator(entry: SimpleNamespace, provider: DHLProvider) -> SimpleNamespace:
    def update_entry(target, data):
        target.data = data

    return SimpleNamespace(
        provider=provider, entry=entry, provider_name="dhl",
        hass=SimpleNamespace(config_entries=SimpleNamespace(async_update_entry=update_entry)),
    )


def _token_payload(refresh: str = "r-neu") -> dict:
    return {"access_token": "a-neu", "refresh_token": refresh, "id_token": "i-neu", "expires_in": 3600}


# ------------------------------------------------------------------ 3.7
@PBT
@given(code=TOKEN, verifier=TOKEN)
def test_dhl_login_code_is_redeemed_once_and_removed_after_persisting(code, verifier):
    config = _dhl_entry_data(
        dhl_login_code=f"dhllogin://de.deutschepost.dhl/login?code={code}", dhl_code_verifier=verifier
    )
    entry = SimpleNamespace(data=dict(config))
    provider = DHLProvider(None, None, None, dict(config))
    provider.auth = DHLAuth(DHLSession(), provider.config)
    async def run():
        http = FakeHttp(lambda m, u, k: FakeResponse(json_data=_token_payload()))
        first = await provider.auth.async_get_session(http)
        second = await provider.auth.async_get_session(http)
        return http, first, second

    http, first, second = asyncio.run(run())
    assert first.access_token == "a-neu" and second is first
    posts = http.posts()
    assert len(posts) == 1  # genau eine Einlösung
    assert posts[0][0] == TOKEN_URL
    assert posts[0][1]["code"] == code and posts[0][1]["code_verifier"] == verifier
    assert provider.config["dhl_login_code"] is None

    PaketZentraleCoordinator._persist_provider_session(_dhl_coordinator(entry, provider))
    assert "dhl_login_code" not in entry.data and "dhl_code_verifier" not in entry.data
    assert json.loads(entry.data[CONF_TOKEN])["refresh_token"] == "r-neu"


# ------------------------------------------------------------------ 3.8
@PBT
@given(remaining=st.integers(min_value=120, max_value=86400), access=TOKEN)
def test_valid_dhl_access_token_causes_no_refresh_request(remaining, access):
    session = DHLSession(access, "refresh", "id", time.time() + remaining)
    async def run():
        http = FakeHttp(lambda m, u, k: FakeResponse(json_data=_token_payload()))
        result = await DHLAuth(session, {"dhl_client_id": "c"}).async_get_session(http)
        return http, result

    http, result = asyncio.run(run())
    assert result.access_token == access
    assert http.requests == []


# ------------------------------------------------------------------ 3.10
@PBT
@given(status=st.sampled_from([400, 401, 403]))
def test_invalid_grant_on_refresh_still_triggers_reauth(status):
    session = DHLSession("a", "refresh-widerrufen", "i", time.time() - 3600)
    async def refresh():
        http = FakeHttp(
            lambda m, u, k: FakeResponse(status=status, json_data={"error": "invalid_grant"})
        )
        await DHLAuth(session, {"dhl_client_id": "c"}).async_get_session(http)

    with pytest.raises(ProviderAuthError):
        asyncio.run(refresh())

    provider = SimpleNamespace(
        timeout=lambda: None, auth_stage="idle",
        async_fetch=None, session_data={},
    )

    async def failing_fetch(_session):
        raise ProviderAuthError("DHL session expired; re-authentication required")

    provider.async_fetch = failing_fetch

    async def load():
        return None

    fake = SimpleNamespace(
        registry=SimpleNamespace(async_load=load), provider=provider,
        _debug=lambda *a, **k: None, _capture_provider_auth_stage=lambda: None,
        _persist_provider_session=lambda: None, provider_auth_stage="idle",
        authentication_required=False,
    )
    with pytest.raises(ConfigEntryAuthFailed):
        asyncio.run(PaketZentraleCoordinator._async_update_data(fake))
    assert fake.authentication_required is True


# ------------------------------------------------------------------ 3.11
@PBT
@given(secret=TOKEN, refresh=TOKEN)
def test_business_refresh_with_client_secret_sends_basic_auth(secret, refresh):
    session = DHLSession("a", "refresh-alt", "i-alt", time.time() - 3600)
    config = {"dhl_client_id": "client-test", "dhl_client_secret": secret}
    async def run():
        http = FakeHttp(lambda m, u, k: FakeResponse(json_data=_token_payload(refresh)))
        return http, await DHLAuth(session, config).async_get_session(http)

    http, result = asyncio.run(run())
    assert (result.access_token, result.refresh_token, result.id_token) == ("a-neu", refresh, "i-neu")
    _method, url, kwargs = http.requests[0]
    assert url == TOKEN_URL
    expected = "Basic " + base64.b64encode(f"client-test:{secret}".encode()).decode()
    assert kwargs["headers"]["Authorization"] == expected
    assert kwargs["data"]["grant_type"] == "refresh_token"
    assert kwargs["data"]["refresh_token"] == "refresh-alt"
    assert kwargs["data"]["client_id"] == "client-test"


# ------------------------------------------------------------------ Migration
@PBT
@given(
    cookies=st.dictionaries(st.from_regex(r"[a-z][a-z-]{2,10}", fullmatch=True), TOKEN, min_size=1, max_size=4),
    wrapped=st.booleans(),
    as_json=st.booleans(),
)
def test_legacy_flat_cookie_format_is_still_read_and_reused(cookies, wrapped, as_json):
    value: object = {"cookies": cookies} if wrapped else dict(cookies)
    if as_json:
        value = json.dumps(value)
    session = AmazonSession.from_value(value)
    assert session.cookies

    async def run():
        auth = AmazonAuth(session, None, None)  # keine Zugangsdaten: Login wäre unmöglich
        http = FakeHttp(lambda m, u, k: FakeResponse(body=ORDER_PAGE))
        parcels = await AmazonClient(auth, ["www.amazon.de"], None).async_fetch(http)
        return auth, http, parcels

    auth, http, parcels = asyncio.run(run())
    assert http.posts() == [] and auth.auth_stage == "session_reused"
    assert [p.order_number for p in parcels] == ["302-1234567-1234567"]
