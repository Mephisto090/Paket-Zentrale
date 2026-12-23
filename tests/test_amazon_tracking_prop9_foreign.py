"""Property 9: Fremdhost wird nie abgerufen.

# Feature: amazon-tracking-stops-diagnostics, Property 9: Fremdhost wird nie abgerufen

**Validates: Requirements 4.3, 4.5, 4.6**
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from hypothesis import given, settings
from hypothesis import strategies as st

from custom_components.parcel_hub.providers.amazon.app_models import AppState
from custom_components.parcel_hub.providers.amazon.app_session import AppAuthAdapter
from custom_components.parcel_hub.providers.amazon.diagnostics_log import LoginTrace

STORES = ["www.amazon.de", "www.amazon.com", "www.amazon.co.uk"]
FOREIGN_HOSTS = [
    "evil.example", "www.amazon.de.evil.example", "amazon.de", "attacker.test",
    "localhost", "127.0.0.1", "www.amazon.com",
]  # fmt: skip
PATHS = ["/gp/your-account/ship-track?id=1", "/progress-tracker/package/x1", "/track", "/orders"]


@dataclass
class _Response:
    status: int = 200
    body: str = "<html><body><p>Seite</p></body></html>"
    headers: dict = field(default_factory=dict)

    async def text(self) -> str:
        return self.body


class _Ctx:
    def __init__(self, http: "_Http", url: str) -> None:
        self.http, self.url = http, url

    async def __aenter__(self) -> _Response:
        self.http.requests.append(self.url)
        return self.http.handler(self.url)

    async def __aexit__(self, *exc: object) -> None:
        return None


class _Http:
    """ClientSession-Attrappe: protokolliert jede angefragte URL."""

    def __init__(self, handler) -> None:
        self.handler = handler
        self.requests: list[str] = []

    def get(self, url: str, **kwargs):
        return _Ctx(self, url)


def _card(i: int, hrefs: list[str], root_href: str | None) -> str:
    links = "".join(f'<a href="{h}">Lieferung verfolgen</a>' for h in hrefs)
    root = f'<a href="{root_href}">Details</a>' if root_href else ""
    return (
        f'<div class="order-card"><span>Bestellnummer 302-{i + 1:07d}-{i + 1:07d}</span>'
        f"<span>Unterwegs</span>{root}{links}</div>"
    )


@st.composite
def foreign_hrefs(draw, store: str) -> str:
    host = draw(st.sampled_from([h for h in FOREIGN_HOSTS if h != store]))
    path = draw(st.sampled_from(PATHS))
    kind = draw(st.integers(0, 5))
    if kind == 0:
        return f"https://{host}{path}"
    if kind == 1:
        return f"//{host}{path}"
    if kind == 2:
        return f"http://{host}{path}"
    if kind == 3:
        return f"https://{store}@{host}{path}"
    if kind == 4:
        return f"https://user:pw@{host}{path}"
    return f"https://{host}:8443{path}"


@st.composite
def redirect_targets(draw, store: str) -> str:
    kind = draw(st.integers(0, 3))
    if kind == 0:
        return draw(foreign_hrefs(store))
    if kind == 1:
        return f"https://{store}.evil.example{draw(st.sampled_from(PATHS))}"
    if kind == 2:
        return f"/\\evil.example{draw(st.sampled_from(PATHS))}"
    return f"https://{store}@evil.example/x"


def _run(store: str, html: str, handler) -> list[str]:
    async def go() -> list[str]:
        adapter = AppAuthAdapter(AppState(), [store], LoginTrace(strict=True))
        adapter.debug = True
        adapter.begin_cycle()
        http = _Http(handler)
        await adapter.async_probe_tracking(http, store, html, {"Accept": "text/html"})
        return http.requests

    return asyncio.run(go())


def _assert_only_store(requests: list[str], store: str) -> None:
    for url in requests:
        parts = urlsplit(url)
        assert parts.scheme == "https", url
        assert parts.hostname == store, url
        assert parts.netloc == store, url


# Fremdhost-Links auf der Bestellseite (Links und Kartenwurzel) -> kein Request
@settings(max_examples=100, deadline=None)
@given(data=st.data(), store=st.sampled_from(STORES))
def test_foreign_links_are_never_requested(data, store):
    n_cards = data.draw(st.integers(1, 3))
    cards = []
    for i in range(n_cards):
        hrefs = data.draw(st.lists(foreign_hrefs(store), min_size=1, max_size=3))
        root = data.draw(st.one_of(st.none(), foreign_hrefs(store)))
        cards.append(_card(i, hrefs, root))
    html = f"<html><body>{''.join(cards)}</body></html>"
    requests = _run(store, html, lambda url: _Response())
    assert requests == []


# Gültiger Store-Link, Redirect-Ziele auf Fremdhosts (auch nach mehreren Hops)
@settings(max_examples=100, deadline=None)
@given(
    data=st.data(),
    store=st.sampled_from(STORES),
    status=st.sampled_from([301, 302, 303, 307, 308]),
    hops_ok=st.integers(0, 2),
)
def test_redirects_to_foreign_hosts_are_never_followed(data, store, status, hops_ok):
    target = data.draw(redirect_targets(store))
    html = f"<html><body>{_card(0, [f'https://{store}/progress-tracker/package/x1'], None)}</body></html>"
    calls = {"n": 0}

    def handler(url: str) -> _Response:
        calls["n"] += 1
        if calls["n"] <= hops_ok:
            return _Response(status=status, headers={"Location": f"/gp/ship-track/hop{calls['n']}"})
        return _Response(status=status, headers={"Location": target})

    requests = _run(store, html, handler)
    assert requests, "Store-Link wurde nicht abgerufen"
    _assert_only_store(requests, store)
    assert len(requests) == hops_ok + 1


# Gemischte Seite: nur Store-Hosts tauchen in der Request-Liste auf
@settings(max_examples=100, deadline=None)
@given(data=st.data(), store=st.sampled_from(STORES))
def test_mixed_page_requests_only_store_host(data, store):
    cards = []
    for i in range(data.draw(st.integers(1, 3))):
        hrefs = data.draw(
            st.lists(
                st.one_of(
                    foreign_hrefs(store),
                    st.sampled_from(PATHS),
                    st.sampled_from(PATHS).map(lambda p: f"https://{store}{p}"),
                ),
                min_size=1,
                max_size=3,
            )
        )
        cards.append(_card(i, hrefs, data.draw(st.one_of(st.none(), foreign_hrefs(store)))))
    target = data.draw(redirect_targets(store))
    html = f"<html><body>{''.join(cards)}</body></html>"

    def handler(url: str) -> _Response:
        return _Response(status=302, headers={"Location": target})

    requests = _run(store, html, handler)
    _assert_only_store(requests, store)
