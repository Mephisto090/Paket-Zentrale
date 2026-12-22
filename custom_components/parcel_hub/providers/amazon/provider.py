"""Amazon provider facade."""

from __future__ import annotations

from aiohttp import ClientSession

from ...const import (
    CONF_AMAZON_APP,
    CONF_AMAZON_STORES,
    CONF_AMAZON_TOTP_SECRET,
    CONF_AUTH_METHOD,
    CONF_DEBUG_LOGGING,
    CONF_TOKEN,
)
from ..base import ProviderAuthError, ProviderClient, ProviderError
from .app_models import AUTH_METHOD_APP, AppState
from .app_session import AppAuthAdapter
from .auth import AmazonAuth, AmazonSession
from .client import AmazonClient
from .diagnostics_log import LoginTrace


class AmazonProvider(ProviderClient):
    provider = "amazon"

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        # The provider lives as long as the coordinator. The app adapter is kept
        # across poll cycles: the two-cycle rejection rule counts on it.
        self._adapter: AppAuthAdapter | None = None
        self._trace: LoginTrace | None = None
        self._client: AmazonClient | None = None

    def _stores(self) -> list[str]:
        value = self.config.get(CONF_AMAZON_STORES, "amazon.de")
        stores = [item.strip().lower() for item in str(value).split(",") if item.strip()]
        allowed = {"amazon.de", "amazon.at", "amazon.fr", "amazon.it", "amazon.es", "amazon.nl", "amazon.pl", "amazon.se", "amazon.com.be"}
        selected = [store for store in stores if store in allowed]
        return [f"www.{store}" for store in (selected or ["amazon.de"])]

    def _session(self) -> AmazonSession:
        token = self.config.get(CONF_TOKEN)
        if isinstance(token, str) and token:
            return AmazonSession.from_value(token)
        return AmazonSession({})

    @property
    def uses_app_login(self) -> bool:
        return self.config.get(CONF_AUTH_METHOD) == AUTH_METHOD_APP

    def _app_adapter(self) -> AppAuthAdapter:
        if self._adapter is None:
            state = AppState.from_dict(self.config.get(CONF_AMAZON_APP))
            if state is None or not state.registrations:
                raise ProviderAuthError("Amazon-App-Registrierung fehlt oder ist unlesbar")
            self._trace = LoginTrace()
            self._adapter = AppAuthAdapter(state, self._stores(), self._trace)
        return self._adapter

    async def async_fetch(self, session: ClientSession) -> list:
        account = self.config.get("account_name")
        if self.uses_app_login:
            adapter = self._app_adapter()
            adapter.debug = bool(self.config.get(CONF_DEBUG_LOGGING, False))
            adapter.begin_cycle()
            self.auth = adapter
            self._client = AmazonClient(adapter, self._stores(), account)
            return await self._client.async_fetch(session)
        # Legacy and browser cookies: no credentials, so no silent web login.
        # An expired cookie raises ProviderAuthError and leads to reauth.
        self.auth = AmazonAuth(
            self._session(), None, None, None, bool(self.config.get(CONF_DEBUG_LOGGING, False))
        )
        self._client = AmazonClient(self.auth, self._stores(), account)
        return await self._client.async_fetch(session)

    @property
    def app_state(self) -> dict | None:
        """Persistable app state, or ``None`` if unchanged or not in app mode."""
        adapter = self._adapter
        if adapter is None or not adapter.dirty:
            return None
        return adapter.state.to_dict()

    def mark_app_state_clean(self) -> None:
        """Remember the current app state as persisted."""
        if self._adapter is not None:
            self._adapter.mark_clean()

    @property
    def login_trace(self) -> LoginTrace | None:
        """Login trace of the app login (history for diagnostics)."""
        return self._trace

    @property
    def store_errors(self) -> dict[str, ProviderError]:
        """Errors per shop from the last fetch (only with the app login)."""
        return dict(self._client.store_errors) if self._client is not None else {}

    @property
    def auth_challenge(self) -> str:
        """Return the last safe Amazon challenge classification."""
        return getattr(getattr(self, "auth", None), "auth_challenge", "unknown")

    @property
    def auth_stage(self) -> str:
        """Return the last secret-free Amazon authentication stage."""
        return getattr(getattr(self, "auth", None), "auth_stage", "idle")

    @property
    def session_data(self) -> dict:
        """Cookie session of the legacy path; empty for the app login."""
        if self.uses_app_login:
            return {}
        return self.auth.session.as_dict()
