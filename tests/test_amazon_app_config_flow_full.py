"""Beispieltests für den vollständigen Config-Flow des Amazon-App-Logins (Task 8.5).

Ergänzt ``test_amazon_app_config_flow.py`` (Phase-0-Pfade) um: Fallback-Formular
bei Fehlern, CVF mit Zustellweg, Nachbarfenster, Abschlussschritt mit Gerätename,
Browser-Import nur mit Token sowie Reauth von Legacy- und App-Einträgen.

Der echte ``PaketZentraleConfigFlow`` läuft gegen ``FakeHttp`` (kein Netzwerk). Für
den Reauth ersetzt ein kleines ``hass``-Objekt ``config_entries`` (``async_get_entry``,
``async_update_entry``). ``FakeHttp`` braucht eine laufende Event-Loop, daher entsteht
alles innerhalb von ``asyncio.run``.

**Validates: Requirements 2.3, 2.5, 3.3, 6.3, 6.4, 10.3, 12.3, 12.5, 15.1, 15.3**
"""

from __future__ import annotations

import asyncio
import copy
from types import SimpleNamespace

import pytest
import voluptuous as vol
from homeassistant.data_entry_flow import FlowResultType

from custom_components.paket_zentrale import config_flow as cf
from custom_components.paket_zentrale.const import (
    CONF_ACCOUNT_NAME,
    CONF_AMAZON_APP,
    CONF_AMAZON_OTP,
    CONF_AMAZON_STORES,
    CONF_AMAZON_TOTP_SECRET,
    CONF_AUTH_METHOD,
    CONF_PASSWORD,
    CONF_PROVIDER,
    CONF_TOKEN,
    CONF_USERNAME,
)
from custom_components.paket_zentrale.providers.amazon.app_models import (
    AppRegistration,
    AppState,
)
from fakes import ORDER_PAGE, FakeHttp, FakeResponse

EMAIL = "user@example.invalid"
PASSWORD = "geheim-nur-test-12345"
TOTP_SECRET = "JBSWY3DPEHPK3PXP"  # nur für Tests
OLD_REFRESH = "Atnr|old-refresh-secret-1234567890"
BROWSER_TOKEN = '{"cookies": {"session-id": "browser-secret-123"}}'

EMAIL_PAGE = '<form id="signIn" action="/ap/signin"><input type="email" name="email"></form>'
PASSWORD_PAGE = (
    '<form id="signIn" action="/ap/signin"><input type="password" name="password"></form>'
)
MFA_PAGE = (
    '<form id="auth-mfa-form" action="/ap/mfa">'
    '<input id="auth-mfa-otpcode" name="otpCode"></form>'
)
CVF_PAGE = (
    '<div id="cvf-page-content"><form action="/ap/cvf/verify" method="post">'
    '<input type="hidden" name="csrf" value="c1"><input type="submit"></form></div>'
)
CVF_CODE_PAGE = (
    '<div id="cvf-page-content"><form action="/ap/cvf/verify" method="post">'
    '<input type="hidden" name="csrf" value="c2"><input type="text" name="code"></form></div>'
)
CAPTCHA_PAGE = '<img alt="CAPTCHA" src="x">'
UNKNOWN_PAGE = "<html><body><p>seltsame Seite</p></body></html>"
APPROVAL_PAGE = '<div id="resend-approval-alert"></div>'
LOGIN_REQUIRED_PAGE = (
    '<form name="signIn" action="/ap/signin"><input type="password" name="password"></form>'
)
REDIRECT_URL = "https://www.amazon.com/ap/maplanding?openid.oa2.authorization_code=THECODE"
REGISTER_OK = {
    "response": {
        "success": {
            "tokens": {
                "bearer": {
                    "refresh_token": "Atnr|new-refresh-secret-value-1234567890",
                    "access_token": "Atna|access-secret-value-1234567890",
                    "expires_in": "3600",
                },
                "website_cookies": [],
            }
        }
    }
}
REGISTER_FAIL = {"response": {"error": {"code": "InvalidValue", "message": "x"}}}
EXCHANGE_OK = {
    "response": {
        "tokens": {
            "cookies": {
                ".amazon.de": [{"Name": "session-id", "Value": '"sid-secret-value-123"'}],
            }
        }
    }
}
REFRESH_OK = {"access_token": "Atna|refreshed-access-secret-123456", "expires_in": "3600"}


