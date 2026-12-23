"""Property 1 der Spec amazon-tracking-stops-diagnostics: Host-Bindung.

# Feature: amazon-tracking-stops-diagnostics, Property 1: Host-Bindung der aufgelösten URL

**Validates: Requirements 4.1, 4.2, 4.3, 4.4**
"""

from __future__ import annotations

from urllib.parse import unquote, urlsplit

from hypothesis import given, settings
from hypothesis import strategies as st

from custom_components.parcel_hub.providers.amazon.parser import resolve_tracking_url

BLOCKED = {
    "cancel", "buy-again", "returns", "signin", "signout",
    "logout", "add-to-cart", "delete",
}  # fmt: skip

stores = st.sampled_from(["www.amazon.de", "www.amazon.com", "www.amazon.co.uk", "www.amazon.fr"])
foreign = st.sampled_from(
    ["evil.example", "www.amazon.de.evil.example", "amazon.de", "attacker.test", "localhost"]
)
seg = st.sampled_from(
    ["gp", "your-account", "ship-track", "progress-tracker", "package", "track", "orders", "x1"]
    + sorted(BLOCKED)
    + [s.upper() for s in sorted(BLOCKED)]
)
paths = st.lists(seg, max_size=5).map(lambda p: "/" + "/".join(p))
queries = st.one_of(st.just(""), st.text(alphabet="abc=&%12-_", max_size=12).map(lambda q: "?" + q))
fragments = st.one_of(st.just(""), st.text(alphabet="abc12", max_size=6).map(lambda f: "#" + f))
noise = st.text(max_size=30)
junk = st.sampled_from(["\\", "\x00", "\n", "\t", " ", "\x7f", "@", "//", "%5c", "%0a"])


@st.composite
def hrefs(draw, store):
    path = draw(paths)
    tail = draw(queries) + draw(fragments)
    kind = draw(st.integers(0, 8))
    if kind == 0:
        return path + tail
    if kind == 1:
        return f"https://{store}{path}{tail}"
    if kind == 2:
        return f"https://{draw(foreign)}{path}{tail}"
    if kind == 3:
        return f"https://user:pw@{store}{path}{tail}"
    if kind == 4:
        return f"//{draw(foreign)}{path}{tail}"
    if kind == 5:
        return f"http://{store}{path}{tail}"
    if kind == 6:
        return f"https://{store}@{draw(foreign)}{path}{tail}"
    if kind == 7:
        a, b = draw(junk), draw(junk)
        return draw(st.sampled_from([f"https://{store}", "", "/"])) + a + path + b + tail
    return draw(noise)


@settings(max_examples=300, deadline=None)
@given(data=st.data(), store=stores)
def test_resolve_tracking_url_host_binding(data, store):
    href = data.draw(hrefs(store))
    result = resolve_tracking_url(href, store)
    if result is None:
        return
    parts = urlsplit(result)
    assert parts.scheme == "https"
    assert parts.hostname == store
    assert parts.netloc == store  # keine Userinfo, kein Port
    assert parts.fragment == "" and "#" not in result
    segments = {s.casefold() for s in unquote(parts.path).split("/") if s}
    assert not segments & BLOCKED
    assert "\\" not in result
    assert not any(ord(c) <= 0x20 or ord(c) == 0x7F for c in result)
