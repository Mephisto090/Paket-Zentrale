"""Tests für den neuen Amazon-Ablauf ``/ax/claim`` (Task 3.6, dritte Nachbesserung).

Die HTML-Seiten unten sind REKONSTRUIERT, keine mitgeschnittenen Originale. Quellen:

* aioamazondevices, Commit 5411dee9 (``tests/test_login.py``): E-Mail-Seite mit
  ``<form name="signIn" method="post" action="/ax/claim?arb=ARB">``, Hidden-Feld
  ``appAction=SIGNIN_CLAIM_COLLECT`` und Feld ``email``; Passwort-Seite unter
  ``/ax/claim`` mit absoluter Action ``https://www.amazon.com/ap/signin``,
  Hidden-Feld ``appAction=SIGNIN_PWD_COLLECT`` und Feld ``password``.
* Home-Assistant-Issue 187595: Die Seite trägt ``appAction=SIGNIN_CLAIM_COLLECT``,
  ``subPageType=FullPageUnifiedClaimCollect`` und
  ``claimCollectionWorkflow=unified``; die Action ist relativ (``/ax/claim?...``).
* Live-Befund mit 0.2.0-alpha.3: Formular-ID ``ap_login_form``; die Seite wurde
  als ``password_form`` erkannt, also enthält sie ein Passwort-Feld (ob sichtbar
  oder versteckt, ist nicht belegt; die Fixture nimmt ein Passwort-Feld ohne
  Wert an, um diesen Fall nachzustellen).

Alle Werte (``ARB``, Tokens) sind erfunden.
"""

from __future__ import annotations

import asyncio
import logging

import pytest

from custom_components.paket_zentrale.providers.amazon.app_auth import (
    AppAuthClient,
    PageClass,
    _AuthCode,
    classify_login_page,
)
from custom_components.paket_zentrale.providers.amazon.app_errors import AppAuthFailure, Reason
from custom_components.paket_zentrale.providers.amazon.diagnostics_log import LoginTrace
from fakes import FakeHttp, FakeResponse

EMAIL = "user@example.invalid"
PASSWORD = "geheim-nur-test-12345"
ARB = "ARB-secret-value-xyz"

CLAIM_URL = f"https://www.amazon.com/ax/claim?arb={ARB}"
REDIRECT_URL = "https://www.amazon.com/ap/maplanding?openid.oa2.authorization_code=THECODE"

# Rekonstruiert: E-Mail-Seite des neuen Ablaufs (siehe Modul-Docstring).
CLAIM_EMAIL_PAGE = f"""
<html><head><title>Amazon Sign-In</title></head><body>
<form id="ap_login_form" name="signIn" method="post" action="/ax/claim?arb={ARB}">
  <input type="hidden" name="appActionToken" value="tok-1">
  <input type="hidden" name="appAction" value="SIGNIN_CLAIM_COLLECT">
  <input type="hidden" name="subPageType" value="FullPageUnifiedClaimCollect">
  <input type="hidden" name="claimCollectionWorkflow" value="unified">
  <input type="email" name="email" id="ap_email">
  <input type="password" name="password" id="ap_password" value="">
  <input type="checkbox" name="rememberMe" value="true">
  <input type="submit" id="continue">
</form></body></html>
"""

# Rekonstruiert: Passwort-Seite unter /ax/claim, Action absolut auf /ap/signin,
# E-Mail nur als verstecktes Feld.
CLAIM_PASSWORD_PAGE = """
<html><head><title>Amazon Sign-In</title></head><body>
<form id="ap_login_form" name="signIn" method="post" action="https://www.amazon.com/ap/signin">
  <input type="hidden" name="appActionToken" value="tok-2">
  <input type="hidden" name="appAction" value="SIGNIN_PWD_COLLECT">
  <input type="hidden" name="email" value="user@example.invalid">
  <input type="password" name="password" id="ap_password">
  <input type="submit" id="signInSubmit">
</form></body></html>
"""

NOT_FOUND_PAGE = (
    "<html><head><title>Seite wurde nicht gefunden</title></head>"
    '<body><div id="g">Seite nicht gefunden</div></body></html>'
)


def test_claim_email_page_with_password_input_is_email_form() -> None:
    """Die Live-Seite (E-Mail- und Passwort-Feld) ist die E-Mail-Seite."""
    assert classify_login_page(CLAIM_EMAIL_PAGE, CLAIM_URL) is PageClass.EMAIL_FORM


