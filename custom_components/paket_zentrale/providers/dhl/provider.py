"""DHL provider facade."""

from __future__ import annotations

import json

from aiohttp import ClientSession

from ...const import CONF_ACCOUNT_NAME, CONF_DEBUG_LOGGING, CONF_DHL_LETTERS, CONF_TOKEN
from ..base import ProviderClient
from .auth import DHLAuth, DHLSession
from .client import DHLClient


class DHLProvider(ProviderClient):
    provider = "dhl"

    def _session(self) -> DHLSession:
        token = self.config.get(CONF_TOKEN)
        if isinstance(token, str) and token:
            try:
                return DHLSession.from_value(json.loads(token))
            except json.JSONDecodeError:
                return DHLSession()
        return DHLSession()

    async def async_fetch(self, session: ClientSession) -> list:
        self.auth = DHLAuth(self._session(), self.config)
        self.client = DHLClient(
            self.auth,
            self.config.get(CONF_ACCOUNT_NAME),
            bool(self.config.get(CONF_DHL_LETTERS, True)),
            bool(self.config.get(CONF_DEBUG_LOGGING, False)),
        )
        return await self.client.async_fetch(session)

    @property
    def last_response_shape(self) -> dict:
        """Expose only redacted DHL response structure for diagnostics."""
        return getattr(getattr(self, "client", None), "last_response_shape", {})

    @property
    def debug_info(self) -> dict:
        """Expose safe, count-only fetch diagnostics."""
        return getattr(getattr(self, "client", None), "debug_info", {})

    @property
    def session_data(self) -> dict:
        """Return only session fields intended for config-entry storage."""
        return {
            "access_token": self.auth.session.access_token,
            "refresh_token": self.auth.session.refresh_token,
            "id_token": self.auth.session.id_token,
            "expires_at": self.auth.session.expires_at,
        }
