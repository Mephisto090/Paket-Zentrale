"""Preservation-Tests für die Spec amazon-shipments-entity-fix (Aufgabe 2).

Observation-first: Die Erwartungen unten wurden am UNGEFIXTEN Code beobachtet
und gelten für Eingaben ohne Bug-Bedingung. Sie müssen vor und nach dem Fix
bestehen. Es werden nur Eingaben abgedeckt, bei denen ``isBugCondition`` falsch ist:

* DHL-Parcels und DHL-Register,
* Amazon-Register ohne ``amazon:tracking:*``-Altlasten und ohne gleiche
  ``provider_id`` unter verschiedenen Identitäten,
* Amazon-Parcels ohne Sendungsnummer-Wechsel (Identität über die Bestellung),
* Amazon-Karten ohne Zeitfenster oder Datumszeitraum,
* Entitätsattribute, die vollständig serialisierbar sind,
* ausgeschaltetes ``debug_logging``.

ANNAHME: Es gibt kein echtes Amazon-Markup. Das HTML (``order-card``,
``data-order-id``, ``data-status`` ...) ist erfunden. Alle Bestellnummern,
Titel und Sendungsnummern sind fiktiv.

# Feature: amazon-shipments-entity-fix, Property 2: Preservation

**Validates: Requirements 3.1, 3.2, 3.3, 3.4, 3.5, 3.6, 3.7, 3.8, 3.9, 3.10**
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
from datetime import date, datetime, timedelta
from types import SimpleNamespace

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from custom_components.parcel_hub.const import (
    ACTIVE_STATUSES,
    ATTR_LAST_SUCCESS,
    CONF_AMAZON_APP,
    CONF_DEBUG_LOGGING,
    STATUS_DELIVERED,
    STATUS_IN_TRANSIT,
    STATUS_ORDERED,
    STATUS_OUT_FOR_DELIVERY,
    STATUS_PREPARING,
    STATUS_PROBLEM,
    STATUS_RETURNED,
    STATUS_UNKNOWN,
)
from custom_components.parcel_hub.coordinator import ParcelHubCoordinator
from custom_components.parcel_hub.models import Parcel, ParcelEvent
from custom_components.parcel_hub.providers.amazon import diagnostics_log as dl
from custom_components.parcel_hub.providers.amazon.app_models import (
    AppRegistration,
    AppState,
)
from custom_components.parcel_hub.providers.amazon.parser import parse_orders
from custom_components.parcel_hub.providers.amazon.provider import AmazonProvider
from custom_components.parcel_hub.providers.dhl.provider import DHLProvider
from custom_components.parcel_hub.registry import ParcelRegistry
from custom_components.parcel_hub.sensor import (
    _ActiveShipmentsSensor,
    _CountSensor,
    _NextDeliverySensor,
    _StatusSummarySensor,
)
from fakes import ORDER_PAGE, FakeHttp, FakeResponse

RUNS = settings(
    max_examples=100,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)

STORE = "www.amazon.de"
ALL_STATUSES = [
    STATUS_ORDERED,
    STATUS_PREPARING,
    STATUS_IN_TRANSIT,
    STATUS_OUT_FOR_DELIVERY,
    STATUS_DELIVERED,
    STATUS_PROBLEM,
    STATUS_RETURNED,
    STATUS_UNKNOWN,
]


# --------------------------------------------------------------------------
# Strategien (nur erfundene Daten)
# --------------------------------------------------------------------------


def _order_id(a: int, b: int, c: int) -> str:
    return f"{a:03d}-{b:07d}-{c:07d}"


order_ids = st.builds(
    _order_id, st.integers(100, 999), st.integers(0, 9_999_999), st.integers(0, 9_999_999)
)
dhl_numbers = st.from_regex(r"[0-9]{12,20}", fullmatch=True)
tba_numbers = st.from_regex(r"TBA[0-9]{9,12}", fullmatch=True)
titles = st.sampled_from(["Kaffeetasse", "USB-Kabel", "Notizbuch", "Wasserflasche"])
accounts = st.one_of(st.none(), st.sampled_from(["konto", "test", "familie"]))


# --------------------------------------------------------------------------
# Hilfen
# --------------------------------------------------------------------------


class _FakeStore:
    def __init__(self, data):
        self._data = data

    async def async_load(self):
        return self._data

    async def async_save(self, data):
        self._data = data


def _registry(data=None) -> ParcelRegistry:
    registry = ParcelRegistry.__new__(ParcelRegistry)
    registry._store = _FakeStore(data)
    registry._parcels = {}
    registry._archive_days = 30
    return registry


def _load(data) -> ParcelRegistry:
    registry = _registry(data)
    asyncio.run(registry.async_load())
    return registry


def _entry(identity, provider_id, *, provider, order=None, tracking=None,
           status="in_transit", **extra) -> dict:
    entry = {
        "identity": identity,
        "provider": provider,
        "provider_id": provider_id,
        "tracking_number": tracking,
        "order_number": order,
        "description": None,
        "status": status,
        "status_text": "x",
        "history": [],
    }
    entry.update(extra)
    return entry


def _event(text: str = "Ereignis", status: str = STATUS_IN_TRANSIT) -> ParcelEvent:
    return ParcelEvent(datetime(2025, 1, 2, 3, 4), status, text)


def _synthetic() -> list[ParcelEvent]:
    return [ParcelEvent(None, STATUS_DELIVERED, "Archiviert")]


def _sensor(data, *, auth_stage="idle", error=None, success="2025-01-01T00:00:00+00:00"):
    sensor = _ActiveShipmentsSensor.__new__(_ActiveShipmentsSensor)
    sensor.coordinator = SimpleNamespace(
        data=data,
        provider_auth_stage=auth_stage,
        last_update_success_time=success,
        provider_error=error,
        debug_logging=False,
        _debug=lambda *a, **k: None,
    )
    return sensor


def _coordinator_with(provider) -> ParcelHubCoordinator:
    coordinator = ParcelHubCoordinator.__new__(ParcelHubCoordinator)
    coordinator.provider = provider
    coordinator.provider_auth_stage = "idle"
    return coordinator


def _card(order_id, *, status_input, title, tracking=None, delivery=None) -> str:
    parts = [f'<div data-order-id="{order_id}" orderID="{order_id}">']
    parts.append(f'<span data-item-title="{title}">{title}</span>')
    if tracking:
        parts.append(f'<span data-tracking-number="{tracking}">{tracking}</span>')
    parts.append(f'<span data-status="{status_input}">{status_input}</span>')
    if delivery:
        parts.append(f'<span class="delivery-text">{delivery}</span>')
    parts.append("</div>")
    return "".join(parts)


class _Collect(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


class _capture_logs:
    """Sammelt alle Logzeilen (Root-Logger, Stufe DEBUG) ohne pytest-Fixture."""

    def __enter__(self) -> _Collect:
        self.handler = _Collect()
        self.root = logging.getLogger()
        self.old_level = self.root.level
        self.root.addHandler(self.handler)
        self.root.setLevel(logging.DEBUG)
        return self.handler

    def __exit__(self, *exc: object) -> None:
        self.root.removeHandler(self.handler)
        self.root.setLevel(self.old_level)


# --------------------------------------------------------------------------
# 3.1 DHL: Identität, Merge, Register, auth_stage
# --------------------------------------------------------------------------


@RUNS
@given(
    number=dhl_numbers,
    pad=st.text(" ", max_size=3),
    lower=st.booleans(),
    provider_id=st.text("abcdef0123456789-", min_size=1, max_size=12),
)
def test_dhl_identity_uses_normalized_tracking_number(number, pad, lower, provider_id):
    raw = pad + (number.lower() if lower else number) + pad
    parcel = Parcel("dhl", provider_id, tracking_number=raw)
    assert parcel.identity == f"dhl:tracking:{number.upper()}"
    assert parcel.as_dict()["identity"] == parcel.identity
    assert parcel.as_dict()["tracking_number"] == raw


def test_dhl_identity_fallbacks_without_tracking():
    assert Parcel("dhl", "pid-1", order_number="ab-1").identity == "dhl:order:AB-1:pid-1"
    assert Parcel("dhl", "pid-2").identity == "dhl:id:pid-2"


@RUNS
@given(
    number=dhl_numbers,
    status=st.sampled_from(sorted(ACTIVE_STATUSES)),
    with_history=st.booleans(),
)
def test_dhl_merge_stores_snapshot_and_is_idempotent(number, status, with_history):
    registry = _registry()
    history = [_event()] if with_history else []
    parcel = Parcel("dhl", number, tracking_number=number, status=status, history=history)
    result = registry.merge([parcel])
    assert result == [parcel]
    assert list(registry._parcels) == [f"dhl:tracking:{number}"]
    assert registry._parcels[parcel.identity] == parcel.as_dict(include_secret=True)
    before = copy.deepcopy(registry._parcels)
    registry.merge([parcel])
    assert registry._parcels == before


def test_dhl_merge_terminal_and_archive_rules():
    number = "000000000001"
    identity = f"dhl:tracking:{number}"

    # Zugestellt gespeichert, DHL meldet wieder aktiv mit synthetischer Historie:
    # der aktive Livezustand wird wiederhergestellt.
    registry = _registry()
    registry.merge([Parcel("dhl", number, tracking_number=number, status=STATUS_DELIVERED,
                           history=[_event(status=STATUS_DELIVERED)])])
    revived = Parcel("dhl", number, tracking_number=number, status=STATUS_IN_TRANSIT,
                     history=_synthetic())
    registry.merge([revived])
    assert registry._parcels[identity]["status"] == STATUS_IN_TRANSIT

    # Aktiv gespeichert, Archivmarker ohne echtes Ereignis: letzter aktiver Stand bleibt.
    registry = _registry()
    registry.merge([Parcel("dhl", number, tracking_number=number, status=STATUS_IN_TRANSIT,
                           history=[_event()])])
    registry.merge([Parcel("dhl", number, tracking_number=number, status=STATUS_DELIVERED,
                           history=_synthetic())])
    assert registry._parcels[identity]["status"] == STATUS_IN_TRANSIT

    # Zugestellt gespeichert, aktiver Snapshot mit echter Historie: terminal bleibt.
    registry = _registry()
    registry.merge([Parcel("dhl", number, tracking_number=number, status=STATUS_DELIVERED,
                           history=[_event(status=STATUS_DELIVERED)])])
    registry.merge([Parcel("dhl", number, tracking_number=number, status=STATUS_IN_TRANSIT,
                           history=[_event()])])
    assert registry._parcels[identity]["status"] == STATUS_DELIVERED

    # Archiviert bleibt archiviert.
    registry = _registry()
    registry.merge([Parcel("dhl", number, tracking_number=number, status=STATUS_IN_TRANSIT)])
    registry._parcels[identity]["archived"] = True
    registry.merge([Parcel("dhl", number, tracking_number=number, status=STATUS_OUT_FOR_DELIVERY)])
    assert registry._parcels[identity]["archived"] is True
    assert registry._parcels[identity]["status"] == STATUS_IN_TRANSIT
    assert registry.visible() == []

    # Leere neue Historie behält die gespeicherte Historie.
    registry = _registry()
    registry.merge([Parcel("dhl", number, tracking_number=number, status=STATUS_IN_TRANSIT,
                           history=[_event("alt")])])
    registry.merge([Parcel("dhl", number, tracking_number=number, status=STATUS_OUT_FOR_DELIVERY)])
    assert registry._parcels[identity]["status"] == STATUS_OUT_FOR_DELIVERY
    assert [h["text"] for h in registry._parcels[identity]["history"]] == ["alt"]


@RUNS
@given(
    numbers=st.lists(dhl_numbers, min_size=0, max_size=5, unique=True),
    statuses=st.lists(st.sampled_from(ALL_STATUSES), min_size=5, max_size=5),
    archived=st.lists(st.booleans(), min_size=5, max_size=5),
)
def test_dhl_register_is_unchanged_by_load(numbers, statuses, archived):
    data = {}
    for number, status, arch in zip(numbers, statuses, archived):
        identity = f"dhl:tracking:{number}"
        extra = {"archived": True} if arch else {}
        data[identity] = _entry(identity, number, provider="dhl", tracking=number,
                                status=status, **extra)
    expected = copy.deepcopy(data)
    registry = _load(data)
    assert registry._parcels == expected
    registry2 = _load(copy.deepcopy(registry._parcels))
    assert registry2._parcels == expected


def test_dhl_provider_has_no_auth_stage_and_coordinator_keeps_idle():
    provider = DHLProvider(None, None, None, {"dhl_client_id": "client-test"})
    assert not hasattr(provider, "auth_stage")
    coordinator = _coordinator_with(provider)
    coordinator._capture_provider_auth_stage()
    assert coordinator.provider_auth_stage == "idle"
    attributes = _sensor([], auth_stage=coordinator.provider_auth_stage).extra_state_attributes
    assert attributes["auth_stage"] == "idle"
    json.dumps(attributes)


@RUNS
@given(stage=st.text("abcdefghijklmnopqrstuvwxyz_", min_size=1, max_size=20))
def test_string_auth_stage_is_kept_unchanged(stage):
    coordinator = _coordinator_with(SimpleNamespace(auth_stage=stage))
    coordinator._capture_provider_auth_stage()
    assert coordinator.provider_auth_stage == stage
    assert _sensor([], auth_stage=stage).extra_state_attributes["auth_stage"] == stage


def test_provider_without_auth_stage_keeps_previous_value():
    coordinator = _coordinator_with(SimpleNamespace())
    coordinator.provider_auth_stage = "otp_requested"
    coordinator._capture_provider_auth_stage()
    assert coordinator.provider_auth_stage == "otp_requested"


# --------------------------------------------------------------------------
# 3.2 / 3.3 Amazon-Parser: Karten ohne Zeitfenster
# --------------------------------------------------------------------------

# (data-status-Eingabe, erwarteter Status, erwarteter Statustext)
STATUS_CASES = [
    ("Shipped", "in_transit", "In transit"),
    ("Unterwegs", "in_transit", "In transit"),
    ("Delivered", "delivered", "Delivered"),
    ("Zugestellt", "delivered", "Delivered"),
    ("Preparing", "preparing", "Preparing"),
    ("Bestellt", "ordered", "Ordered"),
]


@RUNS
@given(
    order=order_ids,
    title=titles,
    tracking=st.one_of(st.none(), tba_numbers),
    status_case=st.sampled_from(STATUS_CASES),
    account=accounts,
)
def test_parser_keeps_fields_for_cards_without_window(order, title, tracking, status_case, account):
    status_input, status, status_text = status_case
    html = _card(order, status_input=status_input, title=title, tracking=tracking)
    (parcel,) = parse_orders(html, STORE, account)
    assert parcel.provider == "amazon"
    assert parcel.provider_id == f"{STORE}:{order}"
    assert parcel.order_number == order
    assert parcel.description == title
    assert parcel.tracking_number == tracking
    assert parcel.status == status
    assert parcel.status_text == status_text
    assert parcel.estimated_delivery is None
    assert parcel.delivery_window is None
    assert parcel.account == account
    data = parcel.as_dict()
    assert data["tracking_number"] == tracking  # 3.3: Feld bleibt erhalten


@RUNS
@given(
    order=order_ids,
    title=titles,
    word=st.sampled_from(["heute", "morgen"]),
    status_input=st.sampled_from(["Shipped", "Unterwegs"]),
)
def test_parser_keeps_relative_delivery_day(order, title, word, status_input):
    html = _card(order, status_input=status_input, title=title,
                 delivery=f"Zustellung: {word}")
    before = datetime.now()
    (parcel,) = parse_orders(html, STORE, "konto")
    after = datetime.now()
    offset = 0 if word == "heute" else 1
    candidates = {
        datetime(d.year, d.month, d.day) + timedelta(days=offset) for d in (before, after)
    }
    assert parcel.estimated_delivery in candidates
    assert parcel.delivery_window is None
    assert parcel.status == "in_transit"


@RUNS
@given(
    order=order_ids,
    day=st.integers(1, 28),
    month=st.sampled_from([("Mai", 5), ("Juni", 6), ("März", 3), ("Oktober", 10)]),
    title=titles,
)
def test_parser_keeps_single_calendar_delivery_day(order, day, month, title):
    name, number = month
    html = _card(order, status_input="Shipped", title=title,
                 delivery=f"Voraussichtlich {day}. {name}")
    (parcel,) = parse_orders(html, STORE, None)
    assert parcel.estimated_delivery is not None
    assert (parcel.estimated_delivery.month, parcel.estimated_delivery.day) == (number, day)
    assert parcel.delivery_window is None


def test_parser_golden_value_for_existing_fixtures():
    (parcel,) = parse_orders(ORDER_PAGE, STORE, "konto")
    assert (parcel.provider_id, parcel.order_number) == (
        f"{STORE}:302-1234567-1234567",
        "302-1234567-1234567",
    )
    assert (parcel.status, parcel.status_text) == ("unknown", "Unknown")
    assert parcel.tracking_number is None and parcel.description is None
    assert parcel.estimated_delivery is None and parcel.delivery_window is None
    assert parcel.raw == {}


def test_parser_returns_multiple_cards_in_order():
    html = (
        _card("302-0000001-0000001", status_input="Zugestellt", title="Kaffeetasse")
        + _card("302-0000002-0000002", status_input="Shipped", title="USB-Kabel",
                tracking="TBA000000001")
    )
    first, second = parse_orders(html, STORE, None)
    assert (first.status, first.tracking_number) == ("delivered", None)
    assert (second.status, second.tracking_number) == ("in_transit", "TBA000000001")
    assert [first.description, second.description] == ["Kaffeetasse", "USB-Kabel"]


# --------------------------------------------------------------------------
# 3.4 Entität „Sendungen“: Schlüssel und Werte bei serialisierbaren Eingaben
# --------------------------------------------------------------------------

_SHIPMENT_KEYS = (
    "identity", "provider", "provider_id", "tracking_number", "order_number",
    "description", "status", "status_text", "location", "status_time",
    "estimated_delivery", "delivery_window", "pickup_location", "pickup_code",
    "return_status", "history", "account",
)

_text = st.text("abcdefghijklmnopqrstuvwxyz0123456789 -", min_size=1, max_size=12)
_parcel_dicts = st.fixed_dictionaries(
    {"identity": _text, "provider": st.sampled_from(["amazon", "dhl"]),
     "status": st.sampled_from(ALL_STATUSES)},
    optional={
        "provider_id": _text,
        "tracking_number": st.one_of(st.none(), _text),
        "order_number": _text,
        "description": st.one_of(st.none(), _text),
        "status_text": _text,
        "location": _text,
        "status_time": st.just("2025-01-02T03:04:00+00:00"),
        "estimated_delivery": st.just("2025-01-03T00:00:00"),
        "delivery_window": st.one_of(st.none(), st.just("10:00-14:00")),
        "pickup_location": _text,
        "pickup_code": _text,
        "return_status": _text,
        "history": st.lists(
            st.fixed_dictionaries({"timestamp": st.none(), "status": _text, "text": _text}),
            max_size=3,
        ),
        "account": _text,
        "archived": st.booleans(),  # kein Attributschlüssel, darf nicht erscheinen
    },
)


@RUNS
@given(
    data=st.lists(_parcel_dicts, max_size=6),
    stage=st.sampled_from(["idle", "session_created", "otp_requested"]),
    error=st.one_of(st.none(), _text),
)
def test_entity_attributes_keep_keys_and_values(data, stage, error):
    sensor = _sensor(data, auth_stage=stage, error=error)
    attributes = sensor.extra_state_attributes
    expected_counts: dict[str, int] = {}
    for parcel in data:
        expected_counts[parcel["status"]] = expected_counts.get(parcel["status"], 0) + 1
    expected_shipments = [
        {key: parcel[key] for key in _SHIPMENT_KEYS
         if key in parcel and parcel[key] is not None}
        for parcel in data
    ]
    assert set(attributes) == {
        "status_counts", "shipments", ATTR_LAST_SUCCESS, "provider_error", "auth_stage"
    }
    assert attributes["status_counts"] == expected_counts
    assert attributes["shipments"] == expected_shipments
    assert attributes[ATTR_LAST_SUCCESS] == "2025-01-01T00:00:00+00:00"
    assert attributes["provider_error"] == error
    assert attributes["auth_stage"] == stage
    assert sensor.native_value == len(data)
    json.dumps(attributes)


def test_entity_attributes_without_data():
    sensor = _sensor(None)
    assert sensor.native_value == 0
    attributes = sensor.extra_state_attributes
    assert attributes["status_counts"] == {} and attributes["shipments"] == []


# --------------------------------------------------------------------------
# 3.5 / 3.9 Amazon mit stabiler Identität: Merge, Schutz, Sensoren
# --------------------------------------------------------------------------


@RUNS
@given(order=order_ids, tracking=st.one_of(st.none(), tba_numbers), title=titles)
def test_amazon_merge_keeps_snapshot_fields_and_is_idempotent(order, tracking, title):
    registry = _registry()
    parcel = Parcel("amazon", f"{STORE}:{order}", order_number=order, tracking_number=tracking,
                    description=title, status=STATUS_IN_TRANSIT)
    registry.merge([parcel])
    registry.merge([parcel])
    entries = registry.all()
    assert len(entries) == 1
    assert entries[0]["tracking_number"] == tracking  # 3.3
    assert entries[0]["order_number"] == order
    assert entries[0]["provider_id"] == f"{STORE}:{order}"
    assert entries[0]["description"] == title


@RUNS
@given(order=order_ids, terminal=st.sampled_from([STATUS_DELIVERED, STATUS_RETURNED]))
def test_amazon_terminal_and_archived_entries_are_protected(order, terminal):
    pid = f"{STORE}:{order}"
    # Terminal mit Historie, aktiver Snapshot ohne Historie: terminal bleibt.
    registry = _registry()
    registry.merge([Parcel("amazon", pid, order_number=order, status=terminal,
                           history=[_event(status=terminal)])])
    registry.merge([Parcel("amazon", pid, order_number=order, status=STATUS_IN_TRANSIT)])
    (entry,) = registry.all()
    assert entry["status"] == terminal

    # Archiviert bleibt archiviert und unsichtbar.
    registry = _registry()
    registry.merge([Parcel("amazon", pid, order_number=order, status=STATUS_IN_TRANSIT)])
    registry.all()[0]["archived"] = True
    registry.merge([Parcel("amazon", pid, order_number=order, status=STATUS_OUT_FOR_DELIVERY)])
    (entry,) = registry.all()
    assert entry["archived"] is True and entry["status"] == STATUS_IN_TRANSIT
    assert registry.visible() == [] and registry.active() == []


@RUNS
@given(
    orders=st.lists(order_ids, min_size=1, max_size=6, unique=True),
    statuses=st.lists(st.sampled_from(ALL_STATUSES), min_size=6, max_size=6),
    archived=st.lists(st.booleans(), min_size=6, max_size=6),
)
def test_count_and_summary_sensors_follow_the_register(orders, statuses, archived):
    registry = _registry()
    for order, status, arch in zip(orders, statuses, archived):
        registry.merge([Parcel("amazon", f"{STORE}:{order}", order_number=order, status=status)])
        if arch:
            registry.all()[-1]["archived"] = True
    entries = registry.all()
    coordinator = SimpleNamespace(registry=registry)

    for status in (STATUS_DELIVERED, STATUS_OUT_FOR_DELIVERY, STATUS_PROBLEM):
        sensor = _CountSensor.__new__(_CountSensor)
        sensor.coordinator = coordinator
        sensor._status = status
        expected = sum(1 for e in entries if e["status"] == status and not e.get("archived"))
        assert sensor.native_value == expected

    summary = _StatusSummarySensor.__new__(_StatusSummarySensor)
    summary.coordinator = coordinator
    visible = [e for e in entries if not e.get("archived")]
    assert summary.native_value == len(visible)
    attributes = summary.extra_state_attributes
    assert attributes["active_count"] == len(registry.active())
    assert attributes["archived_count"] == len(entries) - len(visible)
    assert sum(attributes["status_counts"].values()) == len(visible)


def test_next_delivery_uses_earliest_active_estimate():
    registry = _registry()
    far = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=5)
    near = far - timedelta(days=3)
    for order, when, status in (
        ("302-0000001-0000001", far, STATUS_IN_TRANSIT),
        ("302-0000002-0000002", near, STATUS_OUT_FOR_DELIVERY),
        ("302-0000003-0000003", near - timedelta(days=1), STATUS_DELIVERED),
    ):
        registry.merge([Parcel("amazon", f"{STORE}:{order}", order_number=order,
                               status=status, estimated_delivery=when)])
    sensor = _NextDeliverySensor.__new__(_NextDeliverySensor)
    sensor.coordinator = SimpleNamespace(registry=registry)
    result = sensor._next()
    assert result is not None
    assert result[1]["order_number"] == "302-0000002-0000002"
    value = sensor.native_value
    assert type(value) is date and value == near.date()
    assert sensor.extra_state_attributes["estimated_delivery"] == near.isoformat()
    assert sensor.device_class == "date"


def test_next_delivery_empty_state_is_none():
    sensor = _NextDeliverySensor.__new__(_NextDeliverySensor)
    sensor.coordinator = SimpleNamespace(registry=_registry())
    assert sensor.native_value is None
    assert sensor.extra_state_attributes == {}


def test_next_delivery_midnight_today_is_still_today():
    registry = _registry()
    midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    registry.merge([Parcel("amazon", f"{STORE}:302-0000009-0000009",
                           order_number="302-0000009-0000009",
                           status=STATUS_IN_TRANSIT, estimated_delivery=midnight)])
    sensor = _NextDeliverySensor.__new__(_NextDeliverySensor)
    sensor.coordinator = SimpleNamespace(registry=registry)
    assert sensor.native_value == midnight.date()


# --------------------------------------------------------------------------
# 3.10 Amazon-Register ohne Altlasten bleibt beim Laden unverändert
# --------------------------------------------------------------------------


@RUNS
@given(
    orders=st.lists(order_ids, min_size=0, max_size=6, unique=True),
    trackings=st.lists(st.one_of(st.none(), tba_numbers), min_size=6, max_size=6),
    statuses=st.lists(st.sampled_from(ALL_STATUSES), min_size=6, max_size=6),
    dhl=st.lists(dhl_numbers, max_size=3, unique=True),
    with_id_entry=st.booleans(),
)
def test_clean_amazon_register_is_unchanged_by_load_and_second_load(
    orders, trackings, statuses, dhl, with_id_entry
):
    data = {}
    for order, tracking, status in zip(orders, trackings, statuses):
        pid = f"{STORE}:{order}"
        identity = f"amazon:order:{order}:{pid}"
        data[identity] = _entry(identity, pid, provider="amazon", order=order,
                                tracking=tracking, status=status)
    if with_id_entry:
        pid = f"{STORE}:html-1"
        data[f"amazon:id:{pid}"] = _entry(f"amazon:id:{pid}", pid, provider="amazon")
    for number in dhl:
        data[f"dhl:tracking:{number}"] = _entry(
            f"dhl:tracking:{number}", number, provider="dhl", tracking=number
        )
    expected = copy.deepcopy(data)
    registry = _load(data)
    assert registry._parcels == expected
    # Zweimaliges Laden ändert nichts.
    again = _load(copy.deepcopy(registry._parcels))
    assert again._parcels == expected
    assert [e["identity"] for e in again.all()] == [e["identity"] for e in registry.all()]


# --------------------------------------------------------------------------
# 3.6 Statuswechsel-Erkennung
# --------------------------------------------------------------------------


def _change_fake(register: dict, first_update_done: bool) -> SimpleNamespace:
    return SimpleNamespace(
        registry=SimpleNamespace(snapshot=lambda: copy.deepcopy(register)),
        _first_update_done=first_update_done,
    )


@RUNS
@given(
    keys=st.lists(order_ids, min_size=1, max_size=5, unique=True),
    now=st.lists(st.sampled_from(ALL_STATUSES), min_size=5, max_size=5),
    before=st.lists(st.one_of(st.none(), st.sampled_from(ALL_STATUSES)), min_size=5, max_size=5),
    archived=st.lists(st.booleans(), min_size=5, max_size=5),
    first_done=st.booleans(),
)
def test_status_changes_report_only_real_changes(keys, now, before, archived, first_done):
    register = {}
    previous = {}
    expected = []
    for key, status, old, arch in zip(keys, now, before, archived):
        identity = f"amazon:order:{key}:{STORE}:{key}"
        register[identity] = _entry(identity, f"{STORE}:{key}", provider="amazon",
                                    order=key, status=status, archived=arch)
        if old is not None:
            previous[identity] = old
        if arch:
            continue
        if old is None and not first_done:
            continue
        if old == status:
            continue
        expected.append((identity, status, old))
    fake = _change_fake(register, first_done)
    changes = ParcelHubCoordinator._detect_status_changes(fake, previous)
    assert [(c["identity"], c["status"], c["previous_status"]) for c in changes] == expected
    assert all(c["event_type"] == c["status"] for c in changes)


# --------------------------------------------------------------------------
# 3.7 / 3.8 Debug ausgeschaltet
# --------------------------------------------------------------------------


def _app_config(debug: bool) -> dict:
    state = AppState(
        registrations={
            "amazon.de": AppRegistration(
                device_serial="SERIAL0123456789ABCDEF",
                device_name="Parcel Hub",
                refresh_token="Atnr|refresh-secret-token",
            )
        }
    )
    return {
        "provider": "amazon",
        "auth_method": "app",
        CONF_AMAZON_APP: state.to_dict(),
        "amazon_stores": "amazon.de",
        "account_name": "Test",
        CONF_DEBUG_LOGGING: debug,
    }


def _order_page() -> str:
    return "<html><body>" + _card(
        "302-0000001-0000001", status_input="Shipped", title="Kaffeetasse",
        delivery="Zustellung: morgen",
    ) + "</body></html>"


def _handler(method: str, url: str, kwargs: dict) -> FakeResponse:
    if method == "POST":
        cookies = {".amazon.de": [{"Name": "session-id", "Value": "sid-value",
                                   "Path": "/", "Secure": True}]}
        return FakeResponse(200, json_data={"response": {"tokens": {"cookies": cookies}}})
    return FakeResponse(200, body=_order_page())


def _fetch(debug: bool):
    provider = AmazonProvider(None, None, None, _app_config(debug))

    async def run():
        return await provider.async_fetch(FakeHttp(_handler))

    return asyncio.run(run())


def test_debug_off_writes_no_order_structure_line():
    with _capture_logs() as logs:
        parcels = _fetch(debug=False)
    assert [p.order_number for p in parcels] == ["302-0000001-0000001"]
    assert not [m for m in logs.messages if "amazon_order_structure" in m]


def test_debug_on_still_writes_one_order_structure_line_with_existing_keys():
    with _capture_logs() as logs:
        _fetch(debug=True)
    lines = [m for m in logs.messages if "event=amazon_order_structure" in m]
    assert len(lines) == 1
    for key in ("has_title", "has_tracking", "has_delivery_text", "markers"):
        assert key in lines[0]


def test_card_summary_keeps_existing_keys():
    item = dl.summarize_order_cards(_order_page())["items"][0]
    for key in ("tag", "id", "classes", "markers", "has_title", "has_tracking",
                "has_delivery_text", "children", "text_classes"):
        assert key in item
    assert item["has_title"] is True and item["has_tracking"] is False
    assert item["has_delivery_text"] is True


def test_event_catalog_entry_is_unchanged():
    spec = dl.EVENTS["amazon_order_structure"]
    assert spec.step == 96
    assert spec.http is False and spec.warn is False
    assert spec.level == logging.WARNING
    assert dict(spec.fields)["store"] == "token" and dict(spec.fields)["cards"] == "count"


class _Provider:
    """Provider-Stand-in für einen vollständigen Koordinatorlauf."""

    auth_stage = "idle"
    session_data = {}

    def __init__(self, parcels) -> None:
        self._parcels = parcels

    def timeout(self):
        return None

    async def async_fetch(self, _session):
        return self._parcels


def _run_update(debug: bool, parcels, registry: ParcelRegistry):
    saved: list[dict] = []

    async def save() -> None:
        saved.append(copy.deepcopy(registry._parcels))

    registry.async_save = save  # type: ignore[method-assign]
    fake = SimpleNamespace(
        provider=_Provider(parcels),
        provider_name="amazon",
        registry=registry,
        status_changes=[],
        provider_error="alt",
        authentication_required=True,
        provider_auth_stage="idle",
        last_update_success_time=None,
        provider_status_counts={},
        registry_status_counts={},
        registry_active_count=0,
        registry_visible_count=0,
        _first_update_done=False,
        debug_logging=debug,
    )
    fake._debug = lambda *a, **k: ParcelHubCoordinator._debug(fake, *a, **k)
    fake._capture_provider_auth_stage = lambda: ParcelHubCoordinator._capture_provider_auth_stage(fake)
    fake._persist_provider_session = lambda: None
    fake._detect_status_changes = lambda prev: ParcelHubCoordinator._detect_status_changes(fake, prev)
    visible = asyncio.run(ParcelHubCoordinator._async_update_data(fake))
    return fake, visible, saved


def test_debug_off_coordinator_run_writes_no_debug_lines_and_keeps_results():
    registry = _registry({})
    parcels = [
        Parcel("amazon", f"{STORE}:302-0000001-0000001", order_number="302-0000001-0000001",
               status=STATUS_IN_TRANSIT),
        Parcel("dhl", "000000000001", tracking_number="000000000001", status=STATUS_DELIVERED,
               history=[_event(status=STATUS_DELIVERED)]),
    ]
    with _capture_logs() as logs:
        fake, visible, saved = _run_update(False, parcels, registry)
    assert not [m for m in logs.messages if "Parcel Hub debug" in m]
    assert len(visible) == 2 and len(saved) == 1
    assert fake.provider_error is None and fake.authentication_required is False
    assert fake.provider_auth_stage == "idle"
    assert fake.registry_visible_count == 2 and fake.registry_active_count == 1
    assert fake.registry_status_counts == {STATUS_IN_TRANSIT: 1, STATUS_DELIVERED: 1}
    assert fake.provider_status_counts == {STATUS_IN_TRANSIT: 1, STATUS_DELIVERED: 1}
    assert fake.status_changes == []  # erster Lauf: Bestand ist kein Ereignis


def test_debug_on_coordinator_still_writes_existing_progress_lines():
    registry = _registry({})
    with _capture_logs() as logs:
        _run_update(True, [], registry)
    events = [m for m in logs.messages if "Parcel Hub debug" in m]
    for name in ("update_started", "provider_fetch_finished", "update_finished"):
        assert any(f"event={name}" in m for m in events), name
