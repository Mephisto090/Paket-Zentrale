"""Data models for the Amazon app login (pure functions, no I/O).

Stored structure, shop table, device name and migration of legacy entries.
Secrets that are not needed for refresh and cookie exchange (``adp_token``,
``device_private_key``, ``device_info``, ``customer_info``) are never stored.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

AUTH_METHOD_APP = "app"
AUTH_METHOD_WEB_LEGACY = "web_legacy"
AUTH_METHOD_BROWSER = "browser_cookies"
APP_STATE_VERSION = 1

DEVICE_NAME_PREFIX = "Paket-Zentrale"
DEVICE_NAME_MAX_LENGTH = 40
_DEVICE_NAME_SEPARATOR = " - "
DEFAULT_STORE = "amazon.de"


@dataclass(frozen=True, slots=True)
class StoreInfo:
    store: str  # "amazon.de"
    domain: str  # ".amazon.de"
    host: str  # "www.amazon.de"
    language: str  # "de-DE"
    #: Host of the OAuth sign-in page (``/ap/signin``). Global sign-in on
    #: ``www.amazon.com`` as in aioamazondevices before its change #885
    #: (``use_global_authentication``); the shop ``host`` is only used for
    #: cookies and orders.
    signin_host: str = "www.amazon.com"


def _store(store: str, language: str) -> StoreInfo:
    return StoreInfo(store=store, domain=f".{store}", host=f"www.{store}", language=language)


STORES: dict[str, StoreInfo] = {
    info.store: info
    for info in (
        _store("amazon.de", "de-DE"),
        _store("amazon.at", "de-AT"),
        _store("amazon.fr", "fr-FR"),
        _store("amazon.it", "it-IT"),
        _store("amazon.es", "es-ES"),
        _store("amazon.nl", "nl-NL"),
        _store("amazon.pl", "pl-PL"),
        _store("amazon.se", "sv-SE"),
        _store("amazon.com.be", "nl-BE"),
    )
}


def normalize_stores(value: str | Iterable[str] | None) -> list[str]:
    """Return known shops (without ``www.``), de-duplicated, in input order.

    Falls back to ``amazon.de``. Idempotent.
    """
    if value is None:
        items: list[str] = []
    elif isinstance(value, str):
        items = value.split(",")
    else:
        items = [str(item) for item in value]
    selected: list[str] = []
    for item in items:
        store = item.strip().lower()
        if store.startswith("www."):
            store = store[4:]
        if store in STORES and store not in selected:
            selected.append(store)
    return selected or [DEFAULT_STORE]


def store_domain(store: str) -> str:
    """Cookie domain of a shop (leading dot)."""
    info = STORES.get(store)
    return info.domain if info else f".{store.lower().removeprefix('www.')}"


def cookie_domain_matches(cookie_domain: str, shop_domain: str) -> bool:
    """True if a cookie domain equals the shop domain or is a subdomain of it."""
    cookie = str(cookie_domain).strip().lower().lstrip(".")
    shop = str(shop_domain).strip().lower().lstrip(".")
    if not cookie or not shop:
        return False
    return cookie == shop or cookie.endswith(f".{shop}")


@dataclass(frozen=True, slots=True)
class CookieRecord:
    name: str
    value: str
    domain: str
    path: str = "/"
    secure: bool = True
    expires: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "value": self.value,
            "domain": self.domain,
            "path": self.path,
            "secure": self.secure,
            "expires": self.expires,
        }

    @classmethod
    def from_dict(cls, data: Any) -> CookieRecord | None:
        if not isinstance(data, Mapping):
            return None
        name, value, domain = data.get("name"), data.get("value"), data.get("domain")
        path, secure, expires = data.get("path", "/"), data.get("secure", True), data.get("expires")
        if not (isinstance(name, str) and isinstance(value, str) and isinstance(domain, str) and isinstance(path, str)):
            return None
        if not name or not isinstance(secure, bool):
            return None
        if expires is not None:
            if isinstance(expires, bool) or not isinstance(expires, (int, float)) or not math.isfinite(expires):
                return None
            expires = float(expires)
        return cls(name=name, value=value, domain=domain, path=path, secure=secure, expires=expires)


def _opt_float(value: Any) -> tuple[bool, float | None]:
    """Return (valid, value) for an optional finite number."""
    if value is None:
        return True, None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return False, None
    return True, float(value)


@dataclass(slots=True)
class AppRegistration:
    device_serial: str
    device_name: str
    refresh_token: str
    access_token: str = ""
    access_expires_at: float = 0.0
    registered_at: float = 0.0
    last_token_refresh_ok: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "device_serial": self.device_serial,
            "device_name": self.device_name,
            "refresh_token": self.refresh_token,
            "access_token": self.access_token,
            "access_expires_at": self.access_expires_at,
            "registered_at": self.registered_at,
            "last_token_refresh_ok": self.last_token_refresh_ok,
        }

    @classmethod
    def from_dict(cls, data: Any) -> AppRegistration | None:
        if not isinstance(data, Mapping):
            return None
        strings = {}
        for key in ("device_serial", "device_name", "refresh_token"):
            item = data.get(key)
            if not isinstance(item, str):
                return None
            strings[key] = item
        access_token = data.get("access_token", "")
        if not isinstance(access_token, str):
            return None
        ok1, access_expires = _opt_float(data.get("access_expires_at", 0.0))
        ok2, registered = _opt_float(data.get("registered_at", 0.0))
        ok3, last_ok = _opt_float(data.get("last_token_refresh_ok"))
        if not (ok1 and ok2 and ok3):
            return None
        return cls(
            device_serial=strings["device_serial"],
            device_name=strings["device_name"],
            refresh_token=strings["refresh_token"],
            access_token=access_token,
            access_expires_at=access_expires or 0.0,
            registered_at=registered or 0.0,
            last_token_refresh_ok=last_ok,
        )


@dataclass(slots=True)
class ShopCookies:
    registration: str
    obtained_at: float = 0.0
    variant: str = "A"
    cookies: tuple[CookieRecord, ...] = ()

    def matching_cookies(self, store: str) -> tuple[CookieRecord, ...]:
        """Only cookies whose domain belongs to the shop domain."""
        domain = store_domain(store)
        return tuple(c for c in self.cookies if cookie_domain_matches(c.domain, domain))

    def to_dict(self, store: str) -> dict[str, Any]:
        return {
            "registration": self.registration,
            "obtained_at": self.obtained_at,
            "variant": self.variant,
            "cookies": [c.to_dict() for c in self.matching_cookies(store)],
        }

    @classmethod
    def from_dict(cls, store: str, data: Any) -> ShopCookies | None:
        if not isinstance(data, Mapping):
            return None
        registration, variant = data.get("registration"), data.get("variant", "A")
        raw_cookies = data.get("cookies", [])
        if not isinstance(registration, str) or not isinstance(variant, str):
            return None
        if not isinstance(raw_cookies, (list, tuple)):
            return None
        ok, obtained = _opt_float(data.get("obtained_at", 0.0))
        if not ok:
            return None
        records: list[CookieRecord] = []
        for raw in raw_cookies:
            record = CookieRecord.from_dict(raw)
            if record is None:
                return None
            records.append(record)
        domain = store_domain(store)
        kept = tuple(r for r in records if cookie_domain_matches(r.domain, domain))
        return cls(registration=registration, obtained_at=obtained or 0.0, variant=variant, cookies=kept)


@dataclass(slots=True)
class AppState:
    registrations: dict[str, AppRegistration] = field(default_factory=dict)
    shops: dict[str, ShopCookies] = field(default_factory=dict)
    version: int = APP_STATE_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "registrations": {store: reg.to_dict() for store, reg in self.registrations.items()},
            "shops": {store: shop.to_dict(store) for store, shop in self.shops.items()},
        }

    @classmethod
    def from_dict(cls, data: Any) -> AppState | None:
        """Parse a stored block; ``None`` for unknown/higher versions or invalid data."""
        if not isinstance(data, Mapping):
            return None
        version = data.get("version")
        if isinstance(version, bool) or not isinstance(version, int):
            return None
        if version > APP_STATE_VERSION or version < 1:
            return None
        raw_regs, raw_shops = data.get("registrations", {}), data.get("shops", {})
        if not isinstance(raw_regs, Mapping) or not isinstance(raw_shops, Mapping):
            return None
        registrations: dict[str, AppRegistration] = {}
        for store, raw in raw_regs.items():
            reg = AppRegistration.from_dict(raw)
            if not isinstance(store, str) or reg is None:
                return None
            registrations[store] = reg
        shops: dict[str, ShopCookies] = {}
        for store, raw in raw_shops.items():
            shop = ShopCookies.from_dict(store, raw) if isinstance(store, str) else None
            if shop is None:
                return None
            shops[store] = shop
        return cls(registrations=registrations, shops=shops, version=version)


def _sanitize_name(name: str) -> str:
    cleaned = "".join(ch if (ch.isalnum() or ch in " -_.") else " " for ch in str(name))
    return re.sub(r"\s+", " ", cleaned).strip(" -_.")


def build_device_name(account_name: str, *, multiple_entries: bool) -> str:
    """``Paket-Zentrale`` plus the sanitized account name if several entries exist (max. 40 chars)."""
    if not multiple_entries:
        return DEVICE_NAME_PREFIX
    cleaned = _sanitize_name(account_name)
    if not cleaned:
        return DEVICE_NAME_PREFIX
    name = f"{DEVICE_NAME_PREFIX}{_DEVICE_NAME_SEPARATOR}{cleaned}"[:DEVICE_NAME_MAX_LENGTH]
    name = name.rstrip(" -_.")
    return name if name.startswith(DEVICE_NAME_PREFIX) else DEVICE_NAME_PREFIX


def migrate_legacy_data(data: Mapping[str, Any]) -> dict[str, Any]:
    """Return a copy with all keys kept; set ``auth_method`` only if missing. Idempotent."""
    result = dict(data)
    if not result.get("auth_method"):
        has_credentials = bool(result.get("username")) and bool(result.get("password"))
        result["auth_method"] = AUTH_METHOD_WEB_LEGACY if has_credentials else AUTH_METHOD_BROWSER
    return result
