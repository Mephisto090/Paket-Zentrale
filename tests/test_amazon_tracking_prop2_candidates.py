"""Property 2: Kandidatensuche wirft nie und liefert nur Quellen der Erlaubtliste.

# Feature: amazon-tracking-stops-diagnostics, Property 2: Kandidatensuche wirft nie und liefert nur Quellen der Erlaubtliste

**Validates: Requirements 3.1, 3.6**
"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from custom_components.parcel_hub.providers.amazon.parser import (
    TrackingCandidate,
    tracking_candidates,
)

ALLOWED_SOURCES = {"card_href", "link"}

_HREFS = st.sampled_from(
    [
        "/gp/your-account/ship-track?orderId=302-0000001-0000001",
        "/progress-tracker/package/abc",
        "/gp/css/shiptrack/view.html",
        "/track/xyz",
        "https://www.amazon.de/gp/your-account/ship-track",
        "https://evil.example/x",
        "//evil.example",
        "",
        "javascript:alert(1)",
    ]
)
_TEXTS = st.sampled_from(
    ["Lieferung verfolgen", "Paket verfolgen", "Track package", "Details", "", "1234"]
)

_MARKUP = st.lists(
    st.one_of(
        st.builds(
            lambda h, t: f'<a class="item-card__link" href="{h}">{t}</a>', _HREFS, _TEXTS
        ),
        st.builds(lambda h, t: f"<a href='{h}'>{t}</a>", _HREFS, _TEXTS),
        st.sampled_from(["<a", "</a>", "<a href=", "<div><a href=\"/x\">", "<", ">", "&", "<!--", "<script>"]),
        st.text(max_size=30),
    ),
    max_size=12,
).map("".join)

_SEGMENTS = st.one_of(st.text(max_size=300), _MARKUP)


@settings(max_examples=200, deadline=None)
@given(segment=_SEGMENTS)
def test_tracking_candidates_never_raises_and_sources_allowed(segment: str) -> None:
    result = tracking_candidates(segment)
    assert isinstance(result, list)
    for candidate in result:
        assert isinstance(candidate, TrackingCandidate)
        assert candidate.source in ALLOWED_SOURCES
