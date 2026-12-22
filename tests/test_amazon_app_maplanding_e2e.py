"""Ende-zu-Ende-Test: Login → OTP → Redirect auf /ap/maplanding (HTTP 404) → Registrierung → Cookie-Tausch → Eintrag.

Task 3.6, vierte Nachbesserung (0.2.0-alpha.5).

Die Seiten unten sind AUS DEM LIVE-LOG VON 0.2.0-alpha.4 REKONSTRUIERT, keine
mitgeschnittenen Originale. Belegt sind nur Struktur und Namen aus dem Log:

* E-Mail-Seite (Schritt 20/30): Hidden-Felder + ``email`` + ``password``.
* ``/ap/signin`` Passwortseite (Schritt 31).
* ``/ap/mfa/new-otp`` Geräteauswahl (Schritt 40, ``kind=totp``) mit Formular ``ue_back``.
* ``/ap/mfa`` mit ``otpCode``, ``deviceId``, ``rememberDevice`` (Schritt 41/42).
* Antwort auf den OTP-POST: aiohttp folgte der Weiterleitung selbst, die finale URL ist
  ``https://www.amazon.com/ap/maplanding?...`` mit den Query-Schlüsseln aus dem Log;
  Status 404, Seite „Page Not Found“ mit Formular ``field-keywords``.

Alle Werte (Tokens, Code, ``arb``) sind erfunden.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from homeassistant.data_entry_flow import FlowResultType

from custom_components.paket_zentrale import config_flow as cf
from custom_components.paket_zentrale.const import (
    CONF_AMAZON_APP,
    CONF_AMAZON_TOTP_SECRET,
    CONF_AUTH_METHOD,
    CONF_PASSWORD,
    CONF_USERNAME,
)
from custom_components.paket_zentrale.providers.amazon.app_auth import (
    AppAuthClient,
    _is_code_url,
)
from custom_components.paket_zentrale.providers.amazon.app_errors import AppAuthFailure, Reason
from custom_components.paket_zentrale.providers.amazon.diagnostics_log import LOGGER, LoginTrace
from fakes import ORDER_PAGE, FakeHttp, FakeResponse

EMAIL = "user@example.invalid"
PASSWORD = "geheim-nur-test-12345"
TOTP_SECRET = "JBSWY3DPEHPK3PXP"  # nur für Tests
ARB = "ARB-secret-value-xyz"
AUTH_CODE = "AUTHCODE-secret-value-98765"

CLAIM_URL = f"https://www.amazon.com/ax/claim?arb={ARB}"
MAPLANDING_URL = (
    "https://www.amazon.com/ap/maplanding?openid.assoc_handle=amzn_dp_project_dee_ios"
    "&openid.claimed_id=https%3A%2F%2Fwww.amazon.com%2Fap%2Fid%2Famzn1.account.X"
    "&openid.identity=https%3A%2F%2Fwww.amazon.com%2Fap%2Fid%2Famzn1.account.X"
    "&openid.mode=id_res&openid.ns=http%3A%2F%2Fspecs.openid.net%2Fauth%2F2.0"
    "&openid.ns.oa2=http%3A%2F%2Fwww.amazon.com%2Fap%2Fext%2Foauth%2F2"
    "&openid.ns.pape=http%3A%2F%2Fspecs.openid.net%2Fextensions%2Fpape%2F1.0"
    f"&openid.oa2.authorization_code={AUTH_CODE}"
    "&openid.op_endpoint=https%3A%2F%2Fwww.amazon.com%2Fap%2Fsignin"
    "&openid.pape.auth_policies=http%3A%2F%2Fschemas.openid.net%2Fpape%2Fpolicies%2F2007%2F06%2Fmulti-factor"
    "&openid.pape.auth_time=2026-01-01T00%3A00%3A00Z"
    "&openid.response_nonce=2026-01-01T00%3A00%3A00Z0000"
    "&openid.return_to=https%3A%2F%2Fwww.amazon.com%2Fap%2Fmaplanding"
)

# --- rekonstruierte Seiten (siehe Modul-Docstring) ----------------------------------------

EMAIL_PAGE = f"""
<html><head><title>Amazon Sign-In</title></head><body>
<form id="ap_login_form" name="signIn" method="post" action="/ax/claim?arb={ARB}">
  <input type="hidden" name="appActionToken" value="tok-1">
  <input type="hidden" name="appAction" value="SIGNIN_CLAIM_COLLECT">
  <input type="hidden" name="subPageType" value="FullPageUnifiedClaimCollect">
  <input type="email" name="email" id="ap_email">
  <input type="password" name="password" id="ap_password" value="">
  <input type="submit" id="continue">
</form></body></html>
"""

PASSWORD_PAGE = """
<html><body>
<form id="ap_login_form" name="signIn" method="post" action="https://www.amazon.com/ap/signin">
  <input type="hidden" name="appActionToken" value="tok-2">
  <input type="hidden" name="appAction" value="SIGNIN_PWD_COLLECT">
  <input type="hidden" name="email" value="user@example.invalid">
  <input type="password" name="password" id="ap_password">
  <input type="submit" id="signInSubmit">
