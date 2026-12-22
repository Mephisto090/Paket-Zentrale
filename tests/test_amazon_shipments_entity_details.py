"""Zusätzliche Unit-, Property- und Integrationstests (Spec amazon-shipments-entity-fix, Aufgabe 3.5).

Alle Daten sind erfunden (Bestellnummern wie ``302-0000001-0000001``, Titel wie
„Kaffeetasse“, Sendungsnummern wie ``TBA000000001`` und ``4294967295``).

ANNAHME: Es gibt kein echtes Amazon-Markup. Das HTML (``data-order-id``,
``data-item-title``, ``data-status`` ...) ist erfunden.

Die Integrationstests nutzen den echten ``AmazonProvider`` mit ``FakeHttp``, die
echte ``ParcelRegistry`` mit einem Fake-Store und die echten Methoden von
``ParcelHubCoordinator``. Es werden keine Mocks verwendet.

# Feature: amazon-shipments-entity-fix, Property 1: Bug Condition
# Feature: amazon-shipments-entity-fix, Property 2: Preservation

**Validates: Requirements 2.1, 2.2, 2.3, 2.4, 2.5, 2.6, 2.7, 2.8, 2.9, 3.6, 3.7, 3.10**
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from custom_components.parcel_hub.const import CONF_AMAZON_APP, CONF_DEBUG_LOGGING
from custom_components.parcel_hub.coordinator import (
    ParcelHubCoordinator,
    _registry_merge_details,
    normalize_auth_stage,
)
from custom_components.parcel_hub.models import (
    Parcel,
    amazon_identity,
    is_plausible_tracking,
)
from custom_components.parcel_hub.providers.amazon import diagnostics_log as dl
from custom_components.parcel_hub.providers.amazon.app_models import (
    AppRegistration,
    AppState,
)
from custom_components.parcel_hub.providers.amazon.parser import (
    _delivery_window,
    parse_orders,
)
from custom_components.parcel_hub.providers.amazon.provider import AmazonProvider
from custom_components.parcel_hub.registry import ParcelRegistry
from custom_components.parcel_hub.sensor import _ActiveShipmentsSensor, _json_safe
from fakes import FakeHttp, FakeResponse

RUNS = settings(
    max_examples=60,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)

STORE = "www.amazon.de"
ORDERS = [f"302-000000{i}-000000{i}" for i in range(1, 7)]
DIGITS3 = re.compile(r"\d{3,}")
STATUSES = ["ordered", "preparing", "in_transit", "out_for_delivery", "delivered", "problem"]


# --------------------------------------------------------------------------
# Strategien
# --------------------------------------------------------------------------

order_ids = st.builds(
    lambda a, b, c: f"{a:03d}-{b:07d}-{c:07d}",
    st.integers(100, 999),
    st.integers(0, 9_999_999),
    st.integers(0, 9_999_999),
)
tba_numbers = st.from_regex(r"TBA[0-9]{9,12}", fullmatch=True)
numeric_numbers = st.from_regex(r"[0-9]{10,13}", fullmatch=True)
dhl_numbers = st.from_regex(r"[0-9]{12,20}", fullmatch=True)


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


def _entry(identity, provider_id, *, provider="amazon", order=None, tracking=None,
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


def _order_entry(order, **kwargs) -> tuple[str, dict]:
    pid = f"{STORE}:{order}"
    identity = f"amazon:order:{order}:{pid}"
    return identity, _entry(identity, pid, order=order, **kwargs)


def _phantom_entry(number, order, **kwargs) -> tuple[str, dict]:
    identity = f"amazon:tracking:{number}"
    return identity, _entry(
        identity, f"{STORE}:{order}", order=order, tracking=number, **kwargs
    )


def _card(order_id, *, status_input="Shipped", title=None, tracking=None, delivery=None) -> str:
    parts = [f'<div data-order-id="{order_id}" orderID="{order_id}">']
    if title:
        parts.append(f'<span data-item-title="{title}">{title}</span>')
    if tracking:
        parts.append(f'<span data-tracking-number="{tracking}">{tracking}</span>')
    parts.append(f'<span data-status="{status_input}">{status_input}</span>')
    if delivery:
        parts.append(f'<span class="delivery-text">{delivery}</span>')
    parts.append("</div>")
    return "".join(parts)


def _page(*cards) -> str:
    return "<html><body>" + "".join(cards) + "</body></html>"


def _sensor(coordinator) -> _ActiveShipmentsSensor:
    sensor = _ActiveShipmentsSensor.__new__(_ActiveShipmentsSensor)
    sensor.coordinator = coordinator
    return sensor


def _sensor_ns(data=None, *, stage="idle", error=None, debug_calls=None):
    calls = debug_calls if debug_calls is not None else []
    return _sensor(
        SimpleNamespace(
            data=data if data is not None else [],
            provider_auth_stage=stage,
            last_update_success_time="2025-01-01T00:00:00+00:00",
            provider_error=error,
            debug_logging=True,
            _debug=lambda event, **details: calls.append((event, details)),
        )
    )


def _coordinator_with(provider) -> ParcelHubCoordinator:
    coordinator = ParcelHubCoordinator.__new__(ParcelHubCoordinator)
    coordinator.provider = provider
    coordinator.provider_auth_stage = "idle"
    return coordinator


class _Collect(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


class _capture_logs:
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
# normalize_auth_stage
# --------------------------------------------------------------------------


class _Opaque:
    pass


class _BadStr:
    def __str__(self) -> str:
        raise RuntimeError("boom")


def _raising():
    raise RuntimeError("boom")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("otp_requested", "otp_requested"),
        (lambda: "session_created", "session_created"),
        (42, "42"),
        (None, "fallback"),
        (lambda: None, "fallback"),
        (_raising, "fallback"),
        (len, "fallback"),  # Aufruf ohne Argument wirft TypeError
        (_Opaque(), "fallback"),
        (_BadStr(), "fallback"),
    ],
)
def test_normalize_auth_stage_cases(value, expected):
    assert normalize_auth_stage(value, "fallback") == expected


def test_normalize_auth_stage_non_string_fallback_becomes_idle():
    assert normalize_auth_stage(None, 5) == "idle"  # type: ignore[arg-type]
    assert normalize_auth_stage(None) == "idle"


def test_amazon_auth_stage_is_a_property_and_resolved_by_coordinator():
    assert isinstance(AmazonProvider.auth_stage, property)
    coordinator = _coordinator_with(AmazonProvider(None, None, None, {}))
    coordinator._capture_provider_auth_stage()
    assert coordinator.provider_auth_stage == "idle"


_auth_values = st.one_of(
    st.text(max_size=20),
    st.integers(),
    st.floats(),
    st.none(),
    st.lists(st.integers(), max_size=3),
    st.just(len),
    st.just(_raising),
    st.just(_Opaque()),
    st.just(_BadStr()),
    st.builds(lambda text: (lambda: text), st.text(max_size=20)),
    st.just(lambda: None),
)


# Feature: amazon-shipments-entity-fix, Property 1: Bug Condition
@RUNS
@given(value=_auth_values, previous=st.sampled_from(["idle", "otp_requested"]))
def test_property_any_auth_stage_value_yields_serializable_str(value, previous):
    coordinator = _coordinator_with(SimpleNamespace(auth_stage=value))
    coordinator.provider_auth_stage = previous
    coordinator._capture_provider_auth_stage()
    assert isinstance(coordinator.provider_auth_stage, str)
    if isinstance(value, str):
        assert coordinator.provider_auth_stage == value
    if value is None:
        assert coordinator.provider_auth_stage == previous
    # Auch die Entität bleibt serialisierbar, selbst bei rohem Providerwert im Koordinator.
    attributes = _sensor_ns(stage=value).extra_state_attributes
    assert isinstance(attributes["auth_stage"], str)
    json.dumps(attributes)


# --------------------------------------------------------------------------
# Parcel.identity / Hilfsfunktionen
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("TBA000000001", True),
        ("tba000000001", True),
        (" TBA0000ABCD99 ", True),
        ("TBA1234567", False),  # nur 7 Zeichen nach TBA
        ("4294967295", False),
        ("", False),
        (None, False),
        ("TBA00000-001", False),
    ],
)
def test_is_plausible_tracking(value, expected):
    assert is_plausible_tracking(value) is expected


def test_amazon_identity_with_and_without_order():
    assert (
        Parcel("amazon", f"{STORE}:{ORDERS[0]}", order_number=ORDERS[0]).identity
        == f"amazon:order:{ORDERS[0]}:{STORE}:{ORDERS[0]}"
    )
    assert Parcel("amazon", "pid-1").identity == "amazon:id:pid-1"
    # Bestellnummer wird normalisiert (Leerraum, Großschreibung).
    assert Parcel("amazon", "pid", order_number=" abc-1 ").identity == "amazon:order:ABC-1:pid"
    assert amazon_identity({"provider_id": "p", "order_number": None}) == "amazon:id:p"


def test_dhl_identity_is_unchanged():
    assert Parcel("dhl", "x", tracking_number=" 123456789012 ").identity == "dhl:tracking:123456789012"
    assert Parcel("dhl", "p", order_number="ab").identity == "dhl:order:AB:p"
    assert Parcel("dhl", "p").identity == "dhl:id:p"


# Feature: amazon-shipments-entity-fix, Property 1: Bug Condition
@RUNS
@given(order=st.one_of(st.none(), order_ids), tracking=st.one_of(st.none(), tba_numbers, numeric_numbers))
def test_property_amazon_identity_ignores_tracking_number(order, tracking):
    base = Parcel("amazon", f"{STORE}:p", order_number=order)
    other = Parcel("amazon", f"{STORE}:p", order_number=order, tracking_number=tracking)
    assert base.identity == other.identity
    assert other.identity.startswith("amazon:order:" if order else "amazon:id:")


# --------------------------------------------------------------------------
# migrate_amazon
# --------------------------------------------------------------------------


def test_migrate_merges_phantoms_into_order_entry_and_fills_missing_fields():
    order = ORDERS[0]
    identity, winner = _order_entry(order, status="in_transit")
    p1_key, p1 = _phantom_entry("4294967295", order, status="delivered", description="Kaffeetasse",
                                estimated_delivery="2025-05-14T00:00:00", location="Hub")
    p2_key, p2 = _phantom_entry("TBA000000001", order, status="delivered",
                                history=[{"timestamp": None, "status": "x", "text": "alt"}])
    registry = _load({identity: winner, p1_key: p1, p2_key: p2})
    assert list(registry._parcels) == [identity]
    result = registry._parcels[identity]
    assert result["status"] == "in_transit"  # Eintrag der neuen Parser-Version gewinnt
    assert result["description"] == "Kaffeetasse"
    assert result["estimated_delivery"] == "2025-05-14T00:00:00"
    assert result["location"] == "Hub"
    assert result["history"][0]["text"] == "alt"
    assert result["tracking_number"] == "TBA000000001"  # plausible Nummer ergänzt
    assert result["identity"] == identity
    assert "legacy" not in result
    assert registry.last_cleanup_stats == {"cleaned": 2, "rekeyed": 0, "merged_groups": 1}


def test_migrate_rekeys_orphan_phantom_with_legacy_flag_and_drops_implausible_number():
    order = ORDERS[1]
    key, entry = _phantom_entry("4294967295", order, status="delivered")
    registry = _load({key: entry})
    identity = f"amazon:order:{order}:{STORE}:{order}"
    assert list(registry._parcels) == [identity]
    result = registry._parcels[identity]
    assert result["legacy"] is True
    assert result["tracking_number"] is None
    assert result["order_number"] == order
    assert result["identity"] == identity
    assert registry.last_cleanup_stats == {"cleaned": 1, "rekeyed": 1, "merged_groups": 0}


def test_migrate_keeps_plausible_tracking_on_rekeyed_entry():
    key, entry = _phantom_entry("TBA000000001", ORDERS[2])
    registry = _load({key: entry})
    (result,) = registry._parcels.values()
    assert result["tracking_number"] == "TBA000000001"


def test_migrate_picks_newest_entry_without_target_and_uses_order_from_any_entry():
    order = ORDERS[3]
    old_key, old = _phantom_entry("1111111111", order, status="delivered",
                                  status_time="2025-01-01T00:00:00+00:00", order_number=order)
    new_key, new = _phantom_entry("2222222222", order, status="in_transit",
                                  status_time="2025-02-01T00:00:00+00:00")
    new["order_number"] = None  # Bestellnummer nur im älteren Eintrag
    registry = _load({old_key: old, new_key: new})
    (result,) = registry._parcels.values()
    assert result["status"] == "in_transit"
    assert result["order_number"] == order
    assert registry._parcels and next(iter(registry._parcels)) == f"amazon:order:{order}:{STORE}:{order}"


def test_migrate_without_order_number_uses_id_identity():
    pid = f"{STORE}:html-1"
    key = "amazon:tracking:4294967295"
    registry = _load({key: _entry(key, pid, tracking="4294967295")})
    assert list(registry._parcels) == [f"amazon:id:{pid}"]


def test_migrate_leaves_clean_entries_and_dhl_untouched_and_is_idempotent():
    identity, clean = _order_entry(ORDERS[0], tracking="TBA000000001")
    dhl_key = "dhl:tracking:000000000001"
    dhl = _entry(dhl_key, "000000000001", provider="dhl", tracking="000000000001")
    legacy_key, legacy = _phantom_entry("4294967295", ORDERS[1])
    registry = _load({identity: clean, dhl_key: dhl, legacy_key: legacy})
    assert registry._parcels[dhl_key] == dhl
    assert registry._parcels[identity] == clean
    snapshot = copy.deepcopy(registry._parcels)
    assert registry.migrate_amazon() == {"cleaned": 0, "rekeyed": 0, "merged_groups": 0}
    assert registry._parcels == snapshot


def test_load_ignores_non_dict_store_content():
    registry = _load(None)
    assert registry._parcels == {}
    assert registry.last_cleanup_stats is None


# Feature: amazon-shipments-entity-fix, Property 1: Bug Condition
@st.composite
def _legacy_registers(draw):
    orders = draw(st.lists(order_ids, min_size=1, max_size=5, unique=True))
    numbers = draw(st.lists(st.one_of(numeric_numbers, tba_numbers), unique=True, max_size=8))
    times = st.sampled_from([None, "2025-01-01T00:00:00+00:00", "2025-03-01T00:00:00+00:00"])
    data: dict = {}
    present: set[str] = set()
    for order in orders:
        if draw(st.booleans()):
            identity, entry = _order_entry(
                order,
                tracking=draw(st.one_of(st.none(), tba_numbers)),
                status=draw(st.sampled_from(STATUSES)),
                status_time=draw(times),
            )
            data[identity] = entry
            present.add(order)
    for number in numbers:
        order = draw(st.sampled_from(orders))
        key, entry = _phantom_entry(number, order, status=draw(st.sampled_from(STATUSES)),
                                    status_time=draw(times))
        data[key] = entry
        present.add(order)
    dhl = draw(st.lists(dhl_numbers, unique=True, max_size=3))
    for number in dhl:
        key = f"dhl:tracking:{number}"
        data[key] = _entry(key, number, provider="dhl", tracking=number)
    return data, present


@RUNS
@given(case=_legacy_registers())
def test_property_legacy_register_is_cleaned_idempotently(case):
    data, present = case
    original = copy.deepcopy(data)
    registry = _load(copy.deepcopy(data))
    amazon = {k: v for k, v in registry._parcels.items() if v["provider"] == "amazon"}
    # Genau ein Eintrag je Bestellung unter der Zielidentität.
    assert sorted(e["order_number"] for e in amazon.values()) == sorted(present)
    assert len({e["provider_id"] for e in amazon.values()}) == len(amazon)
    for key, entry in amazon.items():
        assert key == amazon_identity(entry) == entry["identity"]
        tracking = entry.get("tracking_number")
        assert tracking is None or is_plausible_tracking(tracking)
    # DHL bleibt unverändert.
    for key, entry in original.items():
        if entry["provider"] == "dhl":
            assert registry._parcels[key] == entry
    assert len(registry.visible()) == len(present) + sum(
        1 for e in original.values() if e["provider"] == "dhl"
    )
    # Idempotenz beim zweiten Laden und beim erneuten Bereinigen.
    again = _load(copy.deepcopy(registry._parcels))
    assert again._parcels == registry._parcels
    assert registry.migrate_amazon() == {"cleaned": 0, "rekeyed": 0, "merged_groups": 0}


# --------------------------------------------------------------------------
# merge: Duplikatschutz, legacy, Statistik
# --------------------------------------------------------------------------


def _amazon_parcel(order=ORDERS[0], **kwargs) -> Parcel:
    return Parcel("amazon", f"{STORE}:{order}", order_number=order, **kwargs)


def test_merge_statistics_new_updated_unchanged():
    registry = _registry()
    registry.merge([_amazon_parcel(status="in_transit")])
    assert registry.last_merge_stats["new"] == 1
    registry.merge([_amazon_parcel(status="in_transit")])
    assert registry.last_merge_stats["unchanged"] == 1
    registry.merge([_amazon_parcel(status="out_for_delivery")])
    stats = registry.last_merge_stats
    assert (stats["new"], stats["updated"], stats["unchanged"]) == (0, 1, 0)
    assert stats["duplicate_groups"] == 0 and stats["duplicates_folded"] == 0


def test_merge_statistics_count_identity_types():
    registry = _registry()
    registry.merge(
        [
            _amazon_parcel(),
            Parcel("amazon", f"{STORE}:html-1"),
            Parcel("dhl", "000000000001", tracking_number="000000000001"),
        ]
    )
    assert registry.last_merge_stats["identity_types"] == {"tracking": 1, "order": 1, "id": 1}


def test_merge_folds_duplicate_under_other_key_and_keeps_history():
    registry = _registry()
    pid = f"{STORE}:{ORDERS[0]}"
    key = "amazon:tracking:TBA000000001"
    registry._parcels[key] = _entry(
        key, pid, order=ORDERS[0], tracking="TBA000000001",
        history=[{"timestamp": None, "status": "in_transit", "text": "alt"}],
    )
    registry.merge([_amazon_parcel()])
    assert list(registry._parcels) == [f"amazon:order:{ORDERS[0]}:{pid}"]
    (entry,) = registry._parcels.values()
    assert entry["history"][0]["text"] == "alt"
    stats = registry.last_merge_stats
    assert (stats["duplicates_folded"], stats["duplicate_groups"], stats["max_group_size"]) == (1, 1, 2)


def test_merge_overwrites_legacy_entry_completely():
    order = ORDERS[1]
    key, entry = _phantom_entry("4294967295", order, status="delivered",
                                history=[{"timestamp": "2025-01-01T00:00:00", "status": "delivered", "text": "x"}])
    registry = _load({key: entry})
    (legacy_key,) = registry._parcels
    assert registry._parcels[legacy_key]["legacy"] is True
    registry.merge([_amazon_parcel(order, status="in_transit")])
    assert list(registry._parcels) == [legacy_key]
    fresh = registry._parcels[legacy_key]
    assert fresh["status"] == "in_transit"  # falsch „zugestellter“ Altstatus bleibt nicht haften
    assert "legacy" not in fresh and fresh["history"] == []


def test_merge_still_protects_terminal_amazon_entry():
    registry = _registry()
    from custom_components.parcel_hub.models import ParcelEvent

    event = ParcelEvent(datetime(2025, 1, 2, tzinfo=timezone.utc), "delivered", "ok")
    registry.merge([_amazon_parcel(status="delivered", history=[event])])
    registry.merge([_amazon_parcel(status="in_transit")])
    (entry,) = registry._parcels.values()
    assert entry["status"] == "delivered"


# Feature: amazon-shipments-entity-fix, Property 1: Bug Condition
@RUNS
@given(
    order=st.one_of(st.none(), order_ids),
    sequence=st.lists(st.one_of(st.none(), tba_numbers), min_size=1, max_size=6),
)
def test_property_changing_tracking_numbers_never_duplicate(order, sequence):
    registry = _registry()
    pid = f"{STORE}:{order or 'html-1'}"
    for tracking in sequence:
        registry.merge([Parcel("amazon", pid, order_number=order, tracking_number=tracking)])
        assert list(registry._parcels) == [amazon_identity({"provider_id": pid, "order_number": order})]
    (entry,) = registry._parcels.values()
    assert entry["tracking_number"] == sequence[-1]
    assert len(registry.visible()) == 1


# --------------------------------------------------------------------------
# _delivery_window
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Zustellung: morgen, zwischen 10:00 und 14:00 Uhr", "10:00-14:00"),
        ("Lieferung 10:00–14:00 Uhr", "10:00-14:00"),
        ("Delivery between 9:00 and 13:30", "09:00-13:30"),
        ("Zustellung zwischen 08:00 bis 12:00", "08:00-12:00"),
        ("Voraussichtlich 14.–16. Mai", "14.-16. Mai"),
        ("Lieferung 14. bis 16. Mai", "14.-16. Mai"),
        ("Zustellung 3.-5. Juni", "3.-5. Juni"),
        # Kein eindeutiges Fenster
        ("Zustellung bis 14:00", None),
        ("Zustellung zwischen 25:00 und 26:00", None),
        ("Zustellung zwischen 14:00 und 10:00", None),
        ("Zustellung zwischen 10:00 und 10:00", None),
        ("10:00 bis 14:00 Uhr", None),  # weder Stichwort noch „zwischen“
        ("14.–16. Mai", None),  # Zeitraum ohne Liefer-Stichwort
        ("Voraussichtlich 16.–14. Mai", None),
        ("Voraussichtlich 14.–40. Mai", None),
        ("Unterwegs", None),
        # Zugestellt
        ("Zugestellt. Zustellung zwischen 10:00 und 14:00 Uhr", None),
        ("Delivered, Delivery 14.–16. Mai", None),
    ],
)
def test_delivery_window_cases(text, expected):
    value, source = _delivery_window(text)
    assert value == expected
    assert source == ("none" if expected is None else ("date_range" if "." in expected else "time_window"))


# Feature: amazon-shipments-entity-fix, Property 1: Bug Condition
@RUNS
@given(
    h1=st.integers(0, 22),
    m1=st.integers(0, 59),
    h2=st.integers(1, 23),
    m2=st.integers(0, 59),
    word=st.sampled_from(["Zustellung", "Lieferung", "Delivery"]),
)
def test_property_valid_time_window_is_normalized(h1, m1, h2, m2, word):
    if h2 <= h1:
        h2 = h1 + 1
    text = f"{word}: zwischen {h1}:{m1:02d} und {h2}:{m2:02d} Uhr"
    assert _delivery_window(text)[0] == f"{h1:02d}:{m1:02d}-{h2:02d}:{m2:02d}"


def test_parse_orders_sets_window_but_keeps_other_fields():
    html = _page(
        _card(ORDERS[0], title="Kaffeetasse", tracking="TBA000000001",
              delivery="Zustellung: zwischen 10:00 und 14:00 Uhr"),
        _card(ORDERS[1], title="USB-Kabel", delivery="Voraussichtlich 14.–16. Mai"),
        _card(ORDERS[2], title="Notizbuch", status_input="Zugestellt",
              delivery="Zustellung zwischen 10:00 und 14:00 Uhr"),
    )
    first, second, third = parse_orders(html, STORE, None)
    assert first.delivery_window == "10:00-14:00"
    assert (first.description, first.tracking_number, first.status) == (
        "Kaffeetasse", "TBA000000001", "in_transit")
    assert second.delivery_window == "14.-16. Mai" and second.estimated_delivery is None
    assert third.delivery_window is None and third.status == "delivered"


# --------------------------------------------------------------------------
# _card_summary / summarize_order_cards
# --------------------------------------------------------------------------

TITLE_SOURCES = {"attr", "link", "none"}
TRACKING_SOURCES = {"attr", "param", "label", "tba", "none"}
DELIVERY_SOURCES = {"iso_attr", "keyword_relative", "keyword_date", "range_ambiguous",
                    "delivered_skip", "none"}
WINDOW_SOURCES = {"time_window", "date_range", "none"}
STATUS_MARKERS = {"delivered", "out_for_delivery", "returning", "problem", "in_transit",
                  "preparing", "ordered", "unknown"}


def _items(html: str) -> list[dict]:
    return dl.summarize_order_cards(html)["items"]


def test_card_summary_sources_for_title_tracking_and_window():
    html = _page(
        _card(ORDERS[0], title="Kaffeetasse", tracking="TBA000000001",
              delivery="Zustellung: zwischen 10:00 und 14:00 Uhr"),
        f'<div data-order-id="{ORDERS[1]}"><a href="/dp/B000000001">USB-Kabel</a>'
        "<span>Sendungsnummer: TBA000000002</span><span>Unterwegs</span></div>",
        f'<div data-order-id="{ORDERS[2]}"><span>Unterwegs</span>'
        "<span>Paket TBA000000003 unterwegs</span></div>",
        f'<div data-order-id="{ORDERS[3]}"><span>Bestellt</span></div>',
    )
    first, second, third, fourth = _items(html)
    assert (first["title_source"], first["tracking_source"], first["window_source"]) == (
        "attr", "attr", "time_window")
    assert first["status_marker"] == "in_transit"
    assert (second["title_source"], second["tracking_source"]) == ("link", "label")
    assert third["tracking_source"] == "tba" and third["title_source"] == "none"
    assert (fourth["title_source"], fourth["tracking_source"], fourth["window_source"]) == (
        "none", "none", "none")
    assert fourth["status_marker"] == "ordered"
    assert fourth["has_title"] is False and fourth["has_tracking"] is False
    for item in (first, second, third, fourth):
        assert item["title_source"] in TITLE_SOURCES
        assert item["tracking_source"] in TRACKING_SOURCES
        assert item["delivery_source"] in DELIVERY_SOURCES
        assert item["window_source"] in WINDOW_SOURCES
        assert item["status_marker"] in STATUS_MARKERS


def test_card_summary_does_not_contain_values():
    html = _page(_card(ORDERS[0], title="Kaffeetasse", tracking="TBA000000001"))
    text = json.dumps(dl.summarize_order_cards(html))
    for value in ("Kaffeetasse", "TBA000000001", ORDERS[0]):
        assert value not in text


_free_text = st.text(
    alphabet=st.sampled_from(list("abcdefghijklmnopqrstuvwxyzäöü ,.-:0123456789")),
    max_size=60,
)


# Feature: amazon-shipments-entity-fix, Property 2: Preservation
@RUNS
@given(
    texts=st.lists(_free_text, min_size=1, max_size=4),
    with_mail=st.booleans(),
    with_digits=st.booleans(),
    title=st.booleans(),
)
def test_property_order_structure_line_is_masked(texts, with_mail, with_digits, title):
    cards = []
    for index, text in enumerate(texts):
        extra = " max.mustermann@example.invalid" if with_mail else ""
        extra += " 4294967295 Musterstraße" if with_digits else ""
        cards.append(
            _card(f"302-000000{index}-000000{index}",
                  title="Kaffeetasse Mustermann" if title else None,
                  delivery=f"Zustellung {text}{extra}")
        )
    summary = dl.summarize_order_cards(_page(*cards))
    records: list[str] = []

    class _H(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    logger = logging.getLogger("tests.order_structure")
    logger.setLevel(logging.DEBUG)
    handler = _H()
    logger.addHandler(handler)
    try:
        trace = dl.LoginTrace(strict=True, logger=logger)
        trace.event("amazon_order_structure", "info", store="amazon.de",
                    cards=summary["cards"], summary=summary)
    finally:
        logger.removeHandler(handler)
    (line,) = records
    assert "event=amazon_order_structure" in line and "title_source" in line
    assert not DIGITS3.search(line)
    assert "@" not in line
    for secret in ("Mustermann", "Kaffeetasse", "TBA0"):
        assert secret not in line


# --------------------------------------------------------------------------
# Sensor: Sanitizer und Rumpfattribute
# --------------------------------------------------------------------------


def test_json_safe_converts_recursively_and_records_only_types():
    replaced: list[tuple[str, str]] = []
    value = {
        1: "x",
        "when": datetime(2025, 1, 2, 3, 4),
        "items": ({"a", "geheim-xyz"}, [len]),
        "ok": [1, 2.5, True, None, "t"],
    }
    safe = _json_safe(value, "", replaced)
    json.dumps(safe)
    assert safe["1"] == "x" and safe["when"] == "2025-01-02T03:04:00"
    assert safe["items"][0] == "<set>" and safe["items"][1] == ["<builtin_function_or_method>"]
    assert safe["ok"] == [1, 2.5, True, None, "t"]
    assert ("items[0]", "set") in replaced
    assert ("items[1][0]", "builtin_function_or_method") in replaced
    assert "geheim" not in repr(replaced)


def test_sensor_replaces_unserializable_values_and_logs_path_and_type_only():
    calls: list = []
    parcel = {
        "identity": "amazon:order:x",
        "provider": "amazon",
        "status": "in_transit",
        "history": [{"text": {"geheim-xyz"}, "cb": len,
                     "timestamp": datetime(2025, 1, 2, tzinfo=timezone.utc)}],
    }
    attributes = _sensor_ns([parcel], error=ValueError("x"), debug_calls=calls).extra_state_attributes
    json.dumps(attributes)
    entry = attributes["shipments"][0]["history"][0]
    assert entry["text"] == "<set>" and entry["timestamp"].startswith("2025-01-02")
    assert attributes["provider_error"] == "<ValueError>"
    logged = {(d["key"], d["type"]) for e, d in calls if e == "attribute_replaced"}
    assert ("shipments[0].history[0].text", "set") in logged
    assert ("shipments[0].history[0].cb", "builtin_function_or_method") in logged
    assert ("provider_error", "ValueError") in logged
    assert "geheim" not in repr(calls)


def test_sensor_returns_stub_attributes_when_build_fails():
    calls: list = []
    sensor = _sensor_ns([object()], stage=lambda: "otp_requested", error="Fehler", debug_calls=calls)
    attributes = sensor.extra_state_attributes
    assert attributes == {
        "status_counts": {},
        "auth_stage": "otp_requested",
        "provider_error": "Fehler",
        "attribute_error": "AttributeError",
    }
    json.dumps(attributes)
    assert calls == [("attributes_failed", {"exception": "AttributeError"})]


def test_sensor_stub_attributes_with_unserializable_error_value():
    attributes = _sensor_ns([object()], error=ValueError("x")).extra_state_attributes
    assert attributes["provider_error"] == "ValueError"
    json.dumps(attributes)


def test_sensor_survives_failing_debug_logger():
    def boom(*_a, **_k):
        raise RuntimeError("log kaputt")

    sensor = _sensor(
        SimpleNamespace(
            data=[object()], provider_auth_stage="idle", last_update_success_time=None,
            provider_error=None, debug_logging=True, _debug=boom,
        )
    )
    assert sensor.extra_state_attributes["attribute_error"] == "AttributeError"


def test_registry_merge_details_only_contains_counters():
    registry = SimpleNamespace(
        last_merge_stats={"new": 2, "updated": True, "unchanged": "x", "duplicate_groups": 1,
                          "max_group_size": 3,
                          "identity_types": {"tracking": 0, "order": 4, "id": None, "extra": 9}},
        last_cleanup_stats={"cleaned": 5},
    )
    assert _registry_merge_details(registry) == {
        "new": 2, "updated": 0, "unchanged": 0, "cleaned": 5, "duplicate_groups": 1,
        "max_group_size": 3, "identity_types": {"tracking": 0, "order": 4, "id": 0},
    }
    assert _registry_merge_details(SimpleNamespace())["identity_types"] == {
        "tracking": 0, "order": 0, "id": 0}


# --------------------------------------------------------------------------
# Integration: Koordinator mit echtem AmazonProvider, FakeHttp und echter Registry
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


class _ProviderWithFakeHttp:
    """Reicht ``FakeHttp`` an den echten Provider, statt der aiohttp-Sitzung."""

    def __init__(self, provider: AmazonProvider, page: str) -> None:
        self._provider = provider
        self._page = page

    def __getattr__(self, name: str):
        return getattr(self._provider, name)

    def timeout(self):
        return None

    async def async_fetch(self, _session):
        def handler(method: str, url: str, kwargs: dict) -> FakeResponse:
            if method == "POST":
                cookies = {".amazon.de": [{"Name": "session-id", "Value": "sid-value",
                                           "Path": "/", "Secure": True}]}
                return FakeResponse(200, json_data={"response": {"tokens": {"cookies": cookies}}})
            return FakeResponse(200, body=self._page)

        return await self._provider.async_fetch(FakeHttp(handler))


def _run_update(page: str, registry: ParcelRegistry, *, debug: bool, first_done: bool):
    provider = _ProviderWithFakeHttp(AmazonProvider(None, None, None, _app_config(debug)), page)
    fake = SimpleNamespace(
        provider=provider,
        provider_name="amazon",
        registry=registry,
        status_changes=[],
        provider_error=None,
        authentication_required=False,
        provider_auth_stage="idle",
        last_update_success_time=None,
        provider_status_counts={},
        registry_status_counts={},
        registry_active_count=0,
        registry_visible_count=0,
        _first_update_done=first_done,
        debug_logging=debug,
    )
    fake._debug = lambda *a, **k: ParcelHubCoordinator._debug(fake, *a, **k)
    fake._capture_provider_auth_stage = lambda: ParcelHubCoordinator._capture_provider_auth_stage(fake)
    fake._persist_provider_session = lambda: None
    fake._detect_status_changes = lambda prev: ParcelHubCoordinator._detect_status_changes(fake, prev)
    visible = asyncio.run(ParcelHubCoordinator._async_update_data(fake))
    fake.data = visible
    return fake, visible


def _six_cards(**overrides) -> str:
    cards = []
    for index, order in enumerate(ORDERS):
        kwargs = {"status_input": "Shipped", "title": f"Artikel {chr(65 + index)}"}
        kwargs.update(overrides.get(order, {}))
        cards.append(_card(order, **kwargs))
    return _page(*cards)


def _first_run(page: str) -> dict:
    """Erster Abruf auf leerem Register; liefert den gespeicherten Registerinhalt."""
    registry = _registry({})
    _run_update(page, registry, debug=False, first_done=False)
    return copy.deepcopy(registry._parcels)


def _add_phantoms(data: dict, numbers: list[str]) -> dict:
    by_order = {e["order_number"]: e["provider_id"] for e in data.values()}
    for index, number in enumerate(numbers):
        order = ORDERS[index % len(ORDERS)]
        key = f"amazon:tracking:{number}"
        data[key] = _entry(key, by_order[order], order=order, tracking=number, status="delivered")
    return data


PHANTOM_NUMBERS = ["4294967295", "4294967294", "1234567890123", "9876543210987",
                   "1111111111", "2222222222", "3333333333", "4444444444"]


def test_integration_real_provider_attributes_are_serializable_and_window_is_exposed():
    page = _six_cards(**{ORDERS[2]: {"delivery": "Zustellung: zwischen 10:00 und 14:00 Uhr"},
                         ORDERS[3]: {"delivery": "Voraussichtlich 14.–16. Mai"}})
    fake, visible = _run_update(page, _registry({}), debug=False, first_done=False)
    assert isinstance(fake.provider_auth_stage, str)
    assert len(visible) == 6
    attributes = _sensor(fake).extra_state_attributes
    json.dumps(attributes)
    assert attributes["auth_stage"] == fake.provider_auth_stage
    windows = {s["order_number"]: s.get("delivery_window") for s in attributes["shipments"]}
    assert windows[ORDERS[2]] == "10:00-14:00"
    assert windows[ORDERS[3]] == "14.-16. Mai"
    assert windows[ORDERS[0]] is None


def test_integration_legacy_register_14_to_6_entries_without_status_events():
    page = _six_cards()
    data = _add_phantoms(_first_run(page), PHANTOM_NUMBERS)
    assert len(data) == 14
    registry = _registry(copy.deepcopy(data))
    with _capture_logs() as logs:
        fake, visible = _run_update(page, registry, debug=True, first_done=True)
    assert len(visible) == 6 and len(registry._parcels) == 6
    assert all(k.startswith("amazon:order:") for k in registry._parcels)
    assert {e["status"] for e in visible} == {"in_transit"}
    assert fake.status_changes == []
    assert fake.registry_visible_count == 6
    json.dumps(_sensor(fake).extra_state_attributes)

    merge_lines = [m for m in logs.messages if "event=registry_merge" in m]
    assert len(merge_lines) == 1
    assert "'cleaned': 8" in merge_lines[0] and "'order': 6" in merge_lines[0]
    assert "'tracking': 0" in merge_lines[0]
    structure_lines = [m for m in logs.messages if "event=amazon_order_structure" in m]
    assert len(structure_lines) == 1
    for key in ("title_source", "tracking_source", "delivery_source", "window_source", "status_marker"):
        assert key in structure_lines[0]
    leaked = [*ORDERS, "TBA", *PHANTOM_NUMBERS, "amazon:order", "amazon:tracking"]
    for line in merge_lines + structure_lines:
        assert not any(item in line for item in leaked)
        assert not DIGITS3.search(structure_lines[0])


def test_integration_rekeyed_legacy_entry_raises_no_event_but_real_change_does():
    page = _six_cards()
    data = _first_run(page)
    # Bestellung 1 existiert nur noch als Altlast (ohne Gegenstück, Altstatus „zugestellt“).
    order_key = next(k for k, e in data.items() if e["order_number"] == ORDERS[0])
    entry = data.pop(order_key)
    key = "amazon:tracking:4294967295"
    data[key] = _entry(key, entry["provider_id"], order=ORDERS[0], tracking="4294967295",
                       status="delivered")
    registry = _registry(copy.deepcopy(data))
    changed_page = _six_cards(**{ORDERS[1]: {"status_input": "Zugestellt"}})
    fake, visible = _run_update(changed_page, registry, debug=False, first_done=True)
    assert len(visible) == 6
    by_order = {e["order_number"]: e for e in visible}
    rekeyed = by_order[ORDERS[0]]
    assert rekeyed["status"] == "in_transit" and "legacy" not in rekeyed
    assert [(c["event_type"], c["previous_status"]) for c in fake.status_changes] == [
        ("delivered", "in_transit")
    ]
    assert fake.status_changes[0]["identity"].startswith(f"amazon:order:{ORDERS[1]}:")


def test_integration_clean_register_is_stable_and_debug_off_is_silent():
    page = _six_cards()
    registry = _registry({})
    _run_update(page, registry, debug=False, first_done=False)
    before = copy.deepcopy(registry._parcels)
    with _capture_logs() as logs:
        fake, visible = _run_update(page, registry, debug=False, first_done=True)
    assert registry._parcels == before
    assert len(visible) == 6 and fake.status_changes == []
    assert not [m for m in logs.messages
                if "Parcel Hub debug" in m or "amazon_order_structure" in m or "registry_merge" in m]


# Feature: amazon-shipments-entity-fix, Property 2: Preservation
@settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(case=_legacy_registers())
def test_property_registry_merge_line_contains_no_identities_or_digit_runs(case):
    data, present = case
    registry = _load(copy.deepcopy(data))
    parcels = [Parcel("amazon", f"{STORE}:{order}", order_number=order, status="in_transit")
               for order in sorted(present)]
    fake = SimpleNamespace(
        provider=SimpleNamespace(
            auth_stage="idle", session_data={}, timeout=lambda: None,
            async_fetch=None,
        ),
        provider_name="amazon", registry=registry, status_changes=[], provider_error=None,
        authentication_required=False, provider_auth_stage="idle",
        last_update_success_time=None, provider_status_counts={}, registry_status_counts={},
        registry_active_count=0, registry_visible_count=0, _first_update_done=True,
        debug_logging=True,
    )

    async def fetch(_session):
        return parcels

    fake.provider.async_fetch = fetch
    fake._debug = lambda *a, **k: ParcelHubCoordinator._debug(fake, *a, **k)
    fake._capture_provider_auth_stage = lambda: ParcelHubCoordinator._capture_provider_auth_stage(fake)
    fake._persist_provider_session = lambda: None
    fake._detect_status_changes = lambda prev: ParcelHubCoordinator._detect_status_changes(fake, prev)
    with _capture_logs() as logs:
        asyncio.run(ParcelHubCoordinator._async_update_data(fake))
    lines = [m for m in logs.messages if "event=registry_merge" in m]
    assert len(lines) == 1
    line = lines[0]
    assert not DIGITS3.search(line) and "@" not in line
    assert "amazon:" not in line and "dhl:" not in line
    for key, entry in data.items():
        for value in (entry.get("order_number"), entry.get("tracking_number")):
            if value:
                assert value not in line
