"""Amazon provider facade."""

from __future__ import annotations

import json

from aiohttp import ClientSession

from ...const import CONF_AMAZON_OTP, CONF_AMAZON_STORES, CONF_AMAZON_TOTP_SECRET, CONF_DEBUG_LOGGING, CONF_TOKEN
from ..base import ProviderClient
from .auth import AmazonAuth, AmazonSession
from .client import AmazonClient


class AmazonProvider(ProviderClient):
    provider = "amazon"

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

    async def async_fetch(self, session: ClientSession) -> list:
        self.auth = AmazonAuth(self._session(), self.username, self.password, self.config.get(CONF_AMAZON_TOTP_SECRET), bool(self.config.get(CONF_DEBUG_LOGGING, False)))
        return await AmazonClient(self.auth, self._stores(), self.config.get("account_name")).async_fetch(session, otp=self.config.get(CONF_AMAZON_OTP))

    @property
    def auth_challenge(self) -> str:
        """Return the last safe Amazon challenge classification."""
        return getattr(getattr(self, "auth", None), "auth_challenge", "unknown")

    def auth_stage(self) -> str:
        """Return the last secret-free Amazon authentication stage."""
        return getattr(getattr(self, "auth", None), "auth_stage", "idle")

    @property
    def session_data(self) -> dict:
        return self.auth.session.as_dict()
