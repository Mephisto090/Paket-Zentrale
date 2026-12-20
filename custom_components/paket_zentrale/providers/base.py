"""Provider abstractions with strict network defaults."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from aiohttp import ClientSession, ClientTimeout

from ..models import Parcel


class ProviderError(Exception):
    """Base provider error."""


class ProviderAuthError(ProviderError):
    """Provider authentication is invalid or expired."""


class ProviderUnavailable(ProviderError):
    """Provider endpoint is unavailable or not supported."""


class ProviderClient(ABC):
    """Common provider contract."""

    def __init__(
        self,
        username: str | None,
        password: str | None,
        token: str | None,
        config: dict[str, Any] | None = None,
    ) -> None:
        self.username = username
        self.password = password
        self.token = token
        self.config = config or {}

    @abstractmethod
    async def async_fetch(self, session: ClientSession) -> list[Parcel]:
        """Fetch and normalize account shipments."""

    async def async_close(self) -> None:
        """Release provider-local resources."""

    @staticmethod
    def timeout() -> ClientTimeout:
        return ClientTimeout(total=30, connect=10, sock_read=20)

    @staticmethod
    def require_credentials(username: str | None, password: str | None) -> None:
        if not username or not password:
            raise ProviderAuthError("Anmeldedaten fehlen")

    @staticmethod
    def safe_json(data: Any) -> dict[str, Any] | list[Any]:
        return data if isinstance(data, (dict, list)) else {}
