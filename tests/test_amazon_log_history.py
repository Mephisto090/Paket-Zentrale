"""Property test for the login history of LoginTrace (Aufgabe 1.3)."""
import logging

from hypothesis import given, settings, strategies as st

from custom_components.paket_zentrale.providers.amazon import diagnostics_log as dl

_QUIET = logging.getLogger("test_amazon_log_history_quiet")
_QUIET.addHandler(logging.NullHandler())
_QUIET.propagate = False

_EVENT_NAMES = sorted(dl.EVENTS)

_event_strategy = st.tuples(
    st.sampled_from(_EVENT_NAMES),
    st.sampled_from(["ok", "fail", "info"]),
    st.one_of(st.none(), st.sampled_from(["js_wall", "captcha", "unknown_page", "otp_rejected"])),
)


# Feature: amazon-app-login, Property 4: Login-Verlauf ist begrenzt und geordnet
# **Validates: Requirements 17.11, 17.13**
@settings(max_examples=200, deadline=None)
@given(events=st.lists(_event_strategy, min_size=0, max_size=160))
def test_history_is_bounded_and_ordered(events):
    trace = dl.LoginTrace(strict=True, logger=_QUIET)
    for name, status, reason in events:
        fields = {"reason": reason} if reason else {}
        trace.event(name, status, **fields)

    expected = events[-dl.HISTORY_SIZE:]
    history = list(trace.history)

    assert len(history) == min(len(events), 50)
    assert [(h.event, h.status, h.reason) for h in history] == [
        (name, status, reason) for name, status, reason in expected
    ]
    assert [h.step for h in history] == [dl.EVENTS[name].step for name, _s, _r in expected]
    times = [h.at for h in history]
    assert times == sorted(times)
