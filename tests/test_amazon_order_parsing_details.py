"""Tests für Parser-Details und Diagnose der Spec amazon-order-parsing (Aufgabe 3.5).

Unit-Tests (Segmentierung, Status/Titel/Tracking je Karte, ``_delivery_day``,
``summarize_order_cards``, Katalog-Eintrag), Property 3 (Maskierung) und
Integrationstests mit ``FakeHttp`` (Mehrkarten-Seite, ``debug_logging`` an/aus).

ANNAHME: Es gibt keine echte Amazon-Beispielseite. Das gesamte Markup ist
erfunden und folgt den Karten-/Sendungs-Kontexten aus design.md. Alle
Bestellnummern, Titel, Namen, Adressen und E-Mail-Adressen sind fiktiv.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime
from types import SimpleNamespace

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from custom_components.parcel_hub.const import (
    CONF_AMAZON_APP,
    CONF_DEBUG_LOGGING,
    STATUS_DELIVERED,
    STATUS_IN_TRANSIT,
    STATUS_UNKNOWN,
)
from custom_components.parcel_hub.providers.amazon import diagnostics_log as dl
from custom_components.parcel_hub.providers.amazon.app_models import (
    AppRegistration,
    AppState,
)
from custom_components.parcel_hub.providers.amazon.parser import (
    _delivery_day,
    _segment_description,
    _segment_tracking,
    _split_order_cards,
    parse_orders,
)
from custom_components.parcel_hub.providers.amazon.provider import AmazonProvider
from custom_components.parcel_hub.registry import ParcelRegistry
from custom_components.parcel_hub.sensor import _NextDeliverySensor
from fakes import FakeHttp, FakeResponse

STORE = "www.amazon.de"
ORDER_A = "302-0000001-0000001"
ORDER_B = "302-0000002-0000002"
ORDER_C = "302-0000003-0000003"
FOREIGN = "999-0000000-0000000"
TODAY = datetime(2025, 5, 10)


def _card(order_id, *, status_text=None, title=None, tracking=None, delivery=None):
    """Erfundene Bestellkarte (Markup = Annahme)."""
    parts = [f'<div class="order-card" id="card-x" data-order-id="{order_id}">']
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


def _page(*cards: str) -> str:
    return '<html><body><div id="js-yo-main-content">' + "".join(cards) + "</div></body></html>"


# ---------------------------------------------------------------------------
# Segmentierung
# ---------------------------------------------------------------------------


def test_segmentation_keeps_first_occurrence_order_and_splits_per_card():
    html = _page(_card(ORDER_B, title="USB-Kabel"), _card(ORDER_A, title="Kaffeetasse"))
    segments = _split_order_cards(html)
    assert [oid for oid, _ in segments] == [ORDER_B, ORDER_A]
    assert "USB-Kabel" in segments[0][1] and "Kaffeetasse" not in segments[0][1]
    assert "Kaffeetasse" in segments[1][1] and "USB-Kabel" not in segments[1][1]


def test_segmentation_reads_text_context_bestellnr():
    html = f"<div>Bestellnr.</div><div>{ORDER_A}</div><p>Unterwegs</p>"
    assert [oid for oid, _ in _split_order_cards(html)] == [ORDER_A]


def test_segmentation_ignores_script_style_comment_nav_footer():
    html = (
        _card(ORDER_A)
        + f'<script>var a = {{"orderID": "{FOREIGN}"}};</script>'
        + f'<style>.x[data-order-id="{FOREIGN}"] {{}}</style>'
        + f'<!-- data-order-id="{FOREIGN}" -->'
        + f'<nav><a data-order-id="{FOREIGN}">x</a></nav>'
        + f'<footer>Bestellnr. {FOREIGN}</footer>'
    )
    assert [oid for oid, _ in _split_order_cards(html)] == [ORDER_A]


def test_segmentation_repeated_number_stays_in_first_segment():
    html = (
        _card(ORDER_A, title="Kaffeetasse")
        + f'<a href="/gp/your-account/order-details?orderID={ORDER_A}">Details</a>'
        + _card(ORDER_B, title="USB-Kabel")
    )
    segments = _split_order_cards(html)
    assert [oid for oid, _ in segments] == [ORDER_A, ORDER_B]
    assert "order-details" in segments[0][1]


def test_segmentation_fallback_ids_without_order_numbers():
    html = '<div class="order-card">a</div><div class="order-card">b</div>'
    assert [oid for oid, _ in _split_order_cards(html)] == ["html-1", "html-2"]
    assert [p.provider_id for p in parse_orders(html, STORE)] == [
        f"{STORE}:html-1",
        f"{STORE}:html-2",
    ]


def test_segmentation_empty_page_has_no_segments():
    assert _split_order_cards("<html><body>Nichts</body></html>") == []


# ---------------------------------------------------------------------------
# Status, Titel, Tracking je Karte
# ---------------------------------------------------------------------------


def test_title_from_product_link_when_no_attribute():
    segment = '<a href="/dp/B000000000">Gartenschere</a>'
    assert _segment_description(segment) == "Gartenschere"
    assert _segment_description("<span>kein Titel</span>") is None


def test_tracking_only_from_tracking_contexts():
    assert _segment_tracking("<b>Bestellt 1234567890123</b>") is None
    assert _segment_tracking('<a href="/x?trackingId=1234567890123">t</a>') == "1234567890123"
    assert _segment_tracking("<p>Sendungsnummer: <b>TBA000000009</b></p>") == "TBA000000009"
    assert _segment_tracking("<i>TBA000000008</i>") == "TBA000000008"


def test_parse_orders_per_card_values():
    html = _page(
        _card(ORDER_A, status_text="Zugestellt", title="Kaffeetasse"),
        _card(ORDER_B, status_text="Unterwegs", title="USB-Kabel", tracking="TBA000000001"),
        _card(ORDER_C),
    )
    by_order = {p.order_number: p for p in parse_orders(html, STORE, "konto")}
    assert by_order[ORDER_A].status == STATUS_DELIVERED
    assert by_order[ORDER_B].status == STATUS_IN_TRANSIT
    assert by_order[ORDER_B].tracking_number == "TBA000000001"
    assert by_order[ORDER_A].tracking_number is None
    assert by_order[ORDER_C].status == STATUS_UNKNOWN
    assert by_order[ORDER_C].status_text == "Unknown"
    assert by_order[ORDER_C].description is None
    assert all(p.raw == {} and p.account == "konto" for p in by_order.values())


# ---------------------------------------------------------------------------
# _delivery_day
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Zustellung: Mittwoch, 14. Mai", datetime(2025, 5, 14)),
        ("Voraussichtliche Lieferung: 3. Juni", datetime(2025, 6, 3)),
        ("Zustellung: heute", datetime(2025, 5, 10)),
        ("Lieferung morgen", datetime(2025, 5, 11)),
        ("Arriving tomorrow", datetime(2025, 5, 11)),
        ("Delivery today", datetime(2025, 5, 10)),
        ("Arriving Wednesday, May 14", datetime(2025, 5, 14)),
        ("Zustellung: 14.05.", datetime(2025, 5, 14)),
        ("Zustellung: 14.05.2025", datetime(2025, 5, 14)),
        ('<div data-delivery-date="2025-05-16T00:00:00Z">x</div>', datetime(2025, 5, 16)),
    ],
)
def test_delivery_day_unambiguous_forms(text, expected):
    assert _delivery_day(text, TODAY) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Zustellung: zwischen Mittwoch und Freitag",
        "Zustellung: zwischen 14. und 16. Mai",
        "Zustellung: 14.–16. Mai",
        "Lieferung bis 14. Mai",
        "Arriving between May 14 and May 16",
        "Zugestellt. Zustellung: 14. Mai",
        "Keine Angabe zur Lieferung",
        "",
    ],
)
def test_delivery_day_ambiguous_delivered_or_missing_is_none(text):
    assert _delivery_day(text, TODAY) is None


def test_delivery_day_year_rollover():
    assert _delivery_day("Zustellung: Freitag, 2. Januar", datetime(2025, 12, 30)) == datetime(2026, 1, 2)
    assert _delivery_day("Lieferung: 30. Dezember", datetime(2026, 1, 3)) == datetime(2025, 12, 30)


def test_delivery_day_result_is_naive_midnight_and_ignores_time_of_today():
    result = _delivery_day("Zustellung: morgen", datetime(2025, 5, 10, 17, 45))
    assert result == datetime(2025, 5, 11, 0, 0) and result.tzinfo is None


# ---------------------------------------------------------------------------
# summarize_order_cards
# ---------------------------------------------------------------------------


def test_summarize_order_cards_structure_and_flags():
    html = _page(
        _card(ORDER_A, status_text="Zugestellt", title="Geheimer Titel", tracking="TBA000000001"),
        _card(ORDER_B, delivery="Zustellung: morgen"),
    )
    summary = dl.summarize_order_cards(html)
    assert summary["cards"] == 2 and summary["shown"] == 2
    first, second = summary["items"]
    assert first["tag"] == "div" and first["classes"] == ["order-card"]
    assert first["markers"] == ["delivered"]
    assert (first["has_title"], first["has_tracking"], first["has_delivery_text"]) == (True, True, False)
    assert (second["has_title"], second["has_tracking"], second["has_delivery_text"]) == (False, False, True)
    assert "order-status" in first["text_classes"]
    assert "delivery-text" in second["text_classes"]
    flat = repr(summary)
    assert "Geheimer Titel" not in flat and "TBA000000001" not in flat and ORDER_A not in flat


def test_summarize_order_cards_limits_to_ten_but_counts_all():
    html = _page(*[_card(f"302-{i:07d}-0000001") for i in range(1, 13)])
    summary = dl.summarize_order_cards(html)
    assert summary["cards"] == 12 and summary["shown"] == 10 and len(summary["items"]) == 10


def test_summarize_order_cards_empty_and_non_string():
    assert dl.summarize_order_cards("<html></html>") == {
        "cards": 0, "shown": 0, "digital_skipped": "0", "items": [],
    }
    assert dl.summarize_order_cards(None)["cards"] == 0  # type: ignore[arg-type]


def test_summarize_order_cards_outputs_vocabulary_labels_not_free_text():
    html = _page(_card(ORDER_A, status_text="Ihr Paket von Frau Musterfrau ist unterwegs"))
    markers = dl.summarize_order_cards(html)["items"][0]["markers"]
    assert markers == ["in_transit"]


# ---------------------------------------------------------------------------
# Katalog-Eintrag
# ---------------------------------------------------------------------------


def _capturing_logger(name: str):
    records: list[logging.LogRecord] = []

    class _Handler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    logger = logging.getLogger(name)
    logger.handlers = [_Handler()]
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    return logger, records


def test_events_entry_amazon_order_structure():
    spec = dl.EVENTS["amazon_order_structure"]
    assert spec.step == 96
    assert spec.http is False and spec.warn is False
    assert spec.level == logging.WARNING
    assert {"store", "cards", "summary"} <= set(spec.fields)
    assert dl.EVENTS["amazon_orders_fetch"].level == logging.DEBUG  # andere Ereignisse unverändert


def test_event_strict_fields_reject_unknown_field_and_bad_type():
    logger, records = _capturing_logger("test.order_structure.strict")
    trace = dl.LoginTrace(strict=True, logger=logger)
    with pytest.raises(ValueError):
        trace.event("amazon_order_structure", "info", store="www.amazon.de", cards=1,
                    summary={}, html="<b>x</b>")
    with pytest.raises(ValueError):
        trace.event("amazon_order_structure", "info", store="www.amazon.de", cards="1", summary={})
    assert records == []


def test_event_is_written_at_warning_level():
    logger, records = _capturing_logger("test.order_structure.level")
    trace = dl.LoginTrace(strict=True, logger=logger)
    summary = dl.summarize_order_cards(_page(_card(ORDER_A)))
    trace.event("amazon_order_structure", "info", store="www.amazon.de", cards=1, summary=summary)
    assert len(records) == 1 and records[0].levelno == logging.WARNING
    assert "event=amazon_order_structure" in records[0].getMessage()


# ---------------------------------------------------------------------------
# Property 3: Maskierung der Kartenstruktur
# ---------------------------------------------------------------------------

NAME_MARKERS = ["Xaverine Quillfeder", "Ottokar Brandwurm", "Zorbulon Hasenpfeffer"]
ADDRESS_MARKERS = ["Quendelweg Hausnummer Sieben", "Nebelgasse Zweiter Stock", "Rosinenallee Hinterhof"]
EMAILS = ["xaverine@beispiel.invalid", "otto.k@example.invalid", "z.h+tag@mail.example.invalid"]
DIGIT_RUNS = ["123", "98765", "20250514", "1234567890123456"]


@st.composite
def _hostile_pages(draw):
    cards = []
    markers: list[str] = []
    for index in range(draw(st.integers(min_value=0, max_value=4))):
        name = draw(st.sampled_from(NAME_MARKERS))
        address = draw(st.sampled_from(ADDRESS_MARKERS))
        email = draw(st.sampled_from(EMAILS))
        digits = draw(st.sampled_from(DIGIT_RUNS))
        order = draw(st.from_regex(r"[0-9]{3}-[0-9]{7}-[0-9]{7}", fullmatch=True))
        status = draw(st.sampled_from(["Zugestellt", "Unterwegs", "Bestellt", ""]))
        markers += [name, address]
        cards.append(
            f'<div class="order-card c{digits}" id="card-{digits}" data-order-id="{order}" '
            f'data-recipient="{name}" data-addr="{address}">'
            f"<span class=\"order-status\">{status} {name}</span>"
            f"<p>Versand an {name}, {address}, {email}, Tel {digits}</p>"
            f'<span data-item-title="{name} {address}">{name}</span>'
            f"<span class=\"delivery-text\">Zustellung: Mittwoch, 14. Mai {digits}</span>"
            f"</div>"
        )
    return "<html><body>" + "".join(cards) + "</body></html>", markers


# Feature: amazon-order-parsing, Property 3: Diagnose - Maskierte Kartenstruktur nur im Debug-Modus
# **Validates: Requirements 2.7, 3.10**
@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(_hostile_pages())
def test_property_card_structure_line_is_masked(data):
    html, markers = data
    logger, records = _capturing_logger("test.order_structure.property")
    trace = dl.LoginTrace(strict=True, logger=logger)
    summary = dl.summarize_order_cards(html, trace.secrets)
    trace.event(
        "amazon_order_structure", "info", store="www.amazon.de",
        cards=int(summary["cards"]), summary=summary,
    )
    assert len(records) == 1
    line = dl.finalize_line(records[0].getMessage())
    assert not re.search(r"\d{3,}", line)
    assert not dl._EMAIL_LOOSE_RE.search(line) and "@" not in line
    for marker in markers:
        assert marker not in line
        assert all(word not in line for word in marker.split())
    # Der Rohtext der Seite taucht nicht auf: nur Struktur und Vokabular-Label.
    assert "Versand an" not in line and "Mittwoch" not in line


# ---------------------------------------------------------------------------
# Integration mit FakeHttp
# ---------------------------------------------------------------------------

REFRESH = "Atnr|refresh-secret-token"
MULTI_CARD_PAGE = _page(
    _card(ORDER_A, status_text="Zugestellt am 12. Mai", title="Kaffeetasse"),
    _card(ORDER_B, status_text="Unterwegs", title="USB-Kabel", tracking="TBA000000001",
          delivery="Zustellung: morgen"),
    _card(ORDER_C, status_text="Unterwegs", title="Notizbuch", delivery="Zustellung: heute"),
) + f'<script>{{"orderID":"{FOREIGN}"}}</script>'


def _app_config(stores: str, debug: bool) -> dict:
    state = AppState(
        registrations={
            store: AppRegistration(
                device_serial="SERIAL0123456789ABCDEF",
                device_name="Parcel Hub",
                refresh_token=REFRESH,
            )
            for store in stores.split(",")
        }
    )
    return {
        "provider": "amazon",
        "auth_method": "app",
        CONF_AMAZON_APP: state.to_dict(),
        "amazon_stores": stores,
        "account_name": "Test",
        CONF_DEBUG_LOGGING: debug,
    }


def _handler(method: str, url: str, kwargs: dict) -> FakeResponse:
    if method == "POST":
        domain = re.search(r"amazon\.[a-z.]+", url)
        cookies = {
            f".{domain.group(0) if domain else 'amazon.de'}": [
                {"Name": "session-id", "Value": "sid-value", "Path": "/", "Secure": True}
            ]
        }
        return FakeResponse(200, json_data={"response": {"tokens": {"cookies": cookies}}})
    return FakeResponse(200, body=MULTI_CARD_PAGE)


def _fetch(debug: bool, stores: str = "amazon.de"):
    provider = AmazonProvider(None, None, None, _app_config(stores, debug))

    async def run():
        # FakeHttp braucht eine laufende Event-Loop (CookieJar).
        return await provider.async_fetch(FakeHttp(_handler))

    return asyncio.run(run())


def _structure_lines(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if "event=amazon_order_structure" in r.getMessage()
    ]


def test_multi_card_page_gives_active_parcels_and_next_delivery():
    parcels = _fetch(debug=False)
    assert {p.order_number for p in parcels} == {ORDER_A, ORDER_B, ORDER_C}
    registry = ParcelRegistry.__new__(ParcelRegistry)
    registry._parcels = {}
    registry._archive_days = 30
    registry.merge(parcels)
    active = {p["order_number"] for p in registry.active()}
    assert active == {ORDER_B, ORDER_C}

    sensor = _NextDeliverySensor.__new__(_NextDeliverySensor)
    sensor.coordinator = SimpleNamespace(registry=registry)
    result = sensor._next()
    assert result is not None
    # "heute" (ORDER_C) ist früher als "morgen" (ORDER_B).
    assert result[1]["order_number"] == ORDER_C


def test_debug_logging_on_writes_exactly_one_structure_line_per_shop(caplog):
    caplog.set_level(logging.DEBUG, logger=dl.LOGGER.name)
    _fetch(debug=True, stores="amazon.de,amazon.fr")
    lines = _structure_lines(caplog)
    assert len(lines) == 2
    assert sum(" store=amazon.de " in line for line in lines) == 1
    assert sum(" store=amazon.fr " in line for line in lines) == 1
    for line in lines:
        assert not re.search(r"\d{3,}", line)
        assert "Kaffeetasse" not in line and "USB-Kabel" not in line and "Notizbuch" not in line
        assert ORDER_A not in line


def test_debug_logging_off_writes_no_structure_line(caplog):
    caplog.set_level(logging.DEBUG, logger=dl.LOGGER.name)
    _fetch(debug=False, stores="amazon.de,amazon.fr")
    assert _structure_lines(caplog) == []
    # Schritt-95-Zeile bleibt unverändert vorhanden.
    assert any("event=amazon_orders_fetch" in r.getMessage() for r in caplog.records)
