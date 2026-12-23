"""Amazon order and shipment HTML normalization."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from html import unescape
from html.parser import HTMLParser
from typing import Any
from urllib.parse import unquote, urlsplit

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
# Digitale Bestellungen (Audible, Prime Video, Abos): ``D01-0000000-0000000``.
# Sie werden nie ausgegeben, dienen aber als Segmentgrenze.
_DIGITAL_ORDER = r"(?-i:[A-Z])[0-9]{2}-[0-9]{7}-[0-9]{7}"
_DIGITAL_ORDER_FULL = re.compile(rf"{_DIGITAL_ORDER}\Z")
# Karten-Kontext 1: Attribute (data-order-id, orderID, order-id, ...).
# Karten-Kontext 2: Text nach "Bestellnr."/"Bestellnummer"/"Order #" (Label und
# Nummer dürfen in getrennten Tags stehen).
_ORDER_ID = re.compile(
    rf"(?:orderID|orderId|order-id|order_id)\s*=\s*[\"']?({_DIGITAL_ORDER}|[0-9-]{{8,}})"
    r"|(?:Bestellnummer|Bestellnr\.?|Order\s*(?:#|no\.?|number))(?:\s|<[^>]*>|[:#.])*"
    rf"({_ORDER_NUMBER}|{_DIGITAL_ORDER})(?![0-9])",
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
# Produktpfade (ohne Schema, Host, Query) und ``asin=``-Parameter. ``/-/<xx>/dp/``
# ist durch ``/dp/`` abgedeckt.
_PRODUCT_PATH = re.compile(
    r"/(?:dp|gp/product|gp/aw/d|product)/([A-Za-z0-9]{10})(?![A-Za-z0-9])"
)
_ASIN_PARAM = re.compile(r"(?:^|[?&;])asin=([A-Za-z0-9]{10})(?![A-Za-z0-9])", re.I)
_STATUS_ATTR = re.compile(r"data-status\s*=\s*[\"']([^\"']*)[\"']", re.I)
_HTML = re.compile(r"<[^>]+>")


def _clean(value: str) -> str:
    return " ".join(unescape(_HTML.sub(" ", value)).split())


def normalize_status(text: str | None) -> tuple[str, str]:
    """Amazon-Status aus Text. (DHL hat eine eigene Funktion in providers/dhl.)"""
    value = (text or "").casefold()
    # "Nicht zugestellt" und "Wird heute zugestellt" enthalten "zugestellt" und
    # müssen deshalb vor dem Zustellt-Schlüsselwort geprüft werden.
    if "nicht zugestellt" in value:
        return STATUS_PROBLEM, "Problem"
    if any(
        x in value
        for x in ("wird heute", "ankunft heute", "lieferung heute", "arriving today")
    ):
        return STATUS_OUT_FOR_DELIVERY, "Out for delivery"
    if any(x in value for x in ("delivered", "zugestellt")):
        return STATUS_DELIVERED, "Delivered"
    if any(x in value for x in ("out for delivery", "in zustellung")):
        return STATUS_OUT_FOR_DELIVERY, "Out for delivery"
    if any(x in value for x in ("return", "retoure", "rücksend")):
        return STATUS_RETURNING, "Returning"
    if any(x in value for x in ("problem", "delay", "verzög")):
        return STATUS_PROBLEM, "Problem"
    if any(
        x in value
        for x in (
            "shipped", "versandt", "unterwegs", "transit",
            "ankunft", "arriving", "lieferung morgen",
        )
    ):
        return STATUS_IN_TRANSIT, "In transit"
    if any(x in value for x in ("preparing", "vorbereitet", "dispatching")):
        return STATUS_PREPARING, "Preparing"
    if any(x in value for x in ("ordered", "bestellt")):
        return STATUS_ORDERED, "Ordered"
    return STATUS_UNKNOWN, text or "Unknown"


def _split_all_cards(html: str) -> list[tuple[str, str, bool]]:
    """Zerlegt eine Bestellseite in Segmente ``(Bestellnummer, HTML, is_digital)``.

    Skripte, Styles, Kommentare, Navigation und Fußzeile werden zuvor entfernt.
    Ein Segment beginnt am ersten Auftreten einer Bestellnummer in einem
    Karten-Kontext und reicht bis zum Beginn des nächsten Segments. Ohne
    Bestellnummern dienen Kartenmarker als Segmentgrenzen (Ersatz-IDs
    ``html-<n>``); die Ersatz-IDs greifen nur, wenn die Seite gar keine
    Bestellnummer enthält, auch keine digitale. Digitale Karten (``D01-…``) sind
    Segmentgrenzen und werden mit ``is_digital=True`` geliefert.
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
        segments.append(
            (order_id, cleaned[pos:end], bool(_DIGITAL_ORDER_FULL.match(order_id)))
        )
    return segments


