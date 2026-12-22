"""Preservation-Tests für Amazon (Task 14.1, Spec amazon-app-login).

Sichern das bestehende Verhalten nach der Umstellung auf den App-Login:
`parse_orders` liefert für gespeicherte Fixtures das bisherige Ergebnis, der
Browser-Cookie-Import läuft ohne App-Login und ohne Registrierung, Legacy- und
Browser-Einträge lesen weiter `token`, Parcel-IDs haben die Form
`www.amazon.<tld>:<bestellnummer>`, und der Integrationscode deaktiviert nie
die Zertifikatsprüfung. Kein Netzwerkzugriff, HTTP läuft über `FakeHttp`.

**Validates: Requirements 8.5, 12.1, 14.1, 14.2, 14.3, 15.2**
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from unittest.mock import patch

import pytest
from hypothesis import HealthCheck, given, settings, strategies as st
from yarl import URL

from custom_components.paket_zentrale import config_flow as cf
from custom_components.paket_zentrale.const import (
    CONF_AMAZON_APP,
    CONF_AUTH_METHOD,
    CONF_TOKEN,
)
from custom_components.paket_zentrale.providers.amazon.parser import parse_orders
from custom_components.paket_zentrale.providers.amazon.provider import AmazonProvider
from fakes import ORDER_PAGE, FakeHttp, FakeResponse

PBT = settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
# Beim Schwerpunkt Fake-HTTP/Event-Loop pro Beispiel reichen 50 Durchläufe.
PBT_HEAVY = settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])

TLDS = ["de", "at", "fr", "it", "es", "nl", "pl", "se", "com.be"]
ORDER_ID = st.from_regex(r"[0-9]{3}-[0-9]{7}-[0-9]{7}", fullmatch=True)

# ------------------------------------------------------------------ Fixtures
_FIXTURE_SHIPPED = '''<div data-order-id="202-1234567-1234567" orderID="202-1234567-1234567">
      <span data-item-title="Kaffeetasse">Kaffeetasse</span>
      <span data-tracking-number="TBA123456789">TBA123456789</span>
      <span data-status="Shipped">Shipped</span>
    </div>'''

# Gespeicherte Bestellseiten und das bisherige Ergebnis (order, tracking, status,
# status_text, description). Beobachtet vor der Umstellung auf den App-Login.
SNAPSHOTS = {
    "shipped": (
        _FIXTURE_SHIPPED,
        [("202-1234567-1234567", "TBA123456789", "in_transit", "In transit", "Kaffeetasse")],
    ),
    "fakes_order_page": (
        ORDER_PAGE,
        [("302-1234567-1234567", None, "unknown", "Unknown", None)],
    ),
}
_OTHER_ORDER = "303-7654321-7654321"
_TWO_ORDERS = (
    f'<div orderID="202-1234567-1234567"></div><div orderID="{_OTHER_ORDER}"></div>',
    [
        ("202-1234567-1234567", None, "unknown", "Unknown", None),
        (_OTHER_ORDER, None, "unknown", "Unknown", None),
    ],
)
SNAPSHOTS["two_orders"] = _TWO_ORDERS


def _summary(parcels):
    return [
        (p.order_number, p.tracking_number, p.status, p.status_text, p.description)
        for p in parcels
    ]


# ------------------------------------------------------------------ 14.1 Parsing
@PBT
@given(
    name=st.sampled_from(sorted(SNAPSHOTS)),
    tld=st.sampled_from(TLDS),
    account=st.one_of(st.none(), st.from_regex(r"[a-z]{3,10}", fullmatch=True)),
    pad_before=st.text(alphabet=" \n\t", max_size=5),
    pad_after=st.text(alphabet=" \n\t", max_size=5),
)
def test_parse_orders_stored_fixtures_keep_previous_result(name, tld, account, pad_before, pad_after):
    # Feature: amazon-app-login, Preservation: parse_orders-Ergebnis für gespeicherte Fixtures
    html, expected = SNAPSHOTS[name]
    store = f"www.amazon.{tld}"
    parcels = parse_orders(pad_before + html + pad_after, store, account)
    assert _summary(parcels) == expected
    assert [p.provider_id for p in parcels] == [f"{store}:{e[0]}" for e in expected]
    assert all(p.provider == "amazon" and p.account == account and p.raw == {} for p in parcels)


@PBT
@given(order=ORDER_ID, tld=st.sampled_from(TLDS))
def test_parcel_id_has_store_and_order_number_form(order, tld):
    # Feature: amazon-app-login, Preservation: Parcel-ID www.amazon.<tld>:<bestellnummer>
    store = f"www.amazon.{tld}"
    (parcel,) = parse_orders(f'<div orderID="{order}"></div>', store, "konto")
    assert re.fullmatch(r"www\.amazon\.[a-z.]+:\d{3}-\d{7}-\d{7}", parcel.provider_id)
    assert parcel.provider_id == f"{store}:{order}"


# ------------------------------------------------------------------ 15.2 Browser-Import
_BROWSER_TOKEN = json.dumps({"cookies": {"session-id": "sid-browser-123", "at-main": "atm-456"}})


class _Session:
    def __init__(self, http: FakeHttp) -> None:
        self.http = http

    async def __aenter__(self) -> FakeHttp:
        return self.http

    async def __aexit__(self, *exc: object) -> None:
        return None


class _Flow(cf.PaketZentraleConfigFlow):
    handler = "paket_zentrale"
    flow_id = "test-flow"

    async def async_set_unique_id(self, unique_id=None, *, raise_on_progress=True):
        return None

    def _abort_if_unique_id_configured(self, *args, **kwargs) -> None:
        return None

    def _async_current_entries(self, include_ignore=None):
        return []


def _browser_import(token: str, account: str):
    """Browser-Import durchlaufen; liefert Ergebnis und alle Requests aller Sitzungen."""
    sessions: list[FakeHttp] = []

    def handler(method, url, kwargs):
        raise AssertionError(f"Browser-Import darf keine Anfrage senden: {method} {url}")

    def factory(*args, **kwargs):
        http = FakeHttp(handler)
        sessions.append(http)
        return _Session(http)

    async def run():
        flow = _Flow()
        flow.context = {}
        await flow.async_step_user({"account_name": account, "provider": "amazon"})
        return await flow.async_step_credentials({CONF_TOKEN: token})

    with patch.object(cf.aiohttp, "ClientSession", factory):
        result = asyncio.run(run())
    return result, [req for http in sessions for req in http.requests]


@PBT_HEAVY
@given(
    sid=st.from_regex(r"[A-Za-z0-9]{8,24}", fullmatch=True),
    account=st.from_regex(r"[a-z]{3,10}", fullmatch=True),
)
def test_browser_cookie_import_creates_entry_without_app_login_or_registration(sid, account):
    # Feature: amazon-app-login, Preservation: Browser-Cookie-Import ohne App-Login und Registrierung
    token = json.dumps({"cookies": {"session-id": sid}})
    result, requests = _browser_import(token, account)
    assert result["type"].value == "create_entry"
    data = result["data"]
    assert data[CONF_AUTH_METHOD] == "browser_cookies"
    assert data[CONF_TOKEN] == token
    assert CONF_AMAZON_APP not in data
    assert requests == []


# ------------------------------------------------------------------ 12.1 Legacy-Eintrag liest token
def _fetch(config: dict) -> tuple[list, list, list]:
    """Abruf; liefert Parcels, Requests und die je GET im Cookie-Jar sichtbaren Cookies."""

    async def run():
        seen: list[dict[str, str]] = []

        def handler(method, url, kwargs):
            seen.append({k: m.value for k, m in http.cookie_jar.filter_cookies(URL(url)).items()})
            return FakeResponse(body=ORDER_PAGE)

        http = FakeHttp(handler)
        provider = AmazonProvider(None, None, None, config)
        parcels = await provider.async_fetch(http)
        return parcels, http.requests, seen

    return asyncio.run(run())


@PBT_HEAVY
@given(
    stores=st.lists(st.sampled_from(TLDS), min_size=1, max_size=4, unique=True),
    sid=st.from_regex(r"[A-Za-z0-9]{8,24}", fullmatch=True),
    method=st.sampled_from([None, "browser_cookies"]),
)
def test_legacy_and_browser_entries_read_token_and_fetch_without_login(stores, sid, method):
    # Feature: amazon-app-login, Preservation: Legacy-/Browser-Eintrag liest `token`, kein Login
    config = {
        "account_name": "konto",
        "amazon_stores": ",".join(f"amazon.{t}" for t in stores),
        CONF_TOKEN: json.dumps({"cookies": {"session-id": sid}}),
    }
    if method:
        config[CONF_AUTH_METHOD] = method
    parcels, requests, seen = _fetch(config)

    assert not AmazonProvider(None, None, None, config).uses_app_login
    assert all(method_ == "GET" for method_, _url, _kw in requests)  # kein POST, keine Registrierung
    assert all(url.startswith("https://www.amazon.") for _m, url, _kw in requests)
    # Die Token-Cookies gelten für den ersten Shop (Cookie-Domain wie bisher).
    assert seen and seen[0].get("session-id") == sid
    # Parcel-IDs: www.amazon.<tld>:<bestellnummer>, je Shop eindeutig
    assert sorted(p.provider_id for p in parcels) == sorted(
        f"www.amazon.{t}:302-1234567-1234567" for t in stores
    )


# ------------------------------------------------------------------ 8.5 kein ssl=False
def test_integration_code_never_disables_certificate_verification():
    root = Path(__file__).resolve().parent.parent / "custom_components" / "paket_zentrale"
    files = list(root.rglob("*.py"))
    assert files
    pattern = re.compile(r"ssl\s*=\s*False|verify_ssl\s*=\s*False|CERT_NONE|check_hostname\s*=\s*False")
    offenders = [
        str(path.relative_to(root))
        for path in files
        if pattern.search(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []
