"""Key consistency of strings.json, translations/de.json and the code (task 8.4).

Requirements: 7.6, 7.8
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from custom_components.paket_zentrale.providers.amazon.app_errors import (
    ERROR_KEYS,
    Reason,
)

ROOT = Path(__file__).resolve().parents[1] / "custom_components" / "paket_zentrale"
STRINGS = json.loads((ROOT / "strings.json").read_text(encoding="utf-8"))
DE = json.loads((ROOT / "translations" / "de.json").read_text(encoding="utf-8"))
CONFIG_FLOW = (ROOT / "config_flow.py").read_text(encoding="utf-8")

APP_STEPS = {"amazon_otp", "amazon_approval", "amazon_registered"}
# Legacy steps of the old Amazon login; removed from the texts by task 8.3.
LEGACY_STEPS = {"amazon_totp", "amazon_2fa_confirm"}
# Every Reason except TOKEN_REJECTED can be shown in a form; the token key is
# additionally used for reauth and has a text as well.
FORM_KEYS = {ERROR_KEYS[r] for r in Reason}


def _paths(node, prefix=""):
    """Return all leaf paths of a nested dict."""
    if isinstance(node, dict) and node:
        out = set()
        for key, value in node.items():
            out |= _paths(value, f"{prefix}/{key}")
        return out
    return {prefix}


def _placeholders(text: str) -> set[str]:
    return set(re.findall(r"\{(\w+)\}", text))


def test_error_keys_have_text_in_both_files():
    for name, data in (("strings.json", STRINGS), ("de.json", DE)):
        errors = data["config"]["error"]
        missing = sorted(k for k in FORM_KEYS if not errors.get(k, "").strip())
        assert not missing, f"{name}: error keys without text: {missing}"


def test_approval_required_in_both_files():
    assert STRINGS["config"]["error"]["amazon_approval_required"].strip()
    assert DE["config"]["error"]["amazon_approval_required"].strip()


def test_app_steps_present_in_both_files():
    for name, data in (("strings.json", STRINGS), ("de.json", DE)):
        steps = data["config"]["step"]
        missing = sorted(APP_STEPS - set(steps))
        assert not missing, f"{name}: missing steps {missing}"
        for step in APP_STEPS:
            assert steps[step].get("title", "").strip(), f"{name}: {step} title"
            assert steps[step].get("description", "").strip(), f"{name}: {step} description"


def test_legacy_steps_removed_from_texts():
    for data in (STRINGS, DE):
        assert not LEGACY_STEPS & set(data["config"]["step"])


def test_strings_and_de_have_same_structure():
    assert _paths(STRINGS) == _paths(DE)


def test_strings_and_de_have_same_placeholders():
    def walk(node, prefix=""):
        if isinstance(node, dict):
            for key, value in node.items():
                yield from walk(value, f"{prefix}/{key}")
        elif isinstance(node, str):
            yield prefix, _placeholders(node)

    de = dict(walk(DE))
    for path, names in walk(STRINGS):
        assert de.get(path) == names, f"placeholder mismatch at {path}"


def test_flow_error_keys_and_steps_have_texts():
    steps = set(STRINGS["config"]["step"])
    errors = set(STRINGS["config"]["error"])
    used_errors = set(re.findall(r'"base":\s*"([a-z0-9_]+)"', CONFIG_FLOW))
    used_steps = set(re.findall(r'step_id="([a-z0-9_]+)"', CONFIG_FLOW))
    used_steps.discard("init")  # options flow, separate section
    assert not (used_errors - errors), sorted(used_errors - errors)
    assert not (used_steps - LEGACY_STEPS - steps), sorted(used_steps - LEGACY_STEPS - steps)
