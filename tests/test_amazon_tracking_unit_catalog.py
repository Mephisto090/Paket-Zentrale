"""Unit-Tests fuer Ereigniskatalog und Erlaubtlisten der Tracking-Diagnose (Aufgabe 2.4).

Spec: amazon-tracking-stops-diagnostics. Alle Daten sind erfunden.
"""
import logging

import pytest

from custom_components.parcel_hub.providers.amazon import diagnostics_log as dl

_FIELDS = (
    "store", "card_status", "tracking_url_source", "url_pattern", "http_class", "body_size",
    "auth_state", "has_stops_text", "stops_number_present", "has_map_marker",
    "script_json_keys", "xhr_hints", "class_counts",
)


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def _trace() -> tuple[dl.LoginTrace, _Capture]:
    logger = logging.getLogger("test_amazon_tracking_unit_catalog")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    handler = _Capture()
    logger.handlers[:] = [handler]
    return dl.LoginTrace(strict=True, logger=logger), handler


def _emit(trace: dl.LoginTrace, html: str, **overrides: object) -> None:
    summary = dl.summarize_tracking_page(html, trace.secrets)
    fields: dict[str, object] = {
        "store": "www.amazon.de",
        "card_status": "out_for_delivery",
        "tracking_url_source": "link",
        "url_pattern": "/gp/your-account/ship-track",
        "http_class": "2xx",
        "body_size": "4.8e4B",
        "auth_state": summary.auth_state,
        "has_stops_text": summary.has_stops_text,
        "stops_number_present": summary.stops_number_present,
        "has_map_marker": summary.has_map_marker,
        "script_json_keys": summary.script_json_keys,
        "xhr_hints": summary.xhr_hints,
        "class_counts": summary.class_counts,
    }
    fields.update(overrides)
    trace.event("amazon_tracking_structure", "info", **fields)


def test_catalog_entry_step_97_warning_no_warn_no_http():
    spec = dl.EVENTS["amazon_tracking_structure"]
    assert spec.step == 97
    assert spec.http is False
    assert spec.warn is False
    assert spec.level == logging.WARNING
    for name in _FIELDS:
        assert name in spec.fields


def test_event_line_is_written_at_warning_level():
    trace, handler = _trace()
    _emit(trace, "<html><body><p>Ihr Paket ist unterwegs</p></body></html>")
    (record,) = handler.records
    assert record.levelno == logging.WARNING
    message = record.getMessage()
    assert "event=amazon_tracking_structure" in message and "step=97" in message


def test_unknown_field_raises_value_error():
    trace, handler = _trace()
    with pytest.raises(ValueError):
        trace.event("amazon_tracking_structure", "info", store="www.amazon.de", body="<b>x</b>")
    assert handler.records == []


def test_value_outside_enumeration_raises_value_error():
    trace, handler = _trace()
    with pytest.raises(ValueError):
        _emit(trace, "<html></html>", tracking_url_source="somewhere")
    with pytest.raises(ValueError):
        _emit(trace, "<html></html>", http_class="2xx-ok")
    assert handler.records == []


def test_script_with_known_and_unknown_keys_reports_only_allowlisted_names():
    html = (
        "<html><body><script>var d = {\"stopsAway\": 3, \"driverName\": \"Max\","
        " \"remainingStops\": 2, \"secretKey\": 1};</script></body></html>"
    )
    summary = dl.summarize_tracking_page(html)
    assert summary.script_json_keys == ("stopsAway", "remainingStops")
    assert set(summary.script_json_keys) <= set(dl._SCRIPT_KEY_ALLOWLIST)
    trace, handler = _trace()
    _emit(trace, html)
    message = handler.records[0].getMessage()
    assert "script_json_keys=stopsAway,remainingStops" in message
    assert "driverName" not in message and "secretKey" not in message


def test_script_with_only_unknown_keys_yields_empty_names():
    html = "<html><script>var d = {\"driverName\": \"x\", \"other\": 1};</script></html>"
    assert dl.summarize_tracking_page(html).script_json_keys == ()


def test_xhr_hints_only_from_allowlist():
    html = (
        "<html><script>fetch('/progress-tracker/package/abc/tracking-events');"
        "fetch('/internal/secret-endpoint');</script></html>"
    )
    hints = dl.summarize_tracking_page(html).xhr_hints
    assert hints == ("progress-tracker", "tracking-events")
    assert set(hints) <= set(dl._XHR_ALLOWLIST)


def test_page_without_stops_yields_false_flags_and_dash_lists():
    html = "<html><body><p>Ihr Paket ist unterwegs</p></body></html>"
    summary = dl.summarize_tracking_page(html)
    assert summary.has_stops_text is False
    assert summary.stops_number_present is False
    assert summary.has_map_marker is False
    assert summary.script_json_keys == () and summary.xhr_hints == ()
    trace, handler = _trace()
    _emit(trace, html)
    message = handler.records[0].getMessage()
    assert "has_stops_text=false" in message
    assert "stops_number_present=false" in message
    assert "has_map_marker=false" in message
    assert "script_json_keys=-" in message
    assert "xhr_hints=-" in message