def _split_order_cards(html: str) -> list[tuple[str, str]]:
    """Physische Karten-Segmente ``(Bestellnummer, HTML)``; digitale entfallen.

    Wird auch von der Diagnose wiederverwendet.
    """
    return [(oid, seg) for oid, seg, digital in _split_all_cards(html) if not digital]


def _count_digital_cards(html: str) -> int:
    return sum(1 for _oid, _seg, digital in _split_all_cards(html) if digital)


_W = r"[0-9A-Za-zäöüÄÖÜß]"
_DAY_MONTH = r"\d{1,2}\.?\s*[A-Za-zäöüÄÖÜ]+\.?(?:\s+20\d{2})?"

# Oberflächentexte ohne Statusbedeutung. Längere Formen zuerst.
_UI_PHRASES = re.compile(
    rf"Rückgabe\s+oder\s+Widerruf\s*:?\s*(?:Berechtigt\s+)?(?:bis\s+(?:zum\s+)?)?(?:{_DAY_MONTH})?"
    r"|Widerruf,?\s+Rückgabe\s+oder\s+Ersatz"
    r"|Rückgabe\s+oder\s+Widerruf"
    r"|Return\s+or\s+replace\s+items?"
    r"|Return\s+window(?:\s+(?:closes|closed|ends))?",
    re.I,
)

_MONTH_ALT = (
    r"jan(?:uar)?|feb(?:ruar)?|m[äa]r(?:z|ch)?|apr(?:il)?|mai|may|jun[ie]?|jul[iy]?"
    r"|aug(?:ust)?|sep(?:t(?:ember)?)?|okt(?:ober)?|oct(?:ober)?|nov(?:ember)?"
    r"|dez(?:ember)?|dec(?:ember)?"
)
_FIRST = r"(?<![0-9A-Za-zäöüÄÖÜß])"
_LAST = r"(?![0-9A-Za-zäöüÄÖÜß])"
_BLOCK_PHRASES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (status, re.compile(pattern, re.I))
    for status, pattern in (
        (
            STATUS_OUT_FOR_DELIVERY,
            rf"{_FIRST}(?:wird\s+heute\s+zugestellt|zustellung\s+heute|ankunft\s+heute"
            rf"|lieferung\s+heute|arriving\s+today|delivery\s+today|out\s+for\s+delivery"
            rf"|in\s+zustellung){_LAST}",
        ),
        (
            STATUS_PROBLEM,
            rf"{_FIRST}(?:nicht\s+zugestellt|zustellung\s+fehlgeschlagen|zustellversuch"
            rf"|verzög\w*|delay(?:ed)?|problem){_LAST}",
        ),
        (
            STATUS_IN_TRANSIT,
            rf"{_FIRST}(?:ankunft(?:\s+morgen)?|lieferung\s+morgen|arriving(?:\s+tomorrow)?"
            rf"|versandt|unterwegs|shipped|in\s+transit|transit){_LAST}",
        ),
        (
            STATUS_RETURNING,
            rf"{_FIRST}(?:rücksendung|retoure|return\s+in\s+progress){_LAST}",
        ),
        (
            STATUS_PREPARING,
            rf"{_FIRST}(?:wird\s+vorbereitet|versandvorbereitung|vorbereitet|preparing"
            rf"|dispatching){_LAST}",
        ),
        (
            STATUS_ORDERED,
            rf"{_FIRST}(?:bestellt|ordered)(?!\s+(?:am|on)\b){_LAST}",
        ),
        (
            STATUS_DELIVERED,
            rf"{_FIRST}(?:zugestellt|delivered)(?=\s*(?::|\d|heute{_LAST}|gestern{_LAST}"
            rf"|today{_LAST}|yesterday{_LAST}|am\s+\d|on\s+\w+\s+\d"
            rf"|(?:{_MONTH_ALT}){_LAST}\.?\s*\d)){_LAST}",
        ),
    )
)

