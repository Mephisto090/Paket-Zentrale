"""DHL session handling without bundled app credentials."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from dataclasses import dataclass
from urllib.parse import parse_qs, urlencode, urlparse

from aiohttp import ClientResponseError, ClientSession

from ..base import ProviderAuthError, ProviderUnavailable

TOKEN_URL = "https://login.dhl.de/af5f9bb6-27ad-4af4-9445-008e7a5cddb8/login/token"
REDIRECT_URI = "dhllogin://de.deutschepost.dhl/login"
AUTHORIZE_URL = "https://login.dhl.de/af5f9bb6-27ad-4af4-9445-008e7a5cddb8/login/authorize"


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
                raise ProviderAuthError("DHL-Sitzung ist kein gültiges JSON") from err
        if not isinstance(value, dict):
            raise ProviderAuthError("DHL-Sitzung hat ein ungültiges Format")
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
        login_code = self.config.get("dhl_login_code")
        if login_code:
            self.session = await self.async_exchange_login_code(http, login_code)
            return self.session
        if self.session.refresh_token:
            self.session = await self.async_refresh(http)
            return self.session
        raise ProviderAuthError(
            "DHL-Anmeldung erforderlich. Bitte einen dhllogin://-Browsercode "
            "oder eine gültige Sitzung hinterlegen."
        )

    async def async_exchange_login_code(
        self, http: ClientSession, login_code: str
    ) -> DHLSession:
        parsed = urlparse(login_code)
        if parsed.scheme != "dhllogin":
            raise ProviderAuthError("DHL-Browsercode muss mit dhllogin:// beginnen")
        code = parse_qs(parsed.query).get("code", [None])[0]
        client_id = self.config.get("dhl_client_id")
        verifier = self.config.get("dhl_code_verifier")
        if not code or not client_id or not verifier:
            raise ProviderUnavailable(
                "Für den DHL-Browsercode fehlen client_id oder code_verifier. "
                "Diese Werte dürfen nicht in der Integration hartcodiert werden."
            )
        data = {
            "redirect_uri": REDIRECT_URI,
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code_verifier": verifier,
            "code": code,
        }
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        secret = self.config.get("dhl_client_secret")
        if secret:
            headers["Authorization"] = "Basic " + base64.b64encode(
                f"{client_id}:{secret}".encode()
            ).decode()
        try:
            async with http.post(TOKEN_URL, data=data, headers=headers) as response:
                if response.status in (400, 401, 403):
                    raise ProviderAuthError(
                        "DHL-Browsercode wurde abgelehnt oder ist abgelaufen"
                    )
                response.raise_for_status()
                payload = await response.json(content_type=None)
        except ClientResponseError as err:
            raise ProviderUnavailable(
                "DHL-Anmeldung momentan nicht erreichbar"
            ) from err
        self.session = DHLSession.from_value(payload)
        if not self.session.access_token:
            raise ProviderAuthError("DHL-Anmeldung lieferte kein Zugriffstoken")
        return self.session

    async def async_refresh(self, http: ClientSession) -> DHLSession:
        client_id = self.config.get("dhl_client_id")
        if not client_id:
            raise ProviderAuthError(
                "DHL client_id fehlt für die Sitzungserneuerung"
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
        secret = self.config.get("dhl_client_secret")
        if secret:
            headers["Authorization"] = "Basic " + base64.b64encode(
                f"{client_id}:{secret}".encode()
            ).decode()
        try:
            async with http.post(TOKEN_URL, data=data, headers=headers) as response:
                if response.status in (400, 401, 403):
                    raise ProviderAuthError(
                        "DHL-Sitzung ist abgelaufen; erneute Anmeldung erforderlich"
                    )
                response.raise_for_status()
                payload = await response.json(content_type=None)
        except ClientResponseError as err:
            raise ProviderUnavailable(
                "DHL-Token-Erneuerung momentan nicht erreichbar"
            ) from err
        renewed = DHLSession.from_value(payload)
        renewed.refresh_token = renewed.refresh_token or self.session.refresh_token
        return renewed
