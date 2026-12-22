"""Beispieltests für den Phase-0-Config-Flow des Amazon-App-Logins (Task 5.3).

Der echte ``PaketZentraleConfigFlow`` läuft gegen ``FakeHttp``: die
``aiohttp.ClientSession`` im Modul ``config_flow`` wird durch eine Fabrik
ersetzt, die eine ``FakeHttp``-Instanz liefert (kein Netzwerkzugriff).
Eintragsanlage und Unique-ID-Prüfung des Flow-Managers werden auf der
Testklasse durch einfache Varianten ersetzt (kein laufendes ``hass``).

``FakeHttp`` besitzt einen ``CookieJar`` und braucht daher eine laufende
Event-Loop; alles entsteht innerhalb von ``asyncio.run``.
"""

from __future__ import annotations

import asyncio

import pytest
from homeassistant.data_entry_flow import FlowResultType

from custom_components.paket_zentrale import config_flow as cf
from custom_components.paket_zentrale.const import (
    CONF_AMAZON_APP,
    CONF_AMAZON_OTP,
    CONF_AMAZON_TOTP_SECRET,
    CONF_AUTH_METHOD,
    CONF_PASSWORD,
    CONF_TOKEN,
    CONF_USERNAME,
)
from fakes import ORDER_PAGE, FakeHttp, FakeResponse

EMAIL = "user@example.invalid"
PASSWORD = "geheim-nur-test-12345"
TOTP_SECRET = "JBSWY3DPEHPK3PXP"  # nur für Tests

EMAIL_PAGE = '<form id="signIn" action="/ap/signin"><input type="email" name="email"></form>'
PASSWORD_PAGE = (
    '<form id="signIn" action="/ap/signin"><input type="password" name="password"></form>'
)
MFA_PAGE = (
    '<form id="auth-mfa-form" action="/ap/mfa">'
    '<input id="auth-mfa-otpcode" name="otpCode"></form>'
)
APPROVAL_PAGE = '<div id="resend-approval-alert"></div>'
CAPTCHA_PAGE = '<img alt="CAPTCHA" src="x">'
UNKNOWN_PAGE = "<html><body><p>seltsame Seite</p></body></html>"
LOGIN_REQUIRED_PAGE = (
    '<form name="signIn" action="/ap/signin"><input type="password" name="password"></form>'
)
REDIRECT_URL = "https://www.amazon.com/ap/maplanding?openid.oa2.authorization_code=THECODE"
REGISTER_OK = {
    "response": {
        "success": {
            "tokens": {
                "bearer": {
                    "refresh_token": "Atnr|refresh-secret-value-1234567890",
                    "access_token": "Atna|access-secret-value-1234567890",
                    "expires_in": "3600",
                },
                "website_cookies": [],
            }
        }
    }
}
EXCHANGE_OK = {
    "response": {
        "tokens": {
            "cookies": {
                ".amazon.de": [{"Name": "session-id", "Value": '"sid-secret-value-123"'}],
            }
        }
    }
}


class _Session:
    """Async-Kontext um ``FakeHttp`` (ersetzt ``aiohttp.ClientSession``)."""

    def __init__(self, http: FakeHttp) -> None:
        self.http = http

    async def __aenter__(self) -> FakeHttp:
        return self.http

    async def __aexit__(self, *exc: object) -> None:
        return None


class _Flow(cf.PaketZentraleConfigFlow):
    """Config-Flow ohne Home-Assistant-Kern: Eintragsliste und Unique-ID entfallen."""

    handler = "paket_zentrale"
    flow_id = "test-flow"

    async def async_set_unique_id(self, unique_id=None, *, raise_on_progress=True):
        return None

    def _abort_if_unique_id_configured(self, *args, **kwargs) -> None:
        return None

    def _async_current_entries(self, include_ignore=None):
        return []


def _make_flow(monkeypatch, handler):
    """Flow und die von ihm geöffneten ``FakeHttp``-Sitzungen (Liste) erzeugen."""
    sessions: list[FakeHttp] = []

    def factory(*args, **kwargs):
        http = FakeHttp(handler)
        sessions.append(http)
        return _Session(http)

    monkeypatch.setattr(cf.aiohttp, "ClientSession", factory)
    flow = _Flow()
    flow.context = {}
    return flow, sessions


async def _start(flow, user_input):
    result = await flow.async_step_user({"account_name": "Test", "provider": "amazon"})
    assert result["step_id"] == "credentials"
    return await flow.async_step_credentials(user_input)


def _all_requests(sessions):
    return [req for http in sessions for req in http.requests]