_STATUS_RANK = {
    STATUS_PROBLEM: 7,
    STATUS_OUT_FOR_DELIVERY: 6,
    STATUS_IN_TRANSIT: 5,
    STATUS_RETURNING: 4,
    STATUS_PREPARING: 3,
    STATUS_ORDERED: 2,
    STATUS_UNKNOWN: 1,
    STATUS_DELIVERED: 0,
}
_STATUS_LABEL = {
    STATUS_DELIVERED: "Delivered",
    STATUS_OUT_FOR_DELIVERY: "Out for delivery",
    STATUS_RETURNING: "Returning",
    STATUS_PROBLEM: "Problem",
    STATUS_IN_TRANSIT: "In transit",
    STATUS_PREPARING: "Preparing",
    STATUS_ORDERED: "Ordered",
}


@dataclass(frozen=True)
class _Block:
    """Sendungsblock: Status, Text ab der Statusphrase und (später) Datum."""

    status: str
    text: str
    date: datetime | None = None


def _strip_ui(text: str) -> str:
    return " ".join(_UI_PHRASES.sub(" ", text).split())


def _blocks_from_plain(plain: str) -> list[_Block]:
    found: list[tuple[int, int, str]] = []
    for status, pattern in _BLOCK_PHRASES:
        found.extend((m.start(), m.end(), status) for m in pattern.finditer(plain))
    found.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    kept: list[tuple[int, int, str]] = []
    for start, end, status in found:
        if kept and start < kept[-1][1]:
            continue
        kept.append((start, end, status))
    blocks = []
    for index, (start, _end, status) in enumerate(kept):
        stop = kept[index + 1][0] if index + 1 < len(kept) else len(plain)
        # Text vor dem ersten Block gehört zum ersten Block.
        blocks.append(_Block(status, plain[(0 if index == 0 else start) : stop]))
    return blocks


def _status_blocks(segment: str) -> list[_Block]:
    """Sendungsblöcke in Textreihenfolge (UI-Phrasen entfernt)."""
    return _blocks_from_plain(_strip_ui(_clean(segment)))


def _active_block(blocks: list[_Block]) -> _Block:
    # max() liefert bei Gleichstand den ersten Block.
    return max(blocks, key=lambda block: _STATUS_RANK[block.status])


def _segment_status(segment: str) -> tuple[str, str]:
    plain = _strip_ui(_clean(segment))
    if blocks := _blocks_from_plain(plain):
        status = _active_block(blocks).status
        return status, _STATUS_LABEL[status]
    values = [plain] + [_clean(v) for v in _STATUS_ATTR.findall(segment)]
    status, text = normalize_status(" ".join(v for v in values if v))
    return status, ("Unknown" if status == STATUS_UNKNOWN else text)


@dataclass
class _Link:
    asin: str
    href_path: str
    text: str = ""
    title_attr: str = ""
    aria_label: str = ""
    img_alt: str = ""


def _asin_of(href: str) -> str | None:
    """ASIN aus einem Produktlink (absolut oder relativ), sonst ``None``."""
    parts = urlsplit(unescape(href).strip())
    if match := _PRODUCT_PATH.search(parts.path):
        return match.group(1).upper()
    if match := _ASIN_PARAM.search(parts.query):
        return match.group(1).upper()
    return None


