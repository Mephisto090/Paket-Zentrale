"""DHL-Preservation für die Spec amazon-app-login (Aufgabe 14.2).

Der Amazon-App-Login darf DHL-Parser, DHL-Auth und Registry nicht verändern.
Die bestehenden Tests ``test_dhl_parser.py``, ``test_dhl_auth.py`` und die
Registry-Tests in ``test_preservation.py`` laufen unverändert weiter. Hier kommen
Golden-Werte und Property-Tests für Fixtures dazu.

# Feature: amazon-app-login, Preservation: DHL-Parser und Registry unverändert
**Validates: Requirements 14.2**
"""

from __future__ import annotations

import copy
from pathlib import Path

from hypothesis import HealthCheck, given, settings, strategies as st

from custom_components.paket_zentrale.models import Parcel
from custom_components.paket_zentrale.providers.dhl.parser import (
    normalize_status,
    parse_letters,
    parse_shipments,
)
from custom_components.paket_zentrale.registry import ParcelRegistry

PBT = settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])

ROOT = Path(__file__).resolve().parent.parent / "custom_components" / "paket_zentrale"

# Statustext -> bisher erwarteter normalisierter Status.
STATUS_FIXTURES = [
    ("Die Sendung wurde zugestellt", "delivered"),
    ("Zustellung erfolgreich", "delivered"),
    ("Sendung abgeholt", "delivered"),
    ("Die Sendung ist in Zustellung", "out_for_delivery"),
    ("Out for delivery", "out_for_delivery"),
    ("Retoure eingeleitet", "returning"),
    ("Sendung verzögert", "problem"),
    ("Die Sendung ist unterwegs", "in_transit"),
    ("Im Briefzentrum bearbeitet", "in_transit"),
    ("Sendung angekündigt", "preparing"),
    ("Auftragsdaten elektronisch übermittelt", "preparing"),
    ("", "in_transit"),
    ("Völlig neuer Text", "in_transit"),
]

SHIPMENT_FIXTURE = {
    "sendungen": [
        {
            "id": "dhl-fixture-1",
            "sendungsnummer": "00340434123456789012",
            "sendungsinfo": {
                "status": "Die Sendung ist in Zustellung",
                "zustelltag": "2026-12-21",
            },
            "events": [
                {
                    "timestamp": "2026-12-20T08:30:00+01:00",
                    "status": "Die Sendung ist in Zustellung",
                    "location": "Berlin",
                }
            ],
        },
        {
            "id": "dhl-fixture-2",
            "sendungsnummer": "00340434123456789013",
            "sendungsinfo": {"status": "Die Sendung ist unterwegs"},
        },
    ]
}

LETTER_FIXTURE = {
    "advices": [{"id": "letter-1", "matrixCode": "ABC123", "status": "Brief angekündigt"}]
}


def _summary(parcels: list[Parcel]) -> list[tuple]:
    return [
        (
            p.provider, p.provider_id, p.tracking_number, p.description, p.status,
            p.status_text, p.location,
            p.estimated_delivery.isoformat() if p.estimated_delivery else None,
            [(e.timestamp.isoformat() if e.timestamp else None, e.status, e.text, e.location)
             for e in p.history],
            p.account, p.identity,
        )
        for p in parcels
    ]


# ------------------------------------------------------------------ Beispiele
def test_dhl_status_fixtures_keep_their_mapping():
    for text, expected in STATUS_FIXTURES:
        assert normalize_status(text)[0] == expected, text


def test_dhl_shipment_fixture_golden_result():
    parcels = parse_shipments(copy.deepcopy(SHIPMENT_FIXTURE), "konto")
    assert [(p.provider_id, p.tracking_number, p.status, p.location) for p in parcels] == [
        ("dhl-fixture-1", "00340434123456789012", "out_for_delivery", "Berlin"),
        ("dhl-fixture-2", "00340434123456789013", "in_transit", None),
    ]
    assert parcels[0].estimated_delivery.date().isoformat() == "2026-12-21"
    assert all(p.provider == "dhl" and p.account == "konto" for p in parcels)


def test_dhl_letter_fixture_golden_result():
    letters = parse_letters(copy.deepcopy(LETTER_FIXTURE), "konto")
    assert [(p.provider_id, p.description, p.status) for p in letters] == [
        ("letter:ABC123", "Brief", "preparing")
    ]


def test_dhl_and_registry_sources_do_not_reference_amazon_app_login():
    """Quellcode von DHL und Registry kennt den Amazon-App-Login nicht."""
    files = [ROOT / "registry.py", *(ROOT / "providers" / "dhl").glob("*.py")]
    assert files
    for path in files:
        text = path.read_text(encoding="utf-8").lower()
        assert "app_auth" not in text, path
        assert "app_models" not in text, path
        assert "amazon_app" not in text, path


# ------------------------------------------------------------------ Properties
@PBT
@given(st.sampled_from(STATUS_FIXTURES))
def test_property_status_mapping_is_stable(fixture):
    text, expected = fixture
    assert normalize_status(text)[0] == expected
    assert normalize_status(text) == normalize_status(text)


@PBT
@given(
    st.lists(
        st.tuples(
            st.from_regex(r"[0-9]{12,20}", fullmatch=True),
            st.sampled_from(STATUS_FIXTURES),
            st.one_of(st.none(), st.sampled_from(["Berlin", "Köln", "Hamburg"])),
        ),
        min_size=1,
        max_size=5,
        unique_by=lambda item: item[0],
    ),
    st.sampled_from(["konto", None]),
)
def test_property_dhl_parser_and_registry_results_are_identical(entries, account):
    payload = {
        "sendungen": [
            {
                "id": f"id-{number}",
                "sendungsnummer": number,
                "sendungsinfo": {"status": text},
                "events": [
                    {"timestamp": "2026-01-02T03:04:05+00:00", "status": text,
                     **({"location": loc} if loc else {})}
                ],
            }
            for number, (text, _), loc in entries
        ]
    }
    first = parse_shipments(copy.deepcopy(payload), account)
    second = parse_shipments(copy.deepcopy(payload), account)
    assert _summary(first) == _summary(second)
    assert [p.status for p in first] == [expected for _, (_, expected), _ in entries]
    assert [p.location for p in first] == [loc for _, _, loc in entries]

    registry = ParcelRegistry.__new__(ParcelRegistry)
    registry._parcels = {}
    registry._archive_days = 30
    registry.merge(first)
    once = registry.snapshot()
    registry.merge(second)
    assert registry.snapshot() == once
    assert len(registry.all()) == len(entries)
    assert {p["identity"] for p in registry.all()} == {p.identity for p in first}