class _Session:
    def __init__(self, http: FakeHttp) -> None:
        self.http = http

    async def __aenter__(self) -> FakeHttp:
        return self.http

    async def __aexit__(self, *exc: object) -> None:
        return None


class _Flow(cf.PaketZentraleConfigFlow):
    """Config-Flow ohne Home-Assistant-Kern."""

    handler = "paket_zentrale"
    flow_id = "test-flow"
    existing_entries: list = []

    async def async_set_unique_id(self, unique_id=None, *, raise_on_progress=True):
        return None

    def _abort_if_unique_id_configured(self, *args, **kwargs) -> None:
        return None

    def _async_current_entries(self, include_ignore=None):
        return list(self.existing_entries)


def _make_flow(monkeypatch, handler, *, entry=None):
    sessions: list[FakeHttp] = []
    updates: list[tuple[object, dict]] = []

    def factory(*args, **kwargs):
        http = FakeHttp(handler)
        sessions.append(http)
        return _Session(http)

    monkeypatch.setattr(cf.aiohttp, "ClientSession", factory)
    # ``async_abort`` im Reauth entfernt die Benachrichtigung; ohne laufendes hass ein No-op.
    monkeypatch.setattr(
        "homeassistant.config_entries.persistent_notification.async_dismiss",
        lambda *a, **k: None,
    )
    flow = _Flow()
    flow.context = {"entry_id": "entry-1", "source": "reauth"} if entry is not None else {}
    if entry is not None:
        flow.hass = SimpleNamespace(
            config_entries=SimpleNamespace(
                async_get_entry=lambda entry_id: entry if entry_id == "entry-1" else None,
                async_get_known_entry=lambda entry_id: entry,
                flow=SimpleNamespace(async_progress_by_handler=lambda *a, **k: []),
                async_update_entry=lambda e, data=None, **kw: updates.append((e, dict(data))),
            )
        )
    return flow, sessions, updates


def _requests(sessions):
    return [req for http in sessions for req in http.requests]


def _posts(sessions):
    return [p for http in sessions for p in http.posts()]


def _otp_posts(sessions):
    return [p for p in _posts(sessions) if "otpCode" in p[1]]


def _is_post(req, suffix: str) -> bool:
    return req[0] == "POST" and req[1].endswith(suffix)


def _handler(
    *,
    first_page=MFA_PAGE,
    otp_rejects: int = 0,
    order_page=ORDER_PAGE,
    register_response=REGISTER_OK,
    register_status: int = 200,
):
    """Anmeldung, Registrierung, Cookie-Tausch, Refresh, Deregistrierung und Bestellseite."""
    counter = {"otp": 0}

    def handler(method, url, kwargs):
        data = kwargs.get("data") or {}
        if method == "GET":
            if "order-history" in url:
                return FakeResponse(body=order_page, url=url)
            return FakeResponse(body=EMAIL_PAGE, url=url)
        if url.endswith("/auth/register"):
            return FakeResponse(status=register_status, json_data=register_response)
        if url.endswith("/auth/deregister"):
            return FakeResponse(json_data={})
        if "exchangetoken" in url:
            return FakeResponse(json_data=EXCHANGE_OK)
        if url.endswith("/auth/token"):
            if "access_token" in str(kwargs.get("data") or kwargs.get("json") or ""):
                if "requested_token_type': 'access_token" in str(kwargs):
                    return FakeResponse(json_data=REFRESH_OK)
            return FakeResponse(json_data=EXCHANGE_OK)
        if "/ap/cvf" in url:
            if data.get("code"):
                return FakeResponse(body="", url=REDIRECT_URL)
            return FakeResponse(body=CVF_CODE_PAGE, url="https://www.amazon.com/ap/cvf/verify")
        if "email" in data and "password" not in data:
            return FakeResponse(body=PASSWORD_PAGE, url="https://www.amazon.com/ap/signin")
        if "password" in data:
            return FakeResponse(body=first_page, url="https://www.amazon.com/ap/signin")
        if "otpCode" in data:
            counter["otp"] += 1
            if counter["otp"] <= otp_rejects:
                return FakeResponse(body=MFA_PAGE, url="https://www.amazon.com/ap/mfa")
            return FakeResponse(body="", url=REDIRECT_URL)
        raise AssertionError(f"unerwartete Anfrage {method} {url} {data}")

    return handler


