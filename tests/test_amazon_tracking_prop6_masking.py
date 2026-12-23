"""Property 6: Maskierung der Strukturzeile (amazon-tracking-stops-diagnostics, Task 2.3).

Geprüft wird die fertige Logzeile von ``amazon_tracking_structure``, gebaut aus
``summarize_tracking_page``/``tracking_url_pattern`` über ``LoginTrace`` (Event-Katalog
und ``finalize_line``).
"""

from __future__ import annotations

import logging
import re

from hypothesis import given, settings
from hypothesis import strategies as st

from custom_components.parcel_hub.providers.amazon import diagnostics_log as dl

LETTERS = "abcdefghijklmnopqrstuvwxyz"

# Erfundene Werte mit eindeutigem Präfix, damit zufällige Treffer in der Zeile ausgeschlossen sind.
word = st.text(alphabet=LETTERS, min_size=6, max_size=12).map(lambda s: "xqz" + s)
digits = st.text(alphabet="0123456789", min_size=3, max_size=14)
email = st.builds(lambda a, d: f"{a}@mail{d}.example.com", word, st.sampled_from(["", "x", "yy"]))
# Klassennamen dürfen als Struktur erscheinen (Buchstaben), nur Ziffernfolgen müssen weg.
class_name = st.builds(
    lambda w, d: f"kls{w[3:]}{d}", word, digits
)


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


def _build_line(html: str, url: str, secret: str) -> str:
    logger = logging.getLogger("test.prop6.masking")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    handler = _Capture()
    logger.addHandler(handler)
    try:
        trace = dl.LoginTrace(strict=True, logger=logger)
        trace.register_secret(secret)
        secrets = trace.secrets
        summary = dl.summarize_tracking_page(html, secrets)
        trace.event(
            "amazon_tracking_structure",
            "ok",
            store="amazon.de",
            card_status="in_transit",
            tracking_url_source="card_href",
            url_pattern=dl.tracking_url_pattern(url, secrets),
            http_class="2xx",
            body_size=dl.fmt_size(len(html)),
            auth_state=summary.auth_state,
            has_stops_text=summary.has_stops_text,
            stops_number_present=summary.stops_number_present,
            has_map_marker=summary.has_map_marker,
            script_json_keys=summary.script_json_keys,
            xhr_hints=summary.xhr_hints,
            class_counts=summary.class_counts,
        )
    finally:
        logger.removeHandler(handler)
    structure = [ln for ln in handler.lines if "event=amazon_tracking_structure" in ln]
    assert len(structure) == 1
    return structure[0]


def _list_field(line: str, name: str) -> list[str]:
    match = re.search(rf"(?:^|\s){name}=(\S+)", line)
    assert match, f"{name} fehlt in {line!r}"
    return [] if match.group(1) == "-" else match.group(1).split(",")


# Feature: amazon-tracking-stops-diagnostics, Property 6: Maskierung der Strukturzeile
# **Validates: Requirements 5.10, 5.11, 6.1, 6.2, 6.3, 6.4**
@settings(max_examples=200, deadline=None)
@given(
    name=word,
    title=word,
    secret=word,
    mail=email,
    number=digits,
    query_value=word,
    classes=st.lists(class_name, min_size=1, max_size=6),
    keys=st.lists(st.sampled_from(dl._SCRIPT_KEY_ALLOWLIST), max_size=4),
    hints=st.lists(st.sampled_from(dl._XHR_ALLOWLIST), max_size=3),
    noise_key=word,
    stops_text=st.booleans(),
    path_id=digits,
)
def test_tracking_structure_line_is_masked(
    name, title, secret, mail, number, query_value, classes, keys, hints,
    noise_key, stops_text, path_id,
) -> None:
    url = f"https://www.amazon.de/gp/your-account/ship-track/{path_id}?token={query_value}&id={number}#frag"
    script_keys = ", ".join(f'"{k}": {number}' for k in keys)
    script_hints = " ".join(f"/{h}/ {'/api/' if h == 'api' else ''}" for h in hints)
    class_attrs = "".join(f'<div class="{c}">{name}</div>' for c in classes)
    stops = f"Noch {number[:2]} Stopps entfernt" if stops_text else "Hallo"
    html = (
        "<html><head>"
        f"<title>{title} {mail}</title>"
        f'<script>var d = {{{script_keys}, "{noise_key}": "{mail}"}}; var u = "{url}"; {script_hints}</script>'
        "</head><body>"
        f"<p>{name} {secret} {mail} {number}</p><p>{stops}</p>"
        f'<a href="{url}">{title}</a>{class_attrs}'
        "</body></html>"
    )

    line = _build_line(html, url, secret)

    assert not re.search(r"\d{3,}", line), line
    assert "@" not in line
    # Der Feldname ``http_class`` ist Teil des Katalogs, kein URL-Rest.
    assert "http" not in line.replace("http_class=", "").casefold()
    assert "://" not in line
    assert "?" not in line
    for value in (name, title, secret, query_value, noise_key, "frag", "token="):
        assert value.casefold() not in line.casefold(), (value, line)
    assert set(_list_field(line, "script_json_keys")) <= set(dl._SCRIPT_KEY_ALLOWLIST)
    assert set(_list_field(line, "xhr_hints")) <= set(dl._XHR_ALLOWLIST)
