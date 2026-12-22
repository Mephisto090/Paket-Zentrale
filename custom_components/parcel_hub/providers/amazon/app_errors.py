"""Error classification for the Amazon app login.

Pure functions and small value types, no I/O. ``classify_response`` is total
and deterministic. Only ``Reason.TOKEN_REJECTED`` is permanent (leads to
reauth); every other reason is transient or ends the current login attempt.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

Context = Literal["login", "register", "refresh", "exchange", "orders", "deregister"]


class Reason(StrEnum):
    CREDENTIALS_REJECTED = "credentials_rejected"
    OTP_REJECTED = "otp_rejected"
    CAPTCHA = "captcha"
    JS_WALL = "js_wall"
    APPROVAL_ALERT = "approval_alert"
    UNKNOWN_PAGE = "unknown_page"
    UNAVAILABLE = "unavailable"
    RATE_LIMITED = "rate_limited"
    REGISTRATION_FAILED = "registration_failed"
    TOKEN_REJECTED = "token_rejected"
    EXCHANGE_INSUFFICIENT = "exchange_insufficient"
    TOTP_SECRET_INVALID = "totp_secret_invalid"
    UNKNOWN_ERROR = "unknown_error"


# Error keys per reason (design: "Abbildung auf Fehlerschlüssel").
# TOKEN_REJECTED leads to reauth and is not shown in a form; its key is only
# used for log lines.
ERROR_KEYS: dict[Reason, str] = {
    Reason.CREDENTIALS_REJECTED: "amazon_credentials_rejected",
    Reason.OTP_REJECTED: "amazon_otp_rejected",
    Reason.CAPTCHA: "amazon_captcha_required",
    Reason.JS_WALL: "amazon_unknown_page",
    Reason.UNKNOWN_PAGE: "amazon_unknown_page",
    Reason.APPROVAL_ALERT: "amazon_approval_required",
    Reason.UNAVAILABLE: "amazon_unavailable",
    Reason.RATE_LIMITED: "amazon_unavailable",
    Reason.REGISTRATION_FAILED: "amazon_registration_failed",
    Reason.TOKEN_REJECTED: "amazon_token_rejected",
    Reason.EXCHANGE_INSUFFICIENT: "amazon_cookie_exchange_insufficient",
    Reason.TOTP_SECRET_INVALID: "amazon_totp_secret_invalid",
    Reason.UNKNOWN_ERROR: "amazon_unknown_error",
}

# Error codes that prove a permanent rejection of the refresh token. Live
# (Phase 0, step 97): POST exchangetoken/cookies with an invalid token answers
# HTTP 400 with error code "InvalidToken" (as returned by ``_error_code`` in
# app_auth, matched exactly and case-sensitively). Only effective for the
# refresh/exchange contexts with HTTP 400/401/403 (see ``classify_response``).
PERMANENT_CODES: frozenset[str] = frozenset({"InvalidToken"})

_REJECTION_STATUSES = frozenset({400, 401, 403})
_TOKEN_CONTEXTS = frozenset({"refresh", "exchange"})


class AppAuthFailure(Exception):
    """Failure of the app login or of a later token operation."""

    def __init__(
        self,
        reason: Reason,
        step: int = 0,
        http_status: int | None = None,
    ) -> None:
        super().__init__(reason.value)
        self.reason = reason
        self.step = step
        self.http_status = http_status

    @property
    def error_key(self) -> str:
        return ERROR_KEYS[self.reason]

    @property
    def permanent(self) -> bool:
        return self.reason is Reason.TOKEN_REJECTED


def is_rejection(context: str, status: int | None) -> bool:
    """True for 400/401/403 on a token operation (candidate for a strike)."""
    return context in _TOKEN_CONTEXTS and status in _REJECTION_STATUSES


def classify_response(
    context: Context,
    status: int | None,
    content_type: str,
    error_code: str | None,
    page_class: str | None,
) -> Reason | None:
    """Map a response to a ``Reason``; ``None`` means no failure.

    ``status`` is ``None`` for network errors and timeouts. A 400/401/403 on
    refresh or exchange without a code from ``PERMANENT_CODES`` is reported as
    ``UNAVAILABLE``; the caller escalates it via ``RejectionTracker``.
    """
    if status is None:
        return Reason.UNAVAILABLE
    if status == 429:
        return Reason.RATE_LIMITED
    if status >= 500:
        return Reason.UNAVAILABLE
    if (
        is_rejection(context, status)
        and error_code is not None
        and error_code in PERMANENT_CODES
    ):
        return Reason.TOKEN_REJECTED

    # Fixed order: captcha before approval_alert before js_wall.
    if page_class == "captcha":
        return Reason.CAPTCHA
    if page_class == "approval_alert":
        return Reason.APPROVAL_ALERT
    if page_class == "js_wall":
        return Reason.JS_WALL

    if status >= 400:
        if context == "register":
            return Reason.REGISTRATION_FAILED
        if context == "login" and status == 404:
            # Page not found on the sign-in GET: not a transient outage and
            # never a credential problem; the browser import is the way out.
            return Reason.UNKNOWN_PAGE
        return Reason.UNAVAILABLE

    if page_class == "unknown":
        return Reason.UNKNOWN_PAGE
    if page_class == "error_message" and context == "login":
        return Reason.CREDENTIALS_REJECTED
    if (
        context in {"register", "refresh"}
        and 200 <= status < 300
        and "json" not in (content_type or "").lower()
    ):
        return Reason.REGISTRATION_FAILED if context == "register" else Reason.UNKNOWN_PAGE
    return None


class RejectionTracker:
    """Two-cycle rule: two consecutive rejections are permanent."""

    REQUIRED_STRIKES = 2

    def __init__(self) -> None:
        self._strikes = 0

    @property
    def strikes(self) -> int:
        return self._strikes

    def record(self, rejected: bool) -> bool:
        """Record one cycle; True when the token is permanently rejected."""
        if not rejected:
            self._strikes = 0
            return False
        self._strikes += 1
        return self._strikes >= self.REQUIRED_STRIKES

    def reset(self) -> None:
        self._strikes = 0