def test_claim_password_page_with_hidden_email_is_password_form() -> None:
    assert classify_login_page(CLAIM_PASSWORD_PAGE, CLAIM_URL) is PageClass.PASSWORD_FORM


def test_email_then_password_are_two_posts_with_resolved_actions(caplog) -> None:
    caplog.set_level(logging.DEBUG)
    trace = LoginTrace()
    seen: list[tuple[str, str, dict, dict]] = []

    def handler(method, url, kwargs):
        data = kwargs.get("data") or {}
        if method == "GET":
            return FakeResponse(body=CLAIM_EMAIL_PAGE, url=CLAIM_URL)
        seen.append((url, kwargs["headers"].get("Referer", ""), dict(data), kwargs["headers"]))
        if "appAction" in data and data["appAction"] == "SIGNIN_CLAIM_COLLECT":
            return FakeResponse(body=CLAIM_PASSWORD_PAGE, url="https://www.amazon.com/ax/claim")
        if data.get("appAction") == "SIGNIN_PWD_COLLECT":
            return FakeResponse(body="", url=REDIRECT_URL)
        raise AssertionError(f"unexpected post: {data}")

    async def run():
        client = AppAuthClient(FakeHttp(handler), "amazon.de", trace)
        return await client.start_login(EMAIL, PASSWORD, None, "Paket-Zentrale")

    outcome = asyncio.run(run())

    assert isinstance(outcome.state, _AuthCode)
    assert len(seen) == 2
    (url1, ref1, data1, _), (url2, ref2, data2, _) = seen
    # POST 1: relative action resolved against the page URL, query kept.
    assert url1 == f"https://www.amazon.com/ax/claim?arb={ARB}"
    assert ref1 == CLAIM_URL
    assert data1["email"] == EMAIL
    assert data1["appActionToken"] == "tok-1"
    assert data1["subPageType"] == "FullPageUnifiedClaimCollect"
    assert data1["claimCollectionWorkflow"] == "unified"
    assert "password" not in data1 and "rememberMe" not in data1
    # POST 2: absolute action, referer is the page that carried the form.
    assert url2 == "https://www.amazon.com/ap/signin"
    assert ref2 == "https://www.amazon.com/ax/claim"
    assert data2["password"] == PASSWORD
    assert data2["appAction"] == "SIGNIN_PWD_COLLECT" and data2["appActionToken"] == "tok-2"
    assert trace.trail() == "10:ok,20:ok,30:ok,31:ok,50:ok"

    text = "\n".join(r.getMessage() for r in caplog.records)
    # Diagnose: Pfad + Query-SCHLÜSSEL der Action, Feldnamen mit Typ, nie Werte.
    assert "form_path=/ax/claim" in text
    assert "form_query_keys=arb" in text
    assert "form_fields=" in text and "appAction:hidden" in text and "email:email" in text
    assert ARB not in text and "tok-1" not in text and "SIGNIN_CLAIM_COLLECT" not in text
    assert PASSWORD not in text and EMAIL not in text


def test_password_post_http_400_is_logged_as_step_31_fail(caplog) -> None:
    """Live-Befund alpha.3: 400 auf dem Passwort-POST war als 20:fail geloggt."""
    caplog.set_level(logging.DEBUG)
    trace = LoginTrace(strict=True)

    def handler(method, url, kwargs):
        data = kwargs.get("data") or {}
        if method == "GET":
            return FakeResponse(body=CLAIM_EMAIL_PAGE, url=CLAIM_URL)
        if data.get("appAction") == "SIGNIN_CLAIM_COLLECT":
            return FakeResponse(body=CLAIM_PASSWORD_PAGE, url="https://www.amazon.com/ax/claim")
        return FakeResponse(
            status=400, body=NOT_FOUND_PAGE,
            url=f"https://www.amazon.com/ax/claim?arb={ARB}&policy_handle=ph",
        )

    async def run():
        client = AppAuthClient(FakeHttp(handler), "amazon.de", trace)
        await client.start_login(EMAIL, PASSWORD, None, "Paket-Zentrale")

    with pytest.raises(AppAuthFailure) as exc_info:
        asyncio.run(run())

    failure = exc_info.value
    assert failure.step == 31
    assert failure.http_status == 400
    assert failure.reason is Reason.UNKNOWN_PAGE  # never credentials_rejected, never "unavailable"
    assert trace.trail() == "10:ok,20:ok,30:ok,31:fail"
    assert [h.status for h in trace.history][-1] == "fail"

    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "event=amazon_login_password_submit step=31" in warnings[0]
    assert "step=20" not in "\n".join(r.getMessage() for r in caplog.records if "status=fail" in r.getMessage())
    debug = [r.getMessage() for r in caplog.records if "status=fail" in r.getMessage()][0]
    # Request-Feldnamen (ohne Werte) und finale URL (Pfad + Query-Schlüssel).
    assert "req_fields=" in debug and "password" in debug and "appAction" in debug
    assert "path=/ax/claim" in debug and "query_keys=arb,policy_handle" in debug
    assert "http=Bad_Request" in debug
    for line in (r.getMessage() for r in caplog.records):
        assert ARB not in line and PASSWORD not in line and EMAIL not in line


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_any_4xx_on_email_post_is_fail_of_step_30(status) -> None:
    trace = LoginTrace(strict=True)

    def handler(method, url, kwargs):
        if method == "GET":
            return FakeResponse(body=CLAIM_EMAIL_PAGE, url=CLAIM_URL)
        return FakeResponse(status=status, body=NOT_FOUND_PAGE, url=url)

    async def run():
        client = AppAuthClient(FakeHttp(handler), "amazon.de", trace)
        await client.start_login(EMAIL, PASSWORD, None, "Paket-Zentrale")

    with pytest.raises(AppAuthFailure) as exc_info:
        asyncio.run(run())
    assert exc_info.value.step == 30
    assert trace.trail() == "10:ok,20:ok,30:fail"


