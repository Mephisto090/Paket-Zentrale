"""Property test for adjacent TOTP window and invalid secret (Aufgabe 3.4)."""
import base64

import pytest
from hypothesis import given, settings, strategies as st

from custom_components.paket_zentrale.amazon_flow import generate_totp
from custom_components.paket_zentrale.providers.amazon.app_auth import (
    adjacent_window_code,
)

_valid_secrets = st.builds(
    lambda raw, lower, spaced: (
        lambda s: (s.lower() if lower else s)
        if not spaced
        else " ".join(s[i : i + 4] for i in range(0, len(s), 4))
    )(base64.b32encode(raw).decode().rstrip("=")),
    st.binary(min_size=10, max_size=32),
    st.booleans(),
    st.booleans(),
)
_times = st.floats(min_value=60.0, max_value=4_000_000_000.0, allow_nan=False)

# Always contains at least one character outside the Base32 alphabet (0, 1, 8, 9, symbols).
_invalid_secrets = st.builds(
    lambda a, bad, b: a + bad + b,
    st.text(alphabet="ABCDEFGHIJKLMNOPQRSTUVWXYZ234567", max_size=20),
    st.sampled_from(list("0189!-_$%#@") + ["é", "▀"]),
    st.text(alphabet="ABCDEFGHIJKLMNOPQRSTUVWXYZ234567", max_size=20),
)


# Feature: amazon-app-login, Property 15: Nachbarfenster und ungültiges Secret
# **Validates: Requirements 2.1, 2.3, 2.6**
@settings(max_examples=200, deadline=None)
@given(secret=_valid_secrets, now=_times)
def test_adjacent_window_code_is_neighbour_window(secret, now):
    offset = int(now) % 30
    shift = 30 if offset >= 15 else -30
    assert adjacent_window_code(secret, now) == generate_totp(secret, now + shift)
    # The neighbour lies in a different 30 s window than the current one.
    assert int(now + shift) // 30 != int(now) // 30
    assert abs(int(now + shift) // 30 - int(now) // 30) == 1


# Feature: amazon-app-login, Property 15: Nachbarfenster und ungültiges Secret
# **Validates: Requirements 2.1, 2.3, 2.6**
@settings(max_examples=200, deadline=None)
@given(secret=_invalid_secrets, now=_times)
def test_invalid_secret_is_rejected(secret, now):
    with pytest.raises(ValueError):
        generate_totp(secret, now)
    with pytest.raises(ValueError):
        adjacent_window_code(secret, now)
