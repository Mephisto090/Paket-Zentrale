"""Bug-Condition-Exploration: Amazon-Login (Task 1, spec amazon-connect-dhl-session-persistence-fix).

Diese Tests kodieren das ERWARTETE Verhalten. Auf unfixed Code müssen sie
fehlschlagen; die Fehlschläge belegen die Fehler A1 bis A5.
Fixtures sind anonymisiert, es werden keine echten Zugangsdaten verwendet.

**Validates: Requirements 1.1, 1.2, 1.3, 1.4, 1.8, 2.1, 2.2, 2.3, 2.4, 2.8**
"""

from __future__ import annotations

import asyncio
import re
from urllib.parse import urlsplit

import pytest
from aiohttp import ClientConnectionError
from hypothesis import HealthCheck, given, settings, strategies as st

from custom_components.paket_zentrale.providers.amazon.auth import AmazonAuth, AmazonSession
from custom_components.paket_zentrale.providers.amazon.parser import detect_auth_state
from custom_components.paket_zentrale.providers.base import (
    ProviderAuthError,
    ProviderError,
    ProviderUnavailable,
)
from fakes import ORDER_PAGE, FakeHttp, FakeResponse

PBT = settings(max_examples=15, deadline=None, suppress_health_check=[HealthCheck.too_slow])
TOKEN = st.from_regex(r"[A-Za-z0-9]{1,12}", fullmatch=True)
SEGMENT = st.from_regex(r"[a-z]{3,8}", fullmatch=True)


def _auth() -> AmazonAuth:
    return AmazonAuth(AmazonSession({}), "user@example.invalid", "geheim-nur-test")


def _login(handler, auth: AmazonAuth):
    async def run():
        return await auth.async_ensure_session(FakeHttp(handler), "www.amazon.de")

    return asyncio.run(run())


# ---------------------------------------------------------------- A1 (1.1 / 2.1)
def _multi_form_page(segment: str, prefilled: str) -> str:
    return (
        '<html><body>'
        '<form name="languageSwitch" action="/gp/language/switch" method="post">'
        '<input type="hidden" name="lang" value="de_DE"></form>'
        f'<form name="signIn" action="https://www.amazon.de/ap/{segment}" method="post">'
        '<input type="hidden" name="appActionToken" value="tok">'
        '<input type="email" name="email" value="">'
        '<input type="password" name="password">'
        f'<input type="text" name="prefilled" value="{prefilled}">'
        '<input type="checkbox" name="rememberMe" value="true">'
        "</form></body></html>"
    )


@PBT
@given(segment=SEGMENT, prefilled=TOKEN)
def test_signin_form_is_selected_among_multiple_forms(segment, prefilled):
    """Erwartet: POST geht an Action von `signIn`, alle <input> mit value sind enthalten."""

    def handler(method, url, kwargs):
        if method == "GET":
            return FakeResponse(body=_multi_form_page(segment, prefilled))
        if urlsplit(url).path == f"/ap/{segment}":
            return FakeResponse(body=ORDER_PAGE, set_cookies={"session-id": "abc"})
        return FakeResponse(body="<html><body>falsches Ziel</body></html>")

    async def run():
        http = FakeHttp(handler)
        try:
            await _auth().async_ensure_session(http, "www.amazon.de")
        except ProviderError:
            pass
        return http

    http = asyncio.run(run())
    url, form = http.posts()[-1]
    assert urlsplit(url).path == f"/ap/{segment}"
    assert form.get("prefilled") == prefilled


# ---------------------------------------------------------------- A2 (1.2 / 2.2)
@PBT
@given(
    fragment=st.sampled_from(
        ["captcha", "ap/signin", "otpcode", "verification code", "auth-mfa"]
    ),
    where=st.sampled_from(["script", "comment", "link"]),
)
def test_regular_order_page_is_not_classified_as_challenge(fragment, where):
    """Erwartet: `js-yo-main-content` hat Vorrang, `detect_auth_state` liefert None."""
    noise = {
        "script": f"<script>var x = '{fragment}';</script>",
        "comment": f"<!-- {fragment} -->",
        "link": f'<a href="/{fragment}">link</a>',
    }[where]
    html = f'<html><body><div id="js-yo-main-content"></div>{noise}</body></html>'
    assert detect_auth_state(html) is None


