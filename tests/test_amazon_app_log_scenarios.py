"""Property 1: Log-Maskierung über alle Zeilen (Aufgabe 3.9).

Der Szenario-Generator (``scenarios``) und der Ausführer (``run_scenario``) sind
absichtlich wiederverwendbar: Aufgabe 3.10 (Property 3) hängt einen zweiten
Test mit denselben Szenarien an.

Jedes Szenario läuft gegen ``AppAuthClient`` mit ``FakeHttp`` (kein Netzwerk):
Anmeldung, bei Erfolg weiter mit Registrierung, Token-Erneuerung und Cookie-Tausch.
``FakeHttp`` besitzt einen ``aiohttp.CookieJar`` und wird deshalb innerhalb der
Coroutine erzeugt.

Laufzeit: 100 Durchläufe je Test (``max_examples=100``), keine Reduzierung nötig.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import re
import string
from dataclasses import dataclass, field

import aiohttp
from hypothesis import HealthCheck, given, settings, strategies as st

from custom_components.paket_zentrale.providers.amazon.app_auth import (
    AppAuthClient,
    PendingMfa,
    _AuthCode,
)
from custom_components.paket_zentrale.providers.amazon.app_errors import AppAuthFailure
from custom_components.paket_zentrale.providers.amazon.diagnostics_log import LOGGER, LoginTrace
from fakes import FakeHttp, FakeResponse

STORE = "amazon.de"
APP_LOGGER_PREFIX = "custom_components.paket_zentrale"

# -- Seitenvorlagen (Struktur wie in tests/test_amazon_app_login_flow.py) ---------


def _email_page(hidden: str) -> str:
    return (
        '<form id="signIn" action="/ap/signin">'
        f'<input type="hidden" name="appActionToken" value="{hidden}">'
        '<input type="email" name="email"></form>'
    )


def _password_page(hidden: str) -> str:
    return (
        '<form id="signIn" action="/ap/signin">'
        f'<input type="hidden" name="appActionToken" value="{hidden}">'
        '<input type="password" name="password"></form>'
    )


def _mfa_page(hidden: str) -> str:
    return (
        '<form id="auth-mfa-form" action="/ap/mfa">'
        f'<input type="hidden" name="appActionToken" value="{hidden}">'
        '<input id="auth-mfa-otpcode" name="otpCode"></form>'
    )


def _error_page(email: str, text: str) -> str:
    return (
        '<form id="signIn" action="/ap/signin"><input type="password" name="password">'
        f'<div id="auth-error-message-box">{text} {email}</div></form>'
    )


APPROVAL_PAGE = '<div id="resend-approval-alert"></div>'
CAPTCHA_PAGE = '<img alt="CAPTCHA" src="x">'
JS_WALL_PAGE = '<div id="auth-js-alert-box">Diese Website benötigt JavaScript</div>'

# Schritt, an dem ein Szenario scheitert (oder "success").
LOGIN_KINDS = (
    "credentials_rejected", "otp_rejected", "captcha", "js_wall", "approval_alert",
    "unknown_page", "login_timeout_get", "login_timeout_post", "login_429", "login_5xx",
    "login_client_error",
)
REGISTER_KINDS = (
    "register_400", "register_malformed", "register_5xx", "register_429", "register_timeout",
)
REFRESH_KINDS = ("refresh_5xx", "refresh_429", "refresh_timeout", "refresh_403", "refresh_html")
EXCHANGE_KINDS = (
    "exchange_insufficient", "exchange_5xx", "exchange_429", "exchange_timeout",
    "exchange_302", "exchange_401",
)
ALL_KINDS = ("success", *LOGIN_KINDS, *REGISTER_KINDS, *REFRESH_KINDS, *EXCHANGE_KINDS)


@dataclass(frozen=True)
class Secrets:
    """Alle Werte, die in keiner Logzeile stehen dürfen."""

    email: str
    password: str
    totp_secret: str
    manual_otp: str
    authcode: str
    refresh_token: str
    new_refresh_token: str
    access_token: str
    new_access_token: str
    adp_token: str
    device_key: str
    store_cookie: str
    cookie_values: tuple[str, ...]
    hidden: str
    customer_id: str
    order_number: str
    parcel_number: str
    exc_text: str
    error_text: str

    def values(self) -> list[str]:
        out = [
            self.email, self.email.split("@")[0], self.password, self.totp_secret,
            self.manual_otp, self.authcode, self.refresh_token, self.new_refresh_token,
            self.access_token, self.new_access_token, self.adp_token, self.device_key,
            self.store_cookie, *self.cookie_values, self.hidden, self.customer_id,
            self.order_number, self.parcel_number, self.exc_text, self.error_text,
        ]
        return out


@dataclass(frozen=True)
class Scenario:
    kind: str
    secrets: Secrets
    use_totp: bool  # True: automatischer TOTP, False: manuelles OTP über submit_otp
    resume_after_approval: bool = False


@dataclass
class ScenarioResult:
    records: list[logging.LogRecord]
    sent_otp_codes: list[str]
    sent_serials: list[str] = field(default_factory=list)
    outcome: str = ""


# -- Strategien -------------------------------------------------------------------

_ALNUM = string.ascii_letters + string.digits
_part = st.text(alphabet=_ALNUM + "-_.", min_size=4, max_size=12)
_digits = st.from_regex(r"\d{3,8}", fullmatch=True)  # Ziffernfolge ab 3 Ziffern, Werte ohne Log-Treffer


def _secret_strategy(extra: str = "") -> st.SearchStrategy[str]:
    mid = st.text(alphabet=_ALNUM + extra, min_size=0, max_size=6)
    return st.builds(lambda a, d, m, b: f"{a}{d}{m}{b}", _part, _digits, mid, _part)


_secret = _secret_strategy()
_password = _secret_strategy("!#$%&*+@?")
_email = st.builds(
    lambda local, domain: f"{local}@{domain}.invalid", _secret, st.text(alphabet=string.ascii_lowercase, min_size=3, max_size=8)
)
_totp_secret = st.binary(min_size=10, max_size=20).map(
    lambda raw: base64.b32encode(raw).decode().rstrip("=")
)
_order_number = st.from_regex(r"\d{3}-\d{7}-\d{7}", fullmatch=True)
_parcel_number = st.from_regex(r"(JJD|H|DE)\d{9,18}", fullmatch=True)
_exc_text = st.builds(lambda a, d, b: f"{a} {d} {b}", _secret, _password, _digits)


@st.composite
def _secrets(draw) -> Secrets:
    return Secrets(
        email=draw(_email),
        password=draw(_password),
        totp_secret=draw(_totp_secret),
        manual_otp=draw(st.from_regex(r"\d{6}", fullmatch=True)),
        authcode=draw(_secret),
        refresh_token="Atnr|" + draw(_secret),
        new_refresh_token="Atnr|" + draw(_secret),
        access_token="Atna|" + draw(_secret),
        new_access_token="Atna|" + draw(_secret),
        adp_token=draw(_secret),
        device_key=draw(_secret),
        store_cookie=draw(_secret),
        cookie_values=tuple(draw(st.lists(_secret, min_size=2, max_size=3, unique=True))),
        hidden=draw(_secret),
        customer_id=draw(_secret),
        order_number=draw(_order_number),
        parcel_number=draw(_parcel_number),
        exc_text=draw(_exc_text),
        error_text=draw(_exc_text),
    )


@st.composite
def scenarios(draw) -> Scenario:
    """Erfolg oder ein Fehlerpfad aus dem Design, gefüllt mit generierten Geheimnissen."""
    kind = draw(st.sampled_from(ALL_KINDS))
    secrets_ = draw(_secrets())
    use_totp = draw(st.booleans())
    resume = kind == "approval_alert" and draw(st.booleans())
    return Scenario(kind=kind, secrets=secrets_, use_totp=use_totp, resume_after_approval=resume)


# -- Szenario-Ausführung ----------------------------------------------------------


def _build_handler(scn: Scenario):
    s = scn.secrets
    kind = scn.kind
    exc_for_kind = {
        "login_timeout_get": TimeoutError(s.exc_text),
        "login_timeout_post": TimeoutError(s.exc_text),
        "login_client_error": aiohttp.ClientError(s.exc_text),
        "register_timeout": TimeoutError(s.exc_text),
        "refresh_timeout": aiohttp.ClientError(s.exc_text),
        "exchange_timeout": TimeoutError(s.exc_text),
    }
    cookies_json = [
        {"Name": f"c-{i}", "Value": f'"{v}"', "Path": "/", "Secure": True}
        for i, v in enumerate(s.cookie_values)
    ]
    redirect = f"https://www.amazon.com/ap/maplanding?openid.oa2.authorization_code={s.authcode}"
    leaky_json = {
        "error": {"message": f"{s.error_text} {s.email} {s.order_number} {s.parcel_number}"},
        "customer_id": s.customer_id,
    }

    def api(url: str, data: dict) -> FakeResponse | BaseException:
        if url.endswith("/auth/register"):
            if kind == "register_400":
                return FakeResponse(status=400, json_data={"response": leaky_json})
            if kind == "register_malformed":
                return FakeResponse(json_data={"response": {"success": {"tokens": {"bearer": {}}}}})
            if kind == "register_5xx":
                return FakeResponse(status=503, body=f"{s.error_text} {s.order_number}")
            if kind == "register_429":
                return FakeResponse(status=429, json_data=leaky_json)
            if kind == "register_timeout":
                return exc_for_kind[kind]
            return FakeResponse(json_data={"response": {"success": {
                "tokens": {
                    "bearer": {"access_token": s.access_token, "refresh_token": s.refresh_token,
                               "expires_in": "3600"},
                    "mac_dms": {"adp_token": s.adp_token, "device_private_key": s.device_key},
                    "website_cookies": [{"Name": "session-id", "Value": f'"{s.cookie_values[0]}"'}],
                    "store_authentication_cookie": {"cookie": s.store_cookie},
                },
                "extensions": {"customer_info": {
                    "account_pool": s.customer_id, "name": s.email, "home_region": "EU"}},
            }}})
        if url.endswith("/auth/token"):
            if kind == "refresh_5xx":
                return FakeResponse(status=500, body=f"{s.error_text} {s.parcel_number}")
            if kind == "refresh_429":
                return FakeResponse(status=429, json_data=leaky_json)
            if kind == "refresh_timeout":
                return exc_for_kind[kind]
            if kind == "refresh_403":
                return FakeResponse(status=403, json_data={"error": s.error_text, "token": s.refresh_token})
            if kind == "refresh_html":
                return FakeResponse(body=f"<html>{s.error_text} {s.email}</html>")
            return FakeResponse(json_data={
                "access_token": s.new_access_token, "expires_in": 3600,
                "refresh_token": s.new_refresh_token,
            })
        if url.endswith("/ap/exchangetoken/cookies"):
            if kind == "exchange_insufficient":
                return FakeResponse(json_data={"response": {"tokens": {"cookies": {
                    ".amazon.com": [{"Name": "x", "Value": s.cookie_values[0]}]}}}})
            if kind == "exchange_5xx":
                return FakeResponse(status=502, body=f"{s.error_text} {s.order_number}")
            if kind == "exchange_429":
                return FakeResponse(status=429, json_data=leaky_json)
            if kind == "exchange_timeout":
                return exc_for_kind[kind]
            if kind == "exchange_302":
                return FakeResponse(status=302, body=s.error_text)
            if kind == "exchange_401":
                return FakeResponse(status=401, json_data={"error": "invalid_token", "m": s.error_text})
            return FakeResponse(json_data={"response": {"tokens": {"cookies": {".amazon.de": cookies_json}}}})
        return FakeResponse(json_data={})

    def handler(method: str, url: str, kwargs: dict):
        data = kwargs.get("data") or {}
        if "/auth/" in url or "/ap/exchangetoken/" in url:
            return api(url, data)
        # Anmeldeseiten
        if method == "GET":
            if kind == "login_timeout_get":
                return exc_for_kind[kind]
            if kind == "login_client_error":
                return exc_for_kind[kind]
            if kind == "login_429":
                return FakeResponse(status=429, body=f"{s.error_text} {s.email}")
            if kind == "login_5xx":
                return FakeResponse(status=503, body=f"{s.error_text} {s.parcel_number}")
            if kind == "captcha":
                return FakeResponse(body=CAPTCHA_PAGE + f"<p>{s.email} {s.order_number}</p>", url=url)
            return FakeResponse(body=_email_page(s.hidden), url=url)
        if "otpCode" in data:
            if kind == "otp_rejected":
                return FakeResponse(body=_mfa_page(s.hidden), url="https://www.amazon.de/ap/mfa")
            return FakeResponse(body="", url=redirect)
        if "password" in data:
            if kind == "credentials_rejected":
                return FakeResponse(
                    body=_error_page(s.email, s.error_text), url="https://www.amazon.de/ap/signin")
            if kind == "js_wall":
                return FakeResponse(body=JS_WALL_PAGE + f"<p>{s.password}</p>", url="https://www.amazon.de/ap/signin")
            if kind == "approval_alert":
                return FakeResponse(body=APPROVAL_PAGE + f"<p>{s.email}</p>", url="https://www.amazon.de/ap/signin")
            if kind == "unknown_page":
                return FakeResponse(
                    body=f"<html><p>{s.email} {s.password} {s.order_number} {s.parcel_number}</p></html>",
                    url="https://www.amazon.de/ap/signin")
            if kind == "login_timeout_post":
                return exc_for_kind[kind]
            return FakeResponse(body=_mfa_page(s.hidden), url="https://www.amazon.de/ap/mfa")
        if "email" in data:
            return FakeResponse(body=_password_page(s.hidden), url="https://www.amazon.de/ap/signin")
        return FakeResponse(body=_mfa_page(s.hidden), url="https://www.amazon.de/ap/mfa")

    return handler


def _reg(s: Secrets):
    from custom_components.paket_zentrale.providers.amazon.app_models import AppRegistration

    return AppRegistration(
        device_serial="SERIAL0123456789ABCDEF", device_name="Paket-Zentrale",
        refresh_token=s.refresh_token, access_token=s.access_token,
        access_expires_at=1.0, registered_at=1.0,
    )


async def _drive(scn: Scenario, http: FakeHttp, trace: LoginTrace) -> str:
    """Fachlicher Ablauf eines Szenarios; erwartete Fehler (AppAuthFailure) enden es."""
    s = scn.secrets
    client = AppAuthClient(http, STORE, trace)
    try:
        outcome = await client.start_login(
            s.email, s.password, s.totp_secret if scn.use_totp else None, "Paket-Zentrale",
        )
        if outcome.pending is not None and outcome.pending.kind == "approval":
            if scn.resume_after_approval:
                outcome = await client.resume_after_approval(outcome.pending)
            return "approval"
        if outcome.pending is not None and isinstance(outcome.pending, PendingMfa):
            outcome = await client.submit_otp(outcome.pending, s.manual_otp, window="manual")
        if not isinstance(outcome.state, _AuthCode):
            return "no_code"
        code = outcome.state
        reg = await client.register(code.code, code.code_verifier, code.serial, "Paket-Zentrale")
        reg = await client.refresh_access_token(reg)
        await client.exchange_cookies(reg, STORE)
        return "success"
    except AppAuthFailure as err:
        return f"failure:{err.reason.value}"


def run_scenario(scn: Scenario, caplog) -> ScenarioResult:
    """Führt ein Szenario aus und liefert die Logeinträge des Integrations-Loggers."""
    caplog.clear()
    caplog.set_level(logging.DEBUG, logger=APP_LOGGER_PREFIX)
    holder: dict[str, FakeHttp] = {}
    # strict=True: unbekannte oder falsch typisierte Felder lösen ValueError aus.
    trace = LoginTrace(strict=True)

    async def run() -> str:
        http = FakeHttp(_build_handler(scn))
        holder["http"] = http
        return await _drive(scn, http, trace)

    outcome = asyncio.run(run())
    records = [r for r in caplog.records if r.name.startswith(APP_LOGGER_PREFIX)]
    http = holder["http"]
    sent_codes = [d["otpCode"] for _u, d in http.posts() if d.get("otpCode")]
    return ScenarioResult(records=records, sent_otp_codes=sent_codes, outcome=outcome)


# -- Property 1 -------------------------------------------------------------------


# Feature: amazon-app-login, Property 1: Log-Maskierung über alle Zeilen
# **Validates: Requirements 7.7, 8.4, 9.1, 9.3, 9.4, 17.8, 17.9, 17.10**
@settings(
    max_examples=100,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
@given(scn=scenarios())
def test_no_secret_in_any_log_line(scn: Scenario, caplog):
    result = run_scenario(scn, caplog)

    assert result.records, "ein Szenario muss mindestens eine Logzeile erzeugen"
    secrets_to_check = scn.secrets.values() + result.sent_otp_codes
    for record in result.records:
        message = record.getMessage()
        assert record.exc_info is None, "Ausnahmen dürfen nur als Typname geloggt werden"
        for value in secrets_to_check:
            assert value not in message, f"Geheimnis in Logzeile ({scn.kind}): {message}"
        assert not re.search(r"\d{3,}", message), f"Ziffernfolge in Logzeile ({scn.kind}): {message}"
        assert not re.search(r"[^\s@=,]+@[^\s@=,]+\.[a-z]+", message), (
            f"E-Mail-Adresse in Logzeile ({scn.kind}): {message}"
        )


# -- Property 3 -------------------------------------------------------------------

_LINE_RE = re.compile(
    r"^amazon event=(?P<event>[a-z_0-9]+) step=(?P<step>\d{2}) cid=(?P<cid>[a-z]{8}) "
    r"status=(?P<status>ok|fail|info)(?: |$)"
)
_REASON_RE = re.compile(r" reason=(?P<reason>[^\s=]+)(?: |$)")


# Feature: amazon-app-login, Property 3: Struktur der Zeilen, Korrelation und WARNING-Regel
# **Validates: Requirements 17.1, 17.2, 17.7, 17.15, 17.16**
@settings(
    max_examples=100,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
@given(scn=scenarios())
def test_line_structure_correlation_and_warning_rule(scn: Scenario, caplog):
    from custom_components.paket_zentrale.providers.amazon.diagnostics_log import EVENTS

    result = run_scenario(scn, caplog)
    assert result.records, "ein Szenario muss mindestens eine Logzeile erzeugen"

    cids: set[str] = set()
    warnings: list[tuple[logging.LogRecord, re.Match[str]]] = []
    for record in result.records:
        message = record.getMessage()
        match = _LINE_RE.match(message)
        assert match, f"Zeile ohne Ereignisname/Schritt/cid ({scn.kind}): {message}"
        assert match["event"] in EVENTS, f"unbekanntes Ereignis: {message}"
        assert int(match["step"]) == EVENTS[match["event"]].step, f"falscher Schritt: {message}"
        cids.add(match["cid"])
        if record.levelno >= logging.WARNING:
            warnings.append((record, match))
    assert len(cids) == 1, f"Zeilen eines Ablaufs teilen keine Korrelations-ID: {cids}"

    if result.outcome == "success":
        assert not warnings, f"WARNING bei fehlerfreiem Ablauf: {[r.getMessage() for r, _ in warnings]}"
        return

    if result.outcome.startswith("failure:"):
        assert len(warnings) == 1, (
            f"erwartet genau ein WARNING ({scn.kind}), erhalten: {[r.getMessage() for r, _ in warnings]}"
        )
        record, match = warnings[0]
        assert record.levelno == logging.WARNING
        assert match["status"] == "fail"
        reason = _REASON_RE.search(record.getMessage())
        assert reason and reason["reason"] != "-", f"WARNING ohne Grund: {record.getMessage()}"
        assert reason["reason"] == result.outcome.split(":", 1)[1], record.getMessage()
