"""Preservation-Tests für die Spec amazon-order-details-fix (Aufgabe 2).

Observation-first: Die Erwartungen wurden am UNGEFIXTEN Code beobachtet und
gelten für Eingaben ohne Bug-Bedingung. Sie müssen vor und nach dem Fix
bestehen.

ANNAHME: Es gibt kein echtes Amazon-Markup. Das HTML ist erfunden. Alle
Bestellnummern, Sendungsnummern und Titel sind fiktiv.

# Feature: amazon-order-details-fix, Property 2: Preservation

**Validates: Requirements 3.1, 3.2, 3.3, 3.4, 3.5, 3.6, 3.7, 3.8, 3.9, 3.10**
"""

from __future__ import annotations

import asyncio
import copy
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from custom_components.parcel_hub.const import (
    STATUS_DELIVERED,
    STATUS_IN_TRANSIT,
    STATUS_OUT_FOR_DELIVERY,
    STATUS_RETURNED,
)
from custom_components.parcel_hub.models import Parcel, ParcelEvent
from custom_components.parcel_hub.providers.amazon import parser as parser_mod
from custom_components.parcel_hub.providers.amazon.parser import parse_orders
from custom_components.parcel_hub.registry import ParcelRegistry
from custom_components.parcel_hub.sensor import _ActiveShipmentsSensor

from test_amazon_shipments_entity_preservation import _capture_logs, _fetch

RUNS = settings(
    max_examples=100,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)

STORE = "www.amazon.de"
TODAY = datetime(2027, 1, 20, 12, 0)


# --------------------------------------------------------------------------
# Strategien (nur erfundene Daten)
# --------------------------------------------------------------------------


def _order_id(a: int, b: int, c: int) -> str:
    return f"{a:03d}-{b:07d}-{c:07d}"


order_ids = st.builds(
    _order_id, st.integers(100, 999), st.integers(0, 9_999_999), st.integers(0, 9_999_999)
)
digital_ids = st.builds(
    lambda b, c: f"D01-{b:07d}-{c:07d}",
    st.integers(0, 9_999_999),
    st.integers(0, 9_999_999),
)
dhl_numbers = st.from_regex(r"[0-9]{12,20}", fullmatch=True)
tba_numbers = st.from_regex(r"TBA[0-9]{9,12}", fullmatch=True)
titles = st.sampled_from(["Kaffeetasse", "USB-Kabel", "Notizbuch", "Wasserflasche"])
accounts = st.one_of(st.none(), st.sampled_from(["konto", "test"]))

