"""Bug-Condition-Exploration für die Spec amazon-order-parsing (Aufgabe 1).

Diese Tests kodieren das ERWARTETE Verhalten (kartenweise Auswertung) und
MÜSSEN auf dem ungefixten ``parse_orders`` fehlschlagen. Das Scheitern belegt
den Fehler. Nach dem Fix (Aufgabe 3) sollen sie bestehen.

ANNAHME: Es gibt keine echte Amazon-Beispielseite. Das gesamte Markup unten
(``order-card``, ``data-order-id``, ``data-status``, ``data-item-title``,
``data-tracking-number``, Text „Zustellung: Mittwoch, 14. Mai“) ist erfunden
und folgt den Karten-/Sendungs-Kontexten aus design.md. Alle Bestellnummern,
Titel und Sendungsnummern sind fiktiv.

# Feature: amazon-order-parsing, Property 1: Kartenweise Auswertung der Bestellseite

**Validates: Requirements 1.1, 1.2, 1.3, 1.4, 1.5, 1.6**
"""

from __future__ import annotations

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from custom_components.paket_zentrale.const import STATUS_DELIVERED, STATUS_IN_TRANSIT
from custom_components.paket_zentrale.providers.amazon.parser import parse_orders
from custom_components.paket_zentrale.registry import ParcelRegistry

STORE = "www.amazon.de"
ORDER_A = "302-0000001-0000001"
ORDER_B = "302-0000002-0000002"
ORDER_C = "302-0000003-0000003"
FOREIGN = "999-0000000-0000000"


def _card(order_id, *, status_text, title=None, tracking=None, delivery=None):
    """Erfundene Bestellkarte (Markup = Annahme)."""
    parts = [f'<div class="order-card" data-order-id="{order_id}">']
    if title:
        parts.append(f'<span data-item-title="{title}">{title}</span>')
    if status_text:
        parts.append(f'<span class="order-status">{status_text}</span>')
    if tracking:
        parts.append(f'<span data-tracking-number="{tracking}">{tracking}</span>')
    if delivery:
        parts.append(f'<span class="delivery-text">{delivery}</span>')
    parts.append("</div>")
    return "".join(parts)


def _by_order(parcels):
    return {p.order_number: p for p in parcels}


def _registry() -> ParcelRegistry:
    registry = ParcelRegistry.__new__(ParcelRegistry)
    registry._parcels = {}
    registry._archive_days = 30
    return registry


def _page_ab() -> str:
    return (
        "<html><body>"
        + _card(ORDER_A, status_text="Zugestellt am 12. Mai", title="Kaffeetasse")
        + _card(
            ORDER_B,
            status_text="Unterwegs",
            title="USB-Kabel",
            tracking="TBA000000001",
            delivery="Zustellung: Mittwoch, 14. Mai",
        )
        + "</body></html>"
    )


def test_mixed_status_is_assigned_per_card():
    parcels = _by_order(parse_orders(_page_ab(), STORE))
    assert parcels[ORDER_A].status == STATUS_DELIVERED
    assert parcels[ORDER_B].status == STATUS_IN_TRANSIT


def test_description_is_taken_from_own_card():
    parcels = _by_order(parse_orders(_page_ab(), STORE))
    assert parcels[ORDER_A].description == "Kaffeetasse"
    assert parcels[ORDER_B].description == "USB-Kabel"


def test_tracking_number_only_from_own_card():
    parcels = _by_order(parse_orders(_page_ab(), STORE))
    assert parcels[ORDER_A].tracking_number is None
    assert parcels[ORDER_B].tracking_number == "TBA000000001"


def test_order_id_in_script_creates_no_parcel():
    html = _page_ab().replace(
        "</body>", f'<script>var x = {{"orderID": "{FOREIGN}"}};</script></body>'
    )
    ids = [p.order_number for p in parse_orders(html, STORE)]
    assert ids == [ORDER_A, ORDER_B]


def test_estimated_delivery_set_for_unambiguous_day_only():
    html = (
        "<html><body>"
        + _card(
            ORDER_B,
            status_text="Unterwegs",
            tracking="TBA000000001",
            delivery="Zustellung: Mittwoch, 14. Mai",
        )
        + _card(
            ORDER_C,
            status_text="Unterwegs",
            delivery="Zustellung: zwischen Mittwoch und Freitag",
        )
        + "</body></html>"
    )
    parcels = _by_order(parse_orders(html, STORE))
    est = parcels[ORDER_B].estimated_delivery
    assert est is not None and (est.month, est.day) == (5, 14)
    assert parcels[ORDER_C].estimated_delivery is None  # mehrdeutig


def test_non_delivered_card_is_active_in_registry():
    registry = _registry()
    registry.merge(parse_orders(_page_ab(), STORE))
    active = {p["order_number"] for p in registry.active()}
    assert ORDER_B in active
    assert ORDER_A not in active


def test_card_without_status_text_is_unknown_not_inherited():
    html = (
        "<html><body>"
        + _card(ORDER_A, status_text="Zugestellt am 12. Mai")
        + _card(ORDER_C, status_text=None)
        + "</body></html>"
    )
    parcels = _by_order(parse_orders(html, STORE))
    assert parcels[ORDER_A].status == STATUS_DELIVERED
    assert parcels[ORDER_C].status == "unknown"


def test_order_number_in_plain_text_is_detected():
    """Nebenbefund (Hypothese 4): ``\\b`` im Raw-String greift vermutlich nie.

    Annahme: Die Karte nennt die Nummer nur im Text nach „Bestellnr.“, ohne
    Attribut. Kann fehlschlagen; bestätigt dann Hypothese 4 (Karten-Kontext
    ``Bestellnr.`` wird nicht erkannt).
    """
    html = f"<html><body><div class='order-card'>Bestellnr. {ORDER_A} Unterwegs</div></body></html>"
    ids = [p.order_number for p in parse_orders(html, STORE)]
    assert ids == [ORDER_A]


# Scoped PBT: 2 bis 4 Karten, Status-Mix, eigene Titel und Tracking-Nummern.
@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    cards=st.lists(
        st.tuples(st.booleans(), st.booleans()),  # (delivered, has_tracking)
        min_size=2,
        max_size=4,
    )
)
def test_property_cards_are_evaluated_individually(cards):
    titles = ["Kaffeetasse", "USB-Kabel", "Notizbuch", "Gartenschere"]
    body = []
    truth = {}
    for i, (delivered, has_tracking) in enumerate(cards):
        order_id = f"302-000000{i + 1}-000000{i + 1}"
        tracking = f"TBA00000000{i + 1}" if has_tracking else None
        body.append(
            _card(
                order_id,
                status_text="Zugestellt am 12. Mai" if delivered else "Unterwegs",
                title=titles[i],
                tracking=tracking,
            )
        )
        truth[order_id] = (
            STATUS_DELIVERED if delivered else STATUS_IN_TRANSIT,
            titles[i],
            tracking,
        )
    html = "<html><body>" + "".join(body) + f'<script>{{"orderID":"{FOREIGN}"}}</script></body></html>'
    parcels = _by_order(parse_orders(html, STORE))
    assert set(parcels) == set(truth)
    for order_id, (status, title, tracking) in truth.items():
        assert parcels[order_id].status == status
        assert parcels[order_id].description == title
        assert parcels[order_id].tracking_number == tracking