class _LinkCollector(HTMLParser):
    """Sammelt ``<a>``-Elemente mit Produktlink samt Text, Titelattributen und Bild-``alt``."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[_Link] = []
        self._current: _Link | None = None
        self._text: list[str] = []

    def _close(self) -> None:
        if self._current is not None:
            self._current.text = " ".join("".join(self._text).split())
            self.links.append(self._current)
        self._current = None
        self._text = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name.casefold(): value or "" for name, value in attrs}
        if tag == "a":
            self._close()
            asin = _asin_of(values.get("href", ""))
            if asin:
                self._current = _Link(
                    asin=asin,
                    href_path=urlsplit(unescape(values["href"]).strip()).path,
                    title_attr=" ".join(values.get("title", "").split()),
                    aria_label=" ".join(values.get("aria-label", "").split()),
                )
        elif tag == "img" and self._current is not None and not self._current.img_alt:
            self._current.img_alt = " ".join(values.get("alt", "").split())

    def handle_data(self, data: str) -> None:
        if self._current is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            self._close()


def _product_links(segment: str) -> list[_Link]:
    """Produktlinks eines Kartensegments in Textreihenfolge."""
    collector = _LinkCollector()
    try:
        collector.feed(segment)
        collector.close()
    except Exception:  # noqa: BLE001 - fehlerhaftes Markup darf den Abruf nie abbrechen
        pass
    collector._close()
    return collector.links


_ELLIPSIS = re.compile(r"\s*(?:…|\.\.\.)\s*\Z")


def _tidy_title(value: str) -> str:
    """Leerraum normalisieren, abschließendes „…“ entfernen, Doppeltext reduzieren."""
    value = " ".join(value.split())
    truncated = bool(_ELLIPSIS.search(value))
    value = _ELLIPSIS.sub("", value)
    for index, char in enumerate(value):
        if char != " ":
            continue
        first, rest = value[:index].strip(), value[index:].strip()
        if not first or not rest:
            continue
        if first == rest or (truncated and len(rest) >= 3 and first.startswith(rest)):
            return first
    return value


_MORE_ONE = " + 1 weiterer Artikel"
_MORE_MANY = " + {n} weitere Artikel"


_UI_TITLE_PHRASES = tuple(
    sorted(
        (
            "nochmals kaufen", "erneut kaufen", "lieferung verfolgen", "paket verfolgen",
            "sendung verfolgen", "produktsupport erhalten", "bestellung ansehen",
            "bestelldetails", "bestellung anzeigen", "rechnung", "rückgabe", "widerruf",
            "artikel bewerten", "produktbewertung schreiben", "problem melden",
            "buy it again", "buy again", "track package", "track shipment", "view order",
            "view order details", "get product support", "return or replace",
            "write a product review", "zugestellt", "delivered", "ankunft", "arriving",
            "versandt", "shipped", "out for delivery",
        ),
        key=len,
        reverse=True,
    )
)
_TRAILING_PUNCT = " \t.,:;!?-–—"


def _is_ui_text(text: str | None) -> bool:
    """UI-Text (Schaltfläche, Link, Statuszeile) am Textanfang erkennen."""
    norm = " ".join((text or "").split()).casefold().strip(_TRAILING_PUNCT)
    if not norm:
        return False
    for phrase in _UI_TITLE_PHRASES:
        if norm.startswith(phrase) and (
            len(norm) == len(phrase) or not norm[len(phrase)].isalnum()
        ):
            return True
    raw = " ".join(text.split())
    if _UI_PHRASES.match(raw):
        return True
    if match := _DELIVERY_KEYWORD.match(raw):
        if match.end() == len(raw) or not raw[match.end()].isalnum():
            return True
    return bool(_DAY_EXPR.match(raw))


def _usable(value: str) -> str:
    title = _tidy_title(value)
    return "" if _is_ui_text(title) else title


_ALT_NOISE = (
    "logo", "icon", "placeholder", "platzhalter", "pixel", "spacer", "badge",
    "prime", "amazon", "smile",
)
_VOID_TAGS = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
     "source", "track", "wbr"}
)
_PRICE_TEXT = re.compile(r"€|\bEUR\b", re.I)
_ORDER_TEXT = re.compile(rf"{_ORDER_NUMBER}|{_DIGITAL_ORDER}")


def _usable_alt(alt: str) -> str:
    """Bild-``alt`` als Titelkandidat, sonst leer (Logo, Icon, Platzhalter, UI-Text)."""
    value = _tidy_title(alt)
    low = value.casefold()
    if len(value) < 4 or not any(char.isalpha() for char in value):
        return ""
    if any(word in low for word in _ALT_NOISE) or _is_ui_text(value):
        return ""
    return value


def _usable_class_text(text: str) -> str:
    value = _tidy_title(text)
    if not 3 <= len(value) <= 200 or _is_ui_text(value):
        return ""
    if _PRICE_TEXT.search(value) or _ORDER_TEXT.search(value):
        return ""
    if _DAY_EXPR.search(value) and _DELIVERY_KEYWORD.search(value):
        return ""
    return value


class _FallbackCollector(HTMLParser):
    """Sammelt Bild-``alt`` und Texte von Elementen mit Titel-Klassenhinweis."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.alts: list[str] = []
        self.texts: list[tuple[int, str]] = []
        self._stack: list[tuple[str, int]] = []

    @staticmethod
    def _priority(classes: str) -> int:
        low = classes.casefold()
        if "title" in low or "product" in low:
            return 1
        if "primary-text" in low:
            return 2
        return 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name.casefold(): value or "" for name, value in attrs}
        if tag == "img":
            self.alts.append(values.get("alt", ""))
        if tag not in _VOID_TAGS:
            self._stack.append((tag, self._priority(values.get("class", ""))))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "img":
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index][0] == tag:
                del self._stack[index:]
                return

    def handle_data(self, data: str) -> None:
        if any(tag in ("script", "style") for tag, _ in self._stack):
            return
        text = " ".join(data.split())
        if not text:
            return
        for _, priority in reversed(self._stack):
            if priority:
                self.texts.append((priority, text))
                return


