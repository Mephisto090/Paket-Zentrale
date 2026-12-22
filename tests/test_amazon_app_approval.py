"""Property test for the approval notice (Task 3.8, Property 17).

Part 1 checks ``classify_login_page`` on generated HTML (no I/O, 200 runs).
Part 2 drives ``AppAuthClient.start_login``/``resume_after_approval`` with
``FakeHttp`` (no network). Each run starts an event loop and a login, so this
scenario test uses 100 runs, which is still the required minimum.
"""

from __future__ import annotations

import asyncio
from unittest.mock import patch

from hypothesis import given, settings, strategies as st

from custom_components.paket_zentrale.providers.amazon.app_auth import (
    AppAuthClient,
    PageClass,
    classify_login_page,
)
from custom_components.paket_zentrale.providers.amazon.diagnostics_log import LoginTrace
from fakes import FakeHttp, FakeResponse

EMAIL = "user@example.invalid"
PASSWORD = "geheim-nur-test-12345"
SIGNIN_URL = "https://www.amazon.de/ap/signin"

EMAIL_PAGE = '<form id="signIn" action="/ap/signin"><input type="email" name="email"></form>'
PASSWORD_PAGE = (
    '<form id="signIn" action="/ap/signin"><input type="password" name="password"></form>'
)
MFA_PAGE = (
    '<form id="auth-mfa-form" action="/ap/mfa">'
    '<input id="auth-mfa-otpcode" name="otpCode"></form>'
)

# --- Generators --------------------------------------------------------------

_safe_text = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="<>&\x00"),
    max_size=30,
)
_ident = st.from_regex(r"[a-z][a-z0-9-]{0,12}", fullmatch=True)

# Arbitrary extra content without any CAPTCHA feature. Includes distractors
# of other page classes (MFA form, password input, JS text, error box).
_fragment = st.one_of(
    _safe_text,
    _safe_text.map(lambda t: f"<p>{t}</p>"),
    _safe_text.map(lambda t: f'<script>var x = "{t}"; // javascript</script>'),
    _safe_text.map(lambda t: f"<style>.a {{ content: '{t}' }}</style>"),
    _ident.map(lambda i: f'<div id="x-{i}"></div>'),
    _ident.map(lambda i: f'<input name="{i}">'),
    _ident.map(lambda i: f'<a href="/{i}">{i}</a>'),
    st.sampled_from(
        [
            '<form id="auth-mfa-form" action="/ap/mfa"><input name="otpCode"></form>',
            '<input type="password" name="password">',
            '<input type="email" name="email">',
            '<div id="auth-error-message-box">x</div>',
            '<div id="cvf-page-content"></div>',
            '<div id="auth-js-alert-box">JavaScript</div>',
            '<form id="auth-select-device-form"></form>',
        ]
    ),
)
_fragments = st.lists(_fragment, max_size=8)

_approval_markers = st.sampled_from(
    [
        '<div id="resend-approval-alert"></div>',
        '<form id="resend-approval-form" action="/ap/x"></form>',
        '<div id="resend-approval-alert"></div><form id="resend-approval-form"></form>',
    ]
)
_captcha_markers = st.sampled_from(
    [
        '<img alt="CAPTCHA" src="x">',
        '<IMG ALT=" captcha " SRC="x">',
        '<form id="cvf-aamation-challenge-form"></form>',
    ]
)
_urls = st.sampled_from(
    [
        SIGNIN_URL,
        "https://www.amazon.de/ap/cvf/approval?x=1",
        SIGNIN_URL + "?openid.oa2.authorization_code=ABC",
        "",
    ]
)


@st.composite
def _page(draw, markers: tuple[st.SearchStrategy[str], ...]) -> str:
    """Assemble a page: the given markers plus arbitrary extra fragments, shuffled."""
    parts = list(draw(_fragments)) + [draw(m) for m in markers]
    parts = draw(st.permutations(parts))
    return "<html><body>" + "".join(parts) + "</body></html>"


_approval_pages = _page((_approval_markers,))
_captcha_with_approval_pages = _page((_approval_markers, _captcha_markers))
_captcha_pages = _page((_captcha_markers,))


# --- Detection ----------------------------------------------------------------


# Feature: amazon-app-login, Property 17: Erkennung und Wiederholung beim Freigabehinweis
# **Validates: Requirements 7.8**
@settings(max_examples=200, deadline=None)
@given(html=_approval_pages, url=_urls)
def test_property_17_approval_marker_without_captcha_is_approval_alert(html, url):
    assert classify_login_page(html, url) is PageClass.APPROVAL_ALERT


# Feature: amazon-app-login, Property 17: Erkennung und Wiederholung beim Freigabehinweis
# **Validates: Requirements 7.8**
@settings(max_examples=200, deadline=None)
@given(html=st.one_of(_captcha_with_approval_pages, _captcha_pages), url=_urls)
def test_property_17_captcha_feature_always_stays_captcha(html, url):
    assert classify_login_page(html, url) is PageClass.CAPTCHA


# --- Repetition after OK -------------------------------------------------------

_final_pages = st.sampled_from(["mfa", "session_lost"])


# Feature: amazon-app-login, Property 17: Erkennung und Wiederholung beim Freigabehinweis
# **Validates: Requirements 7.8, 7.9, 7.10**
@settings(max_examples=100, deadline=None)
@given(
    start_page=_approval_pages,
    still_pending=st.lists(_approval_pages, max_size=5),
    final=_final_pages,
)
def test_property_17_resume_is_one_get_per_click_without_password(
    start_page, still_pending, final
):
    def login_handler(method, url, kwargs):
        data = kwargs.get("data") or {}
        if method == "GET":
            return FakeResponse(body=EMAIL_PAGE, url=url)
        if "email" in data and "password" not in data:
            return FakeResponse(body=PASSWORD_PAGE, url=SIGNIN_URL)
        if "password" in data:
            return FakeResponse(body=start_page, url=SIGNIN_URL)
        raise AssertionError(f"unexpected post: {data}")

    trace = LoginTrace()
    sleeps: list[float] = []

    async def fake_sleep(delay, *args, **kwargs):
        sleeps.append(delay)

    async def run():
        http = FakeHttp(login_handler)
        client = AppAuthClient(http, "amazon.de", trace)
        outcome = await client.start_login(EMAIL, PASSWORD, None, "Paket-Zentrale")
        assert outcome.approval_required is True
        assert outcome.pending is not None and outcome.pending.kind == "approval"
        pending = outcome.pending

        pages = [(p, "approval") for p in still_pending]
        pages.append((MFA_PAGE if final == "mfa" else EMAIL_PAGE, final))
        index = 0

        def resume_handler(method, url, kwargs):
            nonlocal index
            body = pages[index][0]
            index += 1
            return FakeResponse(body=body, url=SIGNIN_URL)

        http.handler = resume_handler
        baseline = len(http.requests)
        results = []
        for click, (_, kind) in enumerate(pages, start=1):
            before = len(http.requests)
            history_before = len(trace.history)
            result = await client.resume_after_approval(pending)
            sent = http.requests[before:]
            results.append((kind, result, sent, len(trace.history) - history_before))
            # At most one GET per click, never a POST or a password.
            assert len(sent) == 1
            assert sent[0][0] == "GET"
            assert not sent[0][2].get("data")
            assert PASSWORD not in repr(sent[0][2])
            if kind != "approval":
                break
        assert len(http.requests) - baseline == len(results)
        assert len(http.posts()) == 2  # only e-mail and password of start_login
        return results, pending

    with patch("asyncio.sleep", fake_sleep):
        results, pending = asyncio.run(run())

    assert sleeps == []  # no waiting between clicks (Requirement 7.10)
    for kind, result, _sent, new_items in results:
        if kind == "approval":
            assert new_items == 1  # exactly one trace entry per repeated notice
            # Again exactly one approval notice, same pending state.
            assert result.approval_required is True
            assert result.pending is pending
            assert result.state is None and result.rejected is False
        elif kind == "mfa":
            assert result.approval_required is False
            assert result.pending is not None and result.pending.kind == "mfa"
        else:
            assert result.approval_required is False
            assert result.pending is None and result.state is None
