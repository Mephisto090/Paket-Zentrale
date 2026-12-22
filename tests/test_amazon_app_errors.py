"""Property tests for the app error classification (Aufgabe 2.5)."""
from unittest.mock import patch

import pytest
from hypothesis import given, settings, strategies as st

from custom_components.paket_zentrale.providers.amazon import app_errors as ae
from custom_components.paket_zentrale.providers.amazon.app_errors import (
    ERROR_KEYS,
    AppAuthFailure,
    Reason,
    RejectionTracker,
    classify_response,
    is_rejection,
)

CONTEXTS = ["login", "register", "refresh", "exchange", "orders"]
PAGE_CLASSES = [
    None, "captcha", "approval_alert", "js_wall", "unknown",
    "error_message", "otp", "order_list", "other",
]

contexts_st = st.sampled_from(CONTEXTS)
statuses_st = st.one_of(st.none(), st.integers(min_value=100, max_value=599))
content_types_st = st.sampled_from(
    ["", "application/json", "application/json; charset=utf-8", "text/html", "text/plain"]
)
codes_st = st.one_of(st.none(), st.text(max_size=12))
pages_st = st.sampled_from(PAGE_CLASSES)

# Failures that are transient by design: (status, page_class).
transient_st = st.one_of(
    st.just((None, None)),  # network error / timeout
    st.integers(min_value=500, max_value=599).map(lambda s: (s, None)),
    st.just((429, None)),
    st.just((200, "captcha")),
    st.just((200, "unknown")),
)


# Feature: amazon-app-login, Property 9: Fehlerklassifikation ist total und trennt dauerhaft von vorübergehend
# **Validates: Requirements 3.4, 5.4, 5.5, 6.1, 6.2, 7.1, 7.2, 7.3, 7.4, 7.5, 7.8, 16.3**
@settings(max_examples=200, deadline=None)
@given(contexts_st, statuses_st, content_types_st, codes_st, pages_st)
def test_classification_is_total_and_only_token_rejected_is_permanent(
    context, status, content_type, code, page
):
    result = classify_response(context, status, content_type, code, page)
    assert result is None or isinstance(result, Reason)
    # deterministic
    assert result == classify_response(context, status, content_type, code, page)
    if result is not None:
        assert result in ERROR_KEYS
        assert isinstance(ERROR_KEYS[result], str) and ERROR_KEYS[result]
        assert AppAuthFailure(result).permanent == (result is Reason.TOKEN_REJECTED)
    # Permanent only for a known code on a token context with 400/401/403.
    expected = (
        context in {"refresh", "exchange"}
        and status in {400, 401, 403}
        and code in ae.PERMANENT_CODES
    )
    assert (result is Reason.TOKEN_REJECTED) == expected


# Feature: amazon-app-login, Property 9: Fehlerklassifikation ist total und trennt dauerhaft von vorübergehend
# **Validates: Requirements 7.1, 7.5**
@settings(max_examples=200, deadline=None)
@given(
    contexts_st,
    st.integers(min_value=400, max_value=599),
    content_types_st,
    codes_st,
    pages_st,
)
def test_http_error_status_never_means_credentials_rejected(context, status, ct, code, page):
    result = classify_response(context, status, ct, code, page)
    assert result is not Reason.CREDENTIALS_REJECTED
    if context == "login" and status == 404 and page not in {"captcha", "approval_alert", "js_wall"}:
        assert result is Reason.UNKNOWN_PAGE


# Feature: amazon-app-login, Property 9: Fehlerklassifikation ist total und trennt dauerhaft von vorübergehend
# **Validates: Requirements 3.4, 5.4, 5.5, 6.1, 6.2, 16.3**
@settings(max_examples=200, deadline=None)
@given(
    contexts_st,
    st.sampled_from([400, 401, 403]),
    content_types_st,
    st.text(min_size=1, max_size=12),
    st.sampled_from([None, "error_message", "other"]),
)
def test_token_rejected_only_for_permanent_code_on_token_context(
    context, status, content_type, code, page
):
    with patch.object(ae, "PERMANENT_CODES", frozenset({code})):
        result = classify_response(context, status, content_type, code, page)
    if context in {"refresh", "exchange"}:
        assert result is Reason.TOKEN_REJECTED
    else:
        assert result is not Reason.TOKEN_REJECTED
    # Without a known code a rejection is never permanent on its own.
    plain = classify_response(context, status, content_type, None, page)
    assert plain is not Reason.TOKEN_REJECTED
    assert is_rejection(context, status) == (context in {"refresh", "exchange"})


