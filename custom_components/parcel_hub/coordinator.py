"""Data coordinator for Parcel Hub."""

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
    CONF_AMAZON_APP,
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


# Marker for re-keyed legacy registry entries in the pre-merge status map.
_LEGACY_STATUS = "__legacy__"

# Aufeinanderfolgende transiente Anbieterfehler, die mit alten Daten überbrückt werden.
MAX_TOLERATED_FAILURES = 3


def normalize_auth_stage(value: object, fallback: str = "idle") -> str:
    """Return a provider's auth stage as plain ``str``.

    Callables are called, ``None`` and errors give ``fallback``, other
    non-strings are converted with ``str``. Objects without a meaningful
    representation (default ``<... object at ...>``) also give ``fallback``.
    """
    fallback = fallback if isinstance(fallback, str) else "idle"
    try:
        if callable(value):
            value = value()
        if value is None:
            return fallback
        if isinstance(value, str):
            return str(value)
        text = str(value)
    except Exception:  # noqa: BLE001 - provider values are untrusted
        return fallback
    if not text or (text.startswith("<") and text.endswith(">")):
        return fallback
    return text


def _registry_merge_details(registry: object) -> dict[str, object]:
    """Counters of the last merge/cleanup for the debug line (no identities, no IDs)."""
    merge = getattr(registry, "last_merge_stats", None) or {}
    cleanup = getattr(registry, "last_cleanup_stats", None) or {}
    types = merge.get("identity_types") or {}

    def _count(value: object) -> int:
        return value if isinstance(value, int) and not isinstance(value, bool) else 0

    extra = {"enriched": _count(merge.get("enriched"))} if "enriched" in merge else {}
    return {
        **extra,
        "new": _count(merge.get("new")),
        "updated": _count(merge.get("updated")),
        "unchanged": _count(merge.get("unchanged")),
        "cleaned": _count(cleanup.get("cleaned")),
        "duplicate_groups": _count(merge.get("duplicate_groups")),
        "max_group_size": _count(merge.get("max_group_size")),
        "identity_types": {
            key: _count(types.get(key)) for key in ("tracking", "order", "id")
        },
    }


