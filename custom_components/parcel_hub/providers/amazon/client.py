"""Amazon order-history client."""

from __future__ import annotations

import logging
from aiohttp import ClientError, ClientResponseError, ClientSession
from urllib.parse import urlsplit

from ...models import Parcel
from ..base import ProviderAuthError, ProviderError, ProviderUnavailable
from .app_errors import AppAuthFailure, Reason
from .auth import AmazonAuth, AmazonSession, _amazon_base_url
from .parser import detect_auth_state, parse_orders

LOGGER = logging.getLogger(__name__)

ORDER_HISTORY = "/gp/css/order-history?ref_=nav_orders_first"

# Reasons that end the whole cycle even when shop errors are isolated.
_ABORT_REASONS = frozenset({Reason.TOKEN_REJECTED, Reason.RATE_LIMITED})


def _provider_error(err: AppAuthFailure, store: str) -> ProviderError:
    """Map an app-login failure to the provider error classes (no secrets)."""
    if err.permanent:
        return ProviderAuthError(f"Amazon-{store}: Registrierung wurde zurückgewiesen")
    return ProviderUnavailable(f"Amazon-{store}: {err.reason.value}")


class _OrdersRejected(ProviderUnavailable):
    """401/403 on the order page in app mode: transient, never reauth by itself."""


