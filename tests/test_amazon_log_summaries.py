"""Property test for summarize_html / summarize_json (Aufgabe 1.4)."""
import json
import string

from hypothesis import given, settings, strategies as st

from custom_components.paket_zentrale.providers.amazon import diagnostics_log as dl

# Geheimnisse: eindeutiger Marker plus Buchstaben, ohne HTML-/JSON-Sonderzeichen.
secret = st.text(alphabet=string.ascii_letters, min_size=6, max_size=16).map(lambda s: "SECRETxq" + s)
secrets_list = st.lists(secret, min_size=1, max_size=4, unique=True)
field_names = st.lists(
    st.sampled_from(["email", "password", "otpCode", "metadata1", "appActionToken", "claim"]),
    min_size=1, max_size=5, unique=True,
)
form_ids = st.sampled_from(["ap_login_form", "auth-mfa-form", "cvf-form", "signIn"])
json_keys = st.sampled_from(["access_token", "refresh_token", "user", "items", "id", "meta"])


def _assert_clean(summary: object, secret_values: list[str]) -> None:
    text = repr(summary) + json.dumps(summary, default=str)
    for value in secret_values:
        assert value not in text


@st.composite
def html_with_secrets(draw):
    values = draw(secrets_list)
    names = draw(field_names)
    form_id = draw(form_ids)
    inputs = "".join(
        f'<input type="text" name="{name}" value="{draw(st.sampled_from(values))}">' for name in names
    )
    body = "".join(f"<p>{draw(st.sampled_from(values))}</p>" for _ in range(draw(st.integers(0, 3))))
    page = (
        f"<html><head><title>Anmelden</title></head><body>{body}"
        f'<form id="{form_id}" action="/ap/signin">{inputs}</form></body></html>'
    )
    return page, values, names, form_id


# Feature: amazon-app-login, Property 6: Zusammenfassungen enthalten nur Struktur
# Validates: Requirements 17.4, 17.5
@settings(max_examples=100, deadline=None)
@given(html_with_secrets())
def test_html_summary_has_structure_only(case):
    page, values, names, form_id = case
    summary = dl.summarize_html(page)
    _assert_clean(summary, values)
    assert summary["title"] == "Anmelden"
    assert summary["form_ids"] == [form_id]
    assert summary["form_fields"] == names
    assert set(summary) == {"title", "form_ids", "form_fields", "messages", "auth_ids", "noscript", "scripts"}


# Feature: amazon-app-login, Property 6: Zusammenfassungen enthalten nur Struktur
# Validates: Requirements 17.4, 17.5
@settings(max_examples=100, deadline=None)
@given(secrets_list, st.data())
def test_html_messages_are_masked(values, data):
    chosen = data.draw(st.sampled_from(values))
    page = (
        '<html><body><div id="auth-error-message-box">'
        f"<span>Fehler {chosen} bei Anmeldung</span></div></body></html>"
    )
    summary = dl.summarize_html(page, values)
    _assert_clean(summary, values)
    assert any("[redacted]" in message for message in summary["messages"])


json_scalar = st.one_of(st.none(), st.booleans(), st.integers(), st.floats(allow_nan=False), secret)
json_tree = st.recursive(
    json_scalar,
    lambda children: st.one_of(
        st.lists(children, max_size=3),
        st.dictionaries(json_keys, children, max_size=4),
    ),
    max_leaves=12,
)


# Feature: amazon-app-login, Property 6: Zusammenfassungen enthalten nur Struktur
# Validates: Requirements 17.4, 17.6
@settings(max_examples=100, deadline=None)
@given(st.dictionaries(json_keys, json_tree, max_size=5), secret)
def test_json_summary_has_no_values(data, marker):
    data["secret_holder"] = marker
    summary = dl.summarize_json(data)
    leaked = [marker] + [
        s for s in _strings(data) if s.startswith("SECRETxq")
    ]
    _assert_clean(summary, leaked)
    assert set(summary["keys"]) == set(data) or len(data) > 30  # type: ignore[arg-type]
    # Als JSON-Text ergibt sich dieselbe Struktur.
    assert dl.summarize_json(json.dumps(data)) == summary


# Feature: amazon-app-login, Property 6: Zusammenfassungen enthalten nur Struktur
# Validates: Requirements 17.4, 17.6
@settings(max_examples=100, deadline=None)
@given(secrets_list)
def test_json_error_texts_are_masked(values):
    data = {"error": f"invalid {values[0]}", "error_description": f"bad {values[-1]}", "token": values[0]}
    summary = dl.summarize_json(data, values)
    _assert_clean(summary, values)
    assert "[redacted]" in str(summary["error"])
    assert summary["keys"] == {"error": "str", "error_description": "str", "token": "str"}


def _strings(value: object):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)