def test_shipped_permanent_codes_contain_live_invalid_token():
    assert ae.PERMANENT_CODES == frozenset({"InvalidToken"})


@pytest.mark.parametrize("context", ["refresh", "exchange"])
@pytest.mark.parametrize("status", [400, 401, 403])
def test_invalid_token_is_permanent_on_token_contexts(context, status):
    result = classify_response(context, status, "application/json", "InvalidToken", None)
    assert result is Reason.TOKEN_REJECTED
    assert AppAuthFailure(result).permanent


@pytest.mark.parametrize("context", ["login", "register", "orders"])
def test_invalid_token_is_not_permanent_on_other_contexts(context):
    result = classify_response(context, 400, "application/json", "InvalidToken", None)
    assert result is not Reason.TOKEN_REJECTED


@pytest.mark.parametrize("status", [200, 404, 429, 500, None])
def test_invalid_token_with_other_status_is_not_permanent(status):
    result = classify_response("exchange", status, "application/json", "InvalidToken", None)
    assert result is not Reason.TOKEN_REJECTED


@pytest.mark.parametrize("code", ["invalidtoken", "INVALIDTOKEN", "invalid_grant", "", None])
def test_other_codes_are_not_permanent(code):
    result = classify_response("exchange", 400, "application/json", code, None)
    assert result is Reason.UNAVAILABLE


# Feature: amazon-app-login, Property 9: Fehlerklassifikation ist total und trennt dauerhaft von vorübergehend
# **Validates: Requirements 3.4, 5.4, 5.5, 6.1, 6.2, 7.1, 7.2, 7.3, 7.4, 7.5, 16.3**
@settings(max_examples=200, deadline=None)
@given(
    st.lists(
        st.tuples(contexts_st, transient_st, content_types_st, codes_st),
        min_size=1,
        max_size=30,
    )
)
def test_transient_failures_never_trigger_reauth(sequence):
    tracker = RejectionTracker()
    for context, (status, page), content_type, code in sequence:
        result = classify_response(context, status, content_type, code, page)
        assert result is not None
        assert result is not Reason.TOKEN_REJECTED
        assert not AppAuthFailure(result).permanent
        # Not a rejection candidate, so the tracker never reaches a strike.
        assert not is_rejection(context, status)
        assert tracker.record(is_rejection(context, status)) is False
    assert tracker.strikes == 0


# Feature: amazon-app-login, Property 9: Fehlerklassifikation ist total und trennt dauerhaft von vorübergehend
# **Validates: Requirements 7.8, 16.3**
@settings(max_examples=100, deadline=None)
@given(
    contexts_st,
    st.integers(min_value=200, max_value=399),
    content_types_st,
    codes_st,
)
def test_approval_alert_is_transient_and_never_reauth(context, status, content_type, code):
    result = classify_response(context, status, content_type, code, "approval_alert")
    assert result is Reason.APPROVAL_ALERT
    assert ERROR_KEYS[result] == "amazon_approval_required"
    assert not AppAuthFailure(result).permanent
    assert not is_rejection(context, status)


# Feature: amazon-app-login, Property 10: Zwei-Zyklen-Regel für Zurückweisung
# **Validates: Requirements 5.5, 6.1, 6.2**
@settings(max_examples=200, deadline=None)
@given(st.lists(st.booleans(), max_size=50))
def test_two_cycle_rule(cycles):
    tracker = RejectionTracker()
    previous = False
    for rejected in cycles:
        result = tracker.record(rejected)
        # True exactly when the current and the previous cycle were rejected.
        assert result == (rejected and previous)
        if not rejected:
            assert tracker.strikes == 0
        previous = rejected
