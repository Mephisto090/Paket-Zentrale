"""Amazon order and shipment HTML normalization."""

from __future__ import annotations

import re
from html import unescape
from typing import Any
from urllib.parse import urlsplit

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
    state = detect_auth_state(html)
    if state == "captcha":
        return "CAPTCHA"
    if state == "otp_required":
        value = html.casefold()
        if "auth-mfa" in value or "otpcode" in value:
            return "authenticator/TOTP code"
        return "verification code"
    if state == "otp_device_select":
        return "verification device selection"
    if state == "login_required":
        return "Amazon sign-in"
    return "Amazon verification"


def _is_device_select(value: str, url: str | None) -> bool:
    """Geräteauswahl vor dem OTP (Authenticator vs. SMS)."""
    if "auth-select-device-form" in value or "otpdevicecontext" in value:
        return True
    return bool(
        url
        and urlsplit(url).path.rstrip("/").endswith("/ap/mfa/new-otp")
        and "otpcode" not in value
    )


def detect_auth_state(html: str, url: str | None = None) -> str | None:
    """Classify Amazon auth pages without treating normal order pages as login pages."""
    value = html.casefold()
    # (1) Eindeutiger Erfolgsmarker hat Vorrang vor allem anderen.
    if "js-yo-main-content" in value:
        return None
    if _is_device_select(value, url):
        return "otp_device_select"
    # (2) CAPTCHA nur bei spezifischen Markern bzw. Rätseltexten.
    if any(
        marker in value
        for marker in (
            "captcha-placeholder", "validatecaptcha", "cvf_captcha",
            "captcha image", "löse das rätsel", "solve this puzzle",
        )
    ):
        return "captcha"
    # (3) Verifizierung: strukturelle Marker (Formular/Eingabe), danach
    # eindeutige Verifizierungsbegriffe.
    if re.search(
        r'<(?:input|form|div)[^>]+(?:name|id|class|action)=["\'][^"\']*'
        r'(?:auth-mfa|otpcode|/ap/cvf|cvf-)',
        value,
        re.I,
    ):
        return "otp_required"
    if any(
        marker in value
        for marker in (
            "one-time password", "one time password", "einmalpasswort",
            "bestätigungscode", "sicherheitscode", "einmalcode",
            "two-step verification", "2-step verification",
            "2-schritt-verifizierung", "zweistufige verifizierung",
        )
    ):
        return "otp_required"
    if "ap/signin" in value or "auth-workflow" in value:
        if re.search(
            r'<(?:input|form)[^>]+(?:name|id)=["\'][^"\']*'
            r'(?:otp|verification|security.?code|transactionapproval)',
            value,
            re.I,
        ):
            return "otp_required"
    # (4) Anmeldung: auth-workflow oder Anmeldeformular.
    if "auth-workflow" in value:
        return "login_required"
    if re.search(
        r'<(?:form|input)[^>]+(?:action=["\'][^"\']*/ap/signin|'
        r'(?:id|name)=["\'](?:signin|ap_signin|sign-in)[^"\']*|'
        r'name=["\'](?:password|email|sign-in)[^"\']*)',
        value,
        re.I,
    ):
        return "login_required"
    return None