def _login_handler(*, mfa=True, order_page=ORDER_PAGE, password_page=MFA_PAGE, state=None):
    """Handler für die Anmeldung, Registrierung, den Cookie-Tausch und die Bestellseite."""

    def handler(method, url, kwargs):
        data = kwargs.get("data") or {}
        if method == "GET":
            if "order-history" in url:
                return FakeResponse(body=order_page, url=url)
            if state is not None and state.get("approved"):
                return FakeResponse(body=MFA_PAGE, url="https://www.amazon.de/ap/mfa")
            return FakeResponse(body=EMAIL_PAGE, url=url)
        if url.endswith("/auth/register"):
            return FakeResponse(json_data=REGISTER_OK)
        if "exchangetoken" in url:
            return FakeResponse(json_data=EXCHANGE_OK)
        if url.endswith("/auth/token"):
            return FakeResponse(json_data=EXCHANGE_OK)
        if url.endswith("/auth/deregister"):
            return FakeResponse(json_data={})
        if "email" in data and "password" not in data:
            return FakeResponse(body=PASSWORD_PAGE, url="https://www.amazon.de/ap/signin")
        if "password" in data:
            return FakeResponse(body=password_page, url="https://www.amazon.de/ap/signin")
        if "otpCode" in data:
            return FakeResponse(body="", url=REDIRECT_URL)
        raise AssertionError(f"unerwartete Anfrage {method} {url} {data}")

    return handler


def _is_deregister(req) -> bool:
    return req[0] == "POST" and req[1].endswith("/auth/deregister")


def test_credentials_with_totp_secret_posts_exactly_one_otp_and_creates_entry(monkeypatch):
    """Zugangsdaten mit TOTP-Secret: ein OTP-POST, Eintrag mit ``auth_method = app`` (1.1, 2.1)."""
    flow, sessions = _make_flow(monkeypatch, _login_handler())

    async def run():
        return await _start(
            flow,
            {
                CONF_USERNAME: EMAIL,
                CONF_PASSWORD: PASSWORD,
                CONF_AMAZON_TOTP_SECRET: TOTP_SECRET,
                CONF_TOKEN: "",
            },
        )

    async def run_confirmed():
        form = await run()
        assert form["step_id"] == "amazon_registered"
        return await flow.async_step_amazon_registered({})

    result = asyncio.run(run_confirmed())

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_AUTH_METHOD] == "app"
    assert CONF_AMAZON_APP in result["data"]
    assert CONF_TOKEN not in result["data"]
    otp_posts = [p for http in sessions for p in http.posts() if "otpCode" in p[1]]
    assert len(otp_posts) == 1


def test_credentials_without_secret_asks_for_manual_otp_then_creates_entry(monkeypatch):
    """Ohne Secret: Formular ``amazon_otp``, manueller Code setzt die Anmeldung fort (2.2, 2.4)."""
    flow, sessions = _make_flow(monkeypatch, _login_handler())

    async def run():
        first = await _start(flow, {CONF_USERNAME: EMAIL, CONF_PASSWORD: PASSWORD})
        await flow.async_step_amazon_otp({CONF_AMAZON_OTP: "654321"})
        second = await flow.async_step_amazon_registered({})
        return first, second

    first, second = asyncio.run(run())

    assert first["type"] is FlowResultType.FORM
    assert first["step_id"] == "amazon_otp"
    # Vor der Eingabe wurde kein OTP gesendet.
    assert second["type"] is FlowResultType.CREATE_ENTRY
    assert second["data"][CONF_AUTH_METHOD] == "app"
    otp_posts = [p for http in sessions for p in http.posts() if "otpCode" in p[1]]
    assert [p[1]["otpCode"] for p in otp_posts] == ["654321"]


@pytest.mark.parametrize("secret", ["!!!", "kein base32 1", "A"])
def test_invalid_totp_secret_shows_error_without_any_request(monkeypatch, secret):
    """Ungültiges Secret: Fehler ``amazon_totp_secret_invalid``, kein Request (2.6, Property 15)."""
    flow, sessions = _make_flow(monkeypatch, _login_handler())

    async def run():
        return await _start(
            flow,
            {CONF_USERNAME: EMAIL, CONF_PASSWORD: PASSWORD, CONF_AMAZON_TOTP_SECRET: secret},
        )

    try:
        cf.generate_totp(secret)
    except (ValueError, TypeError):
        pass
    else:  # pragma: no cover - Testdaten müssen ungültig sein
        pytest.skip("Secret ist für generate_totp gültig")

    result = asyncio.run(run())

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    assert result["errors"] == {"base": "amazon_totp_secret_invalid"}
    assert sessions == []
    assert _all_requests(sessions) == []