def _defaults(result) -> dict:
    return {
        str(key): key.default()
        for key in result["data_schema"].schema
        if callable(getattr(key, "default", None)) and key.default is not vol.UNDEFINED
    }


def _field_names(result) -> set[str]:
    return {str(key) for key in result["data_schema"].schema}


async def _start(flow, user_input):
    result = await flow.async_step_user({"account_name": "Test", "provider": "amazon"})
    assert result["step_id"] == "credentials"
    return await flow.async_step_credentials(user_input)


CREDS = {CONF_USERNAME: EMAIL, CONF_PASSWORD: PASSWORD, CONF_AMAZON_TOTP_SECRET: TOTP_SECRET}


# --- Fallback-Formular -------------------------------------------------------------------


def _static_handler(page):
    def handler(method, url, kwargs):
        if method == "GET":
            return FakeResponse(body=page, url=url)
        raise AssertionError("nach dieser Seite darf kein POST folgen")

    return handler


@pytest.mark.parametrize(
    "handler, error_key",
    [
        (_static_handler(CAPTCHA_PAGE), "amazon_captcha_required"),
        (_static_handler(UNKNOWN_PAGE), "amazon_unknown_page"),
        (
            _handler(register_response=REGISTER_FAIL, register_status=400),
            "amazon_registration_failed",
        ),
        (_handler(order_page=LOGIN_REQUIRED_PAGE), "amazon_cookie_exchange_insufficient"),
    ],
)
def test_fallback_error_shows_credentials_form_with_browser_import_field_and_no_entry(
    monkeypatch, handler, error_key
):
    """Fallback-Ursachen: Formular ``credentials`` mit Token-Feld, E-Mail vorbelegt, kein Eintrag (15.1, 15.3)."""
    flow, _sessions, _updates = _make_flow(monkeypatch, handler)

    result = asyncio.run(_start(flow, dict(CREDS)))

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    assert result["errors"] == {"base": error_key}
    assert CONF_TOKEN in _field_names(result)  # Browser-Import bleibt erreichbar
    assert _defaults(result)[CONF_USERNAME] == EMAIL
    assert _defaults(result)[CONF_PASSWORD] == ""  # Passwort wird nicht zurückgegeben


def test_approval_required_offers_no_fallback_form(monkeypatch):
    """Freigabehinweis: kein Fallback-Angebot, Schritt ``amazon_approval`` ohne Token-Feld (15.3)."""
    flow, _sessions, _updates = _make_flow(monkeypatch, _handler(first_page=APPROVAL_PAGE))

    result = asyncio.run(_start(flow, dict(CREDS)))

    assert result["step_id"] == "amazon_approval"
    assert result["errors"] == {"base": "amazon_approval_required"}
    assert _field_names(result) == set()


# --- CVF, Nachbarfenster ------------------------------------------------------------------


def test_cvf_asks_for_code_with_delivery_text_and_creates_entry(monkeypatch):
    """CVF: Start-POST, dann ``amazon_otp`` mit Zustellweg E-Mail; Code schließt die Anmeldung ab (2.5)."""
    flow, sessions, _updates = _make_flow(monkeypatch, _handler(first_page=CVF_PAGE))

    async def run():
        form = await _start(flow, {CONF_USERNAME: EMAIL, CONF_PASSWORD: PASSWORD})
        done = await flow.async_step_amazon_otp({CONF_AMAZON_OTP: "123456"})
        final = await flow.async_step_amazon_registered({})
        return form, done, final

    form, done, final = asyncio.run(run())

    assert form["type"] is FlowResultType.FORM
    assert form["step_id"] == "amazon_otp"
    assert form["errors"] == {}
    assert form["description_placeholders"]["delivery"] == "Delivery: e-mail."
    assert CONF_AMAZON_OTP in _field_names(form)
    assert done["step_id"] == "amazon_registered"
    assert final["type"] is FlowResultType.CREATE_ENTRY
    cvf_posts = [p for p in _posts(sessions) if "/ap/cvf" in p[0]]
    assert [p[1].get("code") for p in cvf_posts] == ["", "123456"]


