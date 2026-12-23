"""Unit-Tests für Tracking-Kandidaten und Host-Validierung (Task 1.5).

Nur erfundene Daten.
"""

import pytest

from custom_components.parcel_hub.providers.amazon.parser import (
    TrackingCandidate,
    resolve_tracking_url,
    tracking_candidates,
)

STORE = "www.amazon.de"


# --- tracking_candidates -------------------------------------------------


def test_root_anchor_is_card_href():
    segment = '<a class="item-card__link" href="/gp/your-account/order-details?orderID=302-0000001-0000001"><div>Karte</div></a>'
    assert tracking_candidates(segment) == [
        TrackingCandidate("/gp/your-account/order-details?orderID=302-0000001-0000001", "card_href")
    ]


def test_link_by_path_segment():
    for seg in ("ship-track", "progress-tracker", "shiptrack", "track"):
        href = f"/gp/{seg}/package/ABC"
        segment = f'<div>Karte</div><a href="{href}">Details</a>'
        assert tracking_candidates(segment) == [TrackingCandidate(href, "link")]


@pytest.mark.parametrize("text", ["Lieferung verfolgen", "Paket verfolgen", "Track package"])
def test_link_by_text(text):
    segment = f'<div>Karte</div><a href="/x/y">{text}</a>'
    assert tracking_candidates(segment) == [TrackingCandidate("/x/y", "link")]


def test_unrelated_link_ignored():
    segment = '<div>Karte</div><a href="/gp/help">Hilfe</a>'
    assert tracking_candidates(segment) == []


def test_duplicate_href_listed_once_in_document_order():
    segment = (
        '<a href="/gp/your-account/ship-track?a=1">Karte</a>'
        '<a href="/progress-tracker/package/X">Paket verfolgen</a>'
        '<a href="/progress-tracker/package/X">Lieferung verfolgen</a>'
    )
    result = tracking_candidates(segment)
    assert [c.href for c in result] == [
        "/gp/your-account/ship-track?a=1",
        "/progress-tracker/package/X",
    ]
    assert [c.source for c in result] == ["card_href", "link"]


def test_root_anchor_not_root_when_preceded_by_other_tag():
    segment = '<div><a href="/gp/help">Hilfe</a></div>'
    assert tracking_candidates(segment) == []


def test_malformed_or_empty_markup_gives_list():
    assert tracking_candidates("") == []
    assert tracking_candidates("<a href=") == []
    assert isinstance(tracking_candidates("<<a href='/x'>>><a"), list)


# --- resolve_tracking_url ------------------------------------------------


def test_relative_path_resolved():
    assert (
        resolve_tracking_url("/gp/your-account/ship-track?x=1", STORE)
        == "https://www.amazon.de/gp/your-account/ship-track?x=1"
    )


def test_absolute_same_host_https_accepted():
    assert (
        resolve_tracking_url("https://www.amazon.de/progress-tracker/package/X", STORE)
        == "https://www.amazon.de/progress-tracker/package/X"
    )


def test_host_case_insensitive_and_port_443():
    assert resolve_tracking_url("https://WWW.Amazon.DE:443/a", STORE) == "https://www.amazon.de/a"


def test_fragment_removed():
    assert resolve_tracking_url("/a/b#frag", STORE) == "https://www.amazon.de/a/b"


@pytest.mark.parametrize(
    "href",
    [
        "http://www.amazon.de/a",  # anderes Schema
        "ftp://www.amazon.de/a",
        "https://www.amazon.com/a",  # anderer Host
        "https://www.amazon.de.evil.example/a",
        "https://evil.example/www.amazon.de",
        "https://www.amazon.de@evil.example/a",  # @-Trick
        "https://user:pw@www.amazon.de/a",  # Userinfo
        "https://www.amazon.de:8443/a",  # anderer Port
        "//www.amazon.de/a",  # scheme-relativ
        "//evil.example/a",
        "/a\\b",  # Backslash
        "https:\\\\www.amazon.de\\a",
        "/a\nb",  # Steuerzeichen
        "/a\tb",
        "/a\x00b",
        "ship-track/x",  # relativ ohne führenden Slash
        "javascript:alert(1)",
        "",
    ],
)
def test_invalid_hrefs_rejected(href):
    assert resolve_tracking_url(href, STORE) is None


@pytest.mark.parametrize(
    "segment",
    ["cancel", "buy-again", "returns", "signin", "signout", "logout", "add-to-cart", "delete"],
)
def test_blocklist_segments_rejected(segment):
    assert resolve_tracking_url(f"/gp/{segment}/x", STORE) is None
    assert resolve_tracking_url(f"https://{STORE}/{segment}", STORE) is None
    assert resolve_tracking_url(f"/gp/{segment.upper()}/x", STORE) is None


def test_blocklist_encoded_segment_rejected():
    assert resolve_tracking_url("/gp/%63ancel/x", STORE) is None


def test_blocklist_only_matches_whole_segments():
    assert resolve_tracking_url("/gp/cancellation-info/x", STORE) is not None
