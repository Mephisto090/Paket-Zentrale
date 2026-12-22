"""Example tests for classify_login_page (Task 3.5, Property 17)."""
from __future__ import annotations

import pytest

from custom_components.paket_zentrale.providers.amazon.app_auth import (
    PageClass,
    classify_login_page,
)

URL = "https://www.amazon.de/ap/signin"
CAPTCHA = '<img alt="CAPTCHA" src="x">'


@pytest.mark.parametrize(
    ("html", "url", "expected"),
    [
        ('<form id="signIn"><input name="email"></form>', URL, PageClass.EMAIL_FORM),
        ('<form id="signIn"><input name="password"></form>', URL, PageClass.PASSWORD_FORM),
        ('<form id="auth-select-device-form"></form>', URL, PageClass.DEVICE_SELECT),
        ('<form id="auth-mfa-form"><input id="auth-mfa-otpcode"></form>', URL, PageClass.MFA),
        ('<div id="cvf-page-content"></div>', URL, PageClass.CVF),
        (CAPTCHA, URL, PageClass.CAPTCHA),
        ('<form id="cvf-aamation-challenge-form"></form>', URL, PageClass.CAPTCHA),
        ('<div id="auth-js-alert-box">Amazon benötigt JavaScript</div>', URL, PageClass.JS_WALL),
        ('<div id="resend-approval-alert"></div>', URL, PageClass.APPROVAL_ALERT),
        ('<form id="resend-approval-form"></form>', URL, PageClass.APPROVAL_ALERT),
        ("", "https://www.amazon.com/ap/maplanding?openid.oa2.authorization_code=abc",
         PageClass.CODE_REDIRECT),
        ('<div id="auth-error-message-box">x</div>', URL, PageClass.ERROR_MESSAGE),
        ("<p>hallo</p>", URL, PageClass.UNKNOWN),
        ("", URL, PageClass.UNKNOWN),
    ],
)
def test_classes(html: str, url: str, expected: PageClass) -> None:
    assert classify_login_page(html, url) is expected


def test_approval_with_noise_and_script() -> None:
    html = (
        '<script>var x = "id=cvf-page-content";</script><div id="cvf-page-content">'
        '<div id="resend-approval-alert">bitte bestätigen</div></div><p>JavaScript</p>'
    )
    assert classify_login_page(html, URL) is PageClass.APPROVAL_ALERT


def test_captcha_beats_approval() -> None:
    html = '<div id="resend-approval-alert"></div>' + CAPTCHA
    assert classify_login_page(html, URL) is PageClass.CAPTCHA
    html = '<form id="resend-approval-form"></form><form id="cvf-aamation-challenge-form"></form>'
    assert classify_login_page(html, URL) is PageClass.CAPTCHA


def test_approval_beats_js_wall() -> None:
    html = '<div id="auth-js-alert-box"></div><div id="resend-approval-alert"></div>'
    assert classify_login_page(html, URL) is PageClass.APPROVAL_ALERT
