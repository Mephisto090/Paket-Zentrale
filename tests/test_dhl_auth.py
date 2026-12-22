"""Bug-Condition-Exploration: DHL-Sitzungswiederherstellung nach Neustart (Task 1).

Je Test ist die Ursachenhypothese (H1 bis H5 aus dem Design) angegeben. Die Tests
kodieren das ERWARTETE Verhalten; Bestehen auf unfixed Code widerlegt (bzw. belegt
nicht) die Hypothese, Scheitern liefert ein Gegenbeispiel.

**Validates: Requirements 1.9, 1.10, 1.11, 2.9, 2.10, 2.11**
"""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import pytest
from aiohttp import ClientConnectionError
from hypothesis import HealthCheck, given, settings, strategies as st

from custom_components.paket_zentrale.const import CONF_TOKEN
from custom_components.paket_zentrale.coordinator import PaketZentraleCoordinator
from custom_components.paket_zentrale.providers.base import ProviderAuthError, ProviderUnavailable
from custom_components.paket_zentrale.providers.dhl.auth import DHLAuth, DHLSession
from custom_components.paket_zentrale.providers.dhl.provider import DHLProvider
from fakes import FakeHttp, FakeResponse

PBT = settings(max_examples=12, deadline=None, suppress_health_check=[HealthCheck.too_slow])
TOKEN = st.from_regex(r"[A-Za-z0-9]{8,24}", fullmatch=True)
CONFIG = {"dhl_client_id": "client-test"}


def _expired(refresh: str = "refresh-alt", id_token: str | None = "id-alt") -> DHLSession:
    return DHLSession("access-alt", refresh, id_token, time.time() - 3600)


def _refresh(handler, session: DHLSession, config: dict | None = None):
    holder: dict = {}

    async def run():
        auth = DHLAuth(session, dict(config or CONFIG))
        http = FakeHttp(handler)
        holder["auth"], holder["http"] = auth, http
        return await auth.async_get_session(http)

    try:
        holder["result"] = asyncio.run(run())
    except Exception as err:  # noqa: BLE001 - Test inspiziert die Ausnahme selbst
        holder["error"] = err
    return holder


# ---------------------------------------------------------------- H3 (1.10 / 2.10)
@PBT
@given(id_token=TOKEN, new_refresh=TOKEN)
def test_h3_refresh_without_id_token_keeps_old_id_token(id_token, new_refresh):
    payload = {"access_token": "access-neu", "refresh_token": new_refresh, "expires_in": 3600}
    held = _refresh(
        lambda m, u, k: FakeResponse(json_data=payload), _expired(id_token=id_token)
    )
    assert "error" not in held, held.get("error")
    assert held["result"].id_token == id_token


# ---------------------------------------------------------------- H4 (1.9 / 2.11)
_TRANSIENT = st.sampled_from(
    [ClientConnectionError("down"), TimeoutError(), FakeResponse(status=503)]
)


@PBT
@given(failure=_TRANSIENT)
def test_h4_transient_refresh_failure_does_not_trigger_reauth(failure):
    held = _refresh(lambda m, u, k: failure, _expired())
    assert not isinstance(held.get("error"), ProviderAuthError)
    assert "result" not in held  # kein stiller Erfolg


@PBT
@given(failure=_TRANSIENT)
def test_h4_transient_refresh_failure_is_reported_as_provider_unavailable(failure):
    session = _expired()
    before = (session.access_token, session.refresh_token, session.id_token, session.expires_at)
    held = _refresh(lambda m, u, k: failure, session)
    assert isinstance(held.get("error"), ProviderUnavailable)
    after = (held["auth"].session.access_token, held["auth"].session.refresh_token,
             held["auth"].session.id_token, held["auth"].session.expires_at)
    assert after == before


# ---------------------------------------------------------------- H1 (1.9 / 2.9)
@PBT
@given(refresh=TOKEN)
def test_h1_refresh_request_matches_reference_without_client_secret(refresh):
    """Dokumentiert Header/Body des Refresh-Requests (beweist allein keine Ursache)."""
    payload = {"access_token": "a", "refresh_token": "r", "id_token": "i", "expires_in": 3600}
    held = _refresh(lambda m, u, k: FakeResponse(json_data=payload), _expired(refresh=refresh))
    assert "error" not in held, held.get("error")
    _method, _url, kwargs = held["http"].requests[0]
    assert set(kwargs["data"]) == {"client_id", "grant_type", "refresh_token"}
    assert "Authorization" not in kwargs["headers"]


# ---------------------------------------------------------------- Fehlerklassifikation
@PBT
@given(
    status=st.sampled_from([400, 401, 403]),
    error=st.sampled_from(
        ["invalid_grant", "invalid_request", "invalid_client", "unauthorized_client"]
    ),
)
def test_permanent_oauth_error_triggers_reauth(status, error):
    held = _refresh(
        lambda m, u, k: FakeResponse(status=status, json_data={"error": error}), _expired()
    )
    assert isinstance(held.get("error"), ProviderAuthError)


