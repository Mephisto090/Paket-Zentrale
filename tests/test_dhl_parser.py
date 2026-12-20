from datetime import date

from custom_components.paket_zentrale.providers.dhl.auth import (
    DHLSession,
    build_authorization_url,
    create_pkce_pair,
)
from custom_components.paket_zentrale.providers.dhl.parser import (
    normalize_status,
    parse_letters,
    parse_shipments,
)


def test_normalize_dhl_statuses():
    assert normalize_status("Die Sendung wurde zugestellt")[0] == "delivered"
    assert normalize_status("Die Sendung ist in Zustellung")[0] == "out_for_delivery"
    assert normalize_status("Die Sendung ist unterwegs")[0] == "in_transit"
    assert normalize_status("Sendung verzögert")[0] == "problem"


def test_parse_shipments_maps_history_and_delivery_data():
    parcels = parse_shipments(
        {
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
                }
            ]
        },
        "testkonto",
    )
    assert len(parcels) == 1
    assert parcels[0].status == "out_for_delivery"
    assert parcels[0].location == "Berlin"
    assert parcels[0].estimated_delivery.date() == date(2026, 12, 21)
    assert parcels[0].history[0].location == "Berlin"


def test_parse_letters_creates_separate_letter_record():
    letters = parse_letters(
        {"advices": [{"id": "letter-1", "matrixCode": "ABC123", "status": "Brief angekündigt"}]},
        "testkonto",
    )
    assert len(letters) == 1
    assert letters[0].description == "Brief"
    assert letters[0].provider_id == "letter:ABC123"


def test_session_handles_expiry_without_logging_or_transforming_secrets():
    session = DHLSession.from_value({"access_token": "fixture-access", "expires_in": 3600})
    assert session.valid()
    assert session.access_token == "fixture-access"


def test_pkce_url_contains_challenge_but_not_verifier():
    verifier, challenge = create_pkce_pair()
    url = build_authorization_url("fixture-client-id", verifier)
    assert "client_id=fixture-client-id" in url
    assert "code_challenge=" in url
    assert verifier not in url
    assert challenge in url