# ---------------------------------------------------------------- A3 (1.3 / 2.3)
@PBT
@given(cookie=TOKEN)
def test_unknown_intermediate_page_is_not_a_successful_login(cookie):
    """Erwartet: ProviderAuthError, auth_stage `unknown_page`, keine Sitzung."""

    def handler(method, url, kwargs):
        if method == "GET":
            return FakeResponse(
                body='<form name="signIn" action="/ap/signin">'
                '<input type="email" name="email"><input type="password" name="password"></form>'
            )
        return FakeResponse(
            body="<html><body>Hinweis zu unserem Angebot</body></html>",
            set_cookies={"session-id": cookie},
        )

    auth = _auth()
    with pytest.raises(ProviderAuthError):
        _login(handler, auth)
    assert auth.auth_stage == "unknown_page"
    assert not auth.session.cookies


# ---------------------------------------------------------------- A4 (1.4 / 2.4)
@PBT
@given(
    stage=st.sampled_from(["GET", "POST"]),
    error=st.sampled_from([ClientConnectionError("down"), TimeoutError()]),
)
def test_network_errors_during_login_become_provider_unavailable(stage, error):
    """Erwartet: ClientConnectionError/TimeoutError -> ProviderUnavailable."""

    def handler(method, url, kwargs):
        if method == stage:
            return error
        return FakeResponse(
            body='<form name="signIn" action="/ap/signin">'
            '<input type="email" name="email"><input type="password" name="password"></form>'
        )

    with pytest.raises(ProviderUnavailable):
        _login(handler, _auth())


# ---------------------------------------------------------------- A5 (1.8 / 2.8)
_MFA_PAGE = (
    '<form id="auth-mfa-form" action="/ap/mfa" method="post">'
    '<input type="hidden" name="csrf" value="{csrf}">'
    '<input type="hidden" name="deviceId" value="{dev}">'
    '<input type="text" name="otpCode" id="auth-mfa-otpcode">'
    '<input type="checkbox" name="rememberDevice" value="true"></form>'
)
_CVF_PAGE = (
    '<form action="/ap/cvf/verify" method="post">'
    '<input type="hidden" name="csrf" value="{csrf}">'
    '<input type="text" name="code"></form>'
)


@PBT
@given(csrf=TOKEN, dev=TOKEN)
def test_mfa_form_has_only_mfa_fields(csrf, dev):
    html = _MFA_PAGE.format(csrf=csrf, dev=dev)
    form, url = AmazonAuth._prepare_otp_form(html, "https://www.amazon.de/ap/signin")
    assert urlsplit(url).path == "/ap/mfa"
    assert {"otpCode", "rememberDevice", "deviceId"} <= set(form)
    assert not {"code", "action", "auth-mfa-otpcode"} & set(form)


@PBT
@given(csrf=TOKEN)
def test_cvf_form_has_only_cvf_fields(csrf):
    html = _CVF_PAGE.format(csrf=csrf)
    form, url = AmazonAuth._prepare_otp_form(html, "https://www.amazon.de/ap/signin")
    assert urlsplit(url).path == "/ap/cvf/verify"
    assert form.get("action") == "code" and "code" in form
    assert not {"otpCode", "rememberDevice", "auth-mfa-otpcode"} & set(form)


@PBT
@given(csrf=TOKEN, dev=TOKEN, otp=st.from_regex(r"[0-9]{6}", fullmatch=True))
def test_submitted_mfa_and_cvf_forms_match_variant(csrf, dev, otp):
    """Das tatsächlich gesendete Formular enthält nur Felder der erkannten Variante."""

    def submit(page: str):
        form, url = AmazonAuth._prepare_otp_form(page, "https://www.amazon.de/ap/signin")
        auth = _auth()
        auth.restore_pending_otp(
            {"base": "https://www.amazon.de", "url": url, "form": form, "cookies": {}}
        )
        holder = {}

        async def run():
            http = FakeHttp(
                lambda m, u, k: FakeResponse(body=ORDER_PAGE, set_cookies={"session-id": "x"})
            )
            await auth.async_submit_pending_otp(http, otp)
            holder["form"] = http.posts()[-1][1]

        asyncio.run(run())
        return holder["form"]

    mfa = submit(_MFA_PAGE.format(csrf=csrf, dev=dev))
    assert mfa.get("otpCode") == otp and not {"code", "action"} & set(mfa)
    cvf = submit(_CVF_PAGE.format(csrf=csrf))
    assert cvf.get("code") == otp and cvf.get("action") == "code"
    assert not {"otpCode", "rememberDevice", "auth-mfa-otpcode"} & set(cvf)


