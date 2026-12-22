"""Example tests for the login state machine of ``AppAuthClient`` (Task 3.6).

Covers ``start_login``, ``submit_otp`` and ``resume_after_approval`` with
``FakeHttp``/``FakeResponse`` from ``tests/fakes.py`` (no network access).
Registration, refresh, cookie exchange and deregistration are out of scope
(Task 3.7).

``FakeHttp`` owns an ``aiohttp.CookieJar``, which requires a running event
loop. It is therefore always constructed inside the ``async def run()``
helper of each test, mirroring the pattern used in ``test_amazon_auth.py``.
"""

from __future__ import annotations

import asyncio

import pytest

from custom_components.paket_zentrale.providers.amazon.app_auth import (
    REQUEST_TIMEOUT,
    AppAuthClient,
    PendingMfa,
    _AuthCode,
)
from custom_components.paket_zentrale.providers.amazon.app_errors import AppAuthFailure, Reason
from custom_components.paket_zentrale.providers.amazon.diagnostics_log import LoginTrace
from fakes import FakeHttp, FakeResponse

EMAIL = "user@example.invalid"
PASSWORD = "geheim-nur-test-12345"
TOTP_SECRET = "JBSWY3DPEHPK3PXP"  # test-only Base32 secret, never a real one

EMAIL_PAGE = '<form id="signIn" action="/ap/signin"><input type="email" name="email"></form>'
PASSWORD_PAGE = (
    '<form id="signIn" action="/ap/signin"><input type="password" name="password"></form>'
)
MFA_PAGE = (
    '<form id="auth-mfa-form" action="/ap/mfa">'
    '<input id="auth-mfa-otpcode" name="otpCode"></form>'
)
DEVICE_SELECT_PAGE = (
    '<form id="auth-select-device-form" action="/ap/mfa/select">'
    '<input type="radio" name="otpDeviceContext" value="ctx-totp,TOTP">'
    '<input type="radio" name="otpDeviceContext" value="ctx-sms,SMS">'
    "</form>"
)
CVF_START_PAGE = '<div id="cvf-page-content"><form action="/ap/cvf/start"></form></div>'
CVF_CODE_PAGE = (
    '<div id="cvf-page-content"><form action="/ap/cvf/verify"><input name="code"></form></div>'
)
APPROVAL_PAGE = '<div id="resend-approval-alert"></div>'
CAPTCHA_PAGE = '<img alt="CAPTCHA" src="x">'
JS_WALL_PAGE = '<div id="auth-js-alert-box">Diese Website benötigt JavaScript</div>'
ERROR_PAGE = (
    '<form id="signIn" action="/ap/signin"><input type="password" name="password">'
    '<div id="auth-error-message-box">Passwort falsch</div></form>'
)
REDIRECT_URL = "https://www.amazon.com/ap/maplanding?openid.oa2.authorization_code=THECODE"


def test_start_login_happy_path_with_totp_reaches_authcode():
    """E-Mail -> Passwort -> MFA -> automatischer TOTP -> Code (Requirements 1.1, 2.1)."""

    def handler(method, url, kwargs):
        data = kwargs.get("data") or {}
        if method == "GET":
            return FakeResponse(body=EMAIL_PAGE, url=url)
        if "email" in data and "password" not in data:
            return FakeResponse(body=PASSWORD_PAGE, url="https://www.amazon.de/ap/signin")
        if "password" in data:
            return FakeResponse(body=MFA_PAGE, url="https://www.amazon.de/ap/mfa")
        if "otpCode" in data:
            return FakeResponse(body="", url=REDIRECT_URL)
        raise AssertionError(f"unexpected post: {data}")

    trace = LoginTrace()

    async def run():
        http = FakeHttp(handler)
        client = AppAuthClient(http, "amazon.de", trace)
        outcome = await client.start_login(EMAIL, PASSWORD, TOTP_SECRET, "Paket-Zentrale")
        return outcome, http

    outcome, http = asyncio.run(run())

    assert outcome.rejected is False
    assert isinstance(outcome.state, _AuthCode)
    assert outcome.state.code == "THECODE"
    # Exactly one OTP POST for a code accepted on the first attempt.
    otp_posts = [p for p in http.posts() if "otpCode" in p[1]]
    assert len(otp_posts) == 1
    assert trace.trail() == "10:ok,20:ok,30:ok,31:ok,41:ok,42:ok,50:ok"