def test_unknown_page_after_password_post_is_logged_under_step_31() -> None:
    """Eine unbekannte 200-Seite nach dem Passwort-POST ist Schritt 31, nicht 20."""
    trace = LoginTrace(strict=True)

    def handler(method, url, kwargs):
        data = kwargs.get("data") or {}
        if method == "GET":
            return FakeResponse(body=CLAIM_EMAIL_PAGE, url=CLAIM_URL)
        if data.get("appAction") == "SIGNIN_CLAIM_COLLECT":
            return FakeResponse(body=CLAIM_PASSWORD_PAGE, url="https://www.amazon.com/ax/claim")
        return FakeResponse(body="<p>etwas Neues</p>", url="https://www.amazon.com/ap/signin")

    async def run():
        client = AppAuthClient(FakeHttp(handler), "amazon.de", trace)
        await client.start_login(EMAIL, PASSWORD, None, "Paket-Zentrale")

    with pytest.raises(AppAuthFailure) as exc_info:
        asyncio.run(run())
    assert exc_info.value.step == 31
    assert trace.history[-1].step == 31 and trace.history[-1].status == "fail"


def test_error_box_after_email_post_is_rejected_at_step_30() -> None:
    trace = LoginTrace(strict=True)
    rejected = CLAIM_EMAIL_PAGE.replace(
        "<form", '<div id="auth-warning-message-box">Kein Konto gefunden</div><form', 1
    )
    posts: list[dict] = []

    def handler(method, url, kwargs):
        if method == "GET":
            return FakeResponse(body=CLAIM_EMAIL_PAGE, url=CLAIM_URL)
        posts.append(kwargs.get("data") or {})
        return FakeResponse(body=rejected, url=CLAIM_URL)

    async def run():
        client = AppAuthClient(FakeHttp(handler), "amazon.de", trace)
        await client.start_login(EMAIL, PASSWORD, None, "Paket-Zentrale")

    with pytest.raises(AppAuthFailure) as exc_info:
        asyncio.run(run())
    assert exc_info.value.reason is Reason.CREDENTIALS_REJECTED
    assert exc_info.value.step == 30
    assert len(posts) == 1 and "password" not in posts[0]  # the password is never sent


def test_form_action_outside_allowlist_is_never_posted_to() -> None:
    evil = CLAIM_EMAIL_PAGE.replace(f"/ax/claim?arb={ARB}", "https://evil.example/collect")

    def handler(method, url, kwargs):
        if method == "GET":
            return FakeResponse(body=evil, url=CLAIM_URL)
        raise AssertionError("no POST to a foreign host")

    async def run():
        client = AppAuthClient(FakeHttp(handler), "amazon.de", LoginTrace(strict=True))
        await client.start_login(EMAIL, PASSWORD, None, "Paket-Zentrale")

    with pytest.raises(AppAuthFailure) as exc_info:
        asyncio.run(run())
    assert exc_info.value.reason is Reason.UNKNOWN_PAGE
    assert exc_info.value.step == 30
