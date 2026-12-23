"""Preservation-Tests für die Spec amazon-active-card-title-fix (Aufgabe 2).

Observation-first: Die Erwartungen wurden am UNGEFIXTEN Code beobachtet und
gelten für Eingaben ohne Bug-Bedingung. Sie müssen vor und nach dem Fix
bestehen.

ANNAHME: Es gibt kein echtes Amazon-Markup. Das HTML ist erfunden. Alle
Bestellnummern, ASIN und Titel sind fiktiv.

# Feature: amazon-active-card-title-fix, Property 2: Preservation

**Validates: Requirements 3.1, 3.2, 3.3, 3.4, 3.5, 3.6, 3.7, 3.8**
"""

from __future__ import annotations

import copy

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from custom_components.parcel_hub.models import Parcel, ParcelEvent
from custom_components.parcel_hub.providers.amazon import diagnostics_log as dl
from custom_components.parcel_hub.providers.amazon.parser import _describe
from custom_components.parcel_hub.sensor import _ActiveShipmentsSensor  # noqa: F401

from test_amazon_order_details_preservation import (
    STORE,
    WORD_CASES,
    _digital_card,
    _entry,
    _page,
    _parse,
    _registry,
    order_ids,
    digital_ids,
)
from test_amazon_shipments_entity_preservation import (
    _capture_logs,
    _fetch,
    _order_page,
)

RUNS = settings(
    max_examples=100,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)

ORDER = "302-0000001-0000001"

# Titel ohne UI-Phrase am Anfang (inkl. Phrasenwort mitten im Text).
TITLES = [
    "Kaffeetasse Keramik",
    "Teekanne",
    "USB-Kabel 2m",
    "Geschenkbox zum Kaufen",
    "Notizbuch A5",
    "Wasserflasche Edelstahl",
]
ASINS = ["B000000001", "B000000002", "B000000003", "B000000004"]

titles = st.sampled_from(TITLES)


def _wrap(*inner: str) -> str:
    return f'<div data-order-id="{ORDER}">' + "".join(inner) + "</div>"


def _link(asin: str, title: str, mode: str) -> str:
    href = f"/dp/{asin}"
    if mode == "text":
        return f'<a href="{href}">{title}</a>'
    if mode == "title":
        return f'<a href="{href}" title="{title}"></a>'
    if mode == "aria":
        return f'<a href="{href}" aria-label="{title}"></a>'
    return f'<a href="{href}"><img src="x.jpg" alt="{title}"></a>'


MODES = {"text": "link", "title": "link_attr", "aria": "link_attr", "alt": "link_alt"}


# --------------------------------------------------------------------------
# 3.1 / 3.2 / 3.3 _describe
# --------------------------------------------------------------------------


@RUNS
@given(title=titles, other=titles)
def test_data_item_title_keeps_priority(title, other):
    # Feature: amazon-active-card-title-fix, Property 2: Preservation
    segment = _wrap(
        f'<span data-item-title="{title}">x</span>',
        _link(ASINS[0], other, "text"),
        f'<img src="x.jpg" alt="{other}">',
    )
    assert _describe(segment) == (title, "attr")


@RUNS
@given(title=titles, mode=st.sampled_from(sorted(MODES)))
def test_single_product_link_keeps_title_and_source(title, mode):
    # Feature: amazon-active-card-title-fix, Property 2: Preservation
    segment = _wrap(_link(ASINS[0], title, mode), "<span>shipped</span>")
    assert _describe(segment) == (title, MODES[mode])


@RUNS
@given(
    names=st.lists(titles, min_size=2, max_size=4, unique=True),
    mode=st.sampled_from(sorted(MODES)),
)
def test_more_articles_suffix_counts_distinct_asins(names, mode):
    # Feature: amazon-active-card-title-fix, Property 2: Preservation
    segment = _wrap(*[_link(a, n, mode) for a, n in zip(ASINS, names)])
    extra = len(names) - 1
    suffix = " + 1 weiterer Artikel" if extra == 1 else f" + {extra} weitere Artikel"
    assert _describe(segment) == (names[0] + suffix, MODES[mode])


