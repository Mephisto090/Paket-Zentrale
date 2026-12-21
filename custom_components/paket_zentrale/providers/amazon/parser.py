"""Amazon order and shipment HTML normalization."""

from __future__ import annotations

import re
from html import unescape
from typing import Any

from ...const import (
    STATUS_DELIVERED,
    STATUS_IN_TRANSIT,
    STATUS_ORDERED,
    STATUS_OUT_FOR_DELIVERY,
    STATUS_PREPARING,
    STATUS_PROBLEM,
    STATUS_RETURNING,
    STATUS_UNKNOWN,
)
from ...models import Parcel

_ORDER_ID = re.compile(
    r'(?:orderID|orderId|order-id|order_id|Bestellnummer)[=\\\": ]*([0-9]{3}-[0-9]{7}-[0-9]{7}|[0-9-]{8,})'
    r'|\\b([0-9]{3}-[0-9]{7}-[0-9]{7})\\b',
    re.I,
)
_TRACKING = re.compile(r"\b(?:TBA[0-9A-Z]{8,}|[0-9]{10,30})\b", re.I)
_TAG_TEXT = re.compile(r'<(?:span|div|a|p)[^>]*(?:data-status|data-tracking-number|data-item-title|data-title)=[\"\']([^\"\']+)[\"\'][^>]*>(.*?)</', re.I | re.S)
_HTML = re.compile(r"<[^>]+>")


def _clean(value: str) -> str:
    return " ".join(unescape(_HTML.sub(" ", value)).split())


def normalize_status(text: str | None) -> tuple[str, str]:
    value = (text or "").casefold()
    if any(x in value for x in ("delivered", "zugestellt")):
        return STATUS_DELIVERED, "Delivered"
    if any(x in value for x in ("out for delivery", "in zustellung", "wird heute")):
        return STATUS_OUT_FOR_DELIVERY, "Out for delivery"
    if any(x in value for x in ("return", "retoure", "rücksend")):
        return STATUS_RETURNING, "Returning"
    if any(x in value for x in ("problem", "delay", "verzög", "nicht zugestellt")):
        return STATUS_PROBLEM, "Problem"
    if any(x in value for x in ("shipped", "versandt", "unterwegs", "transit")):
        return STATUS_IN_TRANSIT, "In transit"
    if any(x in value for x in ("preparing", "vorbereitet", "dispatching")):
        return STATUS_PREPARING, "Preparing"
    if any(x in value for x in ("ordered", "bestellt")):
        return STATUS_ORDERED, "Ordered"
    return STATUS_UNKNOWN, text or "Unknown"


def parse_orders(html: str, store: str, account: str | None = None) -> list[Parcel]:
    """Parse only order/shipment metadata; never retain raw HTML."""
    order_ids = []
    for match in _ORDER_ID.finditer(html):
        value = next((group for group in match.groups() if group), None)
        if value:
            order_ids.append(value)
    order_ids = list(dict.fromkeys(order_ids))
    if not order_ids:
        order_ids = [
            f"html-{index}"
            for index, _ in enumerate(
                re.finditer(r"(?:order-card|order-card-container|bestellung)", html, re.I), 1
            )
        ]
    tags = [_clean(match.group(1)) or _clean(match.group(2)) for match in _TAG_TEXT.finditer(html)]
    tracking_numbers = list(dict.fromkeys(_TRACKING.findall(html)))
    status_text = _clean(html)
    status, status_de = normalize_status(status_text)
    description = tags[0] if tags else None
    result: list[Parcel] = []
    for index, order_id in enumerate(order_ids):
        tracking = tracking_numbers[index] if index < len(tracking_numbers) else None
        result.append(
            Parcel(
                provider="amazon",
                provider_id=f"{store}:{order_id}",
                tracking_number=tracking,
                order_number=order_id,
                description=description,
                status=status,
                status_text=status_de,
                account=account,
            )
        )
    return result


def detect_auth_challenge(html: str) -> str:
    """Return a safe description of the Amazon challenge shown in HTML."""
    value = html.casefold()
    if any(marker in value for marker in ("captcha", "cvf_captcha", "solve this puzzle")):
        return "CAPTCHA"
    if any(marker in value for marker in (
        "authenticator app", "authentication app", "authenticator",
        "auth-mfa", "totp", "one-time password app",
    )):
        return "authenticator/TOTP code"
    if any(marker in value for marker in (
        "sms", "text message", "texted", "mobile phone", "telefon",
        "e-mail", "email", "email address",
    )):
        return "SMS/e-mail verification code"
    if any(marker in value for marker in (
        "verification code", "verification-code", "security code",
        "bestätigungscode", "sicherheitscode", "einmalpasswort",
        "one-time password", "einmalcode",
    )):
        return "verification code"
    if "auth-workflow" in value or "/ap/signin" in value:
        return "Amazon sign-in"
    return "Amazon verification"

def detect_auth_state(html: str) -> str | None:
    """Classify Amazon auth pages without treating normal order pages as login pages."""
    value = html.casefold()
    if any(
        marker in value
        for marker in (
            "captcha", "cvf_captcha", "löse das rätsel", "solve this puzzle",
        )
    ):
        return "captcha"
    otp_markers = (
        "auth-mfa", "auth-mfa-otpcode", "auth-mfa-otp", "otpcode",
        "verification-code", "verification code", "verification required",
        "bestätigungscode", "sicherheitscode", "einmalpasswort",
        "einmalcode", "einmal-k code", "one-time password", "one time password",
        "two-step verification", "2-step verification",
        "2-schritt-verifizierung", "zweistufige verifizierung",
        "transactionapproval", "verify your identity", "confirm your identity",
    )
    if any(marker in value for marker in otp_markers):
        return "otp_required"
    # Amazon has several regional MFA templates that expose only an input
    # field and no stable text marker. Treat a verification/code field on an
    # authentication page as an OTP challenge, but do not classify normal
    # order pages as MFA.
    if "ap/signin" in value or "auth-workflow" in value:
        if re.search(
            r'<(?:input|form)[^>]+(?:name|id)=["\'][^"\']*'
            r'(?:otp|verification|security.?code|auth-mfa|transactionapproval)',
            value,
            re.I,
        ):
            return "otp_required"
    # Amazon's order page uses this marker when the session has been
    # redirected into the authentication workflow. It is not necessarily
    # accompanied by the classic /ap/signin form.
    if "auth-workflow" in value or ("ap/signin" in value and "order-card" not in value):
        return "login_required"
    if re.search(
        r'<(?:form|input)[^>]+(?:action=["\'][^"\']*/ap/signin|'
        r'id=["\'](?:ap_signin|sign-in|signin)[^"\']*|'
        r'name=["\'](?:password|email|sign-in)[^"\']*)',
        value,
        re.I,
    ):
        return "login_required"
    return None
