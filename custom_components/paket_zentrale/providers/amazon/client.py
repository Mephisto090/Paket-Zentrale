"""Amazon order-history client."""

from __future__ import annotations

import logging
from aiohttp import ClientError, ClientResponseError, ClientSession
from urllib.parse import urlsplit

from ...models import Parcel
from ..base import ProviderAuthError, ProviderUnavailable
from .auth import AmazonAuth, AmazonSession, _amazon_base_url
from .parser import detect_auth_state, parse_orders

LOGGER = logging.getLogger(__name__)

ORDER_HISTORY = "/gp/css/order-history?ref_=nav_orders_first"


class AmazonClient:
    def __init__(self, auth: AmazonAuth, stores: list[str], account: str | None) -> None:
        self.auth = auth
        self.stores = stores
        self.account = account

    async def _async_get_orders(
        self, http: ClientSession, store: str, base: str, label: str
    ) -> str:
        """Request the order history and return its HTML.

        Shared by the first and the retry request. Cookies come from the
        cookie jar of ``http``; the headers include the browser User-Agent.
        """
        headers = self.auth._headers(base)
        async with http.get(f"https://{store}{ORDER_HISTORY}", headers=headers) as response:
            if response.status in (401, 403):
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
        if state == "otp_required":
            self.auth.auth_stage = "otp_requested"
            raise ProviderAuthError(f"Amazon-{store}: OTP/Verifizierung erforderlich")
        if state == "login_required":
            raise ProviderAuthError(
                f"Amazon-{store}: erneute Anmeldung erforderlich "
                f"(auth_stage={self.auth.auth_stage})"
            )

    async def async_fetch(self, http: ClientSession, otp: str | None = None) -> list[Parcel]:
        result: list[Parcel] = []
        for store in self.stores:
            if self.auth.debug:
                LOGGER.warning("Amazon debug: fetch_started store=%s", store)
            base = _amazon_base_url(store)
            session = await self.auth.async_ensure_session(http, store, otp=otp)
            session.apply_to_jar(http.cookie_jar, base)
            try:
                html = await self._async_get_orders(http, store, base, "order_history_response")
                state = detect_auth_state(html)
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
                    session = await self.auth.async_ensure_session(http, store, otp=otp)
                    session.apply_to_jar(http.cookie_jar, base)
                    html = await self._async_get_orders(
                        http, store, base, "retry_order_history_response"
                    )
                    self._raise_for_state(detect_auth_state(html), store)
                # Take over cookies rotated by Amazon; the coordinator persists them.
                self.auth.session.merge(AmazonSession.from_jar(http.cookie_jar, base))
                result.extend(parse_orders(html, store, self.account))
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
        return result
