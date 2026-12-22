"""DHL session handling without bundled app credentials."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
import time
from dataclasses import dataclass
from urllib.parse import parse_qs, urlencode, urlparse

from aiohttp import ClientError, ClientResponseError, ClientSession

from ..base import ProviderAuthError, ProviderUnavailable

_LOGGER = logging.getLogger(__name__)

TOKEN_URL = "https://login.dhl.de/af5f9bb6-27ad-4af4-9445-008e7a5cddb8/login/token"
REDIRECT_URI = "dhllogin://de.deutschepost.dhl/login"
AUTHORIZE_URL = "https://login.dhl.de/af5f9bb6-27ad-4af4-9445-008e7a5cddb8/login/authorize"


_PERMANENT_OAUTH_ERRORS = frozenset(
    {"invalid_grant", "invalid_request", "invalid_client", "unauthorized_client"}
)


def create_pkce_pair() -> tuple[str, str]:
    """Create a PKCE verifier and S256 challenge for one login attempt."""
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def _build_dhl_app_state() -> str:
    """Create DHL's expected app-login state with a per-attempt random value."""
    state = {
        "rs": True,
        "rv": False,
        "fid": "app-login-mehr-footer",
        "hid": "app-login-mehr-header",
        "rp": False,
        "nonce": secrets.token_urlsafe(18),
    }
    return base64.urlsafe_b64encode(
        json.dumps(state, separators=(",", ":")).encode()
    ).rstrip(b"=").decode()


