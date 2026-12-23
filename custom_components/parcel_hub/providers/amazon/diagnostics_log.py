"""Logging, masking and structural summaries for the Amazon app login.

Every log line of the Amazon provider goes through this module. A fixed event
catalog (``EVENTS``) defines step numbers and a whitelist of fields with value
types. Lines are built as logfmt and pass ``finalize_line`` as a last
safeguard: registered secrets (>= 4 characters), e-mail addresses and digit
runs of three or more digits never reach the logger.

Exceptions are logged as type name only (never ``str(err)`` or ``exc_info``),
because aiohttp error texts contain the URL including the query.
"""

from __future__ import annotations

import http as _http
import json
import logging
import re
import secrets as _secrets
import string
import time
from datetime import datetime
from collections import Counter, deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlsplit

from .auth import _FormParser, _page_info
from .parser import (
    _DELIVERY_ISO_ATTR,
    _DELIVERY_KEYWORD,
    _clean,
    _delivery_day_ex,
    _count_digital_cards,
    _delivered_date,
    _delivery_window,
    _describe,
    _product_links,
    _segment_status,
    _split_order_cards,
    _status_blocks,
    _tidy_title,
    _track,
    _STRIP_BLOCKS,
    detect_auth_state,
)

LOGGER = logging.getLogger("custom_components.parcel_hub.providers.amazon")

# Unknown fields are dropped in production. Tests set this to True so that an
# unknown or ill-typed field raises ``ValueError`` instead.
STRICT_FIELDS = False

HISTORY_SIZE = 50
MIN_SECRET_LENGTH = 4

_PLACEHOLDER_SECRET = "[redacted]"
_PLACEHOLDER_EMAIL = "[email]"
_PLACEHOLDER_DIGITS = "#"

_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_EMAIL_LOOSE_RE = re.compile(r"\S+@\S+")
_DIGITS_RE = re.compile(r"\d{3,}")
_PLACEHOLDER_SPLIT_RE = re.compile(r"(\[redacted\]|\[email\])")
_TOKEN_BAD_RE = re.compile(r"[^\w.\-:/+\[\]#]")

_MAX_TEXT = 120
_MAX_TOKEN = 60
_MAX_LONG_TEXT = 900
_MAX_NAMES = 40
_MAX_PATH = 80


# ---------------------------------------------------------------------------
# Number formats without digit runs of three or more digits ("Ziffernarmes Format")
# ---------------------------------------------------------------------------


def fmt_status(code: int) -> str:
    """Return the HTTP reason phrase with letters and ``_`` only."""
    try:
        phrase = _http.HTTPStatus(int(code)).phrase
    except (ValueError, TypeError):
        return "Unknown"
    cleaned = re.sub(r"[^A-Za-z]+", "_", phrase).strip("_")
    return cleaned or "Unknown"


def fmt_status_class(code: int | None) -> str:
    """Return ``1xx`` to ``5xx`` for a status code, ``-`` otherwise."""
    try:
        value = int(code) if code is not None else 0
    except (ValueError, TypeError):
        return "-"
    if 100 <= value <= 599:
        return f"{value // 100}xx"
    return "-"


def fmt_seconds(value: float) -> str:
    """Seconds with one decimal and suffix ``s``; from 100 s ``>99s``."""
    try:
        number = float(value)
    except (ValueError, TypeError):
        return "0.0s"
    if number != number or number < 0:  # NaN or negative
        return "0.0s"
    rounded = round(number, 1)
    if rounded >= 100:
        return ">99s"
    return f"{rounded:.1f}s"