def test_start_login_without_secret_returns_pending_mfa_for_manual_otp():
    """Ohne TOTP_Secret liefert start_login ``NeedOtp`` (Requirement 2.2)."""

    def handler(method, url, kwargs):
        data = kwargs.get("data") or {}
        if method == "GET":
            return FakeResponse(body=EMAIL_PAGE, url=url)
        if "email" in data and "password" not in data:
            return FakeResponse(body=PASSWORD_PAGE, url="https://www.amazon.de/ap/signin")
        if "password" in data:
            return FakeResponse(body=MFA_PAGE, url="https://www.amazon.de/ap/mfa")
        raise AssertionError(f"unexpected post: {data}")

    async def run():
        http = FakeHttp(handler)
        client = AppAuthClient(http, "amazon.de", LoginTrace())
        outcome = await client.start_login(EMAIL, PASSWORD, None, "Paket-Zentrale")
        return outcome, http

    outcome, http = asyncio.run(run())

    assert outcome.state is None
    assert isinstance(outcome.pending, PendingMfa)
    assert outcome.pending.kind == "mfa"
    # No OTP POST was sent without a secret.
    assert not [p for p in http.posts() if "otpCode" in p[1] and p[1]["otpCode"]]


def test_submit_otp_continues_running_login_without_restart():
    """Manueller OTP setzt die laufende Anmeldung fort (Requirement 2.4)."""

    def handler(method, url, kwargs):
        data = kwargs.get("data") or {}
        if method == "GET":
            raise AssertionError("submit_otp must not restart at the sign-in page")
        if "otpCode" in data and data["otpCode"] == "654321":
            return FakeResponse(body="", url=REDIRECT_URL)
        return FakeResponse(body=MFA_PAGE, url="https://www.amazon.de/ap/mfa")

    async def run():
        http = FakeHttp(handler)
        client = AppAuthClient(http, "amazon.de", LoginTrace())
        pending = PendingMfa(
            kind="mfa",
            post_url="https://www.amazon.de/ap/mfa",
            referer="https://www.amazon.de/ap/mfa",
            form={"otpCode": ""},
            cookies={},
            code_verifier="verifier",
            serial="SERIAL123",
        )
        return await client.submit_otp(pending, "654321", window="manual")

    outcome = asyncio.run(run())

    assert isinstance(outcome.state, _AuthCode)
    assert outcome.state.code == "THECODE"


def test_auto_totp_retries_exactly_once_with_adjacent_window_then_rejected():
    """Nachbarfenster-Regel: genau ein weiterer Versuch, danach OTP_REJECTED (Requirement 2.3)."""

    def handler(method, url, kwargs):
        data = kwargs.get("data") or {}
        if method == "GET":
            return FakeResponse(body=EMAIL_PAGE, url=url)
        if "email" in data and "password" not in data:
            return FakeResponse(body=PASSWORD_PAGE, url="https://www.amazon.de/ap/signin")
        if "password" in data:
            return FakeResponse(body=MFA_PAGE, url="https://www.amazon.de/ap/mfa")
        if "otpCode" in data:
            # Every code is rejected by Amazon in this scenario.
            return FakeResponse(body=MFA_PAGE, url="https://www.amazon.de/ap/mfa")
        raise AssertionError(f"unexpected post: {data}")

    trace = LoginTrace()
    http_holder: list[FakeHttp] = []

    async def run():
        http = FakeHttp(handler)
        http_holder.append(http)
        client = AppAuthClient(http, "amazon.de", trace)
        await client.start_login(EMAIL, PASSWORD, TOTP_SECRET, "Paket-Zentrale")

    with pytest.raises(AppAuthFailure) as exc_info:
        asyncio.run(run())

    assert exc_info.value.reason is Reason.OTP_REJECTED
    assert exc_info.value.step == 42
    http = http_holder[0]
    otp_posts = [p for p in http.posts() if "otpCode" in p[1]]
    assert len(otp_posts) == 2
    # The two attempts used different (current vs. neighbour window) codes.
    assert otp_posts[0][1]["otpCode"] != otp_posts[1][1]["otpCode"]
    assert "42:fail" in trace.trail()


