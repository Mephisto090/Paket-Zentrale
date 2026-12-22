"""Unit tests for providers/amazon/diagnostics_log.py (Aufgabe 1.1)."""
import logging
import re

import pytest

from custom_components.paket_zentrale.providers.amazon import diagnostics_log as dl

LOGGER_NAME = "custom_components.paket_zentrale.providers.amazon"


def test_formats():
    assert dl.fmt_status(200) == "OK"
    assert dl.fmt_status(429) == "Too_Many_Requests"
    assert dl.fmt_status(599) == "Unknown"
    assert dl.fmt_seconds(0.44) == "0.4s"
    assert dl.fmt_seconds(100) == ">99s"
    assert dl.fmt_size(48) == "48B"
    assert dl.fmt_size(48213) == "4.8e4B"
    assert dl.fmt_size(100) == "1.0e2B"
    assert dl.fmt_size(99999) == "1.0e5B"
    assert dl.fmt_size(10**10) == ">9.9e9B"
    assert dl.fmt_count(7) == "7"
    assert dl.fmt_count(100) == "99+"


def test_mask_text_order_and_idempotence():
    text = "pw=hunter2222 mail=a.b@example.de order=302-1234567-7654321"
    masked = dl.mask_text(text, ["hunter2222"])
    assert "hunter2222" not in masked and "@" not in masked
    assert not re.search(r"\d{3}", masked)
    assert dl.mask_text(masked, ["hunter2222"]) == masked


def test_safe_url_has_no_values():
    url = dl.safe_url("https://www.amazon.de/ap/maplanding?openid.oa2.authorization_code=SECRETCODE&b=1")
    assert url.host == "www.amazon.de"
    assert url.query_keys == ("b", "openid.oa2.authorization_code")
    assert "SECRETCODE" not in repr(url)


def test_trace_success_and_failure(caplog):
    caplog.set_level(logging.DEBUG, LOGGER_NAME)
    trace = dl.LoginTrace(strict=True)
    assert re.fullmatch(r"[a-z]{8}", trace.cid)
    trace.register_secret("topsecret-pw")
    trace.event("amazon_login_start", profile="alexa_ios", stores=1, has_totp=True, flow="user", probe=False)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    record = dl.HttpRecord("POST", "https://www.amazon.de/ap/signin?x=topsecret-pw", 200, 0.6, 31000,
                           "text/html; charset=utf-8", set_cookies=["session-id"])
    trace.failure("amazon_login_otp_submit", "js_wall", error_key="amazon_unknown_page",
                  record=record, page="js_wall", exc=ValueError("topsecret-pw 12345"))
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert "step=42" in message and "reason=js_wall" in message and "trail=10:ok,42:fail" in message
    assert "exc=ValueError" in message
    assert all("topsecret-pw" not in r.getMessage() for r in caplog.records)
    assert all(r.getMessage().count(trace.cid) == 1 for r in caplog.records)


def test_unknown_field_is_error_in_strict_and_dropped_otherwise(caplog):
    caplog.set_level(logging.DEBUG, LOGGER_NAME)
    with pytest.raises(ValueError):
        dl.LoginTrace(strict=True).event("amazon_login_start", password="x")
    lenient = dl.LoginTrace(strict=False)
    lenient.event("amazon_login_start", password="hunter2222", stores=1)
    assert "hunter2222" not in caplog.text and "stores=1" in caplog.text


def test_history_is_bounded():
    trace = dl.LoginTrace(strict=True)
    for _ in range(60):
        trace.event("amazon_login_start", "info")
    assert len(trace.history) == 50


def test_summaries_contain_only_structure():
    html = (
        "<html><head><title>Anmelden</title></head><body><noscript>x</noscript><script>a</script>"
        '<form id="signIn"><input name="email" value="me@example.de">'
        '<input type="hidden" name="appActionToken" value="TOKENVALUE99"></form>'
        '<div id="auth-error-message-box">Fehler 123456 fuer me@example.de</div></body></html>'
    )
    summary = dl.summarize_html(html)
    text = repr(summary)
    assert "TOKENVALUE99" not in text and "me@example.de" not in text and "123456" not in text
    assert summary["form_ids"] == ["signIn"] and "email" in summary["form_fields"]
    result = dl.summarize_json({"error": "invalid_grant", "access_token": "SECRETTOKEN", "a": [{"b": 1}]})
    assert "SECRETTOKEN" not in repr(result)
    assert result["error"] == "invalid_grant"