</form></body></html>
"""

DEVICE_SELECT_PAGE = """
<html><body>
<form id="auth-select-device-form" method="post" action="/ap/mfa/new-otp">
  <input type="hidden" name="appActionToken" value="tok-3">
  <input type="hidden" name="appAction" value="NEW_OTP">
  <input type="radio" name="otpDeviceContext" value="ctx-totp,TOTP">
  <input type="submit" id="auth-send-code">
</form>
<form id="ue_back" method="get" action="/ap/signin"></form>
</body></html>
"""

MFA_PAGE = """
<html><body>
<form id="auth-mfa-form" method="post" action="/ap/mfa">
  <input type="hidden" name="appActionToken" value="tok-4">
  <input type="hidden" name="deviceId" value="dev-1">
  <input type="text" id="auth-mfa-otpcode" name="otpCode">
  <input type="checkbox" name="rememberDevice" value="true">
  <input type="submit" id="auth-signin-button">
</form></body></html>
"""

NOT_FOUND_PAGE = (
    "<html><head><title>Page Not Found</title></head><body>"
    '<form action="/s" id="nav-search"><input type="text" name="field-keywords"></form>'
    "</body></html>"
)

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
            "cookies": {".amazon.de": [{"Name": "session-id", "Value": '"sid-secret-value-123"'}]}
        }
    }
}


class _Session:
    def __init__(self, http: FakeHttp) -> None:
        self.http = http

    async def __aenter__(self) -> FakeHttp:
        return self.http

    async def __aexit__(self, *exc: object) -> None:
        return None


class _Flow(cf.PaketZentraleConfigFlow):
    handler = "paket_zentrale"
    flow_id = "test-flow"

    async def async_set_unique_id(self, unique_id=None, *, raise_on_progress=True):
        return None

    def _abort_if_unique_id_configured(self, *args, **kwargs) -> None:
        return None

    def _async_current_entries(self, include_ignore=None):
        return []


def _hop(url: str) -> SimpleNamespace:
    return SimpleNamespace(url=url)


def _handler(*, history_only: bool = False):
    """Login-Handler; die OTP-Antwort ist die maplanding-Seite mit HTTP 404."""

    def handler(method, url, kwargs):
        data = kwargs.get("data") or {}
        if method == "GET":
            if "order-history" in url:
                return FakeResponse(body=ORDER_PAGE, url=url)
            assert urlsplit(url).path != "/ap/maplanding", "maplanding darf nie abgerufen werden"
            return FakeResponse(body=EMAIL_PAGE, url=CLAIM_URL)
        if url.endswith("/auth/register"):
            return FakeResponse(json_data=REGISTER_OK)
        if "exchangetoken" in url or url.endswith("/auth/token"):
            return FakeResponse(json_data=EXCHANGE_OK)
        if url.endswith("/auth/deregister"):
            return FakeResponse(json_data={})
        if data.get("appAction") == "SIGNIN_CLAIM_COLLECT":
            return FakeResponse(body=PASSWORD_PAGE, url="https://www.amazon.com/ax/claim")
        if data.get("appAction") == "SIGNIN_PWD_COLLECT":
            return FakeResponse(body=DEVICE_SELECT_PAGE, url="https://www.amazon.com/ap/mfa/new-otp")
        if "otpDeviceContext" in data:
            return FakeResponse(body=MFA_PAGE, url="https://www.amazon.com/ap/mfa")
        if "otpCode" in data:
            if history_only:
                return FakeResponse(
                    status=404, body=NOT_FOUND_PAGE, url="https://www.amazon.com/ap/mfa-weg",
                    history=[_hop("https://www.amazon.com/ap/mfa"), _hop(MAPLANDING_URL)],
                )
            return FakeResponse(
                status=404, body=NOT_FOUND_PAGE, url=MAPLANDING_URL,
                history=[_hop("https://www.amazon.com/ap/mfa")],
            )
        raise AssertionError(f"unerwartete Anfrage {method} {url} {data}")

    return handler


def _run_flow(monkeypatch, handler):
    sessions: list[FakeHttp] = []

    def factory(*args, **kwargs):
        http = FakeHttp(handler)
        sessions.append(http)
        return _Session(http)

    monkeypatch.setattr(cf.aiohttp, "ClientSession", factory)
    flow = _Flow()
    flow.context = {}

    async def run():
        await flow.async_step_user({"account_name": "Test", "provider": "amazon"})
        form = await flow.async_step_credentials(
            {CONF_USERNAME: EMAIL, CONF_PASSWORD: PASSWORD, CONF_AMAZON_TOTP_SECRET: TOTP_SECRET}
        )
        if form["type"] is FlowResultType.FORM and form["step_id"] == "amazon_registered":
            return await flow.async_step_amazon_registered({})
        return form

    return asyncio.run(run()), sessions


@pytest.mark.parametrize("history_only", [False, True])
def test_login_otp_maplanding_404_registers_exchanges_and_creates_entry(
    monkeypatch, caplog, history_only
):
    """Code in der finalen URL (404) bzw. nur in der Weiterleitungskette: Eintrag wird angelegt."""
    caplog.set_level(logging.DEBUG, logger=LOGGER.name)
    result, sessions = _run_flow(monkeypatch, _handler(history_only=history_only))

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_AUTH_METHOD] == "app"
    assert CONF_AMAZON_APP in result["data"]

    requests = [r for http in sessions for r in http.requests]
    # Die Landeseite wird nie abgerufen.
    assert not [r for r in requests if urlsplit(r[1]).path == "/ap/maplanding"]
    # Genau ein OTP-POST (404 ist kein OTP-Fehler, kein zweiter Versuch).
    assert len([p for http in sessions for p in http.posts() if "otpCode" in p[1]]) == 1

    # Registrierung (Schritt 60) mit Code, Verifier, Client-ID, frc.
    reg_calls = [r for r in requests if r[0] == "POST" and r[1].endswith("/auth/register")]
    assert len(reg_calls) == 1
    body = reg_calls[0][2]["json"]
    assert body["auth_data"]["authorization_code"] == AUTH_CODE
    assert body["auth_data"]["client_id"].encode()
    first_get = next(r for r in requests if r[0] == "GET")
    query = parse_qs(urlsplit(first_get[1]).query)
    verifier = body["auth_data"]["code_verifier"]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
    assert query["openid.oa2.code_challenge"] == [challenge.decode()]
    client_id_hex = body["auth_data"]["client_id"]
    assert bytes.fromhex(client_id_hex).decode().endswith("#A2IVLV5VM2W81")
    assert query["openid.oa2.client_id"] == [f"device:{client_id_hex}"]
    # frc der Registrierung = frc des Start-Cookies der Anmeldung.
    start_cookie = first_get[2]["headers"]["Cookie"]
    start_frc = dict(p.split("=", 1) for p in start_cookie.split("; "))["frc"]
    assert body["user_context_map"]["frc"] == start_frc
    assert body["registration_data"]["device_serial"] == bytes.fromhex(client_id_hex).decode().split("#")[0]
    assert body["registration_data"]["device_name"].startswith("Paket-Zentrale")

    # Cookie-Tausch und Bestellseite wurden angefragt, keine Deregistrierung.
    assert any("exchangetoken" in r[1] or r[1].endswith("/auth/token") for r in requests)
    assert any("order-history" in r[1] for r in requests)
    assert not any(r[1].endswith("/auth/deregister") for r in requests)

    # Logging: Code und Zugangsdaten tauchen nie auf; Tausch-/Eintragsereignisse sind da.
    text = "\n".join(r.getMessage() for r in caplog.records if r.name == LOGGER.name)
    assert "event=amazon_login_authcode" in text and "authcode=present" in text
    assert "event=amazon_cookie_exchange" in text and "event=amazon_entry_created" in text
    for secret in (AUTH_CODE, PASSWORD, EMAIL, ARB, start_frc, verifier):
        assert secret not in text


@pytest.mark.parametrize(
    "url, expected",
    [
        (MAPLANDING_URL, True),
        ("https://www.amazon.com/ap/maplanding?openid.oa2.authorization_code=C", True),
        ("https://www.amazon.com/ap/maplanding?openid.oa2.authorization_code=", False),
        ("https://www.amazon.com/ap/maplanding?x=1", False),
        ("http://www.amazon.com/ap/maplanding?openid.oa2.authorization_code=C", False),
        ("https://evil.example/ap/maplanding?openid.oa2.authorization_code=C", False),
        ("https://www.amazon.com.evil.example/ap/maplanding?openid.oa2.authorization_code=C", False),
        ("https://www.amazon.com/ap/signin?openid.oa2.authorization_code=C", False),
    ],
)
def test_code_url_requires_https_allowed_host_and_maplanding_path(url, expected):
    assert _is_code_url(url) is expected


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://evil.example/ap/maplanding?openid.oa2.authorization_code=EVILCODE",
        "https://www.amazon.com/ap/other?openid.oa2.authorization_code=EVILCODE",
    ],
)
def test_code_on_foreign_host_or_wrong_path_is_not_accepted(bad_url):
    def handler(method, url, kwargs):
        data = kwargs.get("data") or {}
        if method == "GET":
            return FakeResponse(body=EMAIL_PAGE, url=CLAIM_URL)
        if data.get("appAction") == "SIGNIN_CLAIM_COLLECT":
            return FakeResponse(body=PASSWORD_PAGE, url="https://www.amazon.com/ax/claim")
        return FakeResponse(
            status=404, body=NOT_FOUND_PAGE, url="https://www.amazon.com/ap/x",
            history=[_hop(bad_url)],
        )

    async def run():
        client = AppAuthClient(FakeHttp(handler), "amazon.de", LoginTrace(strict=True))
        await client.start_login(EMAIL, PASSWORD, None, "Paket-Zentrale")

    with pytest.raises(AppAuthFailure) as exc_info:
        asyncio.run(run())
    assert exc_info.value.reason is Reason.UNKNOWN_PAGE
