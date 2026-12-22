"""Session adapter for the Amazon app login.

``AppAuthAdapter`` gives ``AmazonClient`` the same surface as ``AmazonAuth``
(``debug``, ``session``, ``auth_stage``, ``_headers``, ``async_ensure_session``)
but takes its cookies from the app registration: stored cookies are reused
while valid, otherwise the refresh token is exchanged for new website cookies.

Rules (design "Lebenszyklus"):

* Cookies are kept per shop and only cookies whose domain belongs to the shop
  are stored (Property 11).
* At most one exchange per shop and cycle. A second request in the same cycle
  raises ``AppAuthFailure(EXCHANGE_INSUFFICIENT)`` (Property 12, requirements
  4.3, 4.6, 16.4).
* Two consecutive cycles with a 400/401/403 on the exchange count as a
  permanent rejection (``TOKEN_REJECTED``).
"""

from __future__ import annotations

import time
from copy import deepcopy
from dataclasses import replace
from typing import Any

from aiohttp import ClientSession

from .app_auth import AppAuthClient
from .app_errors import (
    ERROR_KEYS,
    AppAuthFailure,
    Reason,
    RejectionTracker,
    is_rejection,
)
from .app_models import (
    AppRegistration,
    AppState,
    CookieRecord,
    ShopCookies,
    cookie_domain_matches,
    store_domain,
)
from .auth import AmazonAuth, AmazonSession
from .diagnostics_log import HttpRecord, LoginTrace, summarize_order_cards

# Cookies that expire within this time are exchanged before the request.
EXPIRY_MARGIN_SECONDS = 3600.0


def _store_key(store: str) -> str:
    """Shop key without ``www.`` (``AmazonClient`` passes the web host)."""
    return store.strip().lower().removeprefix("www.")


