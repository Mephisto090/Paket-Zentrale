"""Bug-Condition-Exploration für die Spec amazon-shipments-entity-fix (Aufgabe 1).

Diese Tests kodieren das ERWARTETE Verhalten und MÜSSEN auf dem ungefixten
Code fehlschlagen. Das Scheitern belegt die Fehler. Nach dem Fix (Aufgabe 3)
sollen sie bestehen.

ANNAHME: Es gibt kein echtes Amazon-Markup. Das HTML unten (``order-card``,
``data-order-id``, ``order-status``, ``delivery-text`` ...) ist erfunden.
Alle Bestellnummern, Titel und Sendungsnummern sind fiktiv.

# Feature: amazon-shipments-entity-fix, Property 1: Bug Condition

**Validates: Requirements 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7, 1.8, 1.9**
"""

from __future__ import annotations

import asyncio
import json
import re
from types import SimpleNamespace

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from custom_components.parcel_hub.coordinator import ParcelHubCoordinator
from custom_components.parcel_hub.models import Parcel
from custom_components.parcel_hub.providers.amazon.diagnostics_log import (
    summarize_order_cards,
)
from custom_components.parcel_hub.providers.amazon.parser import parse_orders
from custom_components.parcel_hub.providers.amazon.provider import AmazonProvider
from custom_components.parcel_hub.registry import ParcelRegistry
from custom_components.parcel_hub.sensor import _ActiveShipmentsSensor