def fmt_size(num_bytes: int) -> str:
    """Byte length: ``48B`` below 100, else ``4.8e4B``; huge values ``>9.9e9B``."""
    number = max(0, int(num_bytes))
    if number < 100:
        return f"{number}B"
    exponent = len(str(number)) - 1
    divisor = 10**exponent
    mantissa10 = (number * 10 + divisor // 2) // divisor  # tenths, half up
    if mantissa10 >= 100:
        mantissa10 = 10
        exponent += 1
    if exponent > 9:
        return ">9.9e9B"
    return f"{mantissa10 // 10}.{mantissa10 % 10}e{exponent}B"


def fmt_count(n: int) -> str:
    """Counter from 0 to 99, above that ``99+``."""
    number = max(0, int(n))
    return "99+" if number > 99 else str(number)


# ---------------------------------------------------------------------------
# Masking
# ---------------------------------------------------------------------------


def _clean_secrets(secrets: Iterable[str]) -> list[str]:
    cleaned = {s for s in secrets if isinstance(s, str) and len(s) >= MIN_SECRET_LENGTH}
    return sorted(cleaned, key=len, reverse=True)


def mask_text(text: str, secrets: Iterable[str] = ()) -> str:
    """Mask secrets, e-mail addresses and digit runs (fixed order, idempotent)."""
    text = str(text)
    ordered = _clean_secrets(secrets)
    if ordered:
        pattern = re.compile("|".join(re.escape(s) for s in ordered))
        # Existing placeholders are skipped so that a second pass changes nothing.
        parts = _PLACEHOLDER_SPLIT_RE.split(text)
        for index in range(0, len(parts), 2):
            parts[index] = pattern.sub(_PLACEHOLDER_SECRET, parts[index])
        text = "".join(parts)
    text = _EMAIL_RE.sub(_PLACEHOLDER_EMAIL, text)
    text = _EMAIL_LOOSE_RE.sub(_PLACEHOLDER_EMAIL, text)
    return _DIGITS_RE.sub(_PLACEHOLDER_DIGITS, text)


def finalize_line(line: str, secrets: Iterable[str] = ()) -> str:
    """Last safeguard for a complete log line (same fixed order as ``mask_text``)."""
    return mask_text(line, secrets)


@dataclass(frozen=True, slots=True)
class SafeUrl:
    host: str
    path: str
    query_keys: tuple[str, ...]


def safe_url(url: str, secrets: Iterable[str] = ()) -> SafeUrl:
    """Host, path and sorted query keys. Never query values, userinfo or fragment."""
    try:
        parts = urlsplit(str(url).strip())
        host = parts.hostname or ""
        keys = sorted({key for key, _value in parse_qsl(parts.query, keep_blank_values=True)})
        path = parts.path
    except ValueError:
        return SafeUrl("-", "-", ())
    secrets = tuple(secrets)
    return SafeUrl(
        host=mask_text(host, secrets)[:_MAX_PATH] or "-",
        path=mask_text(path, secrets)[:_MAX_PATH] or "/",
        query_keys=tuple(mask_text(key, secrets)[:_MAX_TOKEN] for key in keys),
    )


def exc_name(err: BaseException | type | str) -> str:
    """Name of the exception type only; never the message."""
    if isinstance(err, str):
        return err
    if isinstance(err, type):
        return err.__name__
    return type(err).__name__


_CID_USED: deque[str] = deque(maxlen=2000)


def new_correlation_id() -> str:
    """Eight lowercase letters, no digits, no account data, unique per process run."""
    while True:
        cid = "".join(_secrets.choice(string.ascii_lowercase) for _ in range(8))
        if cid not in _CID_USED:
            _CID_USED.append(cid)
            return cid


# ---------------------------------------------------------------------------
# Structural summaries
# ---------------------------------------------------------------------------

_MAX_FORM_FIELDS = 30
_MAX_FORM_IDS = 10
_MAX_JSON_KEYS = 30
_MAX_JSON_DEPTH = 4


def _m(value: object, secrets: Sequence[str], limit: int = _MAX_TEXT) -> str:
    return mask_text(re.sub(r"\s+", " ", str(value)).strip(), secrets)[:limit]


def summarize_html(html: str, secrets: Iterable[str] = ()) -> dict[str, object]:
    """Structure of an HTML page without values (requirement 17.5)."""
    secret_list = tuple(secrets)
    html = html if isinstance(html, str) else str(html)
    title = ""
    match = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    if match:
        title = _m(match.group(1), secret_list, 80)
    form_ids: list[str] = []
    form_fields: list[str] = []
    try:
        forms = _FormParser.parse(html)
    except Exception:  # noqa: BLE001 - diagnostics must never break the flow
        forms = []
    for form in forms:
        if form.id and len(form_ids) < _MAX_FORM_IDS:
            form_ids.append(_m(form.id, secret_list, _MAX_TOKEN))
        for name in form.inputs:
            token = _m(name, secret_list, _MAX_TOKEN)
            if token not in form_fields and len(form_fields) < _MAX_FORM_FIELDS:
                form_fields.append(token)
    info = _page_info(html)
    return {
        "title": title,
        "form_ids": form_ids,
        "form_fields": form_fields,
        "messages": [_m(item, secret_list) for item in info.get("messages", [])],
        "auth_ids": [_m(item, secret_list, _MAX_TOKEN) for item in info.get("auth_ids", [])],
        "noscript": bool(info.get("noscript")),
        "scripts": fmt_count(int(info.get("scripts", 0) or 0)),
    }


def _json_structure(value: object, secrets: Sequence[str], depth: int) -> object:
    if isinstance(value, Mapping):
        if depth >= _MAX_JSON_DEPTH:
            return "{...}"
        result: dict[str, object] = {}
        for key in list(value)[:_MAX_JSON_KEYS]:
            result[_m(key, secrets, _MAX_TOKEN)] = _json_structure(value[key], secrets, depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        if not value:
            return []
        if depth >= _MAX_JSON_DEPTH:
            return ["..."]
        return [_json_structure(value[0], secrets, depth + 1)]
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    return "str"


def summarize_json(data: object, secrets: Iterable[str] = ()) -> dict[str, object]:
    """Key structure without values plus masked ``error``/``error_description``."""
    secret_list = tuple(secrets)
    if isinstance(data, (str, bytes, bytearray)):
        try:
            data = json.loads(data)
        except (ValueError, TypeError):
            return {"keys": "invalid_json"}
    summary: dict[str, object] = {"keys": _json_structure(data, secret_list, 0)}
    if isinstance(data, Mapping):
        sources = [data]
        nested = data.get("response")
        if isinstance(nested, Mapping):
            sources.append(nested)
        for name in ("error", "error_description"):
            for source in sources:
                value = source.get(name)
                if isinstance(value, str):
                    summary[name] = _m(value, secret_list)
                    break
    return summary


_MAX_CARDS = 10
_MAX_CLASSES = 8

# Fixed status vocabulary (same keywords as ``normalize_status``). Only these
# canonical labels are ever output, never the text of the page.
_STATUS_VOCAB: tuple[tuple[str, str], ...] = (
    ("delivered", "delivered"), ("zugestellt", "delivered"),
    ("out for delivery", "out_for_delivery"), ("in zustellung", "out_for_delivery"),
    ("wird heute", "out_for_delivery"),
    ("return", "returning"), ("retoure", "returning"), ("rücksend", "returning"),
    ("problem", "problem"), ("delay", "problem"), ("verzög", "problem"),
    ("shipped", "in_transit"), ("versandt", "in_transit"), ("unterwegs", "in_transit"),
    ("transit", "in_transit"),
    ("preparing", "preparing"), ("vorbereitet", "preparing"), ("dispatching", "preparing"),
    ("ordered", "ordered"), ("bestellt", "ordered"),
)
_VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
    "source", "track", "wbr",
})