class AppAuthAdapter:
    """``AmazonAuth``-compatible session source backed by the app registration."""

    # Tells ``AmazonClient`` to collect per-shop errors and continue with other shops.
    isolate_store_errors = True

    def __init__(self, state: AppState, stores: list[str], trace: LoginTrace) -> None:
        self._state = state
        self.stores = list(stores)
        self.trace = trace
        self.debug = False
        self.auth_stage = "idle"
        self._sessions: dict[str, AmazonSession] = {}
        self._current_store: str | None = None
        self._exchanged: set[str] = set()
        self._rejected_this_cycle = False
        self._rate_limited = False
        self._tracker = RejectionTracker()
        self._baseline: dict[str, Any] = deepcopy(state.to_dict())
        self._now = time.time

    # -- AmazonAuth surface ------------------------------------------------

    @staticmethod
    def _headers(base: str, referer: str | None = None, *, form: bool = False) -> dict[str, str]:
        return AmazonAuth._headers(base, referer, form=form)

    @property
    def session(self) -> AmazonSession:
        """Session of the shop currently being processed."""
        store = self._current_store
        if store is None:
            return AmazonSession({})
        return self._session_for(store)

    @session.setter
    def session(self, value: AmazonSession) -> None:
        if self._current_store is not None:
            self._sessions[self._current_store] = value

    # -- lifecycle -----------------------------------------------------------

    def begin_cycle(self) -> None:
        """Start a poll cycle: reset the per-shop exchange counters."""
        self._exchanged.clear()
        self._rejected_this_cycle = False
        self._rate_limited = False

    async def async_refresh_access_token(self, http: ClientSession, store: str) -> None:
        """Renew the access token of the registration responsible for ``store``.

        A rotated refresh token is adopted in the state (requirement 5.6) and
        makes it ``dirty``. Failures follow the same rules as the cookie
        exchange: 429 stops the cycle, repeated 400/401/403 are permanent.
        """
        store = _store_key(store)
        self._raise_if_rate_limited(90)
        home, registration = self._registration_for(store)
        client = AppAuthClient(http, home, self.trace)
        try:
            updated = await client.refresh_access_token(registration)
        except AppAuthFailure as err:
            self._note_rate_limit(err)
            self._record_failure(err, context="refresh")
            raise
        self._record_success()
        self._state.registrations[home] = updated

    def _raise_if_rate_limited(self, step: int) -> None:
        if self._rate_limited:
            self.auth_stage = "rate_limited"
            raise AppAuthFailure(Reason.RATE_LIMITED, step=step, http_status=429)

    def _note_rate_limit(self, err: AppAuthFailure) -> None:
        if err.reason is Reason.RATE_LIMITED:
            self._rate_limited = True

    async def async_ensure_session(
        self, http: ClientSession, store: str, otp: str | None = None
    ) -> AmazonSession:
        """Return the shop session; exchange cookies at most once per shop and cycle."""
        store = _store_key(store)
        self._current_store = store
        # After a 429 no further request goes out in this cycle (requirement 16.3).
        self._raise_if_rate_limited(90)
        session = self._session_for(store)
        if session.cookies and not self._expiring(store):
            self.auth_stage = "session_reused"
            return session

        if store in self._exchanged:
            self.auth_stage = "exchange_insufficient"
            self.trace.failure(
                "amazon_cookie_exchange",
                Reason.EXCHANGE_INSUFFICIENT,
                error_key=ERROR_KEYS[Reason.EXCHANGE_INSUFFICIENT],
                store=store,
                variant="A",
            )
            raise AppAuthFailure(Reason.EXCHANGE_INSUFFICIENT, step=90)

        # Count before the request: a failed exchange is not retried in this cycle.
        self._exchanged.add(store)
        home, registration = self._registration_for(store)
        client = AppAuthClient(http, home, self.trace)
        self.auth_stage = "cookie_exchange"
        try:
            shop = await client.exchange_cookies(registration, store)
        except AppAuthFailure as err:
            self.auth_stage = "exchange_failed"
            self._note_rate_limit(err)
            self._record_failure(err)
            raise
        self._record_success()
        self._state.shops[store] = shop
        new_session = self._session_from_shop(store, shop)
        self._sessions[store] = new_session
        self.auth_stage = "session_created"
        return new_session

    def trace_orders(
        self,
        store: str,
        response: Any,
        html: str,
        auth_state: str | None,
        parcel_count: int | None,
    ) -> None:
        """Step 95: log one order-history fetch (no values, structure only)."""
        store = _store_key(store)
        authenticated = auth_state in (None, "", "authenticated")
        fields: dict[str, object] = {
            "store": store,
            "auth_state": auth_state or "authenticated",
        }
        if parcel_count is not None:
            fields["parcels"] = parcel_count
        status = "ok" if authenticated else "info"
        record = self._record_from_response(response, html)
        if record is not None:
            self.trace.http("amazon_orders_fetch", record, status, **fields)
        else:
            self.trace.event("amazon_orders_fetch", status, **fields)
        if self.debug and authenticated:
            self._trace_order_structure(store, html)

    def _trace_order_structure(self, store: str, html: str) -> None:
        """Debug only: masked card structure; failures never affect the fetch."""
        try:
            summary = summarize_order_cards(html, self.trace.secrets)
            cards = summary.get("cards", 0)
            self.trace.event(
                "amazon_order_structure",
                "info",
                store=store,
                cards=cards if isinstance(cards, int) else 0,
                summary=summary,
            )
        except Exception:  # noqa: BLE001 - diagnostics must not break the fetch
            return

    # -- persistence -----------------------------------------------------------

    @property
    def state(self) -> AppState:
        """Current state including cookies rotated during the cycle."""
        for store in list(self._sessions):
            self._sync_shop(store)
        return self._state

    @property
    def dirty(self) -> bool:
        """True if the persistable state differs from the state at load time."""
        return self.state.to_dict() != self._baseline

    def mark_clean(self) -> None:
        """Remember the current state as persisted."""
        self._baseline = deepcopy(self.state.to_dict())

    # -- internals ---------------------------------------------------------------

    def _session_for(self, store: str) -> AmazonSession:
        session = self._sessions.get(store)
        if session is None:
            shop = self._state.shops.get(store)
            session = self._session_from_shop(store, shop) if shop else AmazonSession({})
            self._sessions[store] = session
        return session

    @staticmethod
    def _session_from_shop(store: str, shop: ShopCookies) -> AmazonSession:
        cookies: dict[str, str] = {}
        meta: dict[str, dict[str, object]] = {}
        for record in shop.matching_cookies(store):
            cookies[record.name] = record.value
            meta[record.name] = {
                "domain": record.domain,
                "path": record.path,
                "secure": record.secure,
            }
        return AmazonSession(cookies, meta)

    def _expiring(self, store: str) -> bool:
        shop = self._state.shops.get(store)
        if shop is None:
            return False
        limit = self._now() + EXPIRY_MARGIN_SECONDS
        return any(
            record.expires is not None and record.expires <= limit
            for record in shop.matching_cookies(store)
        )

    def _registration_for(self, store: str) -> tuple[str, AppRegistration]:
        """Return (home store, registration) responsible for ``store``."""
        regs = self._state.registrations
        shop = self._state.shops.get(store)
        if shop is not None and shop.registration in regs:
            return shop.registration, regs[shop.registration]
        if store in regs:
            return store, regs[store]
        if regs:
            home = next(iter(regs))
            return home, regs[home]
        raise AppAuthFailure(Reason.TOKEN_REJECTED, step=90)

    def _sync_shop(self, store: str) -> None:
        """Write the in-memory session of ``store`` back into the state."""
        session = self._sessions.get(store)
        shop = self._state.shops.get(store)
        if session is None or shop is None or not session.cookies:
            return
        old = {record.name: record for record in shop.cookies}
        default_domain = store_domain(store)
        records: list[CookieRecord] = []
        for name, value in session.cookies.items():
            previous = old.get(name)
            if previous is not None:
                records.append(replace(previous, value=value))
                continue
            info = session.meta.get(name, {})
            domain = str(info.get("domain") or default_domain)
            if not cookie_domain_matches(domain, default_domain):
                continue
            records.append(
                CookieRecord(
                    name=name,
                    value=value,
                    domain=domain,
                    path=str(info.get("path") or "/"),
                    secure=bool(info.get("secure", True)),
                    expires=None,
                )
            )
        self._state.shops[store] = replace(shop, cookies=tuple(records))

    def _record_failure(self, err: AppAuthFailure, context: str = "exchange") -> None:
        """Two-cycle rule: rejections on two consecutive cycles are permanent."""
        if err.reason is Reason.TOKEN_REJECTED:
            return
        if not is_rejection(context, err.http_status):
            return
        if self._rejected_this_cycle:
            return
        self._rejected_this_cycle = True
        if self._tracker.record(True):
            raise AppAuthFailure(
                Reason.TOKEN_REJECTED, step=err.step, http_status=err.http_status
            ) from err

    def _record_success(self) -> None:
        if not self._rejected_this_cycle:
            self._tracker.record(False)

    @staticmethod
    def _record_from_response(response: Any, html: str) -> HttpRecord | None:
        if response is None:
            return None
        url = str(getattr(response, "url", "") or "")
        status = getattr(response, "status", None)
        if not url:
            return None
        return HttpRecord(
            method="GET",
            url=url,
            status=status if isinstance(status, int) else None,
            size=len((html or "").encode("utf-8", "ignore")),
            content_type=getattr(response, "content_type", None),
        )
