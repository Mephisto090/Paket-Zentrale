"""Smoke tests for the README (task 16.3), checked in both languages.

Requirements: 17.14, 17.17, 18.1, 18.2, 18.3, 18.4, 18.5, 18.6
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from custom_components.paket_zentrale.providers.amazon import diagnostics_log
from custom_components.paket_zentrale.providers.amazon.diagnostics_log import EVENTS

README = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
_SPLIT = README.index("\n## Deutsch")
SECTIONS = {"en": README[:_SPLIT], "de": README[_SPLIT:]}

HEADINGS = {
    "en": "Unofficial Amazon interface and device registration",
    "de": "Inoffizielle Amazon-Schnittstelle und Geräteregistrierung",
}
# Requirement 18.2 - 18.6: every statement needs all markers of one group.
STATEMENTS = {
    "en": {
        "unofficial interface (18.2)": ["unofficial", "does not document", "Alexa app"],
        "device name (18.3)": ["registers itself", '"Paket-Zentrale"'],
        "terms of use (18.4)": ["terms of use", "restrictions on your Amazon account"],
        "removal (18.5)": ["Removing the device", "Paket-Zentrale"],
        "cookie import alternative (18.6)": ["browser cookie import", "does not register a device"],
    },
    "de": {
        "unofficial interface (18.2)": ["inoffizielle", "nicht dokumentierte", "Alexa-App"],
        "device name (18.3)": ["registriert sich", "„Paket-Zentrale“"],
        "terms of use (18.4)": ["Nutzungsbedingungen", "Einschränkungen deines Amazon-Kontos"],
        "removal (18.5)": ["Gerät entfernen", "Paket-Zentrale"],
        "cookie import alternative (18.6)": ["Browser-Cookie-Import", "registriert kein Gerät"],
    },
}
LOGGER_NAME = "custom_components.paket_zentrale.providers.amazon"


def _table_rows(text: str) -> dict[str, str]:
    """Event table rows: event name -> step column."""
    rows = {}
    for match in re.finditer(r"^\| `(amazon_\w+)` \| (\d+) \|", text, re.MULTILINE):
        rows[match.group(1)] = match.group(2)
    return rows


@pytest.mark.parametrize("lang", ["en", "de"])
def test_heading_present(lang: str) -> None:
    assert re.search(rf"^#+ {re.escape(HEADINGS[lang])}$", SECTIONS[lang], re.MULTILINE)


@pytest.mark.parametrize("lang", ["en", "de"])
def test_required_statements_in_section(lang: str) -> None:
    text = SECTIONS[lang]
    start = text.index(HEADINGS[lang])
    end = text.find("\n#### ", start)
    section = text[start:end if end != -1 else None]
    for name, markers in STATEMENTS[lang].items():
        for marker in markers:
            assert marker.lower() in section.lower(), f"{lang}: {name} lacks {marker!r}"


@pytest.mark.parametrize("lang", ["en", "de"])
def test_logger_name_matches_code(lang: str) -> None:
    assert diagnostics_log.LOGGER.name == LOGGER_NAME
    assert f"`{LOGGER_NAME}`" in SECTIONS[lang]
    assert f"{LOGGER_NAME}: debug" in SECTIONS[lang]


@pytest.mark.parametrize("lang", ["en", "de"])
def test_event_catalog_matches_events(lang: str) -> None:
    rows = _table_rows(SECTIONS[lang])
    assert set(rows) == set(EVENTS), (
        f"{lang}: missing {set(EVENTS) - set(rows)}, extra {set(rows) - set(EVENTS)}"
    )
    for name, spec in EVENTS.items():
        assert rows[name] == str(spec.step), f"{lang}: step of {name}"


@pytest.mark.parametrize("lang", ["en", "de"])
def test_catalog_has_debug_and_warning_example(lang: str) -> None:
    text = SECTIONS[lang]
    assert re.search(r"^amazon event=\w+ step=\d+ .*status=ok", text, re.MULTILINE)
    assert re.search(r"^amazon event=\w+ step=\d+ .*status=fail .*reason=", text, re.MULTILINE)
