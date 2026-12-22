"""Property test for the HTTPS and host allowlist (Aufgabe 3.3)."""
from urllib.parse import urlsplit

from hypothesis import given, settings, strategies as st

from custom_components.paket_zentrale.providers.amazon.app_auth import (
    allowed_hosts,
    is_allowed_url,
)
from custom_components.paket_zentrale.providers.amazon.app_models import STORES

_ALLOWED = sorted(allowed_hosts())
_label = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789-", min_size=1, max_size=12)
_foreign_hosts = st.one_of(
    st.builds(lambda a, b: f"{a}.{b}", _label, st.sampled_from(["com", "de", "net", "org"])),
    st.sampled_from(_ALLOWED).map(lambda h: f"evil-{h}"),
    st.sampled_from(_ALLOWED).map(lambda h: f"{h}.evil.com"),
    st.sampled_from(_ALLOWED).map(lambda h: f"sub.{h}"),
    st.sampled_from(_ALLOWED).map(lambda h: h[:-1]),
).filter(lambda h: h.lower() not in allowed_hosts())
_path = st.sampled_from(["", "/", "/ap/signin", "/ap/maplanding?x=1", "/a/b#frag"])


def _expected(url: str) -> bool:
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and host is not None
        and host.lower() in allowed_hosts()
        and port in (None, 443)
        and parts.username is None
    )


# Feature: amazon-app-login, Property 14: Nur HTTPS und erlaubte Hosts
# **Validates: Requirements 8.5**
@settings(max_examples=200)
@given(
    scheme=st.sampled_from(["https", "http", "ftp", "file", "javascript", ""]),
    host=st.one_of(st.sampled_from(_ALLOWED), _foreign_hosts),
    path=_path,
)
def test_property_14_only_https_and_allowed_hosts(scheme, host, path):
    url = f"{scheme}://{host}{path}"
    result = is_allowed_url(url)
    assert result == _expected(url)
    if scheme == "https" and host in allowed_hosts():
        assert result is True
    if scheme != "https" or host not in allowed_hosts():
        assert result is False


# Feature: amazon-app-login, Property 14: Nur HTTPS und erlaubte Hosts (beliebige Strings)
# **Validates: Requirements 8.5**
@settings(max_examples=200)
@given(url=st.text(max_size=60))
def test_property_14_arbitrary_strings_never_allowed_without_https(url):
    if not url.lower().startswith("https://"):
        assert is_allowed_url(url) is False


def test_all_configured_stores_are_allowed_and_userinfo_is_not():
    for store in STORES:
        assert is_allowed_url(f"https://{store}/ap/signin")
    assert is_allowed_url("https://api.amazon.com/auth/register")
    assert not is_allowed_url("https://amazon.com@evil.com/")
    assert not is_allowed_url("http://amazon.com/")