# Genau ein bisheriges Statuswort -> beobachteter (Status, Statustext).
WORD_CASES = [
    ("delivered", "delivered", "Delivered"),
    ("out for delivery", "out_for_delivery", "Out for delivery"),
    ("in zustellung", "out_for_delivery", "Out for delivery"),
    ("shipped", "in_transit", "In transit"),
    ("versandt", "in_transit", "In transit"),
    ("unterwegs", "in_transit", "In transit"),
    ("preparing", "preparing", "Preparing"),
    ("vorbereitet", "preparing", "Preparing"),
    ("ordered", "ordered", "Ordered"),
    ("bestellt", "ordered", "Ordered"),
    ("problem", "problem", "Problem"),
    ("delay", "problem", "Problem"),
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


def _registry(data=None, archive_days=30) -> ParcelRegistry:
    registry = ParcelRegistry.__new__(ParcelRegistry)
    registry._store = _FakeStore(data)
    registry._parcels = {}
    registry._archive_days = archive_days
    return registry


def _load(data) -> ParcelRegistry:
    registry = _registry(data)
    asyncio.run(registry.async_load())
    return registry


def _entry(identity, provider, **extra) -> dict:
    base = {
        "identity": identity,
        "provider": provider,
        "provider_id": identity,
        "tracking_number": None,
        "order_number": None,
        "description": None,
        "status": "delivered",
        "status_text": "x",
        "status_time": None,
        "history": [],
    }
    base.update(extra)
    return base


def _event(status=STATUS_IN_TRANSIT) -> ParcelEvent:
    return ParcelEvent(datetime(2025, 1, 2, 3, 4), status, "Ereignis")


def _parse(html, today=TODAY, account=None):
    class FixedDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return today

    with patch.object(parser_mod, "datetime", FixedDT):
        return parse_orders(html, STORE, account)


def _card(order_id, *, word, title=None, tracking=None, extra="") -> str:
    parts = [f'<div data-order-id="{order_id}">']
    if title:
        parts.append(f'<span data-item-title="{title}">{title}</span>')
    if tracking:
        parts.append(f'<span data-tracking-number="{tracking}">{tracking}</span>')
    parts.append(f"<span>{word}</span>")
    if extra:
        parts.append(f"<span>{extra}</span>")
    parts.append("</div>")
    return "".join(parts)


def _digital_card(order_id) -> str:
    # Annahme: Digitale Karte ohne Kartenmarker-Klasse.
    return f'<div data-order-id="{order_id}"><span>Abo</span></div>'


def _page(*cards) -> str:
    return "<html><body>" + "".join(cards) + "</body></html>"


# --------------------------------------------------------------------------
# 3.2 / 3.3 / 3.4 Parser: einfache Karten
# --------------------------------------------------------------------------


@RUNS
@given(
    order=order_ids,
    word_case=st.sampled_from(WORD_CASES),
    title=st.one_of(st.none(), titles),
    tracking=st.one_of(st.none(), tba_numbers),
    account=accounts,
)
def test_simple_card_keeps_status_title_identity(order, word_case, title, tracking, account):
    # Feature: amazon-order-details-fix, Property 2: Preservation
    word, status, status_text = word_case
    html = _page(_card(order, word=word, title=title, tracking=tracking))
    (parcel,) = _parse(html, account=account)
    assert parcel.provider == "amazon"
    assert parcel.provider_id == f"{STORE}:{order}"
    assert parcel.order_number == order
    assert parcel.identity == f"amazon:order:{order}:{STORE}:{order}"
    assert parcel.status == status
    assert parcel.status_text == status_text
    assert parcel.description == title
    assert parcel.tracking_number == tracking
    assert parcel.account == account
    assert parcel.estimated_delivery is None
    assert parcel.delivery_window is None
    assert parcel.status_time is None


@RUNS
@given(
    order=order_ids,
    word=st.sampled_from(["shipped", "versandt", "unterwegs"]),
    offset=st.sampled_from([("heute", 0), ("morgen", 1)]),
    window=st.booleans(),
)
def test_simple_card_keeps_estimated_delivery_and_window(order, word, offset, window):
    # Feature: amazon-order-details-fix, Property 2: Preservation
    rel, days = offset
    extra = f"Zustellung: {rel}" + (", zwischen 10:00 und 14:00" if window else "")
    html = _page(_card(order, word=word, extra=extra))
    (parcel,) = _parse(html)
    assert parcel.status == "in_transit"
    assert parcel.estimated_delivery == datetime(2027, 1, 20) + timedelta(days=days)
    assert parcel.delivery_window == ("10:00-14:00" if window else None)


@RUNS
@given(
    order=order_ids,
    day=st.integers(1, 28),
    month=st.sampled_from([("Mai", 5), ("Juni", 6), ("März", 3)]),
)
def test_simple_card_keeps_calendar_delivery_day(order, day, month):
    # Feature: amazon-order-details-fix, Property 2: Preservation
    name, number = month
    html = _page(_card(order, word="shipped", extra=f"Zustellung: {day}. {name}"))
    (parcel,) = _parse(html)
    assert parcel.estimated_delivery == datetime(2027, number, day)
    assert parcel.delivery_window is None


@RUNS
@given(order=order_ids, rel=st.sampled_from(["heute", "morgen"]))
def test_delivered_card_has_no_delivery_fields(order, rel):
    # Feature: amazon-order-details-fix, Property 2: Preservation
    html = _page(_card(order, word="delivered", extra=f"Zustellung: {rel}, zwischen 10:00 und 14:00"))
    (parcel,) = _parse(html)
    assert parcel.status == "delivered"
    assert parcel.estimated_delivery is None
    assert parcel.delivery_window is None


def test_data_title_attribute_keeps_priority_and_text():
    html = _page(
        f'<div data-order-id="302-0000001-0000001">'
        f'<span data-title="Kaffeetasse  Bohne">x</span>'
        f'<a href="/dp/B000000001">Teekanne</a><span>shipped</span></div>'
    )
    (parcel,) = _parse(html)
    assert parcel.description == "Kaffeetasse Bohne"


# --------------------------------------------------------------------------
# 3.1 Digitale Karten und physische Karten ohne digitalen Nachbarn
# --------------------------------------------------------------------------


@RUNS
@given(ids=st.lists(digital_ids, min_size=1, max_size=4, unique=True))
def test_digital_only_page_yields_no_entries(ids):
    # Feature: amazon-order-details-fix, Property 2: Preservation
    assert _parse(_page(*[_digital_card(i) for i in ids])) == []


@RUNS
@given(
    orders=st.lists(order_ids, min_size=1, max_size=4, unique=True),
    word_cases=st.lists(st.sampled_from(WORD_CASES), min_size=4, max_size=4),
)
def test_physical_cards_without_digital_neighbour_keep_order_and_status(orders, word_cases):
    # Feature: amazon-order-details-fix, Property 2: Preservation
    cards = [_card(o, word=w[0]) for o, w in zip(orders, word_cases)]
    result = _parse(_page(*cards))
    assert [p.order_number for p in result] == orders
    assert [p.status for p in result] == [w[1] for w in word_cases[: len(orders)]]


# --------------------------------------------------------------------------
# 3.5 DHL und Amazon mit status_time: Identität, Merge, archive_due
# --------------------------------------------------------------------------


@RUNS
@given(
    number=dhl_numbers,
    status=st.sampled_from([STATUS_DELIVERED, STATUS_RETURNED]),
    days_later=st.integers(0, 400),
)
def test_dhl_without_status_time_is_never_archived(number, status, days_later):
    # Feature: amazon-order-details-fix, Property 2: Preservation
    identity = f"dhl:tracking:{number}"
    registry = _registry()
    registry._parcels = {identity: _entry(identity, "dhl", tracking_number=number, status=status)}
    now = datetime(2027, 1, 20, tzinfo=timezone.utc) + timedelta(days=days_later)
    with patch("custom_components.parcel_hub.registry.dt_util.utcnow", return_value=now):
        assert registry.archive_due() == 0
        assert registry.archive_due() == 0
    assert not registry._parcels[identity].get("archived")
    assert "terminal_since" not in registry._parcels[identity]


@RUNS
@given(
    provider=st.sampled_from(["dhl", "amazon"]),
    status=st.sampled_from([STATUS_DELIVERED, STATUS_RETURNED]),
    age_days=st.integers(0, 90),
    archive_days=st.integers(1, 60),
    naive=st.booleans(),
)
def test_archive_due_with_status_time_is_unchanged(provider, status, age_days, archive_days, naive):
    # Feature: amazon-order-details-fix, Property 2: Preservation
    now = datetime(2027, 1, 20, 12, 0, tzinfo=timezone.utc)
    stamp = now - timedelta(days=age_days)
    raw = stamp.replace(tzinfo=None).isoformat() if naive else stamp.isoformat()
    identity = f"{provider}:test:1"
    registry = _registry(archive_days=archive_days)
    registry._parcels = {identity: _entry(identity, provider, status=status, status_time=raw)}
    with patch("custom_components.parcel_hub.registry.dt_util.utcnow", return_value=now):
        changed = registry.archive_due()
    due = age_days >= archive_days
    assert changed == (1 if due else 0)
    assert bool(registry._parcels[identity].get("archived")) is due


def test_archive_due_skips_active_and_archived_entries():
    now = datetime(2027, 1, 20, tzinfo=timezone.utc)
    old = (now - timedelta(days=100)).isoformat()
    registry = _registry()
    registry._parcels = {
        "a": _entry("a", "amazon", status=STATUS_IN_TRANSIT, status_time=old),
        "b": _entry("b", "dhl", status=STATUS_DELIVERED, status_time=old, archived=True),
        "c": _entry("c", "dhl", status=STATUS_DELIVERED, status_time="kaputt"),
    }
    with patch("custom_components.parcel_hub.registry.dt_util.utcnow", return_value=now):
        assert registry.archive_due() == 0
    assert not registry._parcels["a"].get("archived")
    assert not registry._parcels["c"].get("archived")


@RUNS
@given(number=dhl_numbers, status=st.sampled_from([STATUS_IN_TRANSIT, STATUS_OUT_FOR_DELIVERY]))
def test_dhl_merge_stores_snapshot_and_is_idempotent(number, status):
    # Feature: amazon-order-details-fix, Property 2: Preservation
    registry = _registry()
    parcel = Parcel("dhl", number, tracking_number=number, status=status, history=[_event()])
    registry.merge([parcel])
    identity = f"dhl:tracking:{number}"
    assert registry._parcels[identity] == parcel.as_dict(include_secret=True)
    before = copy.deepcopy(registry._parcels)
    registry.merge([parcel])
    assert registry._parcels == before
    assert "enriched" not in registry.last_merge_stats or registry.last_merge_stats["enriched"] == 0


# --------------------------------------------------------------------------
# 3.6 / 3.7 Terminal- und Archivschutz, aktive Einträge
# --------------------------------------------------------------------------


@RUNS
@given(order=order_ids, terminal=st.sampled_from([STATUS_DELIVERED, STATUS_RETURNED]))
def test_amazon_terminal_entry_is_protected_against_other_status(order, terminal):
    # Feature: amazon-order-details-fix, Property 2: Preservation
    pid = f"{STORE}:{order}"
    registry = _registry()
    registry.merge([Parcel("amazon", pid, order_number=order, status=terminal,
                           history=[_event(terminal)])])
    before = copy.deepcopy(registry.all()[0])
    registry.merge([Parcel("amazon", pid, order_number=order, status=STATUS_IN_TRANSIT)])
    (entry,) = registry.all()
    assert entry == before
    assert entry["status"] == terminal


@RUNS
@given(order=order_ids, terminal=st.sampled_from([STATUS_DELIVERED, STATUS_RETURNED]))
def test_amazon_terminal_entry_with_same_status_keeps_snapshot(order, terminal):
    # Feature: amazon-order-details-fix, Property 2: Preservation
    # Keine fehlenden Felder, die der frische Snapshot füllen könnte.
    pid = f"{STORE}:{order}"
    registry = _registry()
    parcel = Parcel("amazon", pid, order_number=order, status=terminal)
    registry.merge([parcel])
    before = copy.deepcopy(registry._parcels)
    registry.merge([parcel])
    assert registry._parcels == before


@RUNS
@given(order=order_ids)
def test_amazon_archived_entry_is_unchanged_by_merge(order):
    # Feature: amazon-order-details-fix, Property 2: Preservation
    pid = f"{STORE}:{order}"
    registry = _registry()
    registry.merge([Parcel("amazon", pid, order_number=order, status=STATUS_IN_TRANSIT)])
    registry.all()[0]["archived"] = True
    before = copy.deepcopy(registry._parcels)
    registry.merge([Parcel("amazon", pid, order_number=order, status=STATUS_DELIVERED,
                           description="Kaffeetasse", history=[_event(STATUS_DELIVERED)],
                           status_time=datetime(2026, 12, 21))])
    assert registry._parcels == before
    assert registry.visible() == []


@RUNS
@given(
    order=order_ids,
    first=st.sampled_from([STATUS_IN_TRANSIT, STATUS_OUT_FOR_DELIVERY]),
    second=st.sampled_from([STATUS_IN_TRANSIT, STATUS_OUT_FOR_DELIVERY, STATUS_DELIVERED]),
    title=titles,
)
def test_amazon_active_entry_is_replaced_by_new_snapshot(order, first, second, title):
    # Feature: amazon-order-details-fix, Property 2: Preservation
    pid = f"{STORE}:{order}"
    registry = _registry()
    registry.merge([Parcel("amazon", pid, order_number=order, status=first)])
    new = Parcel("amazon", pid, order_number=order, status=second, description=title)
    registry.merge([new])
    (entry,) = registry.all()
    assert entry == new.as_dict(include_secret=True)
    assert "terminal_since" not in entry


# --------------------------------------------------------------------------
# 3.8 Sensorattribute ohne terminal_since
# --------------------------------------------------------------------------

_SHIPMENT_KEYS = (
    "identity", "provider", "provider_id", "tracking_number", "order_number",
    "description", "status", "status_text", "location", "status_time",
    "estimated_delivery", "delivery_window", "pickup_location", "pickup_code",
    "return_status", "history", "account",
)


@RUNS
@given(
    order=order_ids,
    status=st.sampled_from(["delivered", "in_transit"]),
    stamp=st.one_of(st.none(), st.just("2027-01-01T00:00:00+00:00")),
)
def test_sensor_attributes_keep_keys_and_hide_terminal_since(order, status, stamp):
    # Feature: amazon-order-details-fix, Property 2: Preservation
    identity = f"amazon:order:{order}:{STORE}:{order}"
    entry = _entry(identity, "amazon", status=status, order_number=order,
                   provider_id=f"{STORE}:{order}")
    if stamp:
        entry["terminal_since"] = stamp
    sensor = _ActiveShipmentsSensor.__new__(_ActiveShipmentsSensor)
    sensor.coordinator = SimpleNamespace(
        data=[entry],
        provider_auth_stage="idle",
        last_update_success_time=None,
        provider_error=None,
        debug_logging=False,
        _debug=lambda *a, **k: None,
    )
    attributes = sensor.extra_state_attributes
    (shipment,) = attributes["shipments"]
    assert shipment == {k: entry[k] for k in _SHIPMENT_KEYS if entry.get(k) is not None}
    assert "terminal_since" not in shipment
    assert set(attributes) >= {"status_counts", "shipments", "provider_error", "auth_stage"}
    json.dumps(attributes)


# --------------------------------------------------------------------------
# 3.10 Register mit amazon:order:*-Einträgen laden
# --------------------------------------------------------------------------


@RUNS
@given(
    orders=st.lists(order_ids, min_size=0, max_size=5, unique=True),
    statuses=st.lists(
        st.sampled_from(["delivered", "in_transit", "returned", "ordered"]),
        min_size=5, max_size=5,
    ),
    with_time=st.lists(st.booleans(), min_size=5, max_size=5),
    with_terminal_since=st.lists(st.booleans(), min_size=5, max_size=5),
)
def test_amazon_order_register_is_unchanged_by_load(orders, statuses, with_time, with_terminal_since):
    # Feature: amazon-order-details-fix, Property 2: Preservation
    data = {}
    for order, status, timed, since in zip(orders, statuses, with_time, with_terminal_since):
        pid = f"{STORE}:{order}"
        identity = f"amazon:order:{order}:{pid}"
        extra = {}
        if timed:
            extra["status_time"] = "2026-12-21T00:00:00"
        if since:
            extra["terminal_since"] = "2027-01-01T00:00:00+00:00"
        data[identity] = _entry(identity, "amazon", provider_id=pid, order_number=order,
                                status=status, **extra)
    expected = copy.deepcopy(data)
    registry = _load(data)
    assert registry._parcels == expected
    again = _load(copy.deepcopy(registry._parcels))
    assert again._parcels == expected


# --------------------------------------------------------------------------
# 3.9 Diagnose: ohne debug_logging keine Strukturzeile
# --------------------------------------------------------------------------


def test_debug_off_writes_no_order_structure_line():
    with _capture_logs() as logs:
        parcels = _fetch(debug=False)
    assert [p.order_number for p in parcels] == ["302-0000001-0000001"]
    assert not [m for m in logs.messages if "amazon_order_structure" in m]