@RUNS
@given(title=titles)
def test_same_asin_twice_adds_no_suffix(title):
    # Feature: amazon-active-card-title-fix, Property 2: Preservation
    segment = _wrap(_link(ASINS[0], title, "text"), _link(ASINS[0], title, "aria"))
    assert _describe(segment) == (title, "link")


@RUNS
@given(title=titles)
def test_link_text_wins_over_attr_and_alt(title):
    # Feature: amazon-active-card-title-fix, Property 2: Preservation
    segment = _wrap(
        f'<a href="/dp/{ASINS[0]}" aria-label="Teekanne Glas" title="Notizbuch">'
        f'{title}<img src="x.jpg" alt="USB-Kabel"></a>'
    )
    assert _describe(segment) == (title, "link")


@RUNS
@given(title=titles)
def test_doubled_title_with_ellipsis_is_tidied(title):
    # Feature: amazon-active-card-title-fix, Property 2: Preservation
    segment = _wrap(f'<a href="/dp/{ASINS[0]}">{title} {title}…</a>')
    assert _describe(segment) == (title, "link")


def test_product_name_with_phrase_word_inside_is_kept():
    segment = _wrap(_link(ASINS[0], "Geschenkbox zum Kaufen", "aria"))
    assert _describe(segment) == ("Geschenkbox zum Kaufen", "link_attr")


@RUNS
@given(
    word_case=st.sampled_from(WORD_CASES),
    extra=st.sampled_from(["", "Zustellung: morgen", "Zugestellt: 21. Dezember"]),
)
def test_card_without_any_title_hint_has_no_title(word_case, extra):
    # Feature: amazon-active-card-title-fix, Property 2: Preservation
    segment = _wrap(f"<span>{word_case[0]}</span>", f"<span>{extra}</span>")
    assert _describe(segment) == (None, "none")


def test_links_without_product_target_give_no_title():
    segment = _wrap('<a href="/gp/help">Hilfe</a>', "<span>shipped</span>")
    assert _describe(segment) == (None, "none")


# --------------------------------------------------------------------------
# 3.4 / 3.5 parse_orders: Titel, Status, Datumsfelder, Identität
# --------------------------------------------------------------------------


def _card_with(word, *, link=None, attr_title=None, extra=""):
    parts = [f'<div data-order-id="{ORDER}">']
    if attr_title:
        parts.append(f'<span data-item-title="{attr_title}">{attr_title}</span>')
    if link:
        parts.append(link)
    parts.append(f"<span>{word}</span>")
    if extra:
        parts.append(f"<span>{extra}</span>")
    parts.append("</div>")
    return "".join(parts)


@RUNS
@given(
    word_case=st.sampled_from(WORD_CASES),
    title=titles,
    mode=st.sampled_from(sorted(MODES)),
    extra=st.sampled_from(
        ["", "Zustellung: morgen", "Zustellung: heute, zwischen 10:00 und 14:00"]
    ),
)
def test_link_title_does_not_change_other_fields(word_case, title, mode, extra):
    # Feature: amazon-active-card-title-fix, Property 2: Preservation
    word, status, status_text = word_case
    plain = _parse(_page(_card_with(word, extra=extra)))
    linked = _parse(_page(_card_with(word, link=_link(ASINS[0], title, mode), extra=extra)))
    (a,) = plain
    (b,) = linked
    assert a.description is None
    assert b.description == title
    assert b.status == a.status == status
    assert b.status_text == a.status_text == status_text
    for field in (
        "status_time", "tracking_number", "estimated_delivery", "delivery_window",
        "provider_id", "order_number", "identity", "provider",
    ):
        assert getattr(a, field) == getattr(b, field), field
    assert b.provider_id == f"{STORE}:{ORDER}"
    assert b.identity == f"amazon:order:{ORDER}:{STORE}:{ORDER}"


