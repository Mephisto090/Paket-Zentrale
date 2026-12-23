"""Property 4 der Spec amazon-tracking-stops-diagnostics: Obergrenze je Zyklus.

# Feature: amazon-tracking-stops-diagnostics, Property 4: Obergrenze der Requests und Zeilen je Zyklus

Alle Daten sind erfunden. Kein Netzwerkzugriff, HTTP läuft über ``FakeHttp``.

**Validates: Requirements 2.1, 2.5, 5.1**
"""

from __future__ import annotations

import asyncio

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from custom_components.parcel_hub.providers.amazon.app_session import (
    MAX_TRACKING_PROBES,
    AppAuthAdapter,
)
from custom_components.parcel_hub.providers.amazon.app_models import AppState
from custom_components.parcel_hub.providers.amazon.diagnostics_log import LoginTrace
from fakes import FakeHttp, FakeResponse

STORES = ["www.amazon.de", "www.amazon.com", "www.amazon.co.uk", "www.amazon.fr"]
STATUS_TEXT = {
    "ofd": "Zustellung heute",
    "transit": "Ankunft morgen",
    "delivered": "Zugestellt heute",
    "ordered": "Bestellt",
}
LINKS = ["card", "none", "foreign"]
TRACKING_PAGE = "<html><body>Noch 3 Stopps</body></html>"

card_spec = st.tuples(st.sampled_from(sorted(STATUS_TEXT)), st.sampled_from(LINKS))
store_pages = st.lists(st.lists(card_spec, max_size=6), min_size=1, max_size=4)


def _page(store_index: int, cards: list[tuple[str, str]]) -> str:
    parts = []
    for i, (status, link) in enumerate(cards):
        oid = f"302-{store_index:03d}{i:04d}-0000001"
        href = {
            "card": f' href="/gp/your-account/ship-track?id={store_index}x{i}"',
            "foreign": f' href="https://evil.example/ship-track?id={i}"',
            "none": "",
        }[link]
        parts.append(
            f'<div data-order-id="{oid}"><a class="item-card__link"{href}>'
            f"{STATUS_TEXT[status]}</a></div>"
        )
    return "<html><body><div id=\"js-yo-main-content\">" + "".join(parts) + "</div></body></html>"


@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(pages=store_pages)
def test_tracking_probe_limits_requests_and_lines_per_cycle(pages):
    lines: list[str] = []

    async def run():
        trace = LoginTrace(strict=True)
        original = trace.event

        def recording(name, *args, **kwargs):
            if name == "amazon_tracking_structure":
                lines.append(name)
            return original(name, *args, **kwargs)

        trace.event = recording  # type: ignore[method-assign]
        adapter = AppAuthAdapter(AppState(), list(STORES), trace)
        adapter.debug = True
        adapter.begin_cycle()
        http = FakeHttp(lambda m, u, k: FakeResponse(200, body=TRACKING_PAGE))
        for index, cards in enumerate(pages):
            store = STORES[index % len(STORES)]
            await adapter.async_probe_tracking(http, store, _page(index, cards), {})
        return http

    http = asyncio.run(run())
    assert len(http.requests) <= MAX_TRACKING_PROBES == 2
    assert len(lines) <= MAX_TRACKING_PROBES
    assert all(method == "GET" for method, _url, _kw in http.requests)
