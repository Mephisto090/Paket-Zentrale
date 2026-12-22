"""Property tests for the Amazon app models (Aufgaben 2.2 und 2.3)."""
import json

from hypothesis import given, settings, strategies as st

from custom_components.paket_zentrale.providers.amazon.app_models import (
    APP_STATE_VERSION,
    STORES,
    AppRegistration,
    AppState,
    CookieRecord,
    ShopCookies,
)

_text = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",)), min_size=0, max_size=30
)
_name = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",)), min_size=1, max_size=20
)
# JSON-safe finite numbers (floats survive a JSON round trip exactly).
_number = st.floats(allow_nan=False, allow_infinity=False, width=64)

_registrations = st.builds(
    AppRegistration,
    device_serial=_name,
    device_name=_text,
    refresh_token=_name,
    access_token=_text,
    access_expires_at=_number,
    registered_at=_number,
    last_token_refresh_ok=st.none() | _number,
)


def _cookie(store: str):
    domain = STORES[store].domain
    domains = st.sampled_from([domain, domain.lstrip("."), f"www{domain}", f"sub{domain}"])
    return st.builds(
        CookieRecord,
        name=_name,
        value=_text,
        domain=domains,
        path=st.sampled_from(["/", "/gp", "/ap"]),
        secure=st.booleans(),
        expires=st.none() | _number,
    )


@st.composite
def _shop_entry(draw):
    store = draw(st.sampled_from(sorted(STORES)))
    shop = draw(
        st.builds(
            ShopCookies,
            registration=_name,
            obtained_at=_number,
            variant=st.sampled_from(["A", "B", "C"]),
            cookies=st.lists(_cookie(store), max_size=6).map(tuple),
        )
    )
    return store, shop


_states = st.builds(
    AppState,
    registrations=st.dictionaries(_name, _registrations, max_size=4),
    shops=st.lists(_shop_entry(), max_size=4).map(dict),
    version=st.just(APP_STATE_VERSION),
)


# Feature: amazon-app-login, Property 7: Round-Trip der gespeicherten Struktur
# **Validates: Requirements 4.4, 5.3, 5.6, 8.1**
@settings(max_examples=200, deadline=None)
@given(state=_states)
def test_app_state_round_trip(state):
    stored = state.to_dict()
    # Serialisierung ist JSON-fähig und verlustfrei.
    restored_json = json.loads(json.dumps(stored))
    assert restored_json == stored
    assert AppState.from_dict(stored) == state
    assert AppState.from_dict(restored_json) == state
    # Zweite Serialisierung ist stabil.
    assert AppState.from_dict(stored).to_dict() == stored


# --- Property 16: Gerätename (Task 2.3) ---------------------------------------------------------
import unicodedata as _ud

from hypothesis import given as _given, settings as _settings, strategies as _st

from custom_components.paket_zentrale.providers.amazon.app_models import (
    DEVICE_NAME_MAX_LENGTH as _DN_MAX,
    DEVICE_NAME_PREFIX as _DN_PREFIX,
    _sanitize_name as _dn_sanitize,
    build_device_name as _build_device_name,
)

_account_names = _st.one_of(
    _st.text(max_size=80),
    _st.text(alphabet=_st.characters(categories=("Cc", "Cf", "Zl", "Zp", "Cs", "Co")), max_size=40),
    _st.text(alphabet=_st.sampled_from(list("äöüßéñ漢字😀\u202e\u0000\r\n\t/\\\"'<>&;`$%{}[]()*#@!")) , max_size=60),
    _st.text(alphabet=_st.sampled_from(list("abcXYZ019 -_.")), max_size=80),
)


def _allowed(ch: str) -> bool:
    return ch.isalnum() or ch in " -_."


# Feature: amazon-app-login, Property 16: Gerätename
# **Validates: Requirements 3.2, 10.1, 10.2**
@_settings(max_examples=300, deadline=None)
@_given(name=_account_names, multiple=_st.booleans())
def test_property_16_device_name(name: str, multiple: bool) -> None:
    result = _build_device_name(name, multiple_entries=multiple)

    assert result.startswith(_DN_PREFIX)
    assert len(result) <= _DN_MAX
    assert all(_allowed(c) for c in result)
    assert not any(_ud.category(c).startswith("C") for c in result)

    cleaned = _dn_sanitize(name)
    if not multiple or not cleaned:
        assert result == _DN_PREFIX
    else:
        suffix = result[len(_DN_PREFIX):]
        if suffix:
            assert suffix.startswith(" - ")
            appended = suffix[3:]
            assert appended and cleaned.startswith(appended)
        # kurze Namen erscheinen vollständig
        if len(_DN_PREFIX) + 3 + len(cleaned) <= _DN_MAX:
            assert result == f"{_DN_PREFIX} - {cleaned}".rstrip(" -_.")


@_given(name=_account_names)
def test_property_16_device_name_deterministic(name: str) -> None:
    assert _build_device_name(name, multiple_entries=True) == _build_device_name(name, multiple_entries=True)
