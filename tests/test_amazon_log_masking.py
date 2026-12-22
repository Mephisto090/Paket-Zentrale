"""Property test for masking and number formats of diagnostics_log (Aufgabe 1.2)."""
import re
import string

from hypothesis import given, settings, strategies as st

from custom_components.paket_zentrale.providers.amazon import diagnostics_log as dl

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_DIGITS3 = re.compile(r"\d{3}")
_PLACEHOLDERS = "[redacted][email]#"

_ALNUM = string.ascii_letters + string.digits

# Secrets of at least 8 characters; substrings of the placeholders are excluded,
# because the placeholder itself may legitimately remain in the output.
secrets_st = st.text(alphabet=_ALNUM + "-_!%", min_size=8, max_size=24).filter(
    lambda s: s not in _PLACEHOLDERS and not any(s in p for p in ("[redacted]", "[email]"))
)
emails_st = st.builds(
    lambda user, host, tld: f"{user}@{host}.{tld}",
    st.text(alphabet=string.ascii_lowercase + string.digits + "._", min_size=1, max_size=12),
    st.text(alphabet=string.ascii_lowercase, min_size=1, max_size=10),
    st.sampled_from(["de", "com", "co.uk"]),
)
orders_st = st.from_regex(r"\d{3}-\d{7}-\d{7}", fullmatch=True)
digits_st = st.text(alphabet=string.digits, min_size=3, max_size=20)
free_st = st.text(alphabet=string.ascii_letters + string.digits + " .,:;=/?&-_", max_size=30)


@st.composite
def texts_with_secrets(draw):
    secrets = draw(st.lists(secrets_st, max_size=3))
    pieces = draw(st.lists(
        st.one_of(st.sampled_from(secrets) if secrets else free_st,
                  emails_st, orders_st, digits_st, free_st),
        max_size=8,
    ))
    sep = draw(st.sampled_from([" ", "&", "=", ""]))
    return sep.join(pieces), secrets


# Feature: amazon-app-login, Property 2: Maskierungsfunktionen sind sicher und idempotent
# **Validates: Requirements 9.2, 17.3, 17.9**
@settings(max_examples=200, deadline=None)
@given(texts_with_secrets())
def test_mask_text_safe_and_idempotent(data):
    text, secrets = data
    masked = dl.mask_text(text, secrets)
    for secret in secrets:
        assert secret not in masked
    assert not _EMAIL.search(masked)
    assert not _DIGITS3.search(masked)
    assert dl.mask_text(masked, secrets) == masked
    assert dl.finalize_line(text, secrets) == masked


# Feature: amazon-app-login, Property 2: Maskierungsfunktionen sind sicher und idempotent
# **Validates: Requirements 9.2, 17.3, 17.9**
@settings(max_examples=200, deadline=None)
@given(
    host=st.text(alphabet=string.ascii_lowercase, min_size=3, max_size=10),
    path=st.lists(st.text(alphabet=string.ascii_lowercase, min_size=1, max_size=8), max_size=3),
    query=st.dictionaries(
        st.text(alphabet=string.ascii_lowercase + "_", min_size=1, max_size=8),
        st.text(alphabet=string.ascii_uppercase, min_size=8, max_size=16),
        min_size=1, max_size=4,
    ),
)
def test_safe_url_has_no_query_values(host, path, query):
    url = (f"https://user:PASSWORD@{host}.example/" + "/".join(path)
           + "?" + "&".join(f"{k}={v}" for k, v in query.items()) + "#FRAGMENT")
    result = dl.safe_url(url)
    assert result.host == f"{host}.example"
    assert result.path == "/" + "/".join(path)
    assert result.query_keys == tuple(sorted(query))
    rendered = repr(result)
    for value in query.values():
        assert value not in rendered
    assert "PASSWORD" not in rendered and "FRAGMENT" not in rendered


# Feature: amazon-app-login, Property 2: Maskierungsfunktionen sind sicher und idempotent
# **Validates: Requirements 9.2, 17.3, 17.9**
@settings(max_examples=200, deadline=None)
@given(st.integers(min_value=100, max_value=599))
def test_fmt_status_letters_only(code):
    text = dl.fmt_status(code)
    assert re.fullmatch(r"[A-Za-z_]+", text)


# Feature: amazon-app-login, Property 2: Maskierungsfunktionen sind sicher und idempotent
# **Validates: Requirements 9.2, 17.3, 17.9**
@settings(max_examples=200, deadline=None)
@given(st.floats(min_value=0, max_value=10_000, allow_nan=False))
def test_fmt_seconds_format(value):
    text = dl.fmt_seconds(value)
    assert text == ">99s" or re.fullmatch(r"\d{1,2}\.\ds", text)
    assert not _DIGITS3.search(text)


# Feature: amazon-app-login, Property 2: Maskierungsfunktionen sind sicher und idempotent
# **Validates: Requirements 9.2, 17.3, 17.9**
@settings(max_examples=300, deadline=None)
@given(st.one_of(st.integers(min_value=0, max_value=1_000), st.integers(min_value=0, max_value=10**12)))
def test_fmt_size_format_and_mantissa(n):
    text = dl.fmt_size(n)
    assert not _DIGITS3.search(text)
    if text == ">9.9e9B":
        assert n >= 10**10 - 5 * 10**8
        return
    if n < 100:
        assert text == f"{n}B"
        return
    match = re.fullmatch(r"(\d)\.(\d)e(\d)B", text)
    assert match, text
    mantissa = int(match.group(1)) * 10 + int(match.group(2))
    exponent = int(match.group(3))
    # two significant digits, rounded: error at most half a unit of the last digit
    assert abs(mantissa * 10 ** (exponent - 1) - n) <= 5 * 10 ** (exponent - 1)


# Feature: amazon-app-login, Property 2: Maskierungsfunktionen sind sicher und idempotent
# **Validates: Requirements 9.2, 17.3, 17.9**
@settings(max_examples=200, deadline=None)
@given(st.integers(min_value=-10, max_value=10**6))
def test_fmt_count_at_most_two_digits(n):
    text = dl.fmt_count(n)
    assert not _DIGITS3.search(text)
    assert text == "99+" or re.fullmatch(r"\d{1,2}", text)