def test_cvf_delivery_path_reaches_authcode_with_two_posts():
    """CVF (E-Mail/SMS-Code): zwei POSTs, zweiter mit ``action=code`` (R12)."""

    def handler(method, url, kwargs):
        data = kwargs.get("data") or {}
        if method == "GET":
            return FakeResponse(body=EMAIL_PAGE, url=url)
        if "email" in data and "password" not in data:
            return FakeResponse(body=PASSWORD_PAGE, url="https://www.amazon.de/ap/signin")
        if "password" in data:
            return FakeResponse(body=CVF_START_PAGE, url="https://www.amazon.de/ap/cvf")
        if url.endswith("/ap/cvf/start"):
            return FakeResponse(body=CVF_CODE_PAGE, url="https://www.amazon.de/ap/cvf")
        if data.get("code") == "123456":
            return FakeResponse(body="", url=REDIRECT_URL)
        return FakeResponse(body=CVF_CODE_PAGE, url="https://www.amazon.de/ap/cvf")

    trace = LoginTrace()

    async def run():
        http = FakeHttp(handler)
        client = AppAuthClient(http, "amazon.de", trace)
        outcome = await client.start_login(EMAIL, PASSWORD, None, "Paket-Zentrale")
        assert outcome.pending is not None
        assert outcome.pending.kind == "cvf"
        return await client.submit_otp(outcome.pending, "123456", window="manual")

    outcome2 = asyncio.run(run())

    assert isinstance(outcome2.state, _AuthCode)
    assert outcome2.state.code == "THECODE"
    assert "43:ok" in trace.trail() and "44:ok" in trace.trail()


def test_device_select_detects_delivery_and_continues():
    """Geräteauswahl (otpDeviceContext) wird erkannt und gepostet (R10, R11)."""

    posted_contexts: list[str] = []

    def handler(method, url, kwargs):
        data = kwargs.get("data") or {}
        if method == "GET":
            return FakeResponse(body=EMAIL_PAGE, url=url)
        if "email" in data and "password" not in data:
            return FakeResponse(body=PASSWORD_PAGE, url="https://www.amazon.de/ap/signin")
        if "password" in data:
            return FakeResponse(body=DEVICE_SELECT_PAGE, url="https://www.amazon.de/ap/mfa")
        if "otpDeviceContext" in data:
            posted_contexts.append(data["otpDeviceContext"])
            return FakeResponse(body=MFA_PAGE, url="https://www.amazon.de/ap/mfa/new-otp")
        if "otpCode" in data:
            return FakeResponse(body="", url=REDIRECT_URL)
        raise AssertionError(f"unexpected post: {data}")

    trace = LoginTrace()

    async def run():
        http = FakeHttp(handler)
        client = AppAuthClient(http, "amazon.de", trace)
        return await client.start_login(EMAIL, PASSWORD, TOTP_SECRET, "Paket-Zentrale")

    outcome = asyncio.run(run())

    assert isinstance(outcome.state, _AuthCode)
    assert posted_contexts == ["ctx-totp,TOTP"]
    assert "40:ok" in trace.trail()