def test_approval_notice_then_ok_resumes_login_without_password_and_creates_entry(monkeypatch):
    """Freigabehinweis: Formular ohne Eingabefeld, OK setzt per GET fort (7.8, 7.9)."""
    state: dict = {}
    flow, sessions = _make_flow(
        monkeypatch, _login_handler(password_page=APPROVAL_PAGE, state=state)
    )

    async def run():
        first = await _start(
            flow,
            {CONF_USERNAME: EMAIL, CONF_PASSWORD: PASSWORD, CONF_AMAZON_TOTP_SECRET: TOTP_SECRET},
        )
        state["approved"] = True
        after_ok = await flow.async_step_amazon_approval({})
        await flow.async_step_amazon_otp({CONF_AMAZON_OTP: "123456"})
        final = await flow.async_step_amazon_registered({})
        return first, after_ok, final

    first, after_ok, final = asyncio.run(run())

    assert first["type"] is FlowResultType.FORM
    assert first["step_id"] == "amazon_approval"
    assert first["errors"] == {"base": "amazon_approval_required"}
    assert len(first["data_schema"].schema) == 0  # kein Eingabefeld, nur „OK“
    assert after_ok["step_id"] == "amazon_otp"
    assert final["type"] is FlowResultType.CREATE_ENTRY
    # Das Passwort wurde nur einmal gesendet (nicht bei der Fortsetzung).
    password_posts = [p for http in sessions for p in http.posts() if "password" in p[1]]
    assert len(password_posts) == 1


def test_approval_not_yet_granted_shows_approval_form_again_without_entry(monkeypatch):
    """OK ohne erteilte Freigabe: wieder ``amazon_approval_required``, kein Eintrag (7.9)."""
    # ``state["approved"]`` bleibt ungesetzt: die Fortsetzung sieht die E-Mail-Seite
    # (Sitzung verloren), der Flow startet mit den Zugangsdaten neu und erreicht
    # erneut den Freigabehinweis.
    flow, _sessions = _make_flow(
        monkeypatch, _login_handler(password_page=APPROVAL_PAGE, state={})
    )

    async def run():
        await _start(
            flow,
            {CONF_USERNAME: EMAIL, CONF_PASSWORD: PASSWORD, CONF_AMAZON_TOTP_SECRET: TOTP_SECRET},
        )
        return await flow.async_step_amazon_approval({})

    result = asyncio.run(run())

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "amazon_approval"
    assert result["errors"] == {"base": "amazon_approval_required"}


def test_captcha_shows_error_without_entry(monkeypatch):
    """CAPTCHA: Fehler ``amazon_captcha_required``, kein Eintrag, kein POST (7.3)."""

    def handler(method, url, kwargs):
        if method == "GET":
            return FakeResponse(body=CAPTCHA_PAGE, url=url)
        raise AssertionError("nach einer CAPTCHA-Seite darf kein POST folgen")

    flow, sessions = _make_flow(monkeypatch, handler)

    async def run():
        return await _start(
            flow,
            {CONF_USERNAME: EMAIL, CONF_PASSWORD: PASSWORD, CONF_AMAZON_TOTP_SECRET: TOTP_SECRET},
        )

    result = asyncio.run(run())

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    assert result["errors"] == {"base": "amazon_captcha_required"}
    assert not [p for http in sessions for p in http.posts()]


def test_unknown_page_shows_error_without_entry(monkeypatch):
    """Unbekannte Seite: Fehler ``amazon_unknown_page``, kein Eintrag (7.5)."""

    def handler(method, url, kwargs):
        if method == "GET":
            return FakeResponse(body=UNKNOWN_PAGE, url=url)
        raise AssertionError("nach einer unbekannten Seite darf kein POST folgen")

    flow, sessions = _make_flow(monkeypatch, handler)

    async def run():
        return await _start(
            flow,
            {CONF_USERNAME: EMAIL, CONF_PASSWORD: PASSWORD, CONF_AMAZON_TOTP_SECRET: TOTP_SECRET},
        )

    result = asyncio.run(run())

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    assert result["errors"] == {"base": "amazon_unknown_page"}
    assert not [p for http in sessions for p in http.posts()]


def test_missing_order_page_aborts_without_entry_and_deregisters_device(monkeypatch):
    """Keine Bestellseite: kein Eintrag, Cleanup-Deregistrierung (Phase-0-Abbruch, 1.1)."""
    flow, sessions = _make_flow(monkeypatch, _login_handler(order_page=LOGIN_REQUIRED_PAGE))

    async def run():
        return await _start(
            flow,
            {CONF_USERNAME: EMAIL, CONF_PASSWORD: PASSWORD, CONF_AMAZON_TOTP_SECRET: TOTP_SECRET},
        )

    result = asyncio.run(run())

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    assert result["errors"] == {"base": "amazon_cookie_exchange_insufficient"}
    requests = _all_requests(sessions)
    assert any(r[0] == "POST" and r[1].endswith("/auth/register") for r in requests)
    assert any(_is_deregister(r) for r in requests)