def test_totp_first_window_rejected_second_window_accepted(monkeypatch):
    """Erster TOTP abgelehnt: genau ein Nachbarfenster-Versuch mit anderem Code, dann Eintrag (2.3)."""
    flow, sessions, _updates = _make_flow(monkeypatch, _handler(otp_rejects=1))

    async def run():
        form = await _start(flow, dict(CREDS))
        assert form["step_id"] == "amazon_registered"
        return await flow.async_step_amazon_registered({})

    result = asyncio.run(run())

    codes = [p[1]["otpCode"] for p in _otp_posts(sessions)]
    assert len(codes) == 2
    assert codes[0] != codes[1]
    assert all(len(c) == 6 and c.isdigit() for c in codes)
    assert result["type"] is FlowResultType.CREATE_ENTRY


def test_totp_both_windows_rejected_shows_otp_form_after_exactly_two_posts(monkeypatch):
    """Beide Fenster abgelehnt: ``amazon_otp_rejected`` mit OTP-Formular, nur zwei POSTs, kein Eintrag (2.3)."""
    flow, sessions, _updates = _make_flow(monkeypatch, _handler(otp_rejects=99))

    result = asyncio.run(_start(flow, dict(CREDS)))

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "amazon_otp"
    assert result["errors"] == {"base": "amazon_otp_rejected"}
    assert len(_otp_posts(sessions)) == 2


# --- Abschlussschritt --------------------------------------------------------------------


def test_registered_step_shows_device_name_before_creating_entry(monkeypatch):
    """Abschlussschritt zeigt den Gerätenamen; der Eintrag entsteht erst nach Bestätigung (10.3)."""
    flow, _sessions, _updates = _make_flow(monkeypatch, _handler())

    async def run():
        form = await _start(flow, dict(CREDS))
        again = await flow.async_step_amazon_registered(None)
        final = await flow.async_step_amazon_registered({})
        return form, again, final

    form, again, final = asyncio.run(run())

    assert form["type"] is FlowResultType.FORM
    assert form["step_id"] == "amazon_registered"
    assert form["description_placeholders"]["device_name"] == "Paket-Zentrale"
    assert again["step_id"] == "amazon_registered"
    assert final["type"] is FlowResultType.CREATE_ENTRY
    assert final["data"][CONF_AUTH_METHOD] == "app"
    assert CONF_TOKEN not in final["data"]
    assert CONF_AMAZON_OTP not in final["data"]


def test_registered_step_device_name_contains_account_name_with_several_entries(monkeypatch):
    """Mehrere Einträge: Gerätename enthält den Kontonamen (10.3)."""
    flow, _sessions, _updates = _make_flow(monkeypatch, _handler())
    flow.existing_entries = [object()]

    form = asyncio.run(_start(flow, dict(CREDS)))

    name = form["description_placeholders"]["device_name"]
    assert name.startswith("Paket-Zentrale")
    assert "Test" in name


# --- Browser-Import ----------------------------------------------------------------------


def test_token_only_creates_browser_entry_without_any_request(monkeypatch):
    """Nur Token: Eintrag mit ``browser_cookies``, kein Netzwerkzugriff, keine App-Registrierung (15.1)."""
    flow, sessions, _updates = _make_flow(monkeypatch, _handler())

    result = asyncio.run(_start(flow, {CONF_TOKEN: BROWSER_TOKEN}))

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_AUTH_METHOD] == "browser_cookies"
    assert result["data"][CONF_TOKEN] == BROWSER_TOKEN
    assert CONF_AMAZON_APP not in result["data"]
    assert _requests(sessions) == []


def test_token_next_to_credentials_is_ignored_for_app_login(monkeypatch):
    """Token neben Zugangsdaten: App-Login, der Token landet nicht im Eintrag (15.1)."""
    flow, _sessions, _updates = _make_flow(monkeypatch, _handler())

    async def run():
        await _start(flow, {**CREDS, CONF_TOKEN: BROWSER_TOKEN})
        return await flow.async_step_amazon_registered({})

    result = asyncio.run(run())

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_AUTH_METHOD] == "app"
    assert CONF_TOKEN not in result["data"]