# ------------------------------------------------- Geräteauswahl vor dem OTP
_SIGNIN_PAGE = (
    '<form name="signIn" action="/ap/signin" method="post">'
    '<input type="hidden" name="appActionToken" value="tok">'
    '<input type="email" name="email"><input type="password" name="password"></form>'
)
_DEVICE_PAGE = (
    "<html><head><title>Zwei-Schritt-Verifizierung</title></head><body>"
    '<form id="auth-select-device-form" method="post" action="">'
    '<input type="hidden" name="appAction" value="NEW_OTP">'
    '<input type="hidden" name="workflowState" value="wfs-1">'
    '<input type="radio" name="otpDeviceContext" value="abc123,TOTP">'
    '<input type="radio" name="otpDeviceContext" value="def456,SMS">'
    "</form></body></html>"
)
_SECRET = "JBSWY3DPEHPK3PXP"


def _device_flow(totp_secret: str | None):
    auth = AmazonAuth(
        AmazonSession({}), "user@example.invalid", "geheim-nur-test", totp_secret
    )
    posts: list[tuple[str, dict]] = []

    def handler(method, url, kwargs):
        if method == "GET":
            return FakeResponse(body=_SIGNIN_PAGE)
        data = kwargs.get("data") or {}
        posts.append((url, dict(data)))
        if "password" in data:
            return FakeResponse(body=_DEVICE_PAGE, url="https://www.amazon.de/ap/mfa/new-otp")
        if "otpDeviceContext" in data:
            return FakeResponse(body=_MFA_PAGE.format(csrf="c", dev="d"))
        return FakeResponse(body=ORDER_PAGE, set_cookies={"session-id": "x"})

    session = _login(handler, auth)
    return auth, session, posts


def test_device_select_is_detected_by_form_and_path():
    assert detect_auth_state(_DEVICE_PAGE) == "otp_device_select"
    assert detect_auth_state("<html></html>", "https://www.amazon.de/ap/mfa/new-otp") == "otp_device_select"
    assert detect_auth_state(_MFA_PAGE.format(csrf="c", dev="d")) == "otp_required"


def test_device_select_chooses_totp_and_continues_with_otp(caplog):
    with caplog.at_level("DEBUG"):
        auth, session, posts = _device_flow(_SECRET)
    device_url, device_form = posts[1]
    assert urlsplit(device_url).path == "/ap/mfa/new-otp"  # leere Action -> Response-URL
    assert device_form["otpDeviceContext"] == "abc123,TOTP"
    assert device_form["appAction"] == "NEW_OTP" and device_form["workflowState"] == "wfs-1"
    assert len(posts) == 3 and posts[2][1]["otpCode"].isdigit()
    assert session.cookies and auth.auth_stage == "session_created"
    messages = " ".join(r.getMessage() for r in caplog.records)
    assert "TOTP" in messages and "abc123" not in messages


def test_device_select_without_secret_first_option_is_sent():
    # Ohne Secret wird die erste Option gewählt; danach fehlt der OTP -> Reauth-Fehler.
    auth = AmazonAuth(AmazonSession({}), "user@example.invalid", "geheim-nur-test")
    sent = []

    def handler(method, url, kwargs):
        if method == "GET":
            return FakeResponse(body=_SIGNIN_PAGE)
        data = kwargs.get("data") or {}
        sent.append(dict(data))
        if "password" in data:
            return FakeResponse(body=_DEVICE_PAGE.replace("abc123,TOTP", "zzz,SMS").replace("def456,SMS", "yyy,TOTP"))
        return FakeResponse(body=_MFA_PAGE.format(csrf="c", dev="d"))

    with pytest.raises(ProviderAuthError):
        _login(handler, auth)
    assert sent[1]["otpDeviceContext"] == "zzz,SMS"


def test_device_select_without_options_fails_with_stage():
    auth = _auth()
    page = '<form id="auth-select-device-form" action=""><input type="hidden" name="a" value="b"></form>'

    def handler(method, url, kwargs):
        return FakeResponse(body=_SIGNIN_PAGE if method == "GET" else page)

    with pytest.raises(ProviderAuthError):
        _login(handler, auth)
    assert auth.auth_stage == "otp_device_select"


def test_device_select_runs_only_once():
    auth = AmazonAuth(AmazonSession({}), "user@example.invalid", "x", _SECRET)
    posts = []

    def handler(method, url, kwargs):
        if method == "GET":
            return FakeResponse(body=_SIGNIN_PAGE)
        posts.append(1)
        return FakeResponse(body=_DEVICE_PAGE)

    with pytest.raises(ProviderAuthError):
        _login(handler, auth)
    assert len(posts) == 2  # Login + eine Auswahl, keine Schleife