def _status_markers(text: str) -> list[str]:
    value = text.casefold()
    found: list[str] = []
    for keyword, label in _STATUS_VOCAB:
        if keyword in value and label not in found:
            found.append(label)
    return found


def _is_status_or_delivery_text(text: str) -> bool:
    return bool(_status_markers(text) or _DELIVERY_KEYWORD.search(text))


class _CardStructure(HTMLParser):
    """Collects root tag/id/class, element count and classes of status/delivery text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root: tuple[str, str, str] | None = None
        self.children = 0
        self.text_classes: list[str] = []
        self.class_counter: Counter[str] = Counter()
        self.img_alt_count = 0
        self._stack: list[str] = []

    def _note(self, tag: str, values: dict[str, str | None]) -> None:
        for token in (values.get("class") or "").split():
            self.class_counter[token] += 1
        if tag == "img" and (values.get("alt") or "").strip():
            self.img_alt_count += 1

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        self._note(tag, values)
        ident = values.get("id") or ""
        classes = values.get("class") or ""
        if self.root is None:
            self.root = (tag, ident, classes)
        elif ident or classes:
            self.children += 1
        if tag not in _VOID_TAGS:
            self._stack.append(classes)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        self._note(tag, values)
        if self.root is None:
            self.root = (tag, values.get("id") or "", values.get("class") or "")
        elif values.get("id") or values.get("class"):
            self.children += 1

    def handle_endtag(self, tag: str) -> None:
        if tag not in _VOID_TAGS and self._stack:
            self._stack.pop()

    def handle_data(self, data: str) -> None:
        if self._stack and self._stack[-1] and _is_status_or_delivery_text(data):
            if self._stack[-1] not in self.text_classes:
                self.text_classes.append(self._stack[-1])


def _class_tokens(value: str, secrets: Sequence[str]) -> list[str]:
    tokens: list[str] = []
    for part in value.split()[:_MAX_CLASSES]:
        token = _m(part, secrets, _MAX_TOKEN)
        if token:
            tokens.append(token)
    return tokens


def _safe_source(func: Any) -> str:
    """Run a parser helper; diagnostics must never break the flow."""
    try:
        return str(func())
    except Exception:  # noqa: BLE001
        return "none"


_MAX_PATTERNS = 5
_MAX_BLOCKS = 5
# Path segments that may appear unchanged in a link pattern. Everything else
# (ASINs, IDs, unknown words) becomes ``*``.
_PATH_ALLOWED = frozenset({
    "dp", "gp", "product", "aw", "d", "-", "slredirect", "your-orders", "order-details",
    "order-history", "css", "ship-track", "progress-tracker", "buy-again",
    "product-reviews", "returns", "help", "package", "track",
})
_MAX_CLASS_COUNTS = 10
_LANG_SEGMENT_RE = re.compile(r"[a-z]{2}\Z")
_STATUS_LABELS = frozenset({
    "delivered", "out_for_delivery", "returning", "problem", "in_transit",
    "preparing", "ordered", "unknown",
})


def _path_pattern(path: str) -> str:
    """Path without IDs and query, e.g. ``/dp/*``."""
    parts: list[str] = []
    for segment in path.split("/"):
        if not segment:
            continue
        key = segment.casefold()
        if key in _PATH_ALLOWED or _LANG_SEGMENT_RE.match(key):
            parts.append(key)
        else:
            parts.append("*")
    return "/" + "/".join(parts) if parts else "/"


def _link_summary(segment: str, secrets: Sequence[str]) -> dict[str, object]:
    """Counts and masked path patterns of the product links of a card."""
    try:
        links = _product_links(segment)
    except Exception:  # noqa: BLE001 - diagnostics must never break the flow
        links = []
    with_text = [link for link in links if _tidy_title(link.text)]
    attr_only = [
        link for link in links
        if not _tidy_title(link.text)
        and _tidy_title(link.title_attr or link.aria_label or link.img_alt)
    ]
    patterns: list[str] = []
    for link in links:
        pattern = _m(_path_pattern(link.href_path), secrets, _MAX_PATH)
        if pattern not in patterns and len(patterns) < _MAX_PATTERNS:
            patterns.append(pattern)
    return {
        "product_links": fmt_count(len(links)),
        "product_links_text": fmt_count(len(with_text)),
        "product_links_attr_only": fmt_count(len(attr_only)),
        "link_patterns": patterns,
    }


def _block_markers(segment: str) -> list[str]:
    """Status markers per shipment block from the fixed vocabulary."""
    try:
        blocks = _status_blocks(segment)
    except Exception:  # noqa: BLE001
        return []
    return [block.status for block in blocks[:_MAX_BLOCKS] if block.status in _STATUS_LABELS]


def _card_summary(segment: str, secrets: Sequence[str]) -> dict[str, object]:
    parser = _CardStructure()
    try:
        parser.feed(segment)
        parser.close()
    except Exception:  # noqa: BLE001 - diagnostics must never break the flow
        pass
    tag, ident, classes = parser.root or ("-", "", "")
    plain = _clean(segment)
    text_classes: list[str] = []
    for value in parser.text_classes[:_MAX_CLASSES]:
        text_classes.append(" ".join(_class_tokens(value, secrets)))
    # Sources are fixed tokens from the parser (never values of the page).
    title_source = _safe_source(lambda: _describe(segment)[1])
    tracking_source = _safe_source(lambda: _track(segment)[1])
    delivery_source = _safe_source(lambda: _delivery_day_ex(segment, datetime.now())[1])
    window_source = _safe_source(lambda: _delivery_window(segment)[1])
    status_marker = _safe_source(lambda: _segment_status(segment)[0])
    status_time_source = _safe_source(lambda: _delivered_date(segment, datetime.now())[1])
    ranked = sorted(parser.class_counter.items(), key=lambda kv: (-kv[1], kv[0]))
    class_counts = [
        f"{_m(name, secrets, _MAX_TOKEN)}:{fmt_count(count)}"
        for name, count in ranked[:_MAX_CLASS_COUNTS]
    ]
    return {
        **_link_summary(segment, secrets),
        "class_counts": class_counts,
        "img_alt_count": fmt_count(parser.img_alt_count),
        "blocks": _block_markers(segment),
        "status_time_source": _m(status_time_source, secrets, _MAX_TOKEN),
        "title_source": _m(title_source, secrets, _MAX_TOKEN),
        "tracking_source": _m(tracking_source, secrets, _MAX_TOKEN),
        "delivery_source": _m(delivery_source, secrets, _MAX_TOKEN),
        "window_source": _m(window_source, secrets, _MAX_TOKEN),
        "status_marker": _m(status_marker, secrets, _MAX_TOKEN),
        "tag": _m(tag, secrets, _MAX_TOKEN) or "-",
        "id": _m(ident, secrets, _MAX_TOKEN),
        "classes": _class_tokens(classes, secrets),
        "markers": _status_markers(plain),
        "has_title": title_source != "none",
        "has_tracking": tracking_source != "none",
        "has_delivery_text": bool(
            _DELIVERY_KEYWORD.search(plain) or _DELIVERY_ISO_ATTR.search(segment)
        ),
        "children": fmt_count(parser.children),
        "text_classes": text_classes,
    }


def summarize_order_cards(html: str, secrets: Iterable[str] = ()) -> dict[str, object]:
    """Structure of the order cards of an order page without any values.

    Uses the segmentation of the parser. Per card (at most 10) only tag, ``id``
    and classes of the root, markers from the fixed status vocabulary, booleans
    and the classes of elements carrying status or delivery text are output.
    Never titles, names, addresses, other attribute values or free text. All
    strings pass ``mask_text``.
    """
    secret_list = tuple(secrets)
    html = html if isinstance(html, str) else str(html)
    try:
        segments = _split_order_cards(html)
    except Exception:  # noqa: BLE001 - diagnostics must never break the flow
        segments = []
    cards = [_card_summary(segment, secret_list) for _order_id, segment in segments[:_MAX_CARDS]]
    try:
        digital = _count_digital_cards(html)
    except Exception:  # noqa: BLE001
        digital = 0
    return {
        "cards": len(segments),
        "shown": len(cards),
        "digital_skipped": fmt_count(digital),
        "items": cards,
    }


# ---------------------------------------------------------------------------
# Tracking page structure (presence flags and allowlisted names only)
# ---------------------------------------------------------------------------

_SCRIPT_KEY_ALLOWLIST = (
    "stops", "stopsAway", "stopCount", "remainingStops", "stopsRemaining",
    "deliveryStops", "numberOfStops",
)
_XHR_ALLOWLIST = ("progress-tracker", "ship-track", "shiptrack", "tracking-events", "api")
_MAX_TRACKING_CHARS = 1_000_000
_STOPS_WORD = r"(?:Stopps?|stops?\s+away)"
_STOPS_TEXT_RE = re.compile(r"\bStopps?\b|\bstops?\s+away\b", re.I)
_STOPS_NUMBER_RES = (
    re.compile(rf"\b\d{{1,3}}\s+{_STOPS_WORD}\b", re.I),
    re.compile(rf"\b(?:Noch|Nur|only)\s+\d{{1,3}}\s+(?:Stopps?|stops?)\b", re.I),
    re.compile(rf"\b{_STOPS_WORD}\s*[:\-]?\s*\d{{1,3}}\b", re.I),
)
_MAP_ATTR_RE = re.compile(r"""\b(?:class|id)\s*=\s*["'][^"']*map""", re.I)
_MAP_TEXT_RE = re.compile(r"\b(?:Karte|map)\b", re.I)
_INLINE_SCRIPT_RE = re.compile(
    r"<script\b(?![^>]*\bsrc\s*=)[^>]*>(.*?)</script\s*>", re.I | re.S
)
_AUTH_STATES = frozenset({"authenticated", "login_required", "captcha", "otp_required"})


@dataclass(frozen=True, slots=True)
class TrackingSummary:
    auth_state: str
    has_stops_text: bool
    stops_number_present: bool
    has_map_marker: bool
    script_json_keys: tuple[str, ...]
    xhr_hints: tuple[str, ...]
    class_counts: tuple[str, ...]


def tracking_url_pattern(url: str, secrets: Iterable[str] = ()) -> str:
    """Path pattern of a tracking URL (never host, query or fragment)."""
    try:
        path = urlsplit(str(url).strip()).path
    except ValueError:
        return "-"
    return _m(_path_pattern(path), tuple(secrets), _MAX_PATH) or "-"


def _auth_state_of(html: str) -> str:
    try:
        state = detect_auth_state(html)
    except Exception:  # noqa: BLE001 - diagnostics must never break the flow
        return "-"
    if state is None:
        return "authenticated"
    state = state.casefold()
    if state == "otp_device_select":
        state = "otp_required"
    return state if state in _AUTH_STATES else "-"


def summarize_tracking_page(html: str, secrets: Iterable[str] = ()) -> TrackingSummary:
    """Presence flags of a tracking page. Never values, text or script content."""
    secret_list = tuple(secrets)
    html = (html if isinstance(html, str) else str(html))[:_MAX_TRACKING_CHARS]
    visible = _clean(_STRIP_BLOCKS.sub(" ", html))
    has_stops = bool(_STOPS_TEXT_RE.search(visible))
    number = has_stops and any(rx.search(visible) for rx in _STOPS_NUMBER_RES)
    has_map = bool(_MAP_ATTR_RE.search(html) or _MAP_TEXT_RE.search(visible))
    scripts = "\n".join(_INLINE_SCRIPT_RE.findall(html))
    keys = tuple(
        name for name in _SCRIPT_KEY_ALLOWLIST
        if re.search(rf"""["']?\b{re.escape(name)}\b["']?\s*:""", scripts)
    )
    lowered = scripts.casefold()
    hints = tuple(
        name for name in _XHR_ALLOWLIST
        if ("/api/" if name == "api" else name) in lowered
    )
    parser = _CardStructure()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # noqa: BLE001
        pass
    ranked = sorted(parser.class_counter.items(), key=lambda kv: (-kv[1], kv[0]))
    class_counts = tuple(
        f"{_m(name, secret_list, _MAX_TOKEN)}:{fmt_count(count)}"
        for name, count in ranked[:_MAX_CLASS_COUNTS]
    )
    return TrackingSummary(
        auth_state=_auth_state_of(html),
        has_stops_text=has_stops,
        stops_number_present=bool(number),
        has_map_marker=has_map,
        script_json_keys=keys,
        xhr_hints=hints,
        class_counts=class_counts,
    )


# ---------------------------------------------------------------------------
# Event catalog
# ---------------------------------------------------------------------------

# Field types: "count", "bool", "token", "text", "names", "step", "summary"
# or a tuple of allowed values (enumeration).
FieldType = str | tuple[str, ...]

_COMMON_FIELDS: dict[str, FieldType] = {
    "reason": "token",
    "error_key": "token",
    "exc": "token",
    "summary": "summary",
}

_HTTP_FIELD_ORDER = (
    "method", "host", "path", "query_keys", "http", "class", "dur", "size",
    "ctype", "redirects", "set_cookies", "json_keys",
)


@dataclass(frozen=True, slots=True)
class EventSpec:
    step: int
    http: bool
    fields: Mapping[str, FieldType]
    warn: bool = True  # status=fail also writes one WARNING
    # Log level of the event line. DEBUG by default; ``amazon_order_structure``
    # uses WARNING so the user gets it without changing the logger configuration.
    level: int = logging.DEBUG


def _spec(step: int, http: bool, fields: Mapping[str, FieldType] | None = None, warn: bool = True,
          level: int = logging.DEBUG) -> EventSpec:
    merged = dict(_COMMON_FIELDS)
    merged.update(fields or {})
    return EventSpec(step, http, merged, warn, level)


# Structure of the form of a loaded sign-in page or of a failed POST: path and
# query KEYS of the action, ``name:type`` of every input (hidden included) and
# the field names of the request. Never values (requirement 17.5).
_FORM_DIAG: dict[str, FieldType] = {
    "form_path": "token", "form_query_keys": "names", "form_fields": "names",
    "req_fields": "names",
}


def _form_spec(step: int, http: bool, fields: Mapping[str, FieldType] | None = None) -> EventSpec:
    merged = dict(_FORM_DIAG)
    merged.update(fields or {})
    return _spec(step, http, merged)


_DELIVERY = ("totp", "sms", "voice", "email", "unknown")
_OUTCOME = ("continued", "still_pending", "session_lost")

EVENTS: dict[str, EventSpec] = {
    "amazon_login_start": _spec(10, False, {
        "profile": "token", "stores": "count", "has_totp": "bool",
        "flow": ("user", "reauth", "migration")}),
    "amazon_login_signin_page": _form_spec(20, True, {
        "page": "token", "forms": "names", "req_headers": "names", "start_cookies": "names",
        "language": "token", "assoc_handle": "token", "query_values": "long_text",
        "code_challenge_len": "count", "client_id_len": "count"}),
    "amazon_login_email_submit": _form_spec(30, True, {"page": "token"}),
    "amazon_login_password_submit": _form_spec(31, True, {"page": "token"}),
    "amazon_login_device_select": _form_spec(40, True, {"kind": ("totp", "sms", "voice", "unknown")}),
    "amazon_login_otp_detect": _spec(41, False, {
        "otp_kind": ("mfa", "cvf"), "method": ("auto_totp", "manual"), "delivery": _DELIVERY}),
    "amazon_login_otp_submit": _form_spec(42, True, {
        "attempt": "count", "window": ("current", "adjacent", "manual"), "page": "token"}),
    "amazon_login_cvf_start": _form_spec(43, True, {"page": "token"}),
    "amazon_login_cvf_code": _form_spec(44, True, {"page": "token"}),
    "amazon_login_approval_required": _spec(45, False, {
        "page": "token", "after_step": "step", "markers": ("alert", "form", "both")}),
    "amazon_login_approval_retry": _form_spec(46, True, {"page": "token", "outcome": _OUTCOME}),
    "amazon_login_authcode": _spec(50, False, {
        "authcode": ("present", "absent"), "source": ("location", "history")}),
    "amazon_register": _spec(60, True, {"cookies_in_response": "count", "token_keys": "names"}),
    "amazon_token_received": _spec(70, False, {
        "has_refresh": "bool", "has_access": "bool", "expires_class": "token"}),
    "amazon_token_refresh": _spec(80, True, {"rotated_refresh": "bool"}),
    "amazon_cookie_exchange": _spec(90, True, {
        "store": "token", "variant": "token", "cookie_count": "count", "cookie_names": "names"}),
    "amazon_entry_created": _spec(94, False, {"stores": "count"}, warn=False),
    "amazon_orders_fetch": _spec(95, True, {
        "store": "token", "auth_state": "token", "parcels": "count"}),
    "amazon_order_structure": _spec(96, False, {"store": "token", "cards": "count"},
                                    warn=False, level=logging.WARNING),
    "amazon_tracking_structure": _spec(97, False, {
        "store": "token",
        "card_status": ("out_for_delivery", "in_transit"),
        "tracking_url_source": ("card_href", "link", "none"),
        "url_pattern": "token",
        "http_class": ("2xx", "3xx", "4xx", "5xx", "redirect_blocked", "timeout", "error", "-"),
        "body_size": "token",
        "auth_state": ("authenticated", "login_required", "captcha", "otp_required", "-"),
        "has_stops_text": "bool",
        "stops_number_present": "bool",
        "has_map_marker": "bool",
        "script_json_keys": "names",
        "xhr_hints": "names",
        "class_counts": "names",
    }, warn=False, level=logging.WARNING),
    "amazon_deregister": _spec(98, True, {"purpose": ("remove", "cleanup", "replace")}, warn=False),
    "amazon_error_shown": _spec(99, False, {
        "from_step": "step", "http": "token", "class": "token"}),
}


# ---------------------------------------------------------------------------
# Trace
# ---------------------------------------------------------------------------

Status = Literal["ok", "fail", "info"]
_STATUSES = ("ok", "fail", "info")


@dataclass(frozen=True, slots=True)
class HistoryItem:
    event: str
    step: int
    status: Status
    at: float
    reason: str | None


@dataclass(frozen=True, slots=True)
class HttpRecord:
    """Result of one HTTP request, as reported by the caller (no bodies, no values)."""

    method: str
    url: str
    status: int | None = None
    duration: float = 0.0
    size: int | None = None
    content_type: str | None = None
    redirects: Sequence[str] = ()
    set_cookies: Sequence[str] = ()
    json_keys: Sequence[str] = ()


class LoginTrace:
    """One login attempt: correlation id, secrets, ordered history, log output."""

    def __init__(self, *, strict: bool | None = None, logger: logging.Logger | None = None) -> None:
        self.cid = new_correlation_id()
        self.history: deque[HistoryItem] = deque(maxlen=HISTORY_SIZE)
        self._secrets: set[str] = set()
        self._strict = strict
        self._logger = logger or LOGGER

    # -- secrets -------------------------------------------------------
    def register_secret(self, value: str | None) -> None:
        if isinstance(value, str) and len(value) >= MIN_SECRET_LENGTH:
            self._secrets.add(value)

    @property
    def secrets(self) -> tuple[str, ...]:
        return tuple(self._secrets)

    # -- public logging API --------------------------------------------
    def event(self, name: str, status: Status = "ok", *, record: HttpRecord | None = None,
              warn: bool = True, **fields: object) -> None:
        """Write one DEBUG line (and one WARNING if the step fails).

        ``warn=False`` keeps a failed intermediate step at DEBUG; it still lands in the trail.
        """
        self._emit(name, status, record, fields, warn=warn)

    def failure(self, name: str, reason: object, *, error_key: str | None = None,
                record: HttpRecord | None = None, **fields: object) -> None:
        """Failed step: DEBUG line and exactly one WARNING (unless the event opts out)."""
        fields["reason"] = getattr(reason, "value", reason)
        if error_key is not None:
            fields["error_key"] = error_key
        self._emit(name, "fail", record, fields)

    def http(self, name: str, record: HttpRecord, status: Status = "ok", **fields: object) -> None:
        """Step line with the HTTP fields of requirement 17.3."""
        self._emit(name, status, record, fields)

    def trail(self) -> str:
        """Compact step sequence like ``10:ok,20:ok,31:fail``."""
        return ",".join(
            f"{item.step:02d}:{'fail' if item.status == 'fail' else 'ok'}" for item in self.history
        )

    # -- internals -----------------------------------------------------
    def _is_strict(self) -> bool:
        return STRICT_FIELDS if self._strict is None else self._strict

    def _reject(self, message: str) -> None:
        if self._is_strict():
            raise ValueError(message)

    def _emit(self, name: str, status: str, record: HttpRecord | None,
              fields: Mapping[str, object], *, warn: bool = True) -> None:
        spec = EVENTS.get(name)
        if spec is None:
            self._reject(f"unknown event {name!r}")
            return
        if status not in _STATUSES:
            self._reject(f"invalid status {status!r}")
            return
        secrets = self.secrets
        rendered: list[tuple[str, str]] = []
        summary_text: str | None = None
        reason_text: str | None = None
        for key, value in fields.items():
            kind = spec.fields.get(key)
            if kind is None:
                self._reject(f"field {key!r} not allowed for event {name!r}")
                continue
            try:
                text = self._render_value(key, kind, value, secrets)
            except (TypeError, ValueError) as err:
                self._reject(f"bad value for field {key!r} of {name!r}: {exc_name(err)}")
                continue
            if key == "summary":
                summary_text = text
            else:
                rendered.append((key, text))
                if key == "reason":
                    reason_text = text
        http_parts: list[tuple[str, str]] = []
        if record is not None:
            if spec.http:
                http_parts = self._render_http(record, secrets)
            else:
                self._reject(f"event {name!r} does not carry HTTP fields")

        item = HistoryItem(name, spec.step, status, time.time(), reason_text)  # type: ignore[arg-type]
        self.history.append(item)

        head = [("event", name), ("step", f"{spec.step:02d}"), ("cid", self.cid), ("status", status)]
        ordered_head = [p for p in rendered if p[0] in ("reason", "error_key")]
        rest = [p for p in rendered if p[0] not in ("reason", "error_key")]
        parts = head + ordered_head + http_parts + rest
        if summary_text is not None:
            parts.append(("summary", summary_text))
        self._write(spec.level, parts, secrets)

        if status == "fail" and spec.warn and warn:
            skip = set(_HTTP_FIELD_ORDER) - {"http", "class"}
            skip.add("summary")
            warn_parts = [p for p in parts if p[0] not in skip]
            if not any(p[0] == "reason" for p in warn_parts):
                warn_parts.insert(len(head), ("reason", "-"))
            if not any(p[0] == "error_key" for p in warn_parts):
                warn_parts.insert(len(head) + 1, ("error_key", "-"))
            warn_parts.append(("trail", self.trail()))
            self._write(logging.WARNING, warn_parts, secrets)

    def _write(self, level: int, parts: list[tuple[str, str]], secrets: Sequence[str]) -> None:
        line = "amazon " + " ".join(f"{key}={value}" for key, value in parts)
        self._logger.log(level, "%s", finalize_line(line, secrets))

    # -- value rendering -----------------------------------------------
    def _render_value(self, key: str, kind: FieldType, value: object, secrets: Sequence[str]) -> str:
        if key == "exc":
            return self._token(exc_name(value) if not isinstance(value, str) else value, secrets)  # type: ignore[arg-type]
        if isinstance(kind, tuple):
            text = getattr(value, "value", value)
            if not isinstance(text, str) or text not in kind:
                raise ValueError("value not in enumeration")
            return text
        if kind == "count":
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError("count expects int")
            return fmt_count(value)
        if kind == "step":
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 99:
                raise ValueError("step expects 0..99")
            return f"{value:02d}"
        if kind == "bool":
            if not isinstance(value, bool):
                raise TypeError("bool expects bool")
            return "true" if value else "false"
        if kind == "token":
            return self._token(getattr(value, "value", value), secrets)
        if kind == "text":
            return json.dumps(_m(value, secrets), ensure_ascii=False)
        if kind == "long_text":
            return json.dumps(_m(value, secrets, _MAX_LONG_TEXT), ensure_ascii=False)
        if kind == "names":
            if isinstance(value, str) or not isinstance(value, Iterable):
                raise TypeError("names expects an iterable of str")
            return self._names(value, secrets)
        if kind == "summary":
            if not isinstance(value, Mapping):
                raise TypeError("summary expects a mapping")
            return _render_summary(_mask_tree(value, secrets))
        raise ValueError(f"unknown field type {kind!r}")

    @staticmethod
    def _token(value: object, secrets: Sequence[str]) -> str:
        if not isinstance(value, str):
            raise TypeError("token expects str")
        text = _TOKEN_BAD_RE.sub("_", mask_text(value, secrets))[:_MAX_TOKEN]
        return text or "-"

    def _names(self, values: Iterable[object], secrets: Sequence[str]) -> str:
        items: list[str] = []
        for value in values:
            if not isinstance(value, str):
                raise TypeError("names expects str items")
            items.append(self._token(value, secrets))
            if len(items) >= _MAX_NAMES:
                break
        return ",".join(items) if items else "-"

    def _render_http(self, record: HttpRecord, secrets: Sequence[str]) -> list[tuple[str, str]]:
        url = safe_url(record.url, secrets)
        redirects = [safe_url(target, secrets).path for target in record.redirects][:3]
        ctype = (record.content_type or "").split(";")[0].strip().lower()
        has_status = record.status is not None
        return [
            ("method", self._token(str(record.method).upper(), secrets)),
            ("host", self._token(url.host, secrets)),
            ("path", self._token(url.path, secrets)),
            ("query_keys", self._names(url.query_keys, secrets)),
            ("http", fmt_status(record.status) if has_status else "-"),  # type: ignore[arg-type]
            ("class", fmt_status_class(record.status)),
            ("dur", fmt_seconds(record.duration)),
            ("size", fmt_size(record.size) if record.size is not None else "-"),
            ("ctype", self._token(ctype, secrets) if ctype else "-"),
            ("redirects", self._names(redirects, secrets)),
            ("set_cookies", self._names(record.set_cookies, secrets)),
            ("json_keys", self._names(record.json_keys, secrets)),
        ]


def _mask_tree(value: object, secrets: Sequence[str]) -> object:
    if isinstance(value, Mapping):
        return {_m(k, secrets, _MAX_TOKEN): _mask_tree(v, secrets) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_mask_tree(v, secrets) for v in value]
    if isinstance(value, str):
        return _m(value, secrets)
    return value


def _render_summary(value: object) -> str:
    if isinstance(value, Mapping):
        inner = ", ".join(f"{key}: {_render_summary(item)}" for key, item in value.items())
        return "{" + inner + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_render_summary(item) for item in value) + "]"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return fmt_count(value)
    return json.dumps(str(value), ensure_ascii=False)
