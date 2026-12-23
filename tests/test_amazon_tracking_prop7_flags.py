"""Property 7: Erkennung der Stopp-Flags.

# Feature: amazon-tracking-stops-diagnostics, Property 7: Erkennung der Stopp-Flags

**Validates: Requirements 5.7, 5.8, 5.13**
"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from custom_components.parcel_hub.providers.amazon.diagnostics_log import (
    summarize_tracking_page,
)

_STOP_TEXTS = ("Stopp", "Stopps", "stops away", "stop away")
_FILLER_WORDS = (
    "Lieferung", "Paket", "unterwegs", "heute", "Fahrer", "Ihre", "Sendung",
    "wird", "zugestellt", "Delivery", "package", "arriving", "today",
)

_filler = st.lists(st.sampled_from(_FILLER_WORDS), min_size=0, max_size=5).map(" ".join)
_number = st.integers(min_value=1, max_value=99)
_stop_text = st.sampled_from(_STOP_TEXTS)


def _page(text: str) -> str:
    return f"<html><body><div class='a-row'><p>{text}</p></div></body></html>"


@settings(max_examples=100, deadline=None)
@given(n=_number, stop=_stop_text, before=_filler, after=_filler, prefix=st.sampled_from(("", "Noch ", "Nur ", "only ")))
def test_number_before_stop_text(n, stop, before, after, prefix):
    summary = summarize_tracking_page(_page(f"{before} {prefix}{n} {stop} {after}"))
    assert summary.has_stops_text is True
    assert summary.stops_number_present is True


@settings(max_examples=100, deadline=None)
@given(n=_number, stop=_stop_text, before=_filler, after=_filler, sep=st.sampled_from((" ", ": ", " - ")))
def test_number_after_stop_text(n, stop, before, after, sep):
    summary = summarize_tracking_page(_page(f"{before} {stop}{sep}{n} {after}"))
    assert summary.has_stops_text is True
    assert summary.stops_number_present is True


@settings(max_examples=100, deadline=None)
@given(stop=_stop_text, before=_filler, after=_filler)
def test_stop_text_without_number(stop, before, after):
    summary = summarize_tracking_page(_page(f"{before} {stop} {after}"))
    assert summary.has_stops_text is True
    assert summary.stops_number_present is False


@settings(max_examples=100, deadline=None)
@given(text=_filler, n=st.one_of(st.none(), _number))
def test_no_stop_text_means_both_flags_false(text, n):
    body = text if n is None else f"{text} {n} {text}"
    summary = summarize_tracking_page(_page(body))
    assert summary.has_stops_text is False
    assert summary.stops_number_present is False