# ------------------------------------------------- Diagnose: maskierte Seitenzusammenfassung
def test_unknown_page_summary_and_log_contain_no_secrets(caplog):
    secrets = ["dummy.mail@secret-example.invalid", "COOKIESECRET123", "TOKENSECRET456", "QUERYSECRET789"]

    def handler(method, url, kwargs):
        if method == "GET":
            return FakeResponse(
                body='<form name="signIn" action="/ap/signin">'
                '<input type="email" name="email"><input type="password" name="password"></form>'
            )
        return FakeResponse(
            body=(
                f"<html><head><title>Hinweis fuer {secrets[0]}</title></head><body>"
                f"<!-- {secrets[1]} -->"
                f'<form id="notice" name="n1" action="/notice/go?t={secrets[3]}">'
                f'<input type="hidden" name="csrf" value="{secrets[2]}">'
                f'<input type="text" name="mail" value="{secrets[0]}"></form>'
                f"<script>var c='session-id={secrets[1]}';</script></body></html>"
            ),
            url=f"https://www.amazon.de/ap/notice?token={secrets[2]}&x={secrets[3]}#{secrets[1]}",
            status=200,
            set_cookies={"session-id": secrets[1]},
        )

    auth = _auth()
    with caplog.at_level("WARNING"):
        with pytest.raises(ProviderAuthError):
            _login(handler, auth)
    assert auth.auth_stage == "unknown_page"
    summary = auth.last_page_summary
    assert summary is not None
    assert "www.amazon.de/ap/notice" in summary
    assert "status=200" in summary
    assert "notice" in summary and "/notice/go" in summary
    assert "csrf:hidden" in summary and "mail:text" in summary
    assert "html_length=" in summary
    logtext = "\n".join(record.getMessage() for record in caplog.records)
    assert summary in logtext
    for secret in secrets:
        assert secret not in summary
        assert secret not in logtext


def test_unknown_page_summary_includes_masked_messages_and_structure():
    from custom_components.paket_zentrale.providers.amazon.auth import (
        _summarize_unknown_page,
    )

    html = (
        "<html><head><title>Amazon Anmelden</title>"
        '<meta http-equiv="refresh" content="5; url=/ap/next/123456?secret=ABC">'
        "<script>var s='GEHEIMESSCRIPT987'; window.location = '/ap/cvf/request?a=SECRETQ';</script>"
        "<style>.x{content:'STYLESECRET'}</style></head><body>"
        "<noscript>Bitte JS aktivieren</noscript>"
        '<h1>Sicherheitspruefung</h1>'
        '<div id="auth-error-message-box" class="a-box a-alert a-alert-error">'
        '<div class="a-box-inner a-alert-container"><h4 class="a-alert-heading">Problem</h4>'
        '<div class="a-alert-content"><ul><li><span class="a-list-item">'
        "Der Code 123456 ist\n   ungültig für mail.user@example.invalid"
        "</span></li></ul></div></div></div>"
        '<div id="auth-warning-message-box"></div>'
        "</body></html>"
    )
    summary = _summarize_unknown_page(html, "https://www.amazon.de/ap/signin?x=1", 200)
    assert "Der Code # ist ungültig für [redacted-email]" in summary
    assert "Sicherheitspruefung" in summary and "Problem" in summary
    assert "auth-error-message-box" in summary and "auth-warning-message-box" in summary
    assert "noscript=True" in summary and "scripts=1" in summary
    assert "redirects=['/ap/next/#', '/ap/cvf/request']" in summary
    for leaked in ("GEHEIMESSCRIPT", "STYLESECRET", "SECRETQ", "secret=ABC", "mail.user", "123456"):
        assert leaked not in summary
    msgs = summary.split("messages=", 1)[1].split(" auth_ids=", 1)[0]
    assert not re.search(r"\d{3,}", msgs)


# ------------------------------------------------- Browser-Semantik: leere Action
_MFA_EMPTY_ACTION = (
    '<form id="auth-mfa-form" method="post" action="">'
    '<input type="hidden" name="csrf" value="c">'
    '<input type="text" name="otpCode" id="auth-mfa-otpcode"></form>'
)


def test_mfa_empty_action_posts_to_current_url_without_invented_fields():
    url = "https://www.amazon.de/ap/mfa/new-otp?x=1"
    form, post_url = AmazonAuth._prepare_otp_form(_MFA_EMPTY_ACTION, url)
    assert post_url == url
    assert "otpCode" in form
    # Reference behavior (ioBroker.parcel): deviceId/rememberDevice always sent.
    assert form["deviceId"] == "" and form["rememberDevice"] == "true"
    assert not {"code", "action", "auth-mfa-otpcode"} & set(form)