def _fallback_title(segment: str) -> tuple[str | None, str]:
    collector = _FallbackCollector()
    try:
        collector.feed(segment)
        collector.close()
    except Exception:  # noqa: BLE001 - fehlerhaftes Markup darf den Abruf nie abbrechen
        pass
    for alt in collector.alts:
        if title := _usable_alt(alt):
            return title, "img_alt"
    for priority in (1, 2):
        for prio, text in collector.texts:
            if prio == priority and (title := _usable_class_text(text)):
                return title, "class_text"
    return None, "none"


def _describe(segment: str) -> tuple[str | None, str]:
    """Titel mit Quelle (``attr|link|link_attr|link_alt|img_alt|class_text|none``). UI-Text wird übersprungen."""
    for match in _TITLE_ATTR.finditer(segment):
        if value := _clean(match.group(1)):
            return value, "attr"
    links = _product_links(segment)
    candidates = (
        ("link", lambda link: (link.text,)),
        ("link_attr", lambda link: (link.title_attr, link.aria_label)),
        ("link_alt", lambda link: (link.img_alt,)),
    )

    def first_usable(link: _Link, values: tuple[str, ...]) -> str:
        for value in values:
            if title := _usable(value):
                return title
        return ""

    for source, getter in candidates:
        for link in links:
            if title := first_usable(link, getter(link)):
                titles: dict[str, str] = {}
                for other in links:
                    name = first_usable(
                        other, (other.text, other.title_attr, other.aria_label, other.img_alt)
                    )
                    if name:
                        titles.setdefault(other.asin, name)
                extra = len(titles) - 1 if link.asin in titles else len(titles)
                if extra >= 1:
                    title += _MORE_ONE if extra == 1 else _MORE_MANY.format(n=extra)
                return title, source
    return _fallback_title(segment)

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
    for plain in _open_block_texts(text):
        value, source = _delivery_day_in(plain, today)
        if source != "none":
            return value, source
    return None, "none"


def _open_block_texts(text: str) -> list[str]:
    """Texte der nicht zugestellten Blöcke, aktivster zuerst.

    Ohne erkannten Block oder bei genau einem Block gilt der ganze bereinigte Text.
    """
    plain = _strip_ui(_clean(text))
    blocks = _blocks_from_plain(plain)
    if len(blocks) <= 1:
        return [plain]
    open_blocks = [b for b in blocks if b.status != STATUS_DELIVERED]
    open_blocks.sort(key=lambda b: -_STATUS_RANK[b.status])  # stabil
    return [b.text for b in open_blocks]