class AmazonClient:
    def __init__(self, auth: AmazonAuth, stores: list[str], account: str | None) -> None:
        self.auth = auth
        self.stores = stores
        self.account = account
        # Errors of single shops from the last fetch (only with isolate_store_errors).
        self.store_errors: dict[str, ProviderError] = {}
        self._last_response = None

    async def _async_get_orders(
        self, http: ClientSession, store: str, base: str, label: str
    ) -> str:
        """Request the order history and return its HTML.

        Shared by the first and the retry request. Cookies come from the
        cookie jar of ``http``; the headers include the browser User-Agent.
        """
        headers = self.auth._headers(base)
        async with http.get(f"https://{store}{ORDER_HISTORY}", headers=headers) as response:
            self._last_response = response
            if response.status in (401, 403):
                if getattr(self.auth, "isolate_store_errors", False):
                    # App login: no immediate reauth (two-cycle rule, requirement 6.2).
                    raise _OrdersRejected(f"Amazon-{store}: Bestellseite lehnt Sitzung ab")
                raise ProviderAuthError(f"Amazon-{store}-Sitzung ist abgelaufen")
            response.raise_for_status()
            html = await response.text()
        if self.auth.debug:
            LOGGER.warning(
                "Amazon debug: %s store=%s status=%s path=%s body_chars=%s",
                label,
                store,
                response.status,
                urlsplit(str(response.url)).path,
                len(html),
            )
        return html

    def _raise_for_state(self, state: str | None, store: str) -> None:
        if state == "captcha":
            raise ProviderUnavailable(f"Amazon-{store}: Captcha erkannt")
        app_mode = getattr(self.auth, "isolate_store_errors", False)
        if state == "otp_required":
            self.auth.auth_stage = "otp_requested"
            if app_mode:
                # Reauth only follows a permanent token rejection (requirement 6.1).
                raise ProviderUnavailable(f"Amazon-{store}: Bestellseite verlangt Anmeldung")
            raise ProviderAuthError(f"Amazon-{store}: OTP/Verifizierung erforderlich")
        if state == "login_required":
            if app_mode:
                raise ProviderUnavailable(f"Amazon-{store}: Bestellseite verlangt Anmeldung")
            raise ProviderAuthError(
                f"Amazon-{store}: erneute Anmeldung erforderlich "
                f"(auth_stage={self.auth.auth_stage})"
            )

    async def async_fetch(self, http: ClientSession, otp: str | None = None) -> list[Parcel]:
        """Fetch all shops.

        With ``auth.isolate_store_errors`` (app login) an error of one shop does
        not stop the others; the errors are kept in ``store_errors``. A permanent
        token rejection or a rate limit still ends the cycle at once.
        """
        self.store_errors = {}
        result: list[Parcel] = []
        if not getattr(self.auth, "isolate_store_errors", False):
            for store in self.stores:
                result.extend(await self._async_fetch_store(http, store, otp))
            return result

        succeeded = 0
        for store in self.stores:
            try:
                result.extend(await self._async_fetch_store(http, store, otp))
                succeeded += 1
            except (ProviderAuthError, ProviderUnavailable) as err:
                self.store_errors[store] = err
                cause = err.__cause__
                if isinstance(cause, AppAuthFailure) and cause.reason in _ABORT_REASONS:
                    raise
        if self.store_errors and not succeeded:
            for err in self.store_errors.values():
                if isinstance(err, ProviderAuthError):
                    raise err
            raise next(iter(self.store_errors.values()))
        return result

    async def _async_fetch_store(
        self, http: ClientSession, store: str, otp: str | None
    ) -> list[Parcel]:
        if self.auth.debug:
            LOGGER.warning("Amazon debug: fetch_started store=%s", store)
        base = _amazon_base_url(store)
        try:
            session = await self.auth.async_ensure_session(http, store, otp=otp)
        except AppAuthFailure as err:
            raise _provider_error(err, store) from err
        session.apply_to_jar(http.cookie_jar, base)
        try:
            try:
                html = await self._async_get_orders(http, store, base, "order_history_response")
                state = detect_auth_state(html)
            except _OrdersRejected:
                # Treated like a login page: one exchange and one more request.
                html, state = "", "login_required"
            if self.auth.debug:
                LOGGER.warning(
                    "Amazon debug: order_history_received store=%s auth_state=%s",
                    store,
                    state or "authenticated",
                )
            if state == "captcha":
                raise ProviderUnavailable(f"Amazon-{store}: Captcha erkannt")
            if state in {"login_required", "otp_required"}:
                # A persisted Amazon cookie can expire independently of
                # the Home Assistant entry. Clear only that provider
                # session and retry once with the saved credentials/TOTP.
                if self.auth.debug:
                    LOGGER.warning("Amazon debug: session_expired_retry store=%s", store)
                self.auth.session = AmazonSession({})
                http.cookie_jar.clear()
                try:
                    session = await self.auth.async_ensure_session(http, store, otp=otp)
                except AppAuthFailure as err:
                    raise _provider_error(err, store) from err
                session.apply_to_jar(http.cookie_jar, base)
                html = await self._async_get_orders(
                    http, store, base, "retry_order_history_response"
                )
                state = detect_auth_state(html)
                self._raise_for_state(state, store)
            # Take over cookies rotated by Amazon; the coordinator persists them.
            self.auth.session.merge(AmazonSession.from_jar(http.cookie_jar, base))
            parcels = parse_orders(html, store, self.account)
            trace_orders = getattr(self.auth, "trace_orders", None)
            if trace_orders is not None:
                trace_orders(store, self._last_response, html, state, len(parcels))
            # Order of operations matters: the probe snapshots/restores the cookie
            # jar, so it must run AFTER ``session.merge`` above (cookies rotated by
            # the order fetch are already adopted) and after ``trace_orders``.
            # Debug only, app-login path only (the legacy auth has no such hook).
            probe = getattr(self.auth, "async_probe_tracking", None)
            if probe is not None and self.auth.debug and not state:
                try:
                    await probe(http, store, html, self.auth._headers(base))
                except Exception:  # noqa: BLE001 - diagnostics must not break the fetch
                    pass
            return list(parcels)
        except (ProviderAuthError, ProviderUnavailable) as err:
            if self.auth.debug:
                LOGGER.warning(
                    "Amazon debug: fetch_failed store=%s exception=%s stage=%s",
                    store,
                    type(err).__name__,
                    self.auth.auth_stage,
                )
            raise
        except (ClientResponseError, ClientError, TimeoutError) as err:
            if self.auth.debug:
                LOGGER.warning(
                    "Amazon debug: http_failed store=%s exception=%s status=%s stage=%s",
                    store,
                    type(err).__name__,
                    getattr(err, "status", None),
                    self.auth.auth_stage,
                )
            raise ProviderUnavailable(f"Amazon-{store} momentan nicht erreichbar") from err
