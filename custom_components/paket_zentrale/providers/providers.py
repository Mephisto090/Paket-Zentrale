"""Provider implementations.

The provider protocols are deliberately isolated. The account-discovery endpoints
used by the mobile apps are not stable public APIs. Until an endpoint is verified
for a release, a provider reports a clear unsupported state instead of guessing,
logging credentials, or bypassing bot protection.
"""

from __future__ import annotations

from aiohttp import ClientSession

from ..const import PROVIDER_LABELS
from ..models import Parcel
from .base import ProviderClient, ProviderUnavailable


class AccountProvider(ProviderClient):
    """Guarded account provider base for private provider protocols."""

    provider = "unknown"

    async def async_fetch(self, session: ClientSession) -> list[Parcel]:
        raise ProviderUnavailable(
            f"{PROVIDER_LABELS.get(self.provider, self.provider)}: "
            "Der Kontozugriff ist in dieser Version noch nicht freigegeben."
        )


class DHLProvider(AccountProvider):
    provider = "dhl"


class AmazonProvider(AccountProvider):
    provider = "amazon"


class DPDProvider(AccountProvider):
    provider = "dpd"


class GLSProvider(AccountProvider):
    provider = "gls"


class HermesProvider(AccountProvider):
    provider = "hermes"


class UPSProvider(AccountProvider):
    provider = "ups"


PROVIDER_CLASSES = {
    "dhl": DHLProvider,
    "amazon": AmazonProvider,
    "dpd": DPDProvider,
    "gls": GLSProvider,
    "hermes": HermesProvider,
    "ups": UPSProvider,
}
