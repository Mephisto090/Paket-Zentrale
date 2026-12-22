"""Property test for the legacy data migration (Aufgabe 9.2)."""
import copy

from hypothesis import given, settings, strategies as st

from custom_components.paket_zentrale.providers.amazon.app_models import (
    AUTH_METHOD_APP,
    AUTH_METHOD_BROWSER,
    AUTH_METHOD_WEB_LEGACY,
    migrate_legacy_data,
)

_text = st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=20)
_scalar = st.none() | st.booleans() | st.integers() | _text
_value = st.recursive(
    _scalar,
    lambda inner: st.lists(inner, max_size=3)
    | st.dictionaries(_text, inner, max_size=3),
    max_leaves=6,
)
# Credential values: missing, None, empty or non-empty.
_cred = st.sampled_from([None, "", "user@example.com"]) | _text
_methods = st.sampled_from(
    [AUTH_METHOD_APP, AUTH_METHOD_WEB_LEGACY, AUTH_METHOD_BROWSER, "custom"]
)


@st.composite
def _legacy_data(draw):
    data = draw(st.dictionaries(_text, _value, max_size=8))
    for key in ("username", "password", "auth_method"):
        data.pop(key, None)
    for key in ("username", "password"):
        if draw(st.booleans()):
            data[key] = draw(_cred)
    if draw(st.booleans()):
        data["token"] = draw(_text)
    if draw(st.booleans()):
        data["account_name"] = draw(_text)
    if draw(st.booleans()):
        data["auth_method"] = draw(_methods)
    return data


# Feature: amazon-app-login, Property 8: Migration erhält Daten und ist idempotent
# **Validates: Requirements 12.1, 12.2, 12.4, 12.5, 12.6, 14.3**
@settings(max_examples=200, deadline=None)
@given(data=_legacy_data())
def test_migration_preserves_data_and_is_idempotent(data):
    original = copy.deepcopy(data)
    result = migrate_legacy_data(data)

    # Input is not mutated; result is an independent dict.
    assert data == original
    assert result is not data

    # All original keys are kept with equal values.
    for key, value in original.items():
        assert key in result
        assert result[key] == value
    assert set(result) - set(original) <= {"auth_method"}

    if original.get("auth_method"):
        # An already set auth_method is never overwritten (incl. "app").
        assert result["auth_method"] == original["auth_method"]
    else:
        has_credentials = bool(original.get("username")) and bool(
            original.get("password")
        )
        expected = AUTH_METHOD_WEB_LEGACY if has_credentials else AUTH_METHOD_BROWSER
        assert result["auth_method"] == expected
        # Never switches to the app login automatically.
        assert result["auth_method"] != AUTH_METHOD_APP

    # Idempotent.
    assert migrate_legacy_data(result) == result
