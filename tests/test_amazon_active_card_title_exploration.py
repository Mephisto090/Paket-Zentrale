"""Bug-Condition-Exploration für die Spec amazon-active-card-title-fix (Aufgabe 1).

Diese Tests kodieren das ERWARTETE Verhalten und MÜSSEN auf dem ungefixten
Code fehlschlagen. Das Scheitern belegt die Fehler. Nach dem Fix (Aufgabe 3)
sollen sie bestehen.

ANNAHME: Es gibt kein echtes Amazon-Markup. Das Kartenmarkup unten ist
erfunden und aus der maskierten Diagnose abgeleitet (Wurzel
``<a class="item-card__link">``, Statuszeile in
``item-card__primary-text--text-normal``). Alle Bestellnummern, ASIN und
Titel sind fiktiv.

# Feature: amazon-active-card-title-fix, Property 1: Bug Condition

**Validates: Requirements 1.1, 1.2, 1.3, 1.4, 1.5, 1.6**
"""

from __future__ import annotations

import re

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from custom_components.parcel_hub.models import Parcel
from custom_components.parcel_hub.providers.amazon.diagnostics_log import (
    summarize_order_cards,
)
from custom_components.parcel_hub.providers.amazon.parser import _describe
from custom_components.parcel_hub.registry import ParcelRegistry

STORE = "www.amazon.de"
ORDER = "302-0000001-0000001"

STATUS_SPAN = '<span class="item-card__primary-text--text-normal">Ankunft heute</span>'

UI_TEXTS = [
    "Nochmals kaufen",
    "Lieferung verfolgen",
    "Produktsupport erhalten",
    "Bestellung ansehen oder ändern",
    "Rückgabe oder Widerruf: Berechtigt bis 15. Januar 2028",
    "Zugestellt: 21. Dezember",
]


# --------------------------------------------------------------------------
# Hilfen
# --------------------------------------------------------------------------


class _FakeStore:
    def __init__(self, data=None):
        self._data = data

    async def async_load(self):
        return self._data

    async def async_save(self, data):
        self._data = data


def _registry(parcels=None) -> ParcelRegistry:
    registry = ParcelRegistry.__new__(ParcelRegistry)
    registry._store = _FakeStore()
    registry._parcels = parcels or {}
    registry._archive_days = 30
    return registry


def _entry(identity, provider, **extra):
    base = {
        "identity": identity,
        "provider": provider,
        "provider_id": identity,
        "tracking_number": None,
        "order_number": None,
        "description": None,
        "status": "delivered",
        "status_text": "Delivered",
        "status_time": None,
        "history": [],
    }
    base.update(extra)
    return base


def _card(*inner: str) -> str:
    """Annahme: Karte mit Wurzel <a class="item-card__link">."""
    return (
        f'<div data-order-id="{ORDER}"><a class="item-card__link">'
        + "".join(inner)
        + "</a></div>"
    )


def _fresh(description, status="delivered"):
    pid = f"{STORE}:{ORDER}"
    return Parcel(
        provider="amazon",
        provider_id=pid,
        order_number=ORDER,
        description=description,
        status=status,
    )


# --------------------------------------------------------------------------
# Bug 1: aktive Karten ohne Titel
# --------------------------------------------------------------------------


def test_active_card_img_alt_is_title():
    segment = _card(STATUS_SPAN, '<img src="x.jpg" alt="Kaffeetasse Keramik">')
    assert _describe(segment) == ("Kaffeetasse Keramik", "img_alt")  # ungefixt: (None, none)


def test_active_card_class_text_is_title():
    segment = _card('<span class="item-title">Teekanne</span>', STATUS_SPAN)
    assert _describe(segment) == ("Teekanne", "class_text")  # ungefixt: (None, none)


def test_active_card_status_and_logo_has_no_title():
    segment = _card(STATUS_SPAN, '<img src="l.png" alt="Amazon Logo">')
    assert _describe(segment) == (None, "none")


# --------------------------------------------------------------------------
# Bug 2: UI-Text als Titel
# --------------------------------------------------------------------------


@pytest.mark.parametrize("ui", UI_TEXTS)
@pytest.mark.parametrize("mode", ["aria", "title", "text"])
def test_ui_text_in_link_is_not_title(ui, mode):
    href = "/css/order-details?asin=B000000001"
    if mode == "aria":
        link = f'<a href="{href}" aria-label="{ui}"></a>'
    elif mode == "title":
        link = f'<a href="{href}" title="{ui}"></a>'
    else:
        link = f'<a href="{href}">{ui}</a>'
    segment = _card(STATUS_SPAN, link, '<img src="x.jpg" alt="Kaffeetasse">')
    assert _describe(segment) == ("Kaffeetasse", "img_alt")


