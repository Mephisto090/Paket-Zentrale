"""Small dependency-free helpers for the DHL config flow."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from urllib.parse import urlencode

REDIRECT_URI = "dhllogin://de.deutschepost.dhl/login"
AUTHORIZE_URL = (
    "https://login.dhl.de/af5f9bb6-27ad-4af4-9445-008e7a5cddb8/login/authorize"
)


def create_pkce_pair() -> tuple[str, str]:
    """Create a PKCE verifier and S256 challenge."""
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()
    ).rstrip(b"=").decode()
    return verifier, challenge


def _build_state() -> str:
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
    """Build the DHL browser login URL without exposing the verifier."""
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()
    ).rstrip(b"=").decode()
    params = {
        "redirect_uri": REDIRECT_URI,
        "state": _build_state(),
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