def test_mfa_empty_action_full_login_posts_otp_to_mfa_url(caplog):
    auth = AmazonAuth(
        AmazonSession({}), "user@example.invalid", "geheim-nur-test", _SECRET
    )
    mfa_url = "https://www.amazon.de/ap/mfa/new-otp?x=1"
    posts: list[tuple[str, dict]] = []

    def handler(method, url, kwargs):
        if method == "GET":
            return FakeResponse(body=_SIGNIN_PAGE)
        data = kwargs.get("data") or {}
        posts.append((url, dict(data)))
        if "password" in data:
            return FakeResponse(body=_MFA_EMPTY_ACTION, url=mfa_url)
        return FakeResponse(body=ORDER_PAGE, set_cookies={"session-id": "x"})

    with caplog.at_level("DEBUG"):
        _login(handler, auth)
    otp_url, otp_form = posts[-1]
    assert otp_url == mfa_url
    assert otp_form["otpCode"].isdigit()
    messages = " ".join(r.getMessage() for r in caplog.records)
    assert "post_path=/ap/mfa/new-otp" in messages
    assert otp_form["otpCode"] not in messages


def test_form_with_empty_action_posts_to_current_url():
    url = "https://www.amazon.de/ap/signin?a=1"
    action, form = AmazonAuth._form(
        '<form name="signIn" action=""><input type="hidden" name="k" value="v"></form>', url
    )
    assert action == url and form == {"k": "v"}


# ------------------------------------------------- Referer = Seite mit dem Formular
_MFA_WIDE = (
    '<input type="hidden" name="outside" value="o1">'
    '<form id="auth-mfa-form" method="post" action="/ap/signin">'
    '<input type="hidden" name="appActionToken" value="tok">'
    '<input type="text" name="otpCode" id="auth-mfa-otpcode"></form>'
)


def test_mfa_form_uses_page_wide_hidden_fields_and_empty_device_id():
    form, _url = AmazonAuth._prepare_otp_form(_MFA_WIDE, "https://www.amazon.de/ap/mfa")
    assert form["outside"] == "o1" and form["appActionToken"] == "tok"
    assert form["deviceId"] == "" and form["rememberDevice"] == "true"
    assert "undefined" not in form


def test_mfa_form_keeps_existing_device_id():
    html = _MFA_WIDE.replace(
        '<input type="text"', '<input type="hidden" name="deviceId" value="dev9"><input type="text"'
    )
    form, _url = AmazonAuth._prepare_otp_form(html, "https://www.amazon.de/ap/mfa")
    assert form["deviceId"] == "dev9"


def test_form_posts_use_form_page_url_as_referer(caplog):
    auth = AmazonAuth(AmazonSession({}), "user@example.invalid", "geheim-nur-test", _SECRET)
    mfa_page_url = "https://www.amazon.de/ap/mfa/new-otp?x=1"
    device_page_url = "https://www.amazon.de/ap/mfa/select?d=1"
    sent: list[tuple[str, str, dict]] = []

    get_urls: list[str] = []

    def handler(method, url, kwargs):
        if method == "GET":
            get_urls.append(url)
            return FakeResponse(body=_SIGNIN_PAGE)
        data = kwargs.get("data") or {}
        sent.append((url, kwargs["headers"]["Referer"], dict(data)))
        if "password" in data:
            return FakeResponse(body=_DEVICE_PAGE, url=device_page_url)
        if "otpDeviceContext" in data:
            return FakeResponse(body=_MFA_WIDE, url=mfa_page_url)
        return FakeResponse(body=ORDER_PAGE, set_cookies={"session-id": "x"})

    with caplog.at_level("DEBUG"):
        _login(handler, auth)
    # credentials POST: referer is the sign-in page, not the target URL
    assert sent[0][1] == get_urls[0]
    # device selection: referer is the page that listed the devices
    assert sent[1][1] == device_page_url
    # OTP: referer is the MFA page URL, hidden field outside the form is sent
    otp_url, otp_referer, otp_form = sent[2]
    assert otp_referer == mfa_page_url
    assert otp_form["outside"] == "o1" and otp_form["deviceId"] == ""
    assert otp_form["rememberDevice"] == "true" and otp_form["otpCode"].isdigit()
    messages = " ".join(r.getMessage() for r in caplog.records)
    assert "referer_path=/ap/mfa/new-otp" in messages
    assert otp_form["otpCode"] not in messages