# --- Reauth ------------------------------------------------------------------------------


def _legacy_entry() -> SimpleNamespace:
    return SimpleNamespace(
        entry_id="entry-1",
        title="Amazon – Test",
        data={
            CONF_ACCOUNT_NAME: "Test",
            CONF_PROVIDER: "amazon",
            CONF_USERNAME: EMAIL,
            CONF_PASSWORD: PASSWORD,
            CONF_AMAZON_TOTP_SECRET: TOTP_SECRET,
            CONF_AMAZON_STORES: "amazon.de",
            CONF_TOKEN: BROWSER_TOKEN,
        },
    )


def _app_entry() -> SimpleNamespace:
    entry = _legacy_entry()
    data = dict(entry.data)
    data.pop(CONF_TOKEN)
    state = AppState(
        registrations={
            "amazon.de": AppRegistration(
                device_serial="SERIAL-OLD",
                device_name="Paket-Zentrale Alt",
                refresh_token=OLD_REFRESH,
            )
        }
    )
    data[CONF_AUTH_METHOD] = "app"
    data[CONF_AMAZON_APP] = state.to_dict()
    entry.data = data
    return entry


def _reauth_input(**overrides) -> dict:
    """Eingabe wie nach der Schemavalidierung: leere Felder behalten ihren Vorgabewert."""
    values = {
        CONF_USERNAME: EMAIL,
        CONF_PASSWORD: "",
        CONF_TOKEN: "",
        CONF_AMAZON_TOTP_SECRET: "",
        CONF_AMAZON_STORES: "amazon.de",
    }
    values.update(overrides)
    return values


def test_reauth_form_prefills_email_and_shops_but_not_secrets(monkeypatch):
    """Reauth-Formular: E-Mail und Shops vorbelegt, Passwort/Secret nicht im Formular (12.3, 15.4)."""
    entry = _legacy_entry()
    flow, _sessions, _updates = _make_flow(monkeypatch, _handler(), entry=entry)

    async def run():
        first = await flow.async_step_reauth()
        return first

    result = asyncio.run(run())

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    defaults = _defaults(result)
    assert defaults[CONF_USERNAME] == EMAIL
    assert defaults[CONF_AMAZON_STORES] == "amazon.de"
    assert defaults[CONF_PASSWORD] == ""
    assert defaults[CONF_AMAZON_TOTP_SECRET] == ""
    assert CONF_TOKEN in _field_names(result)


def test_reauth_legacy_entry_switches_to_app_login_and_keeps_other_data(monkeypatch):
    """Legacy-Reauth mit gespeicherten Daten: App-Login, ``token`` entfernt, Rest unverändert (3.3, 12.3, 12.5)."""
    entry = _legacy_entry()
    original = copy.deepcopy(entry.data)
    flow, sessions, updates = _make_flow(monkeypatch, _handler(), entry=entry)

    async def run():
        await flow.async_step_reauth()
        return await flow.async_step_reauth_confirm(_reauth_input())

    result = asyncio.run(run())

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert len(updates) == 1
    updated_entry, data = updates[0]
    assert updated_entry is entry
    assert data[CONF_AUTH_METHOD] == "app"
    assert CONF_AMAZON_APP in data
    assert CONF_TOKEN not in data
    for key in (CONF_ACCOUNT_NAME, CONF_PROVIDER, CONF_USERNAME, CONF_PASSWORD,
                CONF_AMAZON_TOTP_SECRET, CONF_AMAZON_STORES):
        assert data[key] == original[key]
    # Legacy-Eintrag hat keine Registrierung: nichts zu deregistrieren.
    assert not [r for r in _requests(sessions) if r[1].endswith("/auth/deregister")]
    assert entry.data == original  # nur über async_update_entry geändert