@PBT
@given(status=st.sampled_from([400, 401, 403]))
def test_rejection_without_oauth_error_stays_unavailable(status):
    session = _expired()
    held = _refresh(lambda m, u, k: FakeResponse(status=status, json_data={}), session)
    assert isinstance(held.get("error"), ProviderUnavailable)
    assert held["auth"].session.refresh_token == "refresh-alt"


def test_other_oauth_error_stays_unavailable():
    held = _refresh(
        lambda m, u, k: FakeResponse(status=400, json_data={"error": "server_error"}),
        _expired(),
    )
    assert isinstance(held.get("error"), ProviderUnavailable)


# ---------------------------------------------------------------- H2 / H5 (1.11 / 2.9)
def _entry(token: dict | None) -> SimpleNamespace:
    data = {"provider": "dhl", "dhl_client_id": "client-test", "dhl_login_code": None}
    if token is not None:
        data[CONF_TOKEN] = json.dumps(token)
    return SimpleNamespace(data=data)


def _coordinator(entry: SimpleNamespace, provider: DHLProvider) -> SimpleNamespace:
    def update_entry(target, data):
        target.data = data

    return SimpleNamespace(
        provider=provider,
        entry=entry,
        provider_name="dhl",
        hass=SimpleNamespace(config_entries=SimpleNamespace(async_update_entry=update_entry)),
    )


def _provider_for(entry: SimpleNamespace) -> DHLProvider:
    return DHLProvider(None, None, entry.data.get(CONF_TOKEN), dict(entry.data))


@PBT
@given(new_refresh=TOKEN)
def test_h2_h5_rotated_refresh_token_survives_client_failure_and_restart(new_refresh):
    """Refresh ok, danach Folgefehler im Client: neuer Start muss rotiertes Token lesen."""
    entry = _entry({"access_token": "a", "refresh_token": "refresh-alt", "id_token": "i",
                    "expires_at": time.time() - 3600})
    provider = _provider_for(entry)

    def handler(method, url, kwargs):
        if method == "POST":
            return FakeResponse(json_data={"access_token": "neu", "refresh_token": new_refresh,
                                           "id_token": "i2", "expires_in": 3600})
        return ClientConnectionError("down")

    async def run():
        await provider.async_fetch(FakeHttp(handler))

    with pytest.raises(Exception):  # noqa: B017 - Folgefehler wird simuliert
        asyncio.run(run())

    PaketZentraleCoordinator._persist_provider_session(_coordinator(entry, provider))
    restarted = _provider_for(entry)._session()
    assert restarted.refresh_token == new_refresh


@PBT
@given(refresh=TOKEN)
def test_h5_persist_does_not_overwrite_stored_session_with_empty_values(refresh):
    """Eine leere Provider-Sitzung darf das gespeicherte Token nicht ersetzen (1.11)."""
    stored = {"access_token": "a", "refresh_token": refresh, "id_token": "i", "expires_at": 1.0}
    entry = _entry(stored)
    provider = _provider_for(entry)
    provider.auth = DHLAuth(DHLSession(), dict(entry.data))  # leere Sitzung im Provider
    PaketZentraleCoordinator._persist_provider_session(_coordinator(entry, provider))
    assert _provider_for(entry)._session().refresh_token == refresh


# ---------------------------------------------------------------- H6
def test_h6_second_fetch_sends_rotated_refresh_token():
    """Zwei Abrufe im selben Prozess: der zweite muss das rotierte Token senden."""
    sent: list[str] = []

    def handler(method, url, kwargs):
        if method == "POST":
            sent.append(kwargs["data"]["refresh_token"])
            # expires_in <= 60 s: Access-Token gilt sofort wieder als abgelaufen.
            return FakeResponse(json_data={"access_token": f"a{len(sent)}",
                                           "refresh_token": f"refresh-{len(sent)}",
                                           "id_token": "i", "expires_in": 30})
        return ClientConnectionError("down")

    entry = _entry({"access_token": "a", "refresh_token": "refresh-0", "id_token": "i",
                    "expires_at": time.time() - 3600})
    provider = _provider_for(entry)

    async def run():
        http = FakeHttp(handler)
        for _ in range(2):
            with pytest.raises(Exception):  # noqa: B017 - Folgefehler im Client
                await provider.async_fetch(http)

    asyncio.run(run())
    assert sent == ["refresh-0", "refresh-1"]


def test_h6_invalid_stored_token_is_diagnosable_without_leaking_value(caplog):
    secret = "geheim-kein-json-XYZ123"
    provider = DHLProvider(None, None, secret, {CONF_TOKEN: secret, "dhl_client_id": "c"})
    with caplog.at_level("DEBUG"):
        session = provider._session()
    assert session.refresh_token is None
    messages = [r.getMessage() for r in caplog.records]
    assert any("not valid JSON" in m for m in messages)
    assert not any(secret in m for m in messages)