def test_approval_alert_returns_pending_without_creating_state():
    """Freigabehinweis erzeugt ``PendingMfa(kind=approval)`` statt Terminalzustand (OP-12)."""

    def handler(method, url, kwargs):
        data = kwargs.get("data") or {}
        if method == "GET":
            return FakeResponse(body=EMAIL_PAGE, url=url)
        if "email" in data and "password" not in data:
            return FakeResponse(body=PASSWORD_PAGE, url="https://www.amazon.de/ap/signin")
        if "password" in data:
            return FakeResponse(body=APPROVAL_PAGE, url="https://www.amazon.de/ap/signin")
        raise AssertionError(f"unexpected post: {data}")

    trace = LoginTrace()

    async def run():
        http = FakeHttp(handler)
        client = AppAuthClient(http, "amazon.de", trace)
        return await client.start_login(EMAIL, PASSWORD, TOTP_SECRET, "Paket-Zentrale")

    outcome = asyncio.run(run())

    assert outcome.state is None
    assert outcome.approval_required is True
    assert outcome.pending is not None and outcome.pending.kind == "approval"
    assert "45:fail" in trace.trail()
    # Exactly one WARNING for the failed step (Property 3).
    failed = [item for item in trace.history if item.status == "fail"]
    assert len(failed) == 1
    assert failed[0].event == "amazon_login_approval_required"


def test_resume_after_approval_sends_get_without_password_and_continues():
    """Schritt 46: ein GET ohne Passwort; Fortsetzung zur MFA-Seite (Requirement 7.9)."""

    def login_handler(method, url, kwargs):
        data = kwargs.get("data") or {}
        if method == "GET":
            return FakeResponse(body=EMAIL_PAGE, url=url)
        if "email" in data and "password" not in data:
            return FakeResponse(body=PASSWORD_PAGE, url="https://www.amazon.de/ap/signin")
        if "password" in data:
            return FakeResponse(body=APPROVAL_PAGE, url="https://www.amazon.de/ap/signin")
        raise AssertionError(f"unexpected post: {data}")

    trace = LoginTrace()
    gets_after_approval: list[str] = []

    def resume_handler(method, url, kwargs):
        assert not kwargs.get("data"), "resume must not resend the password"
        gets_after_approval.append(method)
        return FakeResponse(body=MFA_PAGE, url="https://www.amazon.de/ap/mfa")

    async def run():
        http = FakeHttp(login_handler)
        client = AppAuthClient(http, "amazon.de", trace)
        outcome = await client.start_login(EMAIL, PASSWORD, TOTP_SECRET, "Paket-Zentrale")
        assert outcome.pending is not None
        http.handler = resume_handler
        return await client.resume_after_approval(outcome.pending)

    outcome2 = asyncio.run(run())

    assert gets_after_approval == ["GET"]
    assert outcome2.pending is not None and outcome2.pending.kind == "mfa"
    assert "46:ok" in trace.trail()


def test_resume_after_approval_still_pending_reports_again_without_delay():
    """Erneuter Freigabehinweis nach OK: wieder ``amazon_approval_required`` (Requirement 7.9/7.10)."""

    def login_handler(method, url, kwargs):
        data = kwargs.get("data") or {}
        if method == "GET":
            return FakeResponse(body=EMAIL_PAGE, url=url)
        if "email" in data and "password" not in data:
            return FakeResponse(body=PASSWORD_PAGE, url="https://www.amazon.de/ap/signin")
        if "password" in data:
            return FakeResponse(body=APPROVAL_PAGE, url="https://www.amazon.de/ap/signin")
        raise AssertionError(f"unexpected post: {data}")

    async def run():
        http = FakeHttp(login_handler)
        client = AppAuthClient(http, "amazon.de", LoginTrace())
        outcome = await client.start_login(EMAIL, PASSWORD, TOTP_SECRET, "Paket-Zentrale")
        http.handler = lambda method, url, kwargs: FakeResponse(
            body=APPROVAL_PAGE, url="https://www.amazon.de/ap/signin"
        )
        return await client.resume_after_approval(outcome.pending)

    outcome2 = asyncio.run(run())

    assert outcome2.approval_required is True
    assert outcome2.pending is not None and outcome2.pending.kind == "approval"


