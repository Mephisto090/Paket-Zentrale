"""Property tests for the Amazon app protocol helpers (Aufgabe 3.2)."""
import base64
import hashlib
import re
from urllib.parse import parse_qs, urlsplit

from hypothesis import given, settings, strategies as st

from custom_components.paket_zentrale.providers.amazon.app_auth import (
    DEVICE_TYPE,
    OAUTH_SCOPE,
    build_client_id,
    build_oauth_url,
    code_challenge,
    create_code_verifier,
)
from custom_components.paket_zentrale.providers.amazon.app_models import STORES

_B64URL = re.compile(r"^[A-Za-z0-9_-]+$")

_serials = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",)), min_size=0, max_size=64
)
_ascii_serials = st.text(
    alphabet="0123456789ABCDEFabcdef", min_size=1, max_size=40
)


# Feature: amazon-app-login, Property 13: PKCE und Client-ID
# **Validates: Requirements 1.1, 3.1, 8.5**
@settings(max_examples=100, deadline=None)
@given(st.integers(min_value=0, max_value=10_000))
def test_property_13_pkce_verifier_and_challenge(_seed):
    verifier = create_code_verifier()
    assert _B64URL.match(verifier)
    assert "=" not in verifier
    # 32 random bytes -> 43 base64url chars without padding
    assert len(verifier) == 43
    expected = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    challenge = code_challenge(verifier)
    assert challenge == expected
    assert _B64URL.match(challenge)


# Feature: amazon-app-login, Property 13: PKCE und Client-ID
# **Validates: Requirements 1.1, 3.1, 8.5**
@settings(max_examples=100, deadline=None)
@given(_serials)
def test_property_13_client_id_roundtrip(serial):
    client_id = build_client_id(serial)
    assert bytes.fromhex(client_id).decode() == serial + "#" + DEVICE_TYPE


# Feature: amazon-app-login, Property 13: PKCE und Client-ID
# **Validates: Requirements 1.1, 3.1, 8.5**
@settings(max_examples=100, deadline=None)
@given(
    st.sampled_from(sorted(STORES)),
    _ascii_serials,
    st.sampled_from(["de-DE", "en-GB", "fr-FR", "sv-SE"]),
)
def test_property_13_oauth_url_parameters(store_key, serial, language):
    store = STORES[store_key]
    verifier = create_code_verifier()
    url = build_oauth_url(store, serial, verifier, language)
    parts = urlsplit(url)

    assert parts.scheme == "https"
    # Global sign-in host (reference aioamazondevices before #885), not the shop host.
    assert parts.hostname == store.signin_host == "www.amazon.com"
    assert parts.path == "/ap/signin"

    q = {k: v for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
    assert all(len(v) == 1 for v in q.values())
    q = {k: v[0] for k, v in q.items()}

    assert q["openid.mode"] == "checkid_setup"
    assert q["openid.claimed_id"] == "http://specs.openid.net/auth/2.0/identifier_select"
    assert q["openid.identity"] == "http://specs.openid.net/auth/2.0/identifier_select"
    assert q["openid.ns"] == "http://specs.openid.net/auth/2.0"
    assert q["openid.ns.pape"] == "http://specs.openid.net/extensions/pape/1.0"
    assert q["openid.pape.max_auth_age"] == "0"
    assert q["accountStatusPolicy"] == "P1"
    assert q["openid.assoc_handle"]
    assert q["pageId"]
    assert q["openid.ns.oa2"]
    assert q["openid.oa2.response_type"] == "code"
    assert q["openid.oa2.scope"] == OAUTH_SCOPE
    assert q["openid.oa2.code_challenge_method"] == "S256"
    assert q["openid.oa2.code_challenge"] == code_challenge(verifier)
    assert q["openid.oa2.client_id"] == "device:" + build_client_id(serial)
    assert q["language"] == language
    assert q["openid.return_to"].startswith("https://")