def test_reauth_app_entry_replaces_registration_and_deregisters_old_device(monkeypatch):
    """App-Reauth: neue Registrierung (alter Gerätename), alte wird nach dem Erfolg deregistriert (3.3, 6.3, 12.5)."""
    entry = _app_entry()
    flow, sessions, updates = _make_flow(monkeypatch, _handler(), entry=entry)

    async def run():
        await flow.async_step_reauth()
        return await flow.async_step_reauth_confirm(_reauth_input())

    result = asyncio.run(run())

    assert result["reason"] == "reauth_successful"
    assert len(updates) == 1
    data = updates[0][1]
    new_refresh = data[CONF_AMAZON_APP]["registrations"]["amazon.de"]["refresh_token"]
    assert data[CONF_AUTH_METHOD] == "app"
    assert new_refresh != OLD_REFRESH
    requests = _requests(sessions)
    register = next(r for r in requests if _is_post(r, "/auth/register"))
    assert register[2]["json"]["registration_data"]["device_name"] == "Paket-Zentrale Alt"
    deregisters = [i for i, r in enumerate(requests) if _is_post(r, "/auth/deregister")]
    assert deregisters
    assert min(deregisters) > requests.index(register)
    assert any(
        r[0] == "POST" and OLD_REFRESH in str(r[2]) for r in requests
    )  # der alte Refresh-Token wurde für das Entfernen verwendet


@pytest.mark.parametrize(
    "handler, error_key, step_id",
    [
        (_static_handler(CAPTCHA_PAGE), "amazon_captcha_required", "reauth_confirm"),
        (
            _handler(register_response=REGISTER_FAIL, register_status=400),
            "amazon_registration_failed",
            "reauth_confirm",
        ),
        (
            _handler(order_page=LOGIN_REQUIRED_PAGE),
            "amazon_cookie_exchange_insufficient",
            "reauth_confirm",
        ),
    ],
)
def test_reauth_failure_leaves_entry_untouched(monkeypatch, handler, error_key, step_id):
    """Fehler im Reauth: Formular mit Ursache, ``async_update_entry`` wird nicht aufgerufen (12.5, 15.4)."""
    entry = _app_entry()
    original = copy.deepcopy(entry.data)
    flow, sessions, updates = _make_flow(monkeypatch, handler, entry=entry)

    async def run():
        await flow.async_step_reauth()
        return await flow.async_step_reauth_confirm(_reauth_input())

    result = asyncio.run(run())

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == step_id
    assert result["errors"] == {"base": error_key}
    assert updates == []
    assert entry.data == original
    # Die bestehende Registrierung wird bei einem Fehlschlag nicht angetastet.
    assert not [r for r in _requests(sessions) if OLD_REFRESH in str(r[2])]


def test_reauth_with_token_and_empty_password_imports_browser_cookies(monkeypatch):
    """Reauth mit Token und leerem Passwortfeld: Browser-Import ohne App-Login (15.1)."""
    entry = _app_entry()
    flow, sessions, updates = _make_flow(monkeypatch, _handler(), entry=entry)

    async def run():
        await flow.async_step_reauth()
        return await flow.async_step_reauth_confirm(_reauth_input(**{CONF_TOKEN: BROWSER_TOKEN}))

    result = asyncio.run(run())

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert len(updates) == 1
    data = updates[0][1]
    assert data[CONF_AUTH_METHOD] == "browser_cookies"
    assert data[CONF_TOKEN] == BROWSER_TOKEN
    assert CONF_AMAZON_APP not in data
    assert data[CONF_USERNAME] == EMAIL
    # Kein neuer Login und keine neue Registrierung.
    assert not [r for r in _requests(sessions) if _is_post(r, "/auth/register")]
    assert not _posts_with_password(sessions)


def _posts_with_password(sessions):
    return [p for p in _posts(sessions) if "password" in p[1]]


def test_reauth_with_token_and_new_password_uses_app_login(monkeypatch):
    """Token plus neues Passwort: App-Login, Token wird nicht übernommen (15.1)."""
    entry = _legacy_entry()
    flow, _sessions, updates = _make_flow(monkeypatch, _handler(), entry=entry)

    async def run():
        await flow.async_step_reauth()
        return await flow.async_step_reauth_confirm(
            _reauth_input(**{CONF_TOKEN: BROWSER_TOKEN, CONF_PASSWORD: "neues-passwort-123"})
        )

    result = asyncio.run(run())

    assert result["reason"] == "reauth_successful"
    data = updates[0][1]
    assert data[CONF_AUTH_METHOD] == "app"
    assert data[CONF_PASSWORD] == "neues-passwort-123"
    assert CONF_TOKEN not in data