def test_resume_after_approval_session_lost_returns_no_pending():
    """Ungültige Sitzung nach Freigabe: ``pending=None`` (neue Anmeldung ist Sache des Flows)."""

    def login_handler(method, url, kwargs):
        data = kwargs.get("data") or {}
        if method == "GET":
            return FakeResponse(body=EMAIL_PAGE, url=url)
        if "email" in data and "password" not in data:
            return FakeResponse(body=PASSWORD_PAGE, url="https://www.amazon.de/ap/signin")
        if "password" in data:
            return FakeResponse(body=APPROVAL_PAGE, url="https://www.amazon.de/ap/signin")
        raise AssertionError(f"unexpected post: {data}")

    async def run():
        http = FakeHttp(login_handler)
        client = AppAuthClient(http, "amazon.de", LoginTrace())
        outcome = await client.start_login(EMAIL, PASSWORD, TOTP_SECRET, "Paket-Zentrale")
        http.handler = lambda method, url, kwargs: FakeResponse(
            body=EMAIL_PAGE, url="https://www.amazon.de/ap/signin"
        )
        return await client.resume_after_approval(outcome.pending)

    outcome2 = asyncio.run(run())

    assert outcome2.pending is None
    assert outcome2.state is None
    assert outcome2.rejected is False


def test_captcha_raises_app_auth_failure_without_consuming_credentials():
    """CAPTCHA wird nicht automatisch gelöst (Requirement 7.3)."""

    def handler(method, url, kwargs):
        if method == "GET":
            return FakeResponse(body=CAPTCHA_PAGE, url=url)
        raise AssertionError("no POST expected after a CAPTCHA page")

    http_holder: list[FakeHttp] = []

    async def run():
        http = FakeHttp(handler)
        http_holder.append(http)
        client = AppAuthClient(http, "amazon.de", LoginTrace())
        await client.start_login(EMAIL, PASSWORD, TOTP_SECRET, "Paket-Zentrale")

    with pytest.raises(AppAuthFailure) as exc_info:
        asyncio.run(run())

    assert exc_info.value.reason is Reason.CAPTCHA
    assert not http_holder[0].posts()


def test_js_wall_raises_app_auth_failure():
    """JS-Sperre (OP-3) meldet ``amazon_unknown_page`` (``JS_WALL``) ohne Klartextinhalt."""

    def handler(method, url, kwargs):
        if method == "GET":
            return FakeResponse(body=EMAIL_PAGE, url=url)
        data = kwargs.get("data") or {}
        if "email" in data:
            return FakeResponse(body=JS_WALL_PAGE, url="https://www.amazon.de/ap/signin")
        raise AssertionError(f"unexpected post: {data}")

    async def run():
        http = FakeHttp(handler)
        client = AppAuthClient(http, "amazon.de", LoginTrace())
        await client.start_login(EMAIL, PASSWORD, TOTP_SECRET, "Paket-Zentrale")

    with pytest.raises(AppAuthFailure) as exc_info:
        asyncio.run(run())

    assert exc_info.value.reason is Reason.JS_WALL