def _delivery_day_in(plain: str, today: datetime) -> tuple[datetime | None, str]:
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


def _resolve_past_day(
    month: int, day: int, year: int | None, today: datetime
) -> datetime | None:
    """Zustelldatum bilden: nächstliegendes Datum, das nicht in der Zukunft liegt.

    Ohne Jahr gilt das aktuelle Jahr, liegt das Datum danach in der Zukunft,
    das Vorjahr. Ungültige Daten (zum Beispiel 29. Februar im Nichtschaltjahr)
    ergeben ``None``. Ergebnis ist naiv um 00:00.
    """
    today = datetime(today.year, today.month, today.day)
    try:
        if year:
            return datetime(year, month, day)
        value = datetime(today.year, month, day)
        if value > today:
            value = datetime(today.year - 1, month, day)
    except ValueError:
        return None
    return value


_DELIVERED_PREFIX = re.compile(
    r"\s*:?\s*(?:am\s+|on\s+)?(?:[A-Za-zäöüÄÖÜ]{2,}\.?,\s*)?", re.I
)
_PAST_REL = re.compile(
    r"(?<![0-9A-Za-zäöü])(?P<rel>heute|gestern|today|yesterday)(?![0-9A-Za-zäöü])", re.I
)


def _delivered_date(text: str, today: datetime) -> tuple[datetime | None, str]:
    """Spätestes Zustelldatum aus den zugestellten Blöcken eines Kartentexts.

    Quelle: ``delivered_date|none``. Liest nach der Zustellzeile
    (``Zugestellt: 21. Dezember``, ``Zugestellt heute/gestern``, ``Delivered May 14``)
    das Datum. Ergebnis ist naiv um 00:00, nie in der Zukunft.
    """
    today = datetime(today.year, today.month, today.day)
    delivered_pattern = dict(_BLOCK_PHRASES)[STATUS_DELIVERED]
    best: datetime | None = None
    for block in _blocks_from_plain(_strip_ui(_clean(text))):
        if block.status != STATUS_DELIVERED:
            continue
        phrase = delivered_pattern.search(block.text)
        if not phrase:
            continue
        rest = block.text[phrase.end() :]
        pos = _DELIVERED_PREFIX.match(rest).end()  # type: ignore[union-attr]
        value: datetime | None = None
        if rel := _PAST_REL.match(rest, pos):
            offset = 0 if rel.group("rel").casefold() in ("heute", "today") else 1
            value = today - timedelta(days=offset)
        elif day := _DAY_EXPR.match(rest, pos):
            if day.group("d1"):
                parts = (day.group("m1"), day.group("d1"), day.group("y1"))
                month = _MONTH_NUMBER[parts[0][:3].casefold()]
            elif day.group("m2"):
                parts = (day.group("m2"), day.group("d2"), day.group("y2"))
                month = _MONTH_NUMBER[parts[0][:3].casefold()]
            elif day.group("d3"):
                parts = ("", day.group("d3"), day.group("y3"))
                month = int(day.group("n3"))
            else:
                continue  # heute/morgen aus _DAY_EXPR: keine Zustellzeile
            value = _resolve_past_day(month, int(parts[1]), int(parts[2]) if parts[2] else None, today)
        if value is not None and (best is None or value > best):
            best = value
    return (best, "delivered_date") if best else (None, "none")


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
    for plain in _open_block_texts(text):
        value, source = _delivery_window_in(plain)
        if source != "none":
            return value, source
    return None, "none"


def _delivery_window_in(plain: str) -> tuple[str | None, str]:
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

@dataclass(frozen=True)
class TrackingCandidate:
    """Tracking-Link einer Karte. Nur im Speicher, nie in ``Parcel`` abgelegt."""

    href: str
    source: str  # "card_href" | "link"


_TRACKING_PATH_SEGMENTS = frozenset({"ship-track", "progress-tracker", "shiptrack", "track"})
_TRACKING_LINK_TEXTS = frozenset(
    {"lieferung verfolgen", "paket verfolgen", "track package"}
)
_TRACKING_BLOCKED_SEGMENTS = frozenset(
    {"cancel", "buy-again", "returns", "signin", "signout", "logout", "add-to-cart", "delete"}
)
_TRACKING_ACTIVE = (STATUS_OUT_FOR_DELIVERY, STATUS_IN_TRANSIT)


