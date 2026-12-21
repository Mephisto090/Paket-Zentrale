"""Data coordinator for Paket-Zentrale."""

from __future__ import annotations

from collections import Counter
from datetime import timedelta
import json
import logging

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    CONF_ARCHIVE_DAYS,
    CONF_AMAZON_OTP,
    CONF_DHL_LOGIN_CODE,
    CONF_DEBUG_LOGGING,
    CONF_PASSWORD,
    CONF_POLL_INTERVAL,
    CONF_PROVIDER,
    CONF_TOKEN,
    CONF_USERNAME,
    DEFAULT_ARCHIVE_DAYS,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    PROVIDER_LABELS,
)
from .registry import ParcelRegistry
from .providers import PROVIDER_CLASSES
from .providers.base import ProviderAuthError, ProviderError, ProviderUnavailable

LOGGER = logging.getLogger(__name__)


class PaketZentraleCoordinator(DataUpdateCoordinator[list[dict]]):
    """Coordinate one provider account and its persistent register."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.entry = entry
        self.provider_name = entry.data[CONF_PROVIDER]
        self.registry = ParcelRegistry(
            hass,
            entry.entry_id,
            int(entry.options.get(CONF_ARCHIVE_DAYS, DEFAULT_ARCHIVE_DAYS)),
        )
        provider_class = PROVIDER_CLASSES[self.provider_name]
        self.provider_error: str | None = None
        self.authentication_required = False
        self.provider_auth_stage = "idle"
        self.last_update_success_time: str | None = None
        self.provider_status_counts: dict[str, int] = {}
        self.registry_status_counts: dict[str, int] = {}
        self.registry_active_count = 0
        self.registry_visible_count = 0
        provider_config = dict(entry.data)
        one_time_amazon_otp = provider_config.get(CONF_AMAZON_OTP)
        if one_time_amazon_otp:
            persisted_data = dict(entry.data)
            persisted_data.pop(CONF_AMAZON_OTP, None)
            hass.config_entries.async_update_entry(entry, data=persisted_data)
        provider_config[CONF_DEBUG_LOGGING] = bool(
            entry.options.get(CONF_DEBUG_LOGGING, False)
        )
        self.provider = provider_class(
            entry.data.get(CONF_USERNAME),
            entry.data.get(CONF_PASSWORD),
            entry.data.get(CONF_TOKEN),
            provider_config,
        )
        interval = int(entry.options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL))
        super().__init__(
            hass,
            LOGGER,
            name=f"{DOMAIN}_{entry.entry_id}",
            update_interval=timedelta(minutes=max(5, interval)),
            config_entry=entry,
        )

    async def _async_update_data(self) -> list[dict]:
        await self.registry.async_load()
        try:
            timeout = self.provider.timeout()
            async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session:
                parcels = await self.provider.async_fetch(session)
        except ProviderAuthError as err:
            self._capture_provider_auth_stage()
            self.authentication_required = True
            self._persist_provider_session()
            raise ConfigEntryAuthFailed(str(err)) from err
        except ProviderUnavailable as err:
            self._capture_provider_auth_stage()
            self._persist_provider_session()
            self.provider_error = str(err)
            return self.registry.visible()
        except (aiohttp.ClientError, TimeoutError) as err:
            self._capture_provider_auth_stage()
            self._persist_provider_session()
            raise UpdateFailed("Provider is currently unavailable") from err
        except ProviderError as err:
            self._capture_provider_auth_stage()
            self._persist_provider_session()
            raise UpdateFailed(str(err)) from err

        self._capture_provider_auth_stage()
        self._persist_provider_session()
        self.provider_error = None
        self.authentication_required = False
        self.last_update_success_time = dt_util.utcnow().isoformat()
        self.provider_status_counts = dict(Counter(parcel.status for parcel in parcels))
        self.registry.merge(parcels)
        self.registry.archive_due()
        await self.registry.async_save()

        self.registry_status_counts = dict(
            Counter(parcel.get("status", "unknown") for parcel in self.registry.all())
        )
        self.registry_active_count = len(self.registry.active())
        self.registry_visible_count = len(self.registry.visible())

        # The overview is intentionally a unified, non-archived register. The
        # previous implementation returned only registry.active(), which made
        # the entity show zero even though DHL had returned and parsed shipments
        # successfully. Status-specific count sensors still expose active,
        # delivered, problem, and out-for-delivery totals separately.
        return self.registry.visible()

    def _capture_provider_auth_stage(self) -> None:
        """Capture a provider's redacted authentication stage for diagnostics."""
        self.provider_auth_stage = getattr(
            self.provider, "auth_stage", self.provider_auth_stage
        )

    def _persist_provider_session(self) -> None:
        """Persist rotated provider tokens even when a later fetch step fails."""
        try:
            session_data = self.provider.session_data
        except AttributeError:
            return
        if not session_data:
            return
        data = dict(self.entry.data)
        data.pop(CONF_AMAZON_OTP, None)
        data[CONF_TOKEN] = json.dumps(session_data)
        if self.provider_name == "dhl":
            data.pop(CONF_DHL_LOGIN_CODE, None)
            data.pop("dhl_code_verifier", None)
        self.hass.config_entries.async_update_entry(self.entry, data=data)

    def set_poll_interval(self, minutes: int) -> int:
        """Apply and persist the polling interval on the active coordinator."""
        value = max(5, min(1440, int(minutes)))
        self.update_interval = timedelta(minutes=value)
        return value

    @property
    def provider_label(self) -> str:
        return PROVIDER_LABELS.get(self.provider_name, self.provider_name)