class ParcelHubCoordinator(DataUpdateCoordinator[list[dict]]):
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
        self.debug_logging = bool(
            entry.options.get(CONF_DEBUG_LOGGING, False)
        )
        self.last_update_success_time: str | None = None
        self.provider_status_counts: dict[str, int] = {}
        self.registry_status_counts: dict[str, int] = {}
        self.registry_active_count = 0
        self.registry_visible_count = 0
        # Statuswechsel des letzten Abrufs; speist die Ereignis-Entität.
        self.status_changes: list[dict] = []
        self._first_update_done = False
        self._transient_failures = 0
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

    def _debug(self, event: str, **details: object) -> None:
        """Write safe coordinator progress details when debug is enabled."""
        if self.debug_logging:
            LOGGER.warning(
                "Parcel Hub debug: provider=%s event=%s details=%s",
                self.provider_name,
                event,
                details,
            )

    async def _async_update_data(self) -> list[dict]:
        await self.registry.async_load()
        self.status_changes = []
        self._debug("update_started")
        try:
            timeout = self.provider.timeout()
            async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session:
                parcels = await self.provider.async_fetch(session)
                self._debug("provider_fetch_finished", count=len(parcels))
        except ProviderAuthError as err:
            self._capture_provider_auth_stage()
            self.authentication_required = True
            self._persist_provider_session()
            self._debug(
                "authentication_failed",
                stage=self.provider_auth_stage,
                exception=type(err).__name__,
            )
            raise ConfigEntryAuthFailed(str(err)) from err
        except ProviderUnavailable as err:
            self._capture_provider_auth_stage()
            self._persist_provider_session()
            self.provider_error = str(err)
            self._debug(
                "provider_unavailable",
                stage=self.provider_auth_stage,
                exception=type(err).__name__,
            )
            if self.provider_name == "dhl" or getattr(self.provider, "uses_app_login", False):
                # Transiente Fehler: kein Reauth, Sitzung, Daten und letzte Pakete bleiben.
                # Wenige Fehlversuche in Folge (z. B. DNS-Timeout) lassen die Entitäten
                # mit den letzten Daten verfügbar; der Fehler bleibt in provider_error.
                if self.provider_name == "dhl":
                    self._transient_failures += 1
                    last_known = self.registry.visible()
                    if last_known and self._transient_failures <= MAX_TOLERATED_FAILURES:
                        return last_known
                raise UpdateFailed(str(err)) from err
            return self.registry.visible()
        except (aiohttp.ClientError, TimeoutError) as err:
            self._capture_provider_auth_stage()
            self._persist_provider_session()
            self._debug(
                "network_failed",
                stage=self.provider_auth_stage,
                exception=type(err).__name__,
            )
            raise UpdateFailed("Provider is currently unavailable") from err
        except ProviderError as err:
            self._capture_provider_auth_stage()
            self._persist_provider_session()
            self._debug(
                "provider_failed",
                stage=self.provider_auth_stage,
                exception=type(err).__name__,
            )
            raise UpdateFailed(str(err)) from err

        self._capture_provider_auth_stage()
        self._persist_provider_session()
        self.provider_error = None
        if self.provider_name == "dhl":
            self._transient_failures = 0
        self.authentication_required = False
        self.last_update_success_time = dt_util.utcnow().isoformat()
        self.provider_status_counts = dict(Counter(parcel.status for parcel in parcels))
        previous_statuses = {
            # Migrated legacy entries must not raise status events (3.6).
            key: _LEGACY_STATUS if parcel.get("legacy") else parcel.get("status")
            for key, parcel in self.registry.snapshot().items()
        }
        self.registry.merge(parcels)
        self.registry.archive_due()
        if self.debug_logging:
            self._debug("registry_merge", **_registry_merge_details(self.registry))
        self.status_changes = self._detect_status_changes(previous_statuses)
        self._first_update_done = True
        await self.registry.async_save()

        self.registry_status_counts = dict(
            Counter(parcel.get("status", "unknown") for parcel in self.registry.all())
        )
        self.registry_active_count = len(self.registry.active())
        self.registry_visible_count = len(self.registry.visible())
        self._debug(
            "update_finished",
            provider_count=len(parcels),
            visible_count=self.registry_visible_count,
            active_count=self.registry_active_count,
        )

        # The overview is intentionally a unified, non-archived register. The
        # previous implementation returned only registry.active(), which made
        # the entity show zero even though DHL had returned and parsed shipments
        # successfully. Status-specific count sensors still expose active,
        # delivered, problem, and out-for-delivery totals separately.
        return self.registry.visible()

    def _detect_status_changes(self, previous_statuses: dict) -> list[dict]:
        """Return status changes since the previous update (no secrets)."""
        changes: list[dict] = []
        for key, parcel in self.registry.snapshot().items():
            if parcel.get("archived", False):
                continue
            status = parcel.get("status", "unknown")
            previous = previous_statuses.get(key)
            if previous == _LEGACY_STATUS:
                # Umgeschlüsselter Altbestand ist kein Ereignis.
                continue
            if previous is None and not self._first_update_done:
                # Bestand beim Start ist kein Ereignis.
                continue
            if previous == status:
                continue
            changes.append(
                {
                    "event_type": status,
                    "identity": parcel.get("identity", key),
                    "provider": parcel.get("provider"),
                    "description": parcel.get("description"),
                    "tracking_number": parcel.get("tracking_number"),
                    "status": status,
                    "previous_status": previous,
                    "status_text": parcel.get("status_text"),
                    "estimated_delivery": parcel.get("estimated_delivery"),
                    "pickup_location": parcel.get("pickup_location"),
                }
            )
        return changes

    def _capture_provider_auth_stage(self) -> None:
        """Capture a provider's redacted authentication stage for diagnostics."""
        try:
            value = getattr(self.provider, "auth_stage", self.provider_auth_stage)
        except Exception:  # noqa: BLE001 - a provider must never break the update
            value = None
        self.provider_auth_stage = normalize_auth_stage(
            value, self.provider_auth_stage
        )

    def _persist_provider_session(self) -> None:
        """Persist rotated provider tokens even when a later fetch step fails."""
        trace = getattr(self.provider, "login_trace", None)
        if trace is not None:
            traces = self.hass.data.setdefault(DOMAIN, {}).setdefault("amazon_trace", {})
            traces[self.entry.entry_id] = trace
        app_state = getattr(self.provider, "app_state", None)
        if app_state:
            # App login: persist the rotated tokens/cookies (only when changed).
            data = dict(self.entry.data)
            data.pop(CONF_AMAZON_OTP, None)
            data[CONF_AMAZON_APP] = app_state
            self.hass.config_entries.async_update_entry(self.entry, data=data)
            self.provider.mark_app_state_clean()
            return
        if getattr(self.provider, "uses_app_login", False):
            # Unchanged app state: never write the legacy token.
            return
        try:
            session_data = self.provider.session_data
        except AttributeError:
            return
        if not session_data:
            return
        is_dhl = self.provider_name == "dhl"
        if is_dhl and not (
            session_data.get("access_token") or session_data.get("refresh_token")
        ):
            # Eine leere Sitzung darf die gespeicherte nie überschreiben (D6).
            return
        data = dict(self.entry.data)
        data.pop(CONF_AMAZON_OTP, None)
        data[CONF_TOKEN] = json.dumps(session_data)
        if is_dhl and session_data.get("access_token"):
            # Login-Code und Verifier erst nach erfolgreich gespeicherter Sitzung entfernen.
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