@RUNS
@given(word_case=st.sampled_from(WORD_CASES), order=order_ids)
def test_card_without_hint_yields_entry_with_empty_description(word_case, order):
    # Feature: amazon-active-card-title-fix, Property 2: Preservation
    html = _page(f'<div data-order-id="{order}"><span>{word_case[0]}</span></div>')
    (parcel,) = _parse(html)
    assert parcel.description is None
    assert parcel.status == word_case[1]
    assert parcel.order_number == order


@RUNS
@given(ids=st.lists(digital_ids, min_size=1, max_size=3, unique=True), order=order_ids)
def test_digital_cards_still_yield_no_entry(ids, order):
    # Feature: amazon-active-card-title-fix, Property 2: Preservation
    cards = [_digital_card(i) for i in ids]
    cards.append(_card_with("shipped").replace(ORDER, order))
    result = _parse(_page(*cards))
    assert [p.order_number for p in result] == [order]


# --------------------------------------------------------------------------
# 3.6 merge
# --------------------------------------------------------------------------


def _parcel(description, status="delivered", **kw):
    return Parcel(
        "amazon", f"{STORE}:{ORDER}", order_number=ORDER,
        description=description, status=status, **kw,
    )


@RUNS
@given(old=titles, new=titles, status=st.sampled_from(["delivered", "returned"]))
def test_terminal_entry_with_valid_description_stays_unchanged(old, new, status):
    # Feature: amazon-active-card-title-fix, Property 2: Preservation
    registry = _registry()
    registry.merge([_parcel(old, status)])
    before = copy.deepcopy(registry._parcels)
    registry.merge([_parcel(new, status)])
    assert registry._parcels == before
    assert registry.last_merge_stats.get("enriched", 0) == 0


@RUNS
@given(title=titles, status=st.sampled_from(["delivered", "returned"]))
def test_terminal_entry_gets_empty_description_filled_without_status_change(title, status):
    # Feature: amazon-active-card-title-fix, Property 2: Preservation
    registry = _registry()
    registry.merge([_parcel(None, status)])
    registry.merge([_parcel(title, status)])
    (entry,) = registry.all()
    assert entry["description"] == title
    assert entry["status"] == status
    assert registry.last_merge_stats.get("enriched") == 1


@RUNS
@given(title=titles, first=titles)
def test_archived_entry_is_untouched_by_new_title(title, first):
    # Feature: amazon-active-card-title-fix, Property 2: Preservation
    registry = _registry()
    registry.merge([_parcel(first, "in_transit")])
    registry.all()[0]["archived"] = True
    registry.all()[0]["description"] = "Produktsupport erhalten"
    before = copy.deepcopy(registry._parcels)
    registry.merge([_parcel(title, "delivered")])
    assert registry._parcels == before


@RUNS
@given(first=st.one_of(st.none(), titles), second=titles)
def test_active_entry_is_replaced_by_fresh_snapshot(first, second):
    # Feature: amazon-active-card-title-fix, Property 2: Preservation
    registry = _registry()
    registry.merge([_parcel(first, "out_for_delivery")])
    fresh = _parcel(second, "out_for_delivery")
    registry.merge([fresh])
    (entry,) = registry.all()
    assert entry == fresh.as_dict(include_secret=True)


@RUNS
@given(old_order=order_ids, title=titles)
def test_entries_not_delivered_by_provider_stay_unchanged(old_order, title):
    # Feature: amazon-active-card-title-fix, Property 2: Preservation
    if old_order == ORDER:
        return
    registry = _registry()
    old = Parcel(
        "amazon", f"{STORE}:{old_order}", order_number=old_order,
        description="Gießkanne", status="delivered",
        history=[ParcelEvent(__import__("datetime").datetime(2025, 1, 2), "delivered", "x")],
    )
    registry.merge([old])
    snapshot = copy.deepcopy(registry._parcels[old.identity])
    registry.merge([_parcel(title, "in_transit")])
    assert registry._parcels[old.identity] == snapshot


