"""Amazon order and shipment HTML normalization."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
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

_ORDER_NUMBER = r"[0-9]{3}-[0-9]{7}-[0-9]{7}"
# Karten-Kontext 1: Attribute (data-order-id, orderID, order-id, ...).
# Karten-Kontext 2: Text nach "Bestellnr."/"Bestellnummer"/"Order #" (Label und
# Nummer dürfen in getrennten Tags stehen).
_ORDER_ID = re.compile(
    r"(?:orderID|orderId|order-id|order_id)\s*=\s*[\"']?([0-9-]{8,})"
    r"|(?:Bestellnummer|Bestellnr\.?|Order\s*(?:#|no\.?|number))(?:\s|<[^>]*>|[:#.])*"
    rf"({_ORDER_NUMBER})(?![0-9])",
    re.I,
)
_CARD_MARKER = re.compile(r"order-card|order-card-container|bestellung", re.I)
_STRIP_BLOCKS = re.compile(
    r"<!--.*?-->|<(script|style|nav|footer)\b.*?</\1\s*>", re.I | re.S
)
_TRACKING_VALUE = r"(?:TBA[0-9A-Z]{8,}|[0-9]{10,30})"
_TRACKING_CONTEXTS = (
    re.compile(rf"data-tracking-number\s*=\s*[\"']({_TRACKING_VALUE})[\"']", re.I),
    re.compile(rf"(?:trackingId|tracking_id|trackingNumber)=({_TRACKING_VALUE})(?![0-9A-Z])", re.I),
    re.compile(
        r"(?:Sendungsnummer|Sendungsverfolgungsnummer|Tracking(?:[- ]?(?:ID|number|nummer))?)"
        rf"(?:\s|<[^>]*>|[:#])*({_TRACKING_VALUE})(?![0-9A-Z])",
        re.I,
    ),
    re.compile(r"(?<![0-9A-Za-z])(TBA[0-9A-Z]{8,})(?![0-9A-Za-z])"),
)
_TITLE_ATTR = re.compile(r"data-(?:item-)?title\s*=\s*[\"']([^\"']*)[\"']", re.I)
_PRODUCT_LINK = re.compile(
    r"<a\b[^>]*href\s*=\s*[\"'][^\"']*(?:/dp/|/gp/product/)[^\"']*[\"'][^>]*>(.*?)</a\s*>",
    re.I | re.S,
)
_STATUS_ATTR = re.compile(r"data-status\s*=\s*[\"']([^\"']*)[\"']", re.I)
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


def _split_order_cards(html: str) -> list[tuple[str, str]]:
    """Zerlegt eine Bestellseite in Karten-Segmente ``(Bestellnummer, HTML)``.

    Skripte, Styles, Kommentare, Navigation und Fußzeile werden zuvor entfernt.
    Ein Segment beginnt am ersten Auftreten einer Bestellnummer in einem
    Karten-Kontext und reicht bis zum Beginn des nächsten Segments. Ohne
    Bestellnummern dienen Kartenmarker als Segmentgrenzen (Ersatz-IDs
    ``html-<n>``). Wird auch von der Diagnose wiederverwendet.
    """
    cleaned = _STRIP_BLOCKS.sub(" ", html)
    starts: dict[str, int] = {}
    for match in _ORDER_ID.finditer(cleaned):
        value = next((group for group in match.groups() if group), None)
        if value and value not in starts:
            starts[value] = match.start()
    if not starts:
        starts = {
            f"html-{index}": match.start()
            for index, match in enumerate(_CARD_MARKER.finditer(cleaned), 1)
        }
    positions: list[tuple[str, int]] = []
    for order_id, pos in starts.items():
        # Segment am Anfang des umgebenden Tags beginnen, falls der Treffer in einem Tag liegt.
        tag_start = cleaned.rfind("<", 0, pos)
        if tag_start != -1 and ">" not in cleaned[tag_start:pos]:
            pos = tag_start
        positions.append((order_id, pos))
    bounds = sorted(pos for _, pos in positions)
    segments = []
    for order_id, pos in positions:
        later = [b for b in bounds if b > pos]
        end = later[0] if later else len(cleaned)
        segments.append((order_id, cleaned[pos:end]))
    return segments


def _segment_status(segment: str) -> tuple[str, str]:
    values = [_clean(segment)] + [_clean(v) for v in _STATUS_ATTR.findall(segment)]
    status, text = normalize_status(" ".join(v for v in values if v))
    return status, ("Unknown" if status == STATUS_UNKNOWN else text)


def _describe(segment: str) -> tuple[str | None, str]:
    """Titel mit Quelle (``attr|link|none``)."""
    for match in _TITLE_ATTR.finditer(segment):
        if value := _clean(match.group(1)):
            return value, "attr"
    for match in _PRODUCT_LINK.finditer(segment):
        if value := _clean(match.group(1)):
            return value, "link"
    return None, "none"


_TRACKING_SOURCES = ("attr", "param", "label", "tba")


def _track(segment: str) -> tuple[str | None, str]:
    """Sendungsnummer mit Quelle (``attr|param|label|tba|none``)."""
    for pattern, source in zip(_TRACKING_CONTEXTS, _TRACKING_SOURCES):
        if match := pattern.search(segment):
            return match.group(1), source
    return None, "none"


def _segment_description(segment: str) -> str | None:
    return _describe(segment)[0]


def _segment_tracking(segment: str) -> str | None:
    return _track(segment)[0]

_MONTH_ALT = (
    r"jan(?:uar)?|feb(?:ruar)?|m[äa]r(?:z|ch)?|apr(?:il)?|mai|may|jun[ie]?|jul[iy]?"
    r"|aug(?:ust)?|sep(?:t(?:ember)?)?|okt(?:ober)?|oct(?:ober)?|nov(?:ember)?"
    r"|dez(?:ember)?|dec(?:ember)?"
)
_MONTH_NUMBER = {
    "jan": 1, "feb": 2, "mär": 3, "mar": 3, "apr": 4, "mai": 5, "may": 5,
    "jun": 6, "jul": 7, "aug": 8, "sep": 9, "okt": 10, "oct": 10, "nov": 11,
    "dez": 12, "dec": 12,
}
_DELIVERY_KEYWORD = re.compile(
    r"(?:Zustellung|Zustelltermin|Zustelldatum|Lieferung|Liefertermin|Lieferdatum"
    r"|Ankunft|voraussichtlich|(?:Expected\s+)?Delivery|Arriving|Arrives|Expected)",
    re.I,
)
# Erste Tagesangabe nach dem Stichwort: relatives Wort, "14. Mai", "May 14",
# "14.05." bzw. "14.05.2025".
_DAY_EXPR = re.compile(
    r"(?<![0-9A-Za-zäöü])(?P<rel>heute|morgen|today|tomorrow)(?![0-9A-Za-zäöü])"
    rf"|(?P<d1>\d{{1,2}})\.\s*(?P<m1>{_MONTH_ALT})(?![A-Za-zäöü])\.?(?:\s+(?P<y1>20\d{{2}}))?"
    rf"|(?<![0-9A-Za-z])(?P<m2>{_MONTH_ALT})(?![A-Za-zäöü])\.?\s+(?P<d2>\d{{1,2}})(?![0-9:])"
    r"(?:st|nd|rd|th)?(?:,?\s+(?P<y2>20\d{2}))?"
    r"|(?P<d3>\d{1,2})\.(?P<n3>\d{1,2})\.(?P<y3>20\d{2})?(?![0-9])",
    re.I,
)
_RANGE_BEFORE = re.compile(r"\b(?:zwischen|between|bis|until|by|to)\b|[–—]|\d\.?\s*-\s*$", re.I)
_RANGE_AFTER = re.compile(r"^\s*(?:[-–—]|bis\b|to\b|und\b|and\b|or\b|oder\b)", re.I)
_DELIVERY_ISO_ATTR = re.compile(
    r"data-[a-z-]*deliver[a-z-]*\s*=\s*[\"'](\d{4})-(\d{2})-(\d{2})(?:[T ][^\"']*)?[\"']",
    re.I,
)


def _resolve_day(month: int, day: int, year: int | None, today: datetime) -> datetime | None:
    """Datum bilden. Ohne Jahr: nächstliegendes Datum, höchstens ~6 Monate zurück."""
    years = [year] if year else [today.year - 1, today.year, today.year + 1]
    floor = today - timedelta(days=183)
    found: list[datetime] = []
    for candidate_year in years:
        try:
            value = datetime(candidate_year, month, day)
        except ValueError:
            continue
        if year or value >= floor:
            found.append(value)
    return min(found) if found else None


def _delivery_day_ex(text: str, today: datetime) -> tuple[datetime | None, str]:
    """Liefertag mit Quelle ermitteln.

    Quelle: ``iso_attr|keyword_relative|keyword_date|range_ambiguous|delivered_skip|none``.
    Erkennt ISO-Datum in ``data-*deliver*``-Attributen sowie nach einem
    Liefer-Stichwort „heute“/„morgen“ (today/tomorrow), „14. Mai“, „May 14“
    und „14.05.“. Zeiträume („zwischen … und …“, „bis“, „14.–16. Mai“) und
    zugestellte Karten liefern ``None``. Ergebnis ist ein naives ``datetime``
    um 00:00. ``today`` wird nur über sein Datum ausgewertet.
    """
    if _segment_status(text)[0] == STATUS_DELIVERED:
        return None, "delivered_skip"
    today = datetime(today.year, today.month, today.day)
    if match := _DELIVERY_ISO_ATTR.search(text):
        try:
            value = datetime(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            return None, "none"
        return value, "iso_attr"
    plain = _clean(text)
    for keyword in _DELIVERY_KEYWORD.finditer(plain):
        window = plain[keyword.end() : keyword.end() + 70]
        day = _DAY_EXPR.search(window)
        if not day:
            continue
        if _RANGE_BEFORE.search(window[: day.start()]) or _RANGE_AFTER.match(
            window[day.end() :]
        ):
            return None, "range_ambiguous"
        if day.group("rel"):
            offset = 0 if day.group("rel").casefold() in ("heute", "today") else 1
            return today + timedelta(days=offset), "keyword_relative"
        if day.group("d1"):
            value = _resolve_day(
                _MONTH_NUMBER[day.group("m1")[:3].casefold()],
                int(day.group("d1")),
                int(day.group("y1")) if day.group("y1") else None,
                today,
            )
        elif day.group("m2"):
            value = _resolve_day(
                _MONTH_NUMBER[day.group("m2")[:3].casefold()],
                int(day.group("d2")),
                int(day.group("y2")) if day.group("y2") else None,
                today,
            )
        else:
            value = _resolve_day(
                int(day.group("n3")),
                int(day.group("d3")),
                int(day.group("y3")) if day.group("y3") else None,
                today,
            )
        return value, "keyword_date" if value else "none"
    return None, "none"


def _delivery_day(text: str, today: datetime) -> datetime | None:
    return _delivery_day_ex(text, today)[0]


_TIME = r"(?<![0-9:])(?:[01]?[0-9]|2[0-3]):[0-5][0-9](?![0-9])"
_TIME_WINDOW = re.compile(
    rf"(?P<pre>zwischen|between)?\s*(?P<t1>{_TIME})(?:\s*Uhr)?\s*"
    rf"(?:[-–—]|bis|und|and|to)\s*(?P<t2>{_TIME})",
    re.I,
)
_DATE_RANGE = re.compile(
    rf"(?<![0-9])(?P<d1>\d{{1,2}})\.?\s*(?:[-–—]|bis)\s*(?P<d2>\d{{1,2}})\.\s*"
    rf"(?P<m>{_MONTH_ALT})(?![A-Za-zäöü])",
    re.I,
)


def _hhmm(value: str) -> str:
    hour, minute = value.split(":")
    return f"{int(hour):02d}:{minute}"


def _delivery_window(text: str) -> tuple[str | None, str]:
    """Zustellfenster aus Kartentext, nur für nicht zugestellte Karten.

    Liefert ``("HH:MM-HH:MM", "time_window")`` für ein eindeutiges
    24-Stunden-Fenster, ``("14.-16. Mai", "date_range")`` für einen
    Datumszeitraum nach einem Liefer-Stichwort, sonst ``(None, "none")``.
    Einzelne Zeiten („bis 14:00“) und ungültige Fenster ergeben ``None``.
    """
    if _segment_status(text)[0] == STATUS_DELIVERED:
        return None, "none"
    plain = _clean(text)
    for match in _TIME_WINDOW.finditer(plain):
        start, end = _hhmm(match.group("t1")), _hhmm(match.group("t2"))
        if start >= end:
            continue
        context = plain[max(0, match.start() - 70) : match.start()]
        if match.group("pre") or _DELIVERY_KEYWORD.search(context):
            return f"{start}-{end}", "time_window"
    for keyword in _DELIVERY_KEYWORD.finditer(plain):
        window = plain[keyword.end() : keyword.end() + 70]
        match = _DATE_RANGE.search(window)
        if match and 1 <= int(match.group("d1")) < int(match.group("d2")) <= 31:
            return (
                f"{int(match.group('d1'))}.-{int(match.group('d2'))}. {match.group('m')}",
                "date_range",
            )
    return None, "none"

def parse_orders(html: str, store: str, account: str | None = None) -> list[Parcel]:
    """Parse only order/shipment metadata per order card; never retain raw HTML."""
    result: list[Parcel] = []
    today = datetime.now()
    for order_id, segment in _split_order_cards(html):
        status, status_text = _segment_status(segment)
        result.append(
            Parcel(
                provider="amazon",
                provider_id=f"{store}:{order_id}",
                tracking_number=_segment_tracking(segment),
                order_number=order_id,
                description=_segment_description(segment),
                status=status,
                status_text=status_text,
                estimated_delivery=_delivery_day(segment, today),
                delivery_window=_delivery_window(segment)[0],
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