def test_ui_links_do_not_count_as_more_articles():
    links = "".join(
        f'<a href="/dp/B00000000{i}" aria-label="{UI_TEXTS[i % len(UI_TEXTS)]}"></a>'
        for i in range(1, 7)
    )
    segment = _card(STATUS_SPAN, links, '<span class="item-title">Teekanne</span>')
    description, source = _describe(segment)
    assert description == "Teekanne", description  # ungefixt: UI-Text + weitere Artikel
    assert source == "class_text"


def test_data_item_title_is_exempt_from_ui_filter():
    segment = _card('<div data-item-title="Nochmals kaufen"></div>')
    assert _describe(segment) == ("Nochmals kaufen", "attr")


def test_product_name_with_phrase_word_inside_stays_title():
    segment = _card('<a href="/dp/B000000001" aria-label="Geschenkbox zum Kaufen"></a>')
    assert _describe(segment) == ("Geschenkbox zum Kaufen", "link_attr")


@settings(max_examples=20, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(ui=st.sampled_from(UI_TEXTS), alt=st.sampled_from(["Kaffeetasse", "Teekanne Glas"]))
def test_property_ui_text_never_becomes_title(ui, alt):
    segment = _card(
        STATUS_SPAN,
        f'<a href="/css/order-details?asin=B000000001" aria-label="{ui}"></a>',
        f'<img src="x.jpg" alt="{alt}">',
    )
    description, source = _describe(segment)
    assert description == alt
    assert source == "img_alt"


# --------------------------------------------------------------------------
# Bug 3: Register
# --------------------------------------------------------------------------


def test_terminal_entry_with_ui_text_description_is_replaced():
    fresh = _fresh("Kaffeetasse")
    registry = _registry(
        {
            fresh.identity: _entry(
                fresh.identity,
                "amazon",
                provider_id=fresh.provider_id,
                order_number=ORDER,
                description="Produktsupport erhalten",
            )
        }
    )
    registry.merge([fresh])
    stored = registry._parcels[fresh.identity]
    assert stored["description"] == "Kaffeetasse"  # ungefixt: UI-Text bleibt
    assert stored["status"] == "delivered"
    assert registry.last_merge_stats.get("enriched") == 1


def test_terminal_entry_with_valid_description_is_unchanged():
    fresh = _fresh("Teekanne")
    registry = _registry(
        {
            fresh.identity: _entry(
                fresh.identity,
                "amazon",
                provider_id=fresh.provider_id,
                order_number=ORDER,
                description="Kaffeetasse",
            )
        }
    )
    registry.merge([fresh])
    assert registry._parcels[fresh.identity]["description"] == "Kaffeetasse"
    assert registry.last_merge_stats.get("enriched") == 0


def test_active_entry_gets_fresh_title():
    fresh = _fresh("Kaffeetasse", status="out_for_delivery")
    registry = _registry(
        {
            fresh.identity: _entry(
                fresh.identity,
                "amazon",
                provider_id=fresh.provider_id,
                order_number=ORDER,
                status="out_for_delivery",
                status_text="Out for delivery",
            )
        }
    )
    registry.merge([fresh])
    assert registry._parcels[fresh.identity]["description"] == "Kaffeetasse"


def test_entry_not_delivered_by_provider_stays_unchanged():
    other = "302-0000002-0000002"
    old_id = f"amazon:order:{other}:{STORE}:{other}"
    old = _entry(old_id, "amazon", order_number=other, description="Gießkanne")
    fresh = _fresh("Kaffeetasse")
    registry = _registry({old_id: dict(old)})
    registry.merge([fresh])
    assert registry._parcels[old_id] == old


# --------------------------------------------------------------------------
# Bug 4: Diagnose
# --------------------------------------------------------------------------


def _summary_item(*inner):
    return summarize_order_cards("<html><body>" + _card(*inner) + "</body></html>")["items"][0]


def test_summary_has_class_counts_and_img_alt_count():
    item = _summary_item(
        STATUS_SPAN,
        '<span class="item-title row12345">Teekanne</span>',
        '<img src="x.jpg" alt="Kaffeetasse">',
        '<img src="y.jpg" alt="">',
    )
    assert "class_counts" in item, "class_counts fehlt"
    assert "img_alt_count" in item, "img_alt_count fehlt"
    text = str(item)
    assert "Teekanne" not in text and "Kaffeetasse" not in text
    assert not re.search(r"\d{3,}", text)


@pytest.mark.parametrize(
    "href,expected",
    [
        ("/css/order-details?asin=B000000001", "/css/order-details"),
        ("/your-orders/order-details?asin=B000000001", "/your-orders/order-details"),
        ("/unbekannter-slug/abc?asin=B000000001", "/*/*"),
    ],
)
def test_link_patterns_use_allowlist(href, expected):
    item = _summary_item(STATUS_SPAN, f'<a href="{href}" aria-label="Kaffeetasse"></a>')
    assert expected in item["link_patterns"], item["link_patterns"]