def test_dhl_entry_unchanged_by_merge():
    registry = _registry()
    parcel = Parcel("dhl", "123456789012", tracking_number="123456789012",
                    status="in_transit", description="Kaffeetasse")
    registry.merge([parcel])
    before = copy.deepcopy(registry._parcels)
    registry.merge([parcel])
    assert registry._parcels == before
    assert registry._parcels[parcel.identity] == parcel.as_dict(include_secret=True)


# --------------------------------------------------------------------------
# 3.7 / 3.8 Sensorattribute, Diagnose
# --------------------------------------------------------------------------


def test_sensor_attribute_keys_are_unchanged():
    from test_amazon_order_details_preservation import _SHIPMENT_KEYS
    from types import SimpleNamespace

    identity = f"amazon:order:{ORDER}:{STORE}:{ORDER}"
    entry = _entry(identity, "amazon", status="in_transit", order_number=ORDER,
                   provider_id=f"{STORE}:{ORDER}", description="Kaffeetasse")
    sensor = _ActiveShipmentsSensor.__new__(_ActiveShipmentsSensor)
    sensor.coordinator = SimpleNamespace(
        data=[entry], provider_auth_stage="idle", last_update_success_time=None,
        provider_error=None, debug_logging=False, _debug=lambda *a, **k: None,
    )
    attributes = sensor.extra_state_attributes
    (shipment,) = attributes["shipments"]
    assert shipment == {k: entry[k] for k in _SHIPMENT_KEYS if entry.get(k) is not None}
    assert set(attributes) >= {"status_counts", "shipments", "provider_error", "auth_stage"}


_OLD_SUMMARY_KEYS = (
    "product_links", "product_links_text", "product_links_attr_only", "link_patterns",
    "blocks", "status_time_source", "title_source", "tracking_source", "delivery_source",
    "window_source", "status_marker", "tag", "id", "classes", "markers", "has_title",
    "has_tracking", "has_delivery_text", "children", "text_classes",
)


@RUNS
@given(title=titles, mode=st.sampled_from(sorted(MODES)))
def test_summary_keeps_existing_keys_and_title_source(title, mode):
    # Feature: amazon-active-card-title-fix, Property 2: Preservation
    html = "<html><body>" + _wrap(_link(ASINS[0], title, mode), "<span>shipped</span>") + "</body></html>"
    summary = dl.summarize_order_cards(html)
    assert {"cards", "shown", "digital_skipped", "items"} <= set(summary)
    (item,) = summary["items"]
    for key in _OLD_SUMMARY_KEYS:
        assert key in item, key
    assert item["title_source"] == MODES[mode]
    assert item["has_title"] is True
    assert item["link_patterns"] == ["/dp/*"]
    assert item["product_links"] == dl.fmt_count(1)
    assert title not in str(item)


def test_summary_digital_skipped_is_counted():
    html = "<html><body>" + _digital_card("D01-0000001-0000001") + "</body></html>"
    summary = dl.summarize_order_cards(html)
    assert summary["cards"] == 0
    assert summary["digital_skipped"] == dl.fmt_count(1)


def test_debug_off_writes_no_order_structure_line():
    with _capture_logs() as logs:
        parcels = _fetch(debug=False)
    assert [p.order_number for p in parcels] == [ORDER]
    assert not [m for m in logs.messages if "amazon_order_structure" in m]


def test_event_catalog_entry_for_structure_is_unchanged():
    spec = dl.EVENTS["amazon_order_structure"]
    assert spec.step == 96
    assert spec.http is False and spec.warn is False
    assert _order_page()  # Testseite verfügbar
