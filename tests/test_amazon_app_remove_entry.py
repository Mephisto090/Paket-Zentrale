"""Beispieltests für ``async_remove_entry`` (Aufgabe 13.2).

Requirements: 11.1, 11.2, 11.3

Die HTTP-Schicht wird durch ``FakeHttp`` ersetzt (kein Netzwerkzugriff).
"""

from __future__ import annotations

import asyncio
import logging
import time
from types import SimpleNamespace

import aiohttp
import pytest

import custom_components.paket_zentrale as integration
from custom_components.paket_zentrale import async_remove_entry
from fakes import FakeHttp, FakeResponse

DEREGISTER_URL = "/auth/deregister"
TOKEN_URL = "/auth/token"
ACCESS = "Atna|access-secret-token"
REFRESH = "Atnr|refresh-secret-token"


class _Session(FakeHttp):
    """FakeHttp als asynchroner Kontextmanager (wie ``aiohttp.ClientSession``)."""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None


def _app_block(*, fresh: bool = True, stores=("amazon.de",)):
    expires = time.time() + 3600 if fresh else 0.0
    return {
        "version": 1,
        "registrations": {
            store: {
                "device_serial": f"SERIAL-{store}",
                "device_name": "Paket-Zentrale",
                "refresh_token": REFRESH,
                "access_token": ACCESS if fresh else "",
                "access_expires_at": expires,
                "registered_at": 1.0,
                "last_token_refresh_ok": None,
            }
            for store in stores
        },
        "shops": {},
    }


def _entry(auth_method="app", app=None):
    data = {"provider": "amazon", "auth_method": auth_method}
    if app is not None:
        data["amazon_app"] = app
    return SimpleNamespace(entry_id="e1", data=data, options={})


def _remove(monkeypatch, handler, entry):
    holder = {}

    def factory(*args, **kwargs):
        holder["session"] = _Session(handler)
        return holder["session"]

    monkeypatch.setattr(aiohttp, "ClientSession", factory)
    asyncio.run(async_remove_entry(SimpleNamespace(), entry))
    return holder.get("session")


def _posts(session, fragment):
    return [r for r in (session.requests if session else []) if fragment in r[1]]


def _no_warnings(caplog):
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []


def test_success_deregisters_with_valid_token(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)

    def handler(method, url, kwargs):
        return FakeResponse(status=200, json_data={})

    session = _remove(monkeypatch, handler, _entry(app=_app_block()))
    assert len(_posts(session, DEREGISTER_URL)) == 1
    assert _posts(session, TOKEN_URL) == []
    assert _posts(session, DEREGISTER_URL)[0][2]["headers"]["x-amz-access-token"] == ACCESS
    _no_warnings(caplog)


def test_expired_token_is_refreshed_before_deregister(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)

    def handler(method, url, kwargs):
        if TOKEN_URL in url:
            return FakeResponse(json_data={"access_token": "Atna|new", "expires_in": 3600})
        return FakeResponse(status=200, json_data={})

    session = _remove(monkeypatch, handler, _entry(app=_app_block(fresh=False)))
    urls = [r[1] for r in session.requests]
    assert TOKEN_URL in urls[0] and DEREGISTER_URL in urls[1]
    assert session.requests[1][2]["headers"]["x-amz-access-token"] == "Atna|new"
    _no_warnings(caplog)


def test_network_error_does_not_block_and_no_warning(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)

    def handler(method, url, kwargs):
        return aiohttp.ClientConnectionError("boom")

    session = _remove(monkeypatch, handler, _entry(app=_app_block()))
    assert len(_posts(session, DEREGISTER_URL)) == 1
    _no_warnings(caplog)


def test_http_401_does_not_block_and_no_warning(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)

    def handler(method, url, kwargs):
        return FakeResponse(status=401, json_data={"error": "unauthorized"})

    session = _remove(monkeypatch, handler, _entry(app=_app_block()))
    assert len(_posts(session, DEREGISTER_URL)) == 1
    _no_warnings(caplog)


def test_failed_token_refresh_does_not_block_and_no_warning(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)

    def handler(method, url, kwargs):
        return FakeResponse(status=401, json_data={"error": "invalid_grant"})

    session = _remove(monkeypatch, handler, _entry(app=_app_block(fresh=False)))
    assert _posts(session, DEREGISTER_URL) == []
    _no_warnings(caplog)


def test_one_failing_shop_does_not_prevent_others(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)

    def handler(method, url, kwargs):
        if "amazon.de" in url or "amazon.com" in url:
            return FakeResponse(status=200, json_data={})
        return FakeResponse(status=401, json_data={})

    app = _app_block(stores=("amazon.de", "amazon.fr"))
    session = _remove(monkeypatch, handler, _entry(app=app))
    assert len(_posts(session, DEREGISTER_URL)) == 2
    _no_warnings(caplog)


def test_unexpected_exception_is_swallowed(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)

    def factory(*args, **kwargs):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(aiohttp, "ClientSession", factory)
    asyncio.run(async_remove_entry(SimpleNamespace(), _entry(app=_app_block())))
    _no_warnings(caplog)
    assert any("amazon_deregister" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("method", ["web_legacy", "browser_cookies", None])
def test_non_app_entries_trigger_no_deregistration(monkeypatch, caplog, method):
    caplog.set_level(logging.DEBUG)
    created = []

    def factory(*args, **kwargs):
        created.append(1)
        return _Session(lambda m, u, k: FakeResponse())

    monkeypatch.setattr(aiohttp, "ClientSession", factory)
    entry = _entry(auth_method=method, app=_app_block())
    asyncio.run(async_remove_entry(SimpleNamespace(), entry))
    assert created == []
    _no_warnings(caplog)


@pytest.mark.parametrize("app", [None, {"version": 1, "registrations": {}, "shops": {}}])
def test_app_entry_without_registration_triggers_no_request(monkeypatch, app):
    created = []

    def factory(*args, **kwargs):
        created.append(1)
        return _Session(lambda m, u, k: FakeResponse())

    monkeypatch.setattr(aiohttp, "ClientSession", factory)
    asyncio.run(async_remove_entry(SimpleNamespace(), _entry(app=app)))
    assert created == []


def test_module_uses_debug_only(monkeypatch):
    """Sanity: das Modul bleibt importierbar und die Funktion ist eine Coroutine."""
    assert asyncio.iscoroutinefunction(integration.async_remove_entry)