STORE = "www.amazon.de"
ORDERS = [f"302-000000{i}-000000{i}" for i in range(1, 7)]
PLAUSIBLE = re.compile(r"^TBA[0-9A-Z]{8,}$", re.IGNORECASE)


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
           status="in_transit"):
    return {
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


def _sensor(provider_auth_stage, data=None) -> _ActiveShipmentsSensor:
    sensor = _ActiveShipmentsSensor.__new__(_ActiveShipmentsSensor)
    sensor.coordinator = SimpleNamespace(
        data=data or [],
        provider_auth_stage=provider_auth_stage,
        last_update_success_time="2025-01-01T00:00:00+00:00",
        provider_error=None,
        debug_logging=False,
    )
    return sensor


def _coordinator_with(provider) -> ParcelHubCoordinator:
    coordinator = ParcelHubCoordinator.__new__(ParcelHubCoordinator)
    coordinator.provider = provider
    coordinator.provider_auth_stage = "idle"
    return coordinator


def _card(order_id, *, status_text="Unterwegs", title=None, delivery=None):
    parts = [f'<div class="order-card" data-order-id="{order_id}">']
    if title:
        parts.append(f'<span data-item-title="{title}">{title}</span>')
    parts.append(f'<span class="order-status">{status_text}</span>')
    if delivery:
        parts.append(f'<span class="delivery-text">{delivery}</span>')
    parts.append("</div>")
    return "".join(parts)


def _page(*cards) -> str:
    return "<html><body>" + "".join(cards) + "</body></html>"


class _CallableStage:
    def __call__(self):
        return "otp_requested"


class _Opaque:
    pass


def _provider_standin(kind):
    class Raising:
        @property
        def auth_stage(self):
            raise RuntimeError("boom")

    values = {
        "method": SimpleNamespace(auth_stage=lambda: "idle"),
        "callable_obj": SimpleNamespace(auth_stage=_CallableStage()),
        "number": SimpleNamespace(auth_stage=42),
        "none": SimpleNamespace(auth_stage=None),
        "object": SimpleNamespace(auth_stage=_Opaque()),
        "raising_property": Raising(),
    }
    return values[kind]


# --------------------------------------------------------------------------
# Bug 1: auth_stage
# --------------------------------------------------------------------------


def test_real_amazon_provider_attributes_are_json_serializable():
    provider = AmazonProvider(None, None, None, {})
    coordinator = _coordinator_with(provider)
    coordinator._capture_provider_auth_stage()
    assert isinstance(coordinator.provider_auth_stage, str)

    attributes = _sensor(coordinator.provider_auth_stage).extra_state_attributes
    json.dumps(attributes)  # Ungefixt: TypeError (gebundene Methode)


@pytest.mark.parametrize(
    "kind",
    ["method", "callable_obj", "number", "none", "object", "raising_property"],
)
def test_provider_standins_yield_str_auth_stage(kind):
    coordinator = _coordinator_with(_provider_standin(kind))
    try:
        coordinator._capture_provider_auth_stage()
    except Exception as err:  # noqa: BLE001 - ungefixt: Ausnahme der Property
        pytest.fail(f"_capture_provider_auth_stage warf {type(err).__name__}")
    assert isinstance(coordinator.provider_auth_stage, str)


# --------------------------------------------------------------------------
# Bug 2: Register / Identität
# --------------------------------------------------------------------------


def _phantom_register() -> dict:
    data: dict = {}
    for order in ORDERS:
        pid = f"{STORE}:{order}"
        identity = f"amazon:order:{order}:{pid}"
        data[identity] = _entry(identity, pid, order=order)
    # 8 Phantome aus v0.2.1; alle gehören zu den 6 Bestellungen (teils doppelt).
    phantom_numbers = [
        "4294967295", "4294967294", "1234567890123", "9876543210987",
        "1111111111", "2222222222", "3333333333", "4444444444",
    ]
    for i, number in enumerate(phantom_numbers):
        order = ORDERS[i % 6]
        identity = f"amazon:tracking:{number}"
        data[identity] = _entry(
            identity, f"{STORE}:{order}", order=order, tracking=number,
            status="delivered",
        )
    data["dhl:tracking:000000000001"] = _entry(
        "dhl:tracking:000000000001", "000000000001", provider="dhl",
        tracking="000000000001",
    )
    return data


def test_phantom_register_is_cleaned_on_load():
    registry = _load(_phantom_register())
    entries = list(registry._parcels.values())
    amazon = [e for e in entries if e["provider"] == "amazon"]
    dhl = [e for e in entries if e["provider"] == "dhl"]
    assert len(amazon) == 6, f"{len(amazon)} statt 6 Amazon-Einträge"
    assert len(dhl) == 1
    assert all(k.startswith("amazon:order:") for k in registry._parcels if k.startswith("amazon:"))
    for entry in amazon:
        number = entry.get("tracking_number")
        assert number is None or PLAUSIBLE.match(number)


def test_changing_tracking_number_does_not_create_duplicate():
    registry = _registry()
    pid = f"{STORE}:{ORDERS[0]}"
    for tracking in (None, "TBA000000001"):
        registry.merge(
            [Parcel(provider="amazon", provider_id=pid, order_number=ORDERS[0],
                    tracking_number=tracking)]
        )
        registry.merge(
            [Parcel(provider="amazon", provider_id=pid, order_number=ORDERS[0],
                    tracking_number=tracking)]
        )
    assert len(registry._parcels) == 1, sorted(registry._parcels)


# Scoped PBT: beliebige Folgen wechselnder Sendungsnummern, eine Bestellung.
@settings(max_examples=30, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    sequence=st.lists(
        st.sampled_from([None, "TBA000000001", "TBA000000002"]),
        min_size=2,
        max_size=4,
    ).filter(lambda seq: len(set(seq)) > 1)
)
def test_property_one_entry_per_provider_id(sequence):
    registry = _registry()
    pid = f"{STORE}:{ORDERS[1]}"
    for tracking in sequence:
        registry.merge(
            [Parcel(provider="amazon", provider_id=pid, order_number=ORDERS[1],
                    tracking_number=tracking)]
        )
    assert len(registry._parcels) == 1


def test_merge_exposes_statistics():
    registry = _registry()
    registry.merge(
        [Parcel(provider="amazon", provider_id=f"{STORE}:{ORDERS[0]}",
                order_number=ORDERS[0])]
    )
    stats = getattr(registry, "last_merge_stats", None)
    assert stats is not None, "registry.last_merge_stats fehlt"
    for key in ("new", "updated", "unchanged", "duplicate_groups", "identity_types"):
        assert key in stats


# --------------------------------------------------------------------------
# Bug 3: delivery_window
# --------------------------------------------------------------------------


def test_time_window_is_set():
    html = _page(
        _card(ORDERS[0], title="Kaffeetasse",
              delivery="Zustellung: morgen, zwischen 10:00 und 14:00 Uhr")
    )
    parcel = parse_orders(html, STORE)[0]
    assert parcel.delivery_window == "10:00-14:00"


def test_date_range_is_set_and_estimated_delivery_stays_none():
    html = _page(_card(ORDERS[1], delivery="Voraussichtlich 14.–16. Mai"))
    parcel = parse_orders(html, STORE)[0]
    assert parcel.delivery_window == "14.-16. Mai"
    assert parcel.estimated_delivery is None


# --------------------------------------------------------------------------
# Bug 4: Diagnose
# --------------------------------------------------------------------------


def test_card_summary_contains_source_fields():
    html = _page(_card(ORDERS[2]))  # Karte ohne Titel
    item = summarize_order_cards(html)["items"][0]
    for key in ("title_source", "tracking_source", "delivery_source", "status_marker"):
        assert key in item, f"{key} fehlt in der Kartenzusammenfassung"
    assert item["title_source"] == "none"


def test_non_serializable_attribute_value_does_not_break_entity():
    parcel = {
        "identity": "amazon:order:x",
        "provider": "amazon",
        "status": "in_transit",
        "history": [{"text": {"a", "b"}, "callback": len}],  # set + Funktion
    }
    sensor = _sensor("idle", data=[parcel])
    attributes = sensor.extra_state_attributes  # darf nicht werfen
    json.dumps(attributes)
