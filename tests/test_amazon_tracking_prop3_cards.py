"""Property 3: Auswahl der Karten (amazon-tracking-stops-diagnostics, Task 1.4)."""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from custom_components.parcel_hub.providers.amazon.parser import (
    _segment_status,
    active_cards_for_tracking,
)

# Erfundene Kartentexte je Zielstatus.
CARD_TEXT = {
    "out_for_delivery": "Zustellung heute",
    "in_transit": "Unterwegs",
    "preparing": "Wird vorbereitet",
    "ordered": "Bestellt",
    "delivered": "Zugestellt heute",
    "problem": "Nicht zugestellt",
}
ACTIVE = {"out_for_delivery", "in_transit"}


def _page(statuses: list[str]) -> str:
    cards = "".join(
        f'<div class="order-card"><span>Bestellnummer 302-{i + 1:07d}-{i + 1:07d}</span>'
        f"<span>{CARD_TEXT[status]}</span></div>"
        for i, status in enumerate(statuses)
    )
    return f"<html><body>{cards}</body></html>"


# Feature: amazon-tracking-stops-diagnostics, Property 3: Auswahl der Karten
# **Validates: Requirements 2.1, 2.2, 2.3**
@settings(max_examples=200, deadline=None)
@given(
    statuses=st.lists(st.sampled_from(sorted(CARD_TEXT)), max_size=12),
    limit=st.integers(min_value=-1, max_value=6),
)
def test_property_3_card_selection(statuses: list[str], limit: int) -> None:
    html = _page(statuses)
    result = active_cards_for_tracking(html, limit)

    assert len(result) <= max(limit, 0)
    assert all(status in ACTIVE for status, _segment in result)
    assert all(_segment_status(segment)[0] == status for status, segment in result)

    ranks = [0 if status == "out_for_delivery" else 1 for status, _ in result]
    assert ranks == sorted(ranks)

    expected = [s for s in statuses if s == "out_for_delivery"] + [
        s for s in statuses if s == "in_transit"
    ]
    assert [status for status, _ in result] == expected[: max(limit, 0)]


def test_zero_limit_and_empty_page() -> None:
    assert active_cards_for_tracking(_page(["out_for_delivery"]), 0) == []
    assert active_cards_for_tracking("", 2) == []