def test_credentials_rejected_on_password_error_page():
    """Falsches Passwort führt zu ``CREDENTIALS_REJECTED`` (Requirement 7.1)."""

    def handler(method, url, kwargs):
        if method == "GET":
            return FakeResponse(body=EMAIL_PAGE, url=url)
        data = kwargs.get("data") or {}
        if "email" in data and "password" not in data:
            return FakeResponse(body=PASSWORD_PAGE, url="https://www.amazon.de/ap/signin")
        if "password" in data:
            return FakeResponse(body=ERROR_PAGE, url="https://www.amazon.de/ap/signin")
        raise AssertionError(f"unexpected post: {data}")

    async def run():
        http = FakeHttp(handler)
        client = AppAuthClient(http, "amazon.de", LoginTrace())
        await client.start_login(EMAIL, PASSWORD, TOTP_SECRET, "Paket-Zentrale")

    with pytest.raises(AppAuthFailure) as exc_info:
        asyncio.run(run())

    assert exc_info.value.reason is Reason.CREDENTIALS_REJECTED
    assert exc_info.value.step == 31


SIGNIN_404_PAGE = (
    '<html><head><title>Page Not Found</title></head><body>'
    '<div id="ap_error_page_message">Leider gibt es diese Seite nicht.</div></body></html>'
)


def _run_first_get(response_factory, caplog=None):
    """Run ``start_login`` against a first GET answered by ``response_factory``."""

    def handler(method, url, kwargs):
        if method == "GET":
            return response_factory(url)
        raise AssertionError("no POST may be sent after a failed sign-in GET")

    holder: list[FakeHttp] = []

    async def run():
        http = FakeHttp(handler)
        holder.append(http)
        client = AppAuthClient(http, "amazon.de", LoginTrace())
        await client.start_login(EMAIL, PASSWORD, TOTP_SECRET, "Paket-Zentrale")

    with pytest.raises(AppAuthFailure) as exc_info:
        asyncio.run(run())
    assert not holder[0].posts()
    return exc_info.value


def test_signin_get_404_error_page_is_unknown_page_not_credentials_rejected(caplog):
    """Live-Befund alpha.1: 404 mit Fehlerseite im Schritt 20 ist nie ``credentials_rejected``."""
    import logging

    caplog.set_level(logging.DEBUG)
    requested: list[str] = []

    def answer(url):
        requested.append(url)
        return FakeResponse(status=404, body=SIGNIN_404_PAGE, url=url)

    failure = _run_first_get(answer)

    # Global sign-in host, also for the shop amazon.de (reference before #885).
    assert requested[0].startswith("https://www.amazon.com/ap/signin?")
    assert failure.reason is Reason.UNKNOWN_PAGE
    assert failure.error_key == "amazon_unknown_page"
    assert failure.step == 20
    assert failure.http_status == 404
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "credentials_rejected" not in text
    # Diagnose: Seitenzusammenfassung, Header-Namen, Start-Cookies, Sprache, assoc_handle.
    assert "Page Not Found" in text
    assert "Leider gibt es diese Seite nicht" in text
    assert "req_headers=" in text and "User-Agent" in text
    assert "start_cookies=frc,map-md" in text
    assert "language=en-US" in text
    assert "assoc_handle=amzn_dp_project_dee_ios" in text
    # Diagnose alpha.3: feste Query-Werte, nur Längen für code_challenge/client_id.
    assert "pageId=amzn_dp_project_dee_ios" in text
    assert "openid.oa2.scope=device_auth_access" in text
    assert "openid.return_to=https://www.amazon.com/ap/maplanding" in text
    assert "code_challenge_len=43" in text
    assert "client_id_len=" in text
    from urllib.parse import parse_qs, urlsplit

    query = parse_qs(urlsplit(requested[0]).query)
    assert query["openid.oa2.code_challenge"][0] not in text
    assert query["openid.oa2.client_id"][0] not in text


def test_signin_get_200_error_message_page_is_unknown_page():
    """Auch eine Fehlerseite mit 200 vor jedem POST ist nicht ``credentials_rejected``."""
    failure = _run_first_get(lambda url: FakeResponse(body=ERROR_PAGE.replace("password", "x"), url=url))
    assert failure.reason is Reason.UNKNOWN_PAGE


@pytest.mark.parametrize(
    ("status", "reason"),
    [(403, Reason.UNAVAILABLE), (429, Reason.RATE_LIMITED), (503, Reason.UNAVAILABLE)],
)
def test_signin_get_other_error_status_is_never_credentials_rejected(status, reason):
    failure = _run_first_get(lambda url: FakeResponse(status=status, body=SIGNIN_404_PAGE, url=url))
    assert failure.reason is reason


def test_signin_get_404_with_usable_form_continues():
    """Wie in der Referenz: ein 404 auf ``/ap/signin`` mit Anmeldeformular wird akzeptiert."""

    def handler(method, url, kwargs):
        data = kwargs.get("data") or {}
        if method == "GET":
            return FakeResponse(status=404, body=EMAIL_PAGE, url=url)
        if "email" in data and "password" not in data:
            return FakeResponse(body=PASSWORD_PAGE, url="https://www.amazon.de/ap/signin")
        if "password" in data:
            return FakeResponse(body="", url=REDIRECT_URL)
        raise AssertionError(f"unexpected post: {data}")

    async def run():
        client = AppAuthClient(FakeHttp(handler), "amazon.de", LoginTrace())
        return await client.start_login(EMAIL, PASSWORD, None, "Paket-Zentrale")

    outcome = asyncio.run(run())
    assert isinstance(outcome.state, _AuthCode)


def test_signin_get_uses_browser_user_agent_and_reference_oauth_language():
    seen = {}

    def handler(method, url, kwargs):
        seen["headers"] = kwargs["headers"]
        seen["url"] = url
        return FakeResponse(body=CAPTCHA_PAGE, url=url)

    async def run():
        client = AppAuthClient(FakeHttp(handler), "amazon.de", LoginTrace())
        await client.start_login(EMAIL, PASSWORD, None, "Paket-Zentrale")

    with pytest.raises(AppAuthFailure):
        asyncio.run(run())
    assert seen["headers"]["User-Agent"].startswith("Mozilla/5.0")
    assert seen["headers"]["Accept-Language"] == "de-DE"
    assert "language=en-US" in seen["url"]


def test_authorization_code_is_never_logged_and_maplanding_is_not_fetched():
    """Der Code steht nie im Log; ``/ap/maplanding`` wird nie abgerufen (Sicherheit, Requirement 8.4)."""

    fetched_urls: list[str] = []

    def handler(method, url, kwargs):
        fetched_urls.append(url)
        data = kwargs.get("data") or {}
        if method == "GET":
            return FakeResponse(body=EMAIL_PAGE, url=url)
        if "email" in data and "password" not in data:
            return FakeResponse(body=PASSWORD_PAGE, url="https://www.amazon.de/ap/signin")
        if "password" in data:
            return FakeResponse(body=MFA_PAGE, url="https://www.amazon.de/ap/mfa")
        if "otpCode" in data:
            return FakeResponse(body="", url=REDIRECT_URL)
        raise AssertionError(f"unexpected post: {data}")

    trace = LoginTrace()

    async def run():
        http = FakeHttp(handler)
        client = AppAuthClient(http, "amazon.de", trace)
        return await client.start_login(EMAIL, PASSWORD, TOTP_SECRET, "Paket-Zentrale")

    outcome = asyncio.run(run())

    assert isinstance(outcome.state, _AuthCode)
    # The real Amazon redirect target (/ap/maplanding) is never requested;
    # the authorization code is read from the redirect URL instead.
    assert not any("/ap/maplanding" in u for u in fetched_urls)
    for item in trace.history:
        assert item.reason is None or "thecode" not in str(item.reason).lower()


def test_timeouts_use_the_configured_client_timeout():
    """Jede Anfrage verwendet ``ClientTimeout(total=30, connect=10, sock_read=20)`` (Requirement 16.2)."""
    assert REQUEST_TIMEOUT.total == 30
    assert REQUEST_TIMEOUT.connect == 10
    assert REQUEST_TIMEOUT.sock_read == 20
