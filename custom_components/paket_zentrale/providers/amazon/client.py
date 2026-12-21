"""Amazon order-history client."""

from __future__ import annotations

import logging
from aiohttp import ClientResponseError, ClientSession
from urllib.parse import urlsplit

from ...models import Parcel
from ..base import ProviderAuthError, ProviderUnavailable
from .auth import AmazonAuth, AmazonSession
from .parser import detect_auth_state, parse_orders

LOGGER = logging.getLogger(__name__)

ORDER_HISTORY = "/gp/css/order-history?ref_=nav_orders_first"


class AmazonClient:
    def __init__(self, auth: AmazonAuth, stores: list[str], account: str | None) -> None:
        self.auth = auth
        self.stores = stores
        self.account = account

    async def async_fetch(self, http: ClientSession, otp: str | None = None) -> list[Parcel]:
        result: list[Parcel] = []
        for store in self.stores:
            if self.auth.debug:
                LOGGER.warning("Amazon debug: fetch_started store=%s", store)
            session = await self.auth.async_ensure_session(http, store, otp=otp)
            headers = {"Accept": "text/html", "Accept-Language": "de-DE,de;q=0.9"}
            if session.header():
                headers["Cookie"] = session.header()
            try:
                async with http.get(f"https://{store}{ORDER_HISTORY}", headers=headers) as response:
                    if response.status in (401, 403):
                        raise ProviderAuthError(f"Amazon-{store}-Sitzung ist abgelaufen")
                    response.raise_for_status()
                    html = await response.text()
                if self.auth.debug:
                    LOGGER.warning(
                        "Amazon debug: order_history_response store=%s status=%s path=%s body_chars=%s",
                        store,
                        response.status,
                        urlsplit(str(response.url)).path,
                        len(html),
                    )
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
                    session = await self.auth.async_ensure_session(
                        http, store, otp=otp
                    )
                    if session.header():
                        headers["Cookie"] = session.header()
                    async with http.get(
                        f"https://{store}{ORDER_HISTORY}", headers=headers
                    ) as retry_response:
                        if retry_response.status in (401, 403):
                            raise ProviderAuthError(
                                f"Amazon-{store}-Sitzung ist abgelaufen"
                            )
                        retry_response.raise_for_status()
                        html = await retry_response.text()
                    if self.auth.debug:
                        LOGGER.warning(
                            "Amazon debug: retry_order_history_response store=%s status=%s path=%s body_chars=%s",
                            store,
                            retry_response.status,
                            urlsplit(str(retry_response.url)).path,
                            len(html),
                        )
                    state = detect_auth_state(html)
                    if state == "captcha":
                        raise ProviderUnavailable(f"Amazon-{store}: Captcha erkannt")
                    if state == "otp_required":
                        self.auth.auth_stage = "otp_requested"
                        raise ProviderAuthError(
                            f"Amazon-{store}: OTP/Verifizierung erforderlich"
                        )
                    if state == "login_required":
                        raise ProviderAuthError(
                            f"Amazon-{store}: erneute Anmeldung erforderlich "
                            f"(auth_stage={self.auth.auth_stage})"
                        )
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
            except ClientResponseError as err:
                if self.auth.debug:
                    LOGGER.warning(
                        "Amazon debug: http_failed store=%s exception=%s status=%s stage=%s",
                        store,
                        type(err).__name__,
                        err.status,
                        self.auth.auth_stage,
                    )
                raise ProviderUnavailable(f"Amazon-{store} momentan nicht erreichbar") from err
        return result
