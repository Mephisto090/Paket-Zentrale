"""Bug-Condition-Exploration für die Spec amazon-order-details-fix (Aufgabe 1).

Diese Tests kodieren das ERWARTETE Verhalten und MÜSSEN auf dem ungefixten
Code fehlschlagen. Das Scheitern belegt die Fehler. Nach dem Fix (Aufgabe 3)
sollen sie bestehen.

ANNAHME: Es gibt kein echtes Amazon-Markup. Das HTML unten ist erfunden.
Alle Bestellnummern, ASIN und Titel sind fiktiv.

# Feature: amazon-order-details-fix, Property 1: Bug Condition

**Validates: Requirements 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7, 1.8, 1.9, 1.10, 1.11**
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from custom_components.parcel_hub.models import Parcel
from custom_components.parcel_hub.providers.amazon import parser as parser_mod
from custom_components.parcel_hub.providers.amazon.diagnostics_log import (
    summarize_order_cards,
)
from custom_components.parcel_hub.providers.amazon.parser import parse_orders
from custom_components.parcel_hub.registry import ParcelRegistry

STORE = "www.amazon.de"
ORDER = "302-0000001-0000001"
ORDER2 = "302-0000002-0000002"
DIGITAL = "D01-0000001-0000001"
TODAY = datetime(2027, 1, 20, 12, 0)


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


def _registry(parcels=None, archive_days=30) -> ParcelRegistry:
    registry = ParcelRegistry.__new__(ParcelRegistry)
    registry._store = _FakeStore()
    registry._parcels = parcels or {}
    registry._archive_days = archive_days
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


def _card(order_id, *inner):
    # Annahme: Karte beginnt mit Bestellnummer als Attribut.
    return f'<div class="order-card" data-order-id="{order_id}">' + "".join(inner) + "</div>"


def _page(*cards) -> str:
    return "<html><body>" + "".join(cards) + "</body></html>"


def _parse(html, today=TODAY):
    class FixedDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return today

    with patch.object(parser_mod, "datetime", FixedDT):
        return parse_orders(html, STORE)


def _single(inner, today=TODAY):
    result = _parse(_page(_card(ORDER, inner)), today)
    assert len(result) == 1
    return result[0]


DIGITAL_CARD = _card(
    DIGITAL,
    "<span>Vorbestellt</span><span>Datum der Veröffentlichung: 29. Dezember 2027</span>",
)


# --------------------------------------------------------------------------
# Bug 1: Status
# --------------------------------------------------------------------------


def test_ankunft_morgen_is_in_transit():
    parcel = _single("<span>Ankunft morgen</span>")
    assert parcel.status == "in_transit", parcel.status  # ungefixt: unknown


def test_ankunft_morgen_with_digital_neighbour():
    result = _parse(_page(_card(ORDER, "<span>Ankunft morgen</span>"), DIGITAL_CARD))
    assert len(result) == 1
    assert result[0].status == "in_transit", result[0].status  # ungefixt: ordered


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Ankunft heute", "out_for_delivery"),
        ("Lieferung heute", "out_for_delivery"),
        ("Wird heute zugestellt", "out_for_delivery"),
        ("Nicht zugestellt", "problem"),
    ],
)
def test_status_phrases(text, expected):
    parcel = _single(f"<span>{text}</span>")
    assert parcel.status == expected, f"{text!r} -> {parcel.status}"


@settings(max_examples=20, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    phrase=st.sampled_from(
        [
            ("Ankunft morgen", "in_transit"),
            ("Lieferung morgen", "in_transit"),
            ("Ankunft heute", "out_for_delivery"),
            ("Wird heute zugestellt", "out_for_delivery"),
            ("Nicht zugestellt", "problem"),
        ]
    ),
    neighbour=st.booleans(),
)
def test_property_phrase_status_with_optional_digital_neighbour(phrase, neighbour):
    text, expected = phrase
    cards = [_card(ORDER, f"<span>{text}</span>")]
    if neighbour:
        cards.append(DIGITAL_CARD)
    result = _parse(_page(*cards))
    assert [p.status for p in result] == [expected]


def test_two_blocks_delivered_and_arriving():
    parcel = _single(
        "<div>Zugestellt: 16. Dezember</div><div>Ankunft morgen</div>"
    )
    assert parcel.status == "in_transit", parcel.status  # ungefixt: delivered
    assert parcel.estimated_delivery == datetime(2027, 1, 21)
    assert parcel.status_time is None


def test_ui_phrases_do_not_change_status():
    parcel = _single(
        "<span>Ankunft morgen</span>"
        "<span>Rückgabe oder Widerruf: Berechtigt bis 15. Januar 2028</span>"
        "<button>Widerruf, Rückgabe oder Ersatz</button>"
        "<button>Return or replace items</button>"
    )
    assert parcel.status == "in_transit", parcel.status  # ungefixt: returning


# --------------------------------------------------------------------------
# Bug 2: status_time
# --------------------------------------------------------------------------


def test_status_time_previous_year_across_new_year():
    parcel = _single("<span>Zugestellt: 21. Dezember</span>")
    assert parcel.status_time == datetime(2026, 12, 21), parcel.status_time


def test_status_time_same_year():
    parcel = _single("<span>Zugestellt: 21. Dezember</span>", today=datetime(2026, 12, 22))
    assert parcel.status_time == datetime(2026, 12, 21), parcel.status_time


def test_status_time_latest_of_two_delivered_blocks():
    parcel = _single(
        "<div>Zugestellt: 16. Dezember</div><div>Zugestellt: 18. Dezember</div>"
    )
    assert parcel.status == "delivered"
    assert parcel.status_time == datetime(2026, 12, 18), parcel.status_time


def test_status_time_invalid_date_is_none_without_error():
    parcel = _single(
        "<span>Zugestellt: 29. Februar</span>", today=datetime(2027, 3, 10)
    )
    assert parcel.status == "delivered"
    assert parcel.status_time is None


# --------------------------------------------------------------------------
# Bug 3: Titel
# --------------------------------------------------------------------------

STATUS = "<span>Ankunft morgen</span>"


@pytest.mark.parametrize(
    "markup,expected",
    [
        # Heute schon abgedeckt (Gegenprobe)
        (f'<a href="https://www.amazon.de/dp/B000000001">Kaffeetasse</a>', "Kaffeetasse"),
        (f'<a href="/-/de/dp/B000000001/ref=x">Kaffeetasse</a>', "Kaffeetasse"),
        (f'<a href="/gp/product/B000000001">Kaffeetasse</a>', "Kaffeetasse"),
        # Nicht abgedeckt
        (f"<a href=/dp/B000000001>Kaffeetasse</a>", "Kaffeetasse"),
        (f'<a href="/gp/aw/d/B000000002">Gießkanne</a>', "Gießkanne"),
        (
            '<a href="/dp/B000000002" aria-label="Gießkanne"><img src="x.jpg"></a>',
            "Gießkanne",
        ),
        (
            '<a href="/dp/B000000002"><img src="x.jpg" alt="Gießkanne"></a>',
            "Gießkanne",
        ),
        (
            '<a href="/dp/B000000004">Vorratsdose Vorratsdose…</a>',
            "Vorratsdose",
        ),
    ],
)
def test_title_forms(markup, expected):
    parcel = _single(STATUS + markup)
    assert parcel.description == expected, parcel.description


def test_two_distinct_asins_get_suffix():
    parcel = _single(
        STATUS
        + '<a href="/dp/B000000001">Kaffeetasse</a>'
        + '<a href="/dp/B000000003">Teekanne</a>'
    )
    assert parcel.description == "Kaffeetasse + 1 weiterer Artikel", parcel.description


def test_same_asin_in_image_and_text_link_counts_once():
    parcel = _single(
        STATUS
        + '<a href="/dp/B000000001"><img src="x.jpg" alt="Kaffeetasse"></a>'
        + '<a href="/dp/B000000001">Kaffeetasse</a>'
    )
    assert parcel.description == "Kaffeetasse", parcel.description


# --------------------------------------------------------------------------
# Bug 2: Register (Archivierung, Anreicherung)
# --------------------------------------------------------------------------


def test_amazon_delivered_without_status_time_is_archived_after_days():
    amazon_id = f"amazon:order:{ORDER}:{STORE}:{ORDER}"
    dhl_id = "dhl:tracking:000000000001"
    registry = _registry(
        {
            amazon_id: _entry(amazon_id, "amazon", order_number=ORDER),
            dhl_id: _entry(dhl_id, "dhl", tracking_number="000000000001"),
        }
    )
    now = datetime(2027, 1, 20, tzinfo=timezone.utc)
    with patch("custom_components.parcel_hub.registry.dt_util.utcnow", return_value=now):
        registry.archive_due()
    assert not registry._parcels[amazon_id].get("archived")
    later = now + timedelta(days=31)
    with patch("custom_components.parcel_hub.registry.dt_util.utcnow", return_value=later):
        registry.archive_due()
    assert registry._parcels[amazon_id].get("archived"), "Amazon nicht archiviert"
    assert not registry._parcels[dhl_id].get("archived"), "DHL darf nicht archiviert werden"


def test_merge_enriches_terminal_amazon_entry():
    pid = f"{STORE}:{ORDER}"
    parcel = Parcel(
        provider="amazon",
        provider_id=pid,
        order_number=ORDER,
        description="Kaffeetasse",
        status="delivered",
        status_time=datetime(2026, 12, 21),
    )
    registry = _registry({parcel.identity: _entry(parcel.identity, "amazon", provider_id=pid)})
    registry.merge([parcel])
    stored = registry._parcels[parcel.identity]
    assert stored["status"] == "delivered"
    assert stored["description"] == "Kaffeetasse"
    assert stored["status_time"] is not None
    assert registry.last_merge_stats.get("enriched") == 1


# --------------------------------------------------------------------------
# Bug 4: Diagnose
# --------------------------------------------------------------------------


def test_card_summary_has_link_and_block_diagnostics():
    html = _page(
        _card(
            ORDER,
            "<span>Ankunft morgen</span>",
            '<a href="/dp/B000000001"><img src="x.jpg"></a>',
            '<a href="/gp/aw/d/B000000003"><img src="y.jpg"></a>',
        ),
        DIGITAL_CARD,
    )
    summary = summarize_order_cards(html)
    item = summary["items"][0]
    for key in ("product_links", "product_links_text", "link_patterns", "blocks"):
        assert key in item, f"{key} fehlt in der Kartenzusammenfassung"
    assert "digital_skipped" in summary, "digital_skipped fehlt"
    patterns = str(item.get("link_patterns"))
    assert not re.search(r"\d{3,}", patterns)
    assert "B000000001" not in patterns