def build_authorization_url(client_id: str, verifier: str) -> str:
    """Build the DHL browser-login URL without exposing the verifier."""
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    params = {
        "redirect_uri": REDIRECT_URI,
        "state": _build_dhl_app_state(),
        "client_id": client_id,
        "response_type": "code",
        "scope": "openid offline_access",
        "claims": json.dumps(
            {
                "id_token": {
                    "email": None,
                    "post_number": None,
                    "twofa": None,
                    "service_mask": None,
                    "deactivate_account": None,
                    "last_login": None,
                    "customer_type": None,
                    "display_name": None,
                    "data_confirmation_required": None,
                }
            },
            separators=(",", ":"),
        ),
        "nonce": "",
        "login_hint": "",
        "prompt": "login",
        "ui_locales": "de-DE",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    return f"{AUTHORIZE_URL}?{urlencode(params)}"


@dataclass(slots=True)
class DHLSession:
    access_token: str | None = None
    refresh_token: str | None = None
    id_token: str | None = None
    expires_at: float | None = None

    @classmethod
    def from_value(cls, value: str | dict | None) -> "DHLSession":
        if not value:
            return cls()
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except json.JSONDecodeError as err:
                raise ProviderAuthError("DHL session is not valid JSON") from err
        if not isinstance(value, dict):
            raise ProviderAuthError("DHL session has an invalid format")
        expires_at = value.get("expires_at")
        if expires_at is None and value.get("expires_in"):
            expires_at = time.time() + float(value["expires_in"])
        return cls(
            value.get("access_token"),
            value.get("refresh_token"),
            value.get("id_token"),
            float(expires_at) if expires_at else None,
        )

    def valid(self) -> bool:
        return bool(
            self.access_token
            and (not self.expires_at or self.expires_at > time.time() + 60)
        )


class DHLAuth:
    """Exchange user-provided login material and refresh DHL sessions."""

    def __init__(self, session: DHLSession, config: dict[str, str | None]) -> None:
        self.session = session
        self.config = config

    async def async_get_session(self, http: ClientSession) -> DHLSession:
        if self.session.valid():
            return self.session

        # A dhllogin:// value is a short-lived, one-time authorization code.
        # Once a session exists, always prefer its refresh token so a stale
        # browser code cannot break every manual or scheduled update.
        if self.session.refresh_token:
            self.session = await self.async_refresh(http)
            return self.session

        login_code = self.config.get("dhl_login_code")
        if login_code:
            self.session = await self.async_exchange_login_code(http, login_code)
            return self.session

        raise ProviderAuthError(
            "DHL authentication required. Provide a dhllogin:// browser code "
            "or a valid session."
        )

    async def async_exchange_login_code(
        self, http: ClientSession, login_code: str
    ) -> DHLSession:
        parsed = urlparse(login_code)
        if parsed.scheme != "dhllogin":
            raise ProviderAuthError("DHL browser code must start with dhllogin://")
        code = parse_qs(parsed.query).get("code", [None])[0]
        client_id = self.config.get("dhl_client_id")
        verifier = self.config.get("dhl_code_verifier")
        if not code or not client_id or not verifier:
            raise ProviderUnavailable(
                "The DHL browser code requires client_id and code_verifier. "
                "These values must not be hardcoded in the integration."
            )
        data = {
            "redirect_uri": REDIRECT_URI,
            "grant_type": "authorization_code",
            "code_verifier": verifier,
            "code": code,
        }
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/x-www-form-urlencoded",
            "Origin": "https://login.dhl.de",
        }
        secret = self.config.get("dhl_client_secret") or ""
        headers["Authorization"] = "Basic " + base64.b64encode(
            f"{client_id}:{secret}".encode()
        ).decode()
        try:
            async with http.post(TOKEN_URL, data=data, headers=headers) as response:
                if response.status in (400, 401, 403):
                    raise ProviderAuthError(
                        "DHL browser code was rejected or has expired"
                    )
                response.raise_for_status()
                payload = await response.json(content_type=None)
        except ClientResponseError as err:
            raise ProviderUnavailable(
                "DHL authentication is currently unavailable"
            ) from err
        self.session = DHLSession.from_value(payload)
        if not self.session.access_token:
            raise ProviderAuthError("DHL authentication returned no access token")
        # A dhllogin:// value is single-use. Do not let the provider reuse it
        # on the next update; the coordinator persists the exchanged session
        # and removes the configured browser code.
        self.config["dhl_login_code"] = None
        return self.session

    async def async_refresh(self, http: ClientSession) -> DHLSession:
        client_id = self.config.get("dhl_client_id")
        if not client_id:
            raise ProviderAuthError(
                "DHL client_id is required to refresh the session"
            )
        data = {
            "grant_type": "refresh_token",
            "client_id": client_id,
            "refresh_token": self.session.refresh_token,
        }
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        # Privater Zugang (H1 bestätigt): ohne Secret keinen Authorization-Header
        # senden, DHL lehnt Basic base64(client_id:) mit invalid_request ab.
        secret = self.config.get("dhl_client_secret") or ""
        if secret:
            headers["Authorization"] = "Basic " + base64.b64encode(
                f"{client_id}:{secret}".encode()
            ).decode()
        _LOGGER.debug(
            "DHL refresh start: token_present=%s refresh_token_present=%s "
            "expires_at_in_past=%s",
            bool(self.session.access_token),
            bool(self.session.refresh_token),
            bool(self.session.expires_at and self.session.expires_at <= time.time()),
        )
        try:
            async with http.post(TOKEN_URL, data=data, headers=headers) as response:
                status = response.status
                if status in (400, 401, 403):
                    oauth_error = await self._async_oauth_error(response)
                    _LOGGER.debug(
                        "DHL refresh rejected: refresh_status=%s oauth_error=%s",
                        status,
                        oauth_error,
                    )
                    if oauth_error in _PERMANENT_OAUTH_ERRORS:
                        raise ProviderAuthError(
                            "DHL session rejected; re-authentication required"
                        )
                    # Ohne auswertbaren OAuth-Fehler ist die Ablehnung nicht
                    # eindeutig dauerhaft; Sitzung nicht verwerfen.
                    raise ProviderUnavailable(
                        "DHL token refresh was rejected without a permanent OAuth error"
                    )
                response.raise_for_status()
                payload = await response.json(content_type=None)
        except (ClientError, TimeoutError) as err:
            _LOGGER.debug(
                "DHL refresh failed: error_class=%s refresh_status=%s",
                type(err).__name__,
                getattr(err, "status", None),
            )
            raise ProviderUnavailable(
                "DHL token refresh is currently unavailable"
            ) from err
        renewed = DHLSession.from_value(payload)
        id_token_in_response = bool(renewed.id_token)
        refresh_token_rotated = bool(
            renewed.refresh_token and renewed.refresh_token != self.session.refresh_token
        )
        renewed.refresh_token = renewed.refresh_token or self.session.refresh_token
        renewed.id_token = renewed.id_token or self.session.id_token
        _LOGGER.debug(
            "DHL refresh ok: refresh_status=%s id_token_in_response=%s "
            "refresh_token_rotated=%s",
            status,
            id_token_in_response,
            refresh_token_rotated,
        )
        return renewed

    @staticmethod
    async def _async_oauth_error(response) -> str | None:
        """Return the OAuth error code of a response without logging any body."""
        try:
            payload = await response.json(content_type=None)
        except Exception:  # noqa: BLE001 - body may be empty or not JSON
            return None
        if isinstance(payload, dict) and isinstance(payload.get("error"), str):
            return payload["error"]
        return None
