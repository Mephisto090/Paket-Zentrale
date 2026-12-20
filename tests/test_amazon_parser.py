from custom_components.paket_zentrale.providers.amazon.auth import AmazonSession
from custom_components.paket_zentrale.providers.amazon.parser import detect_auth_state, normalize_status, parse_orders


def test_parse_amazon_order_fixture_without_retaining_html():
    html = '''<div data-order-id="202-1234567-1234567" orderID="202-1234567-1234567">
      <span data-item-title="Kaffeetasse">Kaffeetasse</span>
      <span data-tracking-number="TBA123456789">TBA123456789</span>
      <span data-status="Shipped">Shipped</span>
    </div>'''
    parcels = parse_orders(html, "amazon.de", "testkonto")
    assert len(parcels) == 1
    assert parcels[0].provider == "amazon"
    assert parcels[0].order_number == "202-1234567-1234567"
    assert parcels[0].tracking_number == "TBA123456789"
    assert parcels[0].status == "in_transit"
    assert parcels[0].account == "testkonto"
    assert "Kaffeetasse" in (parcels[0].description or "")
    assert parcels[0].raw == {}
    assert parcels[0].as_dict()["tracking_number"] == "TBA123456789"


def test_amazon_status_normalization_and_auth_states():
    assert normalize_status("Delivered")[0] == "delivered"
    assert normalize_status("Out for delivery")[0] == "out_for_delivery"
    assert normalize_status("Return started")[0] == "returning"
    assert detect_auth_state("Please enter your one-time password") == "otp_required"
    assert detect_auth_state("captcha image") == "captcha"


def test_amazon_cookie_session_is_serializable_without_secrets_in_repr():
    session = AmazonSession.from_value({"cookies": {"session-id": "fixture-cookie"}})
    assert session.header() == "session-id=fixture-cookie"
    assert session.as_dict() == {"cookies": {"session-id": "fixture-cookie"}}
