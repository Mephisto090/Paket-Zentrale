"""Preservation-Tests für die Spec amazon-order-parsing (Aufgabe 2).

Observation-first: Die Erwartungen unten wurden am UNGEFIXTEN ``parse_orders``
beobachtet (Goldwerte) und müssen vor und nach dem Fix gelten. Sie decken nur
Eingaben ohne Bug-Bedingung ab: Einzelkarten, reine ``orderID``-Seiten,
Ersatz-IDs und ``normalize_status``.

ANNAHME: Das Markup ist erfunden (keine echte Amazon-Seite). Alle Bestellnummern,
Titel und Sendungsnummern sind fiktiv.

# Feature: amazon-order-parsing, Property 2: Unveränderte Ergebnisse und Identitäten

**Validates: Requirements 3.1, 3.2, 3.3, 3.4, 3.5, 3.6**
"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from custom_components.parcel_hub.const import (
    STATUS_DELIVERED,
    STATUS_IN_TRANSIT,
    STATUS_ORDERED,
    STATUS_OUT_FOR_DELIVERY,
    STATUS_PREPARING,
    STATUS_PROBLEM,
    STATUS_RETURNING,
    STATUS_UNKNOWN,
)
from custom_components.parcel_hub.providers.amazon.parser import (
    normalize_status,
    parse_orders,
)

RUNS = settings(max_examples=120, deadline=None)

TLDS = ["de", "com", "co.uk", "fr", "it", "es", "nl", "pl", "se"]
ACCOUNTS = st.one_of(st.none(), st.text("abcdefghijklmnopqrstuvwxyz0123456789_-", min_size=1, max_size=12))
WHITESPACE = st.text(" \t\r\n", max_size=8)
TITLES = st.text(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 ",
    min_size=1,
    max_size=20,
).map(str.strip).filter(bool).map(lambda s: " ".join(s.split())).filter(
    # Testartefakt: Der Parser liest den Status aus dem gesamten Kartentext. Ein
    # zufälliger Titel wie "ZUGESTELLT" würde daher den Status überschreiben.
    # Titel dürfen deshalb keine Statuswörter aus normalize_status enthalten.
    lambda s: normalize_status(s)[0] == STATUS_UNKNOWN
)
# Die Strategie erzeugt nur Titel ohne Mehrfach-Leerzeichen und Whitespace-Ränder:
# Schon der ungefixte Parser faltete Whitespace über ``_clean`` (" ".join(split())),
# das ist also Basisverhalten und kein Fehler des Fixes.

# (Eingabewert für data-status, erwarteter Status, erwarteter Statustext)
STATUS_CASES = [
    ("Shipped", STATUS_IN_TRANSIT, "In transit"),
    ("Unterwegs", STATUS_IN_TRANSIT, "In transit"),
    ("Delivered", STATUS_DELIVERED, "Delivered"),
    ("Zugestellt", STATUS_DELIVERED, "Delivered"),
    ("Out for delivery", STATUS_OUT_FOR_DELIVERY, "Out for delivery"),
    ("Preparing", STATUS_PREPARING, "Preparing"),
    ("Bestellt", STATUS_ORDERED, "Ordered"),
]


def _order_id(a: int, b: int, c: int) -> str:
    return f"{a:03d}-{b:07d}-{c:07d}"


order_ids = st.builds(
    _order_id,
    st.integers(100, 999),
    st.integers(0, 9_999_999),
    st.integers(0, 9_999_999),
)
unique_orders = st.lists(order_ids, min_size=1, max_size=6, unique=True)
stores = st.sampled_from(TLDS).map(lambda tld: f"www.amazon.{tld}")


# --------------------------------------------------------------------------
# Einzelkarte (Req. 3.1, 3.2, 3.6)
# --------------------------------------------------------------------------

def _single_card(order_id, title, tracking, status_input):
    return (
        f'<div data-order-id="{order_id}" orderID="{order_id}">'
        f'<span data-item-title="{title}">{title}</span>'
        f'<span data-tracking-number="{tracking}">{tracking}</span>'
        f'<span data-status="{status_input}">{status_input}</span>'
        "</div>"
    )


@RUNS
@given(
    order_id=order_ids,
    title=TITLES,
    tracking=st.from_regex(r"TBA[0-9]{9,12}", fullmatch=True),
    status_case=st.sampled_from(STATUS_CASES),
    store=stores,
    account=ACCOUNTS,
    pre=WHITESPACE,
    post=WHITESPACE,
)
def test_single_card_keeps_all_fields(order_id, title, tracking, status_case, store, account, pre, post):
    status_input, status, status_text = status_case
    html = pre + _single_card(order_id, title, tracking, status_input) + post
    parcels = parse_orders(html, store, account)
    assert len(parcels) == 1
    p = parcels[0]
    assert p.provider == "amazon"
    assert p.provider_id == f"{store}:{order_id}"
    assert p.order_number == order_id
    assert p.tracking_number == tracking
    assert p.description == title
    assert p.status == status
    assert p.status_text == status_text
    assert p.account == account
    assert p.estimated_delivery is None
    assert p.raw == {}


def test_single_card_golden_value():
    """Goldwert aus tests/test_amazon_parser.py, am ungefixten Code beobachtet."""
    html = (
        '<div data-order-id="202-1234567-1234567" orderID="202-1234567-1234567">'
        '<span data-item-title="Kaffeetasse">Kaffeetasse</span>'
        '<span data-tracking-number="TBA123456789">TBA123456789</span>'
        '<span data-status="Shipped">Shipped</span></div>'
    )
    (p,) = parse_orders(html, "www.amazon.de", "testkonto")
    assert (p.provider_id, p.order_number, p.tracking_number) == (
        "www.amazon.de:202-1234567-1234567",
        "202-1234567-1234567",
        "TBA123456789",
    )
    assert (p.description, p.status, p.status_text) == ("Kaffeetasse", STATUS_IN_TRANSIT, "In transit")
    assert p.account == "testkonto"
    assert p.raw == {}


# --------------------------------------------------------------------------
# Reine orderID-Seiten (Req. 3.2, 3.3, 3.6)
# --------------------------------------------------------------------------

@RUNS
@given(
    orders=unique_orders,
    store=stores,
    account=ACCOUNTS,
    pre=WHITESPACE,
    post=WHITESPACE,
    sep=WHITESPACE,
    repeat=st.booleans(),
)
def test_order_id_only_pages_keep_order_and_unknown_status(orders, store, account, pre, post, sep, repeat):
    divs = [f'<div orderID="{o}"></div>' for o in orders]
    if repeat:  # spätere Wiederholungen ändern die Reihenfolge des ersten Auftretens nicht
        divs += divs[:1]
    html = pre + sep.join(divs) + post
    parcels = parse_orders(html, store, account)
    assert [p.order_number for p in parcels] == orders
    for p, order_id in zip(parcels, orders):
        assert p.provider_id == f"{store}:{order_id}"
        assert p.status == STATUS_UNKNOWN
        assert p.status_text == "Unknown"
        assert p.tracking_number is None
        assert p.description is None
        assert p.estimated_delivery is None
        assert p.account == account
        assert p.raw == {}


def test_order_id_only_golden_value():
    html = '<div orderID="302-0000001-0000001"></div><div orderID="302-0000002-0000002"></div>'
    parcels = parse_orders(html, "www.amazon.de", "k")
    assert [(p.provider_id, p.status, p.status_text) for p in parcels] == [
        ("www.amazon.de:302-0000001-0000001", "unknown", "Unknown"),
        ("www.amazon.de:302-0000002-0000002", "unknown", "Unknown"),
    ]


# --------------------------------------------------------------------------
# Ersatz-IDs html-<n> (Req. 3.4)
# --------------------------------------------------------------------------

@RUNS
@given(
    marker=st.sampled_from(["order-card", "order-card-container", "bestellung"]),
    count=st.integers(1, 6),
    store=stores,
    account=ACCOUNTS,
)
def test_fallback_ids_without_order_numbers(marker, count, store, account):
    html = "".join(f'<div class="{marker}"></div>' for _ in range(count))
    parcels = parse_orders(html, store, account)
    # Ein Marker-Treffer je Vorkommen, Zählung ab 1.
    assert [p.order_number for p in parcels] == [f"html-{i}" for i in range(1, count + 1)]
    for p in parcels:
        assert p.provider_id == f"{store}:{p.order_number}"
        assert p.status == STATUS_UNKNOWN
        assert p.raw == {}


def test_no_orders_no_markers_gives_empty_result():
    assert parse_orders("<p>nix</p>", "www.amazon.de", "k") == []


# --------------------------------------------------------------------------
# normalize_status (Req. 3.5)
# --------------------------------------------------------------------------

NORMALIZE_GOLD = [
    ("Delivered", STATUS_DELIVERED, "Delivered"),
    ("zugestellt", STATUS_DELIVERED, "Delivered"),
    ("Out for delivery", STATUS_OUT_FOR_DELIVERY, "Out for delivery"),
    ("In Zustellung", STATUS_OUT_FOR_DELIVERY, "Out for delivery"),
    ("Retoure", STATUS_RETURNING, "Returning"),
    ("Return started", STATUS_RETURNING, "Returning"),
    ("Problem", STATUS_PROBLEM, "Problem"),
    # amazon-order-details-fix (Bug 1, Req. 2.3): früher "delivered", jetzt "problem"
    ("Nicht zugestellt", STATUS_PROBLEM, "Problem"),
    ("Shipped", STATUS_IN_TRANSIT, "In transit"),
    ("Unterwegs", STATUS_IN_TRANSIT, "In transit"),
    ("Preparing", STATUS_PREPARING, "Preparing"),
    ("Bestellt", STATUS_ORDERED, "Ordered"),
    ("xyz", STATUS_UNKNOWN, "xyz"),
    ("", STATUS_UNKNOWN, "Unknown"),
    (None, STATUS_UNKNOWN, "Unknown"),
]


def test_normalize_status_golden_values():
    for text, status, status_text in NORMALIZE_GOLD:
        assert normalize_status(text) == (status, status_text), text


@RUNS
@given(
    case=st.sampled_from([c for c in NORMALIZE_GOLD if c[1] != STATUS_UNKNOWN]),
    pre=st.text(" \t\n", max_size=5),
    upper=st.booleans(),
)
def test_normalize_status_is_case_and_padding_insensitive(case, pre, upper):
    text, status, status_text = case
    value = pre + (text.upper() if upper else text) + pre
    assert normalize_status(value) == (status, status_text)
