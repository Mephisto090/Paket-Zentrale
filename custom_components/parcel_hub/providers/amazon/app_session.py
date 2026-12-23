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

import asyncio
import time
from collections.abc import Mapping
from copy import copy, deepcopy
from dataclasses import replace
from http.cookies import SimpleCookie
from typing import Any

from aiohttp import ClientSession
from yarl import URL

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
from .diagnostics_log import (
    HttpRecord,
    LoginTrace,
    fmt_size,
    fmt_status_class,
    summarize_order_cards,
    summarize_tracking_page,
    tracking_url_pattern,
)
from .parser import active_cards_for_tracking, resolve_tracking_url, tracking_candidates

# Cookies that expire within this time are exchanged before the request.
EXPIRY_MARGIN_SECONDS = 3600.0

# Tracking probe (debug only, see spec amazon-tracking-stops-diagnostics).
MAX_TRACKING_PROBES = 2
TRACKING_TIMEOUT_SECONDS = 10
MAX_TRACKING_REDIRECTS = 3
MAX_TRACKING_CHARS = 1_000_000


def _store_key(store: str) -> str:
    """Shop key without ``www.`` (``AmazonClient`` passes the web host)."""
    return store.strip().lower().removeprefix("www.")


_JarKey = tuple[str, str, str]


def _snapshot_jar(jar: Any) -> dict[_JarKey, Any] | None:
    """Copy of all cookies of an aiohttp jar, keyed by (domain, path, name)."""
    if jar is None:
        return None
    try:
        return {(m["domain"], m["path"], m.key): copy(m) for m in jar}
    except Exception:  # noqa: BLE001
        return None


def _restore_jar(jar: Any, snapshot: dict[_JarKey, Any] | None, store: str) -> None:
    """Undo cookie changes made while probing (new, changed or removed cookies)."""
    if jar is None or snapshot is None:
        return
    try:
        current = {(m["domain"], m["path"], m.key): m.value for m in jar}
        stale = {
            key
            for key, value in current.items()
            if key not in snapshot or snapshot[key].value != value
        }
        if stale:
            jar.clear(lambda m: (m["domain"], m["path"], m.key) in stale)
        url = URL(f"https://{store}/")
        for key, morsel in snapshot.items():
            if key in current and key not in stale:
                continue
            cookie: SimpleCookie = SimpleCookie()
            cookie[key[2]] = morsel
            jar.update_cookies(cookie, url)
    except Exception:  # noqa: BLE001 - restoring is best effort
        return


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
        self._tracking_probed = 0
        self._tracking_seen: set[str] = set()
        self._tracking_stop = False
        self._last_tracking_status: int | None = None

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
        self._tracking_probed = 0
        self._tracking_seen = set()
        self._tracking_stop = False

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

    # -- tracking probe (debug only) ------------------------------------------

    async def async_probe_tracking(
        self,
        http: ClientSession,
        store: str,
        html: str,
        headers: Mapping[str, str],
    ) -> None:
        """Debug only: fetch the tracking page of up to 2 active cards per cycle.

        Writes one masked ``amazon_tracking_structure`` line per examined card.
        Never touches ``auth_stage``, rate-limit flag, failure counters, session
        or app state. Any ``Exception`` is swallowed; ``CancelledError`` is not.
        """
        if not self.debug or self._tracking_stop:
            return
        try:
            remaining = MAX_TRACKING_PROBES - self._tracking_probed
            for card_status, segment in active_cards_for_tracking(html, remaining):
                if self._tracking_stop or self._tracking_probed >= MAX_TRACKING_PROBES:
                    break
                self._tracking_probed += 1
                try:
                    await self._probe_card(http, store, card_status, segment, headers)
                except Exception:  # noqa: BLE001 - diagnostics must not break the fetch
                    continue
        except Exception:  # noqa: BLE001 - diagnostics must not break the fetch
            return

    async def _probe_card(
        self,
        http: ClientSession,
        store: str,
        card_status: str,
        segment: str,
        headers: Mapping[str, str],
    ) -> None:
        url: str | None = None
        source = "none"
        for candidate in tracking_candidates(segment):
            resolved = resolve_tracking_url(candidate.href, store)
            if resolved is not None:
                url, source = resolved, candidate.source
                break
        fields: dict[str, object] = {
            "store": _store_key(store),
            "card_status": card_status,
            "tracking_url_source": source,
            "url_pattern": "-",
            "http_class": "-",
            "body_size": "-",
        }
        html = ""
        if url is not None:
            if url in self._tracking_seen:
                return
            self._tracking_seen.add(url)
            fields["url_pattern"] = tracking_url_pattern(url, self.trace.secrets)
            http_class, html = await self._fetch_tracking_page(http, url, store, headers)
            fields["http_class"] = http_class
            if http_class == "4xx" and self._last_tracking_status == 429:
                self._tracking_stop = True
            if html:
                fields["body_size"] = fmt_size(len(html.encode("utf-8", "ignore")))
        summary = summarize_tracking_page(html, self.trace.secrets)
        if not html:
            fields["auth_state"] = "-"
        else:
            fields["auth_state"] = summary.auth_state
        fields.update(
            has_stops_text=summary.has_stops_text,
            stops_number_present=summary.stops_number_present,
            has_map_marker=summary.has_map_marker,
            script_json_keys=summary.script_json_keys,
            xhr_hints=summary.xhr_hints,
            class_counts=summary.class_counts,
        )
        self.trace.event("amazon_tracking_structure", "info", **fields)

    async def _fetch_tracking_page(
        self,
        http: ClientSession,
        url: str,
        store: str,
        headers: Mapping[str, str],
    ) -> tuple[str, str]:
        """GET a tracking page. Returns ``(http_class, text)``; never raises.

        Redirects are followed manually (max 3), every target is validated by
        ``resolve_tracking_url``. Total timeout 10 s, text capped at 1,000,000
        characters, GET with the order-history headers only.

        Cookie handling: aiohttp's ``ClientSession`` writes ``Set-Cookie`` of
        every response (also 3xx with ``allow_redirects=False``) into
        ``http.cookie_jar``. The jar is therefore snapshotted before and
        restored afterwards, so the probe leaves no cookie behind that a later
        ``AmazonSession.from_jar`` + ``merge`` could adopt into the app state.
        The probe itself never calls ``session.merge``.
        """
        self._last_tracking_status = None
        jar = getattr(http, "cookie_jar", None)
        snapshot = _snapshot_jar(jar)
        try:
            for _hop in range(MAX_TRACKING_REDIRECTS + 1):
                async with asyncio.timeout(TRACKING_TIMEOUT_SECONDS):
                    async with http.get(url, headers=dict(headers), allow_redirects=False) as response:
                        status = response.status
                        self._last_tracking_status = status
                        if 300 <= status < 400:
                            location = response.headers.get("Location", "")
                            target = resolve_tracking_url(location, store)
                            if target is None:
                                return "redirect_blocked", ""
                            url = target
                            continue
                        if status >= 400:
                            return fmt_status_class(status), ""
                        text = await response.text()
                        return fmt_status_class(status), text[:MAX_TRACKING_CHARS]
            return "redirect_blocked", ""
        except TimeoutError:
            return "timeout", ""
        except Exception:  # noqa: BLE001 - only the class is reported, never the message
            return "error", ""
        finally:
            _restore_jar(jar, snapshot, store)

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