class _TrackingLinkCollector(HTMLParser):
    """Sammelt alle ``<a href>`` mit Linktext; das erste Start-Tag gilt als Wurzel."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str, bool]] = []  # (href, text, is_root)
        self._seen_tag = False
        self._href: str | None = None
        self._root = False
        self._text: list[str] = []

    def _close(self) -> None:
        if self._href is not None:
            text = " ".join("".join(self._text).split())
            self.links.append((self._href, text, self._root))
        self._href = None
        self._root = False
        self._text = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        is_root = not self._seen_tag
        self._seen_tag = True
        if tag != "a":
            return
        self._close()
        href = next((value for name, value in attrs if name.casefold() == "href"), None)
        if href is not None and href.strip():
            self._href = href
            self._root = is_root

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            self._close()


def _path_segments(href: str) -> set[str]:
    try:
        path = urlsplit(unescape(href).strip()).path
    except ValueError:
        return set()
    return {part.casefold() for part in path.split("/") if part}


def tracking_candidates(segment: str) -> list[TrackingCandidate]:
    """Tracking-Kandidaten einer Karte in Dokumentreihenfolge; Fehler ergeben ``[]``."""
    try:
        collector = _TrackingLinkCollector()
        collector.feed(segment)
        collector.close()
        collector._close()
        found: list[TrackingCandidate] = []
        seen: set[str] = set()
        for href, text, is_root in collector.links:
            if href in seen:
                continue
            if is_root:
                source = "card_href"
            elif (
                _path_segments(href) & _TRACKING_PATH_SEGMENTS
                or text.casefold().strip(_TRAILING_PUNCT) in _TRACKING_LINK_TEXTS
            ):
                source = "link"
            else:
                continue
            seen.add(href)
            found.append(TrackingCandidate(href, source))
        return found
    except Exception:  # noqa: BLE001 - fehlerhaftes Markup darf den Abruf nie abbrechen
        return []


def resolve_tracking_url(href: str, store: str) -> str | None:
    """``https://<store>/pfad[?query]`` oder ``None``.

    Nur relative Pfade mit führendem ``/`` oder ``https``-URLs mit exakt dem
    Store-Host (ohne Userinfo, Port leer oder 443). Fragmente entfallen.
    """
    try:
        if not isinstance(href, str) or not isinstance(store, str) or not store:
            return None
        if any(ord(char) <= 0x20 or ord(char) == 0x7F for char in href) or "\\" in href:
            return None
        if href.startswith("//"):
            return None
        parts = urlsplit(href)
        if href.startswith("/"):
            if parts.scheme or parts.netloc:
                return None
        else:
            if parts.scheme.casefold() != "https" or "@" in parts.netloc:
                return None
            if parts.hostname != store.casefold() or parts.port not in (None, 443):
                return None
        path = parts.path or "/"
        decoded = unquote(path)
        if "\\" in decoded or any(ord(c) < 0x20 or ord(c) == 0x7F for c in decoded):
            return None
        if {s.casefold() for s in decoded.split("/") if s} & _TRACKING_BLOCKED_SEGMENTS:
            return None
        return f"https://{store}{path}" + (f"?{parts.query}" if parts.query else "")
    except ValueError:
        return None


def active_cards_for_tracking(html: str, limit: int) -> list[tuple[str, str]]:
    """``[(status, segment)]`` aktiver Karten, ``out_for_delivery`` zuerst, höchstens ``limit``."""
    if limit <= 0:
        return []
    cards = [
        (status, segment)
        for _oid, segment in _split_order_cards(html)
        if (status := _segment_status(segment)[0]) in _TRACKING_ACTIVE
    ]
    cards.sort(key=lambda card: card[0] != STATUS_OUT_FOR_DELIVERY)  # stabil
    return cards[:limit]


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
                status_time=(
                    _delivered_date(segment, today)[0] if status == STATUS_DELIVERED else None
                ),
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
