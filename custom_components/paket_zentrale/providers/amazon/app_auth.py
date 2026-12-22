"""Protocol helpers for the Amazon app login (profile ``alexa_ios``).

The flow is derived from the public behaviour of the Alexa iOS app as
documented by the Apache-2.0 library ``aioamazondevices`` (reference only,
nothing copied). Pure helper functions and the page classifier live at the
top of the module; the stateful ``AppAuthClient`` (login state machine)
follows below.

All traffic is HTTPS only. Certificate verification is never disabled.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time as _time
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from email.utils import parsedate_to_datetime
from typing import Literal
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from aiohttp import ClientError, ClientSession, ClientTimeout

from ...amazon_flow import generate_totp
from .app_errors import ERROR_KEYS, AppAuthFailure, Reason, classify_response
from .app_models import (
    DEFAULT_STORE,
    STORES,
    AppRegistration,
    CookieRecord,
    ShopCookies,
    StoreInfo,
    cookie_domain_matches,
)
from .auth import _FormParser, _HiddenParser, _select_form
from .client import ORDER_HISTORY
from .diagnostics_log import HttpRecord, LoginTrace, safe_url, summarize_html, summarize_json
from .parser import detect_auth_state, parse_orders

# --- Profile "alexa_ios" (values read from aioamazondevices 18.x, const/http.py) ---
APP_NAME = "Amazon Alexa"
APP_VERSION = "2.2.798175.0"
OS_VERSION = "27.3"
DEVICE_TYPE = "A2IVLV5VM2W81"
DEVICE_MODEL = "iPhone"
APP_BUNDLE_ID = "com.amazon.echo"
USER_AGENT = f"AmazonWebView/{APP_NAME}/{APP_VERSION}/iOS/{OS_VERSION}/{DEVICE_MODEL}"
#: User-Agent of the HTML sign-in steps. The current aioamazondevices sends a
#: desktop browser agent on every request, including ``/ap/signin``; the app
#: agent above stays for the API calls (register, token, exchange).
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36 Edg/152.0.0.0"
)
#: ``language`` parameter of the OAuth URL. The reference always sends ``en-US``
#: here; only ``Accept-Language`` follows the shop.
OAUTH_LANGUAGE = "en-US"
ASSOC_HANDLE = "amzn_dp_project_dee_ios"
API_HOST = "api.amazon.com"
API_BASE_URL = f"https://{API_HOST}"
RETURN_TO_URL = "https://www.amazon.com/ap/maplanding"
SIGNIN_PATH = "/ap/signin"
OAUTH_SCOPE = "device_auth_access"

TOTP_STEP_SECONDS = 30
_HALF_WINDOW_SECONDS = TOTP_STEP_SECONDS // 2

_EXTRA_HOSTS = frozenset({"amazon.com", "www.amazon.com", API_HOST})

#: Diagnose-Release (design "Phase 0: Prototyp als Diagnose-Release"). Schaltet
#: nur die Probe-Schritte P0-7 bis P0-10 frei (Varianten B/C des Cookie-Tauschs,
#: zweite Bestell-URL, Probe mit ungültigem Token, Cleanup-Deregistrierung).
#: Wird im Endrelease entfernt (Aufgabe 15.1); kein Wegwerfcode.
PROBE_MODE = True

#: Zweite Bestell-URL für die Phase-0-Probe (Schritt 96, Design-Tabelle "Ablauf
#: des Versuchs"). ``client.ORDER_HISTORY`` bleibt die reguläre URL (Variante A).
PROBE_ORDER_HISTORY_URL = "/gp/your-account/order-history"


def create_code_verifier() -> str:
    """Return a PKCE verifier: base64url without padding of 32 random bytes."""
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")


def code_challenge(verifier: str) -> str:
    """Return the S256 challenge: base64url without padding of SHA-256(verifier)."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def build_client_id(serial: str) -> str:
    """Return hex of ``<serial>#<DEVICE_TYPE>``."""
    return f"{serial}#{DEVICE_TYPE}".encode().hex()


def build_oauth_url(store: StoreInfo, serial: str, code_verifier: str, language: str) -> str:
    """Build the sign-in URL with OpenID, OAuth2 and PKCE parameters."""
    params = {
        "openid.return_to": RETURN_TO_URL,
        "openid.oa2.code_challenge_method": "S256",
        "openid.assoc_handle": ASSOC_HANDLE,
        "openid.identity": "http://specs.openid.net/auth/2.0/identifier_select",
        "pageId": ASSOC_HANDLE,
        "accountStatusPolicy": "P1",
        "openid.claimed_id": "http://specs.openid.net/auth/2.0/identifier_select",
        "openid.mode": "checkid_setup",
        "openid.ns.oa2": "http://www.amazon.com/ap/ext/oauth/2",
        "openid.oa2.client_id": f"device:{build_client_id(serial)}",
        "language": language,
        "openid.ns.pape": "http://specs.openid.net/extensions/pape/1.0",
        "openid.oa2.code_challenge": code_challenge(code_verifier),
        "openid.oa2.scope": OAUTH_SCOPE,
        "openid.ns": "http://specs.openid.net/auth/2.0",
        "openid.pape.max_auth_age": "0",
        "openid.oa2.response_type": "code",
    }
    return f"https://{store.signin_host}{SIGNIN_PATH}?{urlencode(params)}"


#: Query parameters whose values are never logged (they vary per attempt).
_UNLOGGED_QUERY_KEYS = frozenset({"openid.oa2.code_challenge", "openid.oa2.client_id"})


def _query_values(query: Mapping[str, list[str]]) -> str:
    """``key=value`` pairs of all fixed sign-in parameters, sorted by key."""
    return "&".join(
        f"{key}={values[0] if values else ''}"
        for key, values in sorted(query.items())
        if key not in _UNLOGGED_QUERY_KEYS
    )


def allowed_hosts(stores: list[str] | None = None) -> frozenset[str]:
    """Hosts the client may contact: configured shops, amazon.com, api.amazon.com."""
    hosts: set[str] = set(_EXTRA_HOSTS)
    for name in stores if stores is not None else STORES:
        hosts.add(name)
        hosts.add(f"www.{name}")
    return frozenset(hosts)


def is_allowed_url(url: str, stores: list[str] | None = None) -> bool:
    """True only for https URLs on an allowed Amazon host (default port only)."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return False
    if parts.scheme != "https" or not host or port not in (None, 443):
        return False
    if parts.username is not None or parts.password is not None:
        return False
    return host.lower() in allowed_hosts(stores)


def adjacent_window_code(secret: str, now: float) -> str:
    """TOTP code of the neighbouring 30 s window.

    Second in window >= 15: next window, otherwise previous window.
    Raises ValueError for an invalid secret (from ``generate_totp``).
    """
    offset = int(now) % TOTP_STEP_SECONDS
    shift = TOTP_STEP_SECONDS if offset >= _HALF_WINDOW_SECONDS else -TOTP_STEP_SECONDS
    return generate_totp(secret, now + shift)


# --- Page classification (R10, design "Freigabehinweis") ---------------------

import enum as _enum
from html.parser import HTMLParser as _HTMLParser
from urllib.parse import parse_qs as _parse_qs


class PageClass(str, _enum.Enum):
    """Structural class of an Amazon sign-in page."""

    EMAIL_FORM = "email_form"
    PASSWORD_FORM = "password_form"
    DEVICE_SELECT = "device_select"
    MFA = "mfa"
    CVF = "cvf"
    CAPTCHA = "captcha"
    JS_WALL = "js_wall"
    APPROVAL_ALERT = "approval_alert"
    CODE_REDIRECT = "code_redirect"
    ERROR_MESSAGE = "error_message"
    UNKNOWN = "unknown"


_CODE_PARAM = "openid.oa2.authorization_code"
_SIGNIN_FORM_PAGES = frozenset({
    PageClass.EMAIL_FORM, PageClass.PASSWORD_FORM, PageClass.DEVICE_SELECT,
    PageClass.MFA, PageClass.CVF,
})
_EMAIL_NAMES = frozenset({"email", "ap_email"})
_PASSWORD_NAMES = frozenset({"password", "ap_password"})
_MFA_FORM_IDS = frozenset({"auth-mfa-form", "verification-code-form"})
_ERROR_IDS = frozenset(
    {"auth-error-message-box", "auth-warning-message-box", "ap_error_page_message"}
)


class _PageFeatures(_HTMLParser):
    """Collects the structural features used by ``classify_login_page``."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.ids: set[str] = set()
        self.form_ids: set[str] = set()
        self.forms = 0
        self.input_names: set[str] = set()
        #: Names/ids of inputs that are not ``type=hidden`` (what a user sees).
        self.visible_names: set[str] = set()
        self.captcha_img = False
        self.js_text = False
        self.error_box_visible = False
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        elem_id = a.get("id", "")
        if elem_id:
            self.ids.add(elem_id)
            if elem_id in _ERROR_IDS and "a-hidden" not in a.get("class", "").split():
                self.error_box_visible = True
        if tag == "form":
            self.forms += 1
            if elem_id:
                self.form_ids.add(elem_id)
        elif tag == "input":
            hidden = a.get("type", "").strip().lower() == "hidden"
            for key in ("name", "id"):
                if a.get(key):
                    self.input_names.add(a[key])
                    if not hidden:
                        self.visible_names.add(a[key])
        elif tag == "img" and a.get("alt", "").strip().lower() == "captcha":
            self.captcha_img = True
        elif tag in ("script", "style"):
            self._skip += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip and "javascript" in data.lower():
            self.js_text = True


def classify_login_page(html: str, url: str) -> PageClass:
    """Classify a sign-in page by structure only (never by user values).

    Fixed order for the special classes: captcha, approval_alert, js_wall,
    unknown. A CAPTCHA feature always wins over the approval notice.
    """
    try:
        query = _parse_qs(urlsplit(url).query)
    except ValueError:
        query = {}
    f = _PageFeatures()
    try:
        f.feed(html or "")
        f.close()
    except Exception:  # noqa: BLE001 - malformed markup must never raise
        pass

    if f.captcha_img or "cvf-aamation-challenge-form" in f.form_ids:
        return PageClass.CAPTCHA
    if "resend-approval-alert" in f.ids or "resend-approval-form" in f.form_ids:
        return PageClass.APPROVAL_ALERT
    if query.get(_CODE_PARAM):
        return PageClass.CODE_REDIRECT
    if f.form_ids & _MFA_FORM_IDS or "auth-mfa-otpcode" in f.input_names:
        return PageClass.MFA
    if "auth-select-device-form" in f.form_ids:
        return PageClass.DEVICE_SELECT
    if "cvf-page-content" in f.ids:
        return PageClass.CVF
    # The new flow (``/ax/claim``) collects the e-mail first and the password on
    # a following page. A form that shows an e-mail field is therefore an
    # e-mail form even if it also carries a password input (live finding with
    # 0.2.0-alpha.3); the reference does the same (e-mail field checked first).
    # A hidden ``email`` input (prefilled on the password page) does not count.
    if f.visible_names & _EMAIL_NAMES:
        return PageClass.EMAIL_FORM
    if f.input_names & _PASSWORD_NAMES:
        return PageClass.PASSWORD_FORM
    if f.input_names & _EMAIL_NAMES:
        return PageClass.EMAIL_FORM
    if f.ids & _ERROR_IDS:
        return PageClass.ERROR_MESSAGE
    if f.forms == 0 and ("auth-js-alert-box" in f.ids or f.js_text):
        return PageClass.JS_WALL
    return PageClass.UNKNOWN


def _page_features(html: str) -> _PageFeatures:
    f = _PageFeatures()
    try:
        f.feed(html or "")
        f.close()
    except Exception:  # noqa: BLE001 - malformed markup must never raise
        pass
    return f


def _error_box_present(html: str) -> bool:
    """True if the page shows an Amazon error/warning box (not a hidden one)."""
    return _page_features(html).error_box_visible


def _asks_for(html: str, names: frozenset[str]) -> bool:
    """True if the page has an input named (or with id) one of ``names``."""
    return bool(_page_features(html).input_names & names)


# --- Login state machine (AppAuthClient.start_login/submit_otp/...) ----------

#: Request timeout for every single Amazon request (design "Timeouts").
REQUEST_TIMEOUT = ClientTimeout(total=30, connect=10, sock_read=20)

#: Hard cap on manually followed redirects (design "Weiterleitungen").
MAX_REDIRECTS = 8

_OTP_FIELD_CANDIDATES = ("otpCode", "otpcode", "code", "verificationCode")

#: Event name per step, used to log a failure with the step that actually failed.
_STEP_EVENTS = {
    20: "amazon_login_signin_page",
    30: "amazon_login_email_submit",
    31: "amazon_login_password_submit",
    40: "amazon_login_device_select",
    42: "amazon_login_otp_submit",
    43: "amazon_login_cvf_start",
    44: "amazon_login_cvf_code",
    46: "amazon_login_approval_retry",
}

#: Pages on which an Amazon error box after a credential POST means "rejected".
_CREDENTIAL_PAGES = frozenset({
    PageClass.EMAIL_FORM, PageClass.PASSWORD_FORM, PageClass.ERROR_MESSAGE,
})


@dataclass
class PendingMfa:
    """In-memory challenge state. Never written to ``entry.data``."""

    kind: Literal["mfa", "cvf", "device_select", "approval"]
    post_url: str
    referer: str
    form: dict[str, str]
    cookies: dict[str, str]
    code_verifier: str
    serial: str
    delivery: Literal["totp", "sms", "voice", "email", "unknown"] = "unknown"


@dataclass
class LoginOutcome:
    """Result of one login step: terminal (``state``), pending or rejected."""

    state: object | None = None
    pending: PendingMfa | None = None
    rejected: bool = False
    approval_required: bool = False


def _otp_delivery(kind: str, page_class: PageClass) -> Literal["totp", "sms", "voice", "email", "unknown"]:
    if page_class is PageClass.CVF:
        return "email"
    return "unknown"


def _device_kind_token(value: str) -> Literal["totp", "sms", "voice", "unknown"]:
    lowered = value.casefold()
    if "totp" in lowered:
        return "totp"
    if "sms" in lowered:
        return "sms"
    if "voice" in lowered:
        return "voice"
    return "unknown"


def _extract_authcode(url: str) -> str | None:
    try:
        query = parse_qs(urlsplit(url).query)
    except ValueError:
        return None
    values = query.get(_CODE_PARAM)
    return values[0] if values else None


def _is_code_url(url: str, stores: list[str] | None = None) -> bool:
    """True if ``url`` may carry the authorization code: https, allowed host,
    return_to path ``/ap/maplanding`` and a non-empty code parameter.

    The HTTP status of that page is irrelevant (live finding alpha.4: the
    landing page answers 404 although the code is in the URL).
    """
    if not is_allowed_url(url, stores):
        return False
    try:
        path = urlsplit(url).path
    except ValueError:
        return False
    return path.rstrip("/") == urlsplit(RETURN_TO_URL).path and bool(_extract_authcode(url))


def _cookie_header(cookies: dict[str, str]) -> str:
    return "; ".join(f"{k}={v}" for k, v in cookies.items())


# --- Token operations: helpers (task 3.7) -------------------------------------

#: Assumed lifetime of an access token without usable ``expires_in`` (AUD: 60 min).
DEFAULT_ACCESS_TTL = 3600.0
_SHORT_TOKEN_SECONDS = 2 * 3600


@dataclass
class _ApiResponse:
    """One answered API request: status, parsed JSON (or ``None``) and log record."""

    status: int
    content_type: str
    payload: object | None
    record: HttpRecord


def _mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def _error_code(payload: object) -> str | None:
    """Error code of a token or register response, if one is present."""
    data = _mapping(payload)
    code = data.get("error")
    if isinstance(code, str) and code:
        return code
    err = _mapping(_mapping(data.get("response")).get("error"))
    nested = err.get("code")
    return nested if isinstance(nested, str) and nested else None


def _seconds(value: object) -> float | None:
    """Positive finite number of seconds from an int/float/digit string."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if isinstance(value, (int, float)) and 0 < value < 10**9:
        return float(value)
    return None


def _expires_class(seconds: float | None) -> str:
    if seconds is None:
        return "unknown"
    return "short" if seconds <= _SHORT_TOKEN_SECONDS else "long"


def _clean_cookie_value(value: str) -> str:
    return value.replace('"', "")


def _cookie_expiry(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if value > 0 else None
    if isinstance(value, str) and value.strip():
        try:
            return parsedate_to_datetime(value.strip()).timestamp()
        except (TypeError, ValueError):
            return None
    return None


def _cookie_secure(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() != "false"
    return True


def _build_frc() -> str:
    """Random ``frc`` start cookie value (313 bytes, base64 without padding; R7)."""
    return base64.b64encode(secrets.token_bytes(313)).rstrip(b"=").decode("ascii")


def _build_map_md(serial: str) -> str:
    """Start cookie ``map-md`` (R7): base64 of a JSON with device identity.

    Layout as in the current aioamazondevices: ``app_identifier`` with the
    app version minus its last component (the app drops it) and the bundle
    id, ``device_registration_data`` with only ``software_version``, base64
    without padding. The reference names the purpose "prevent CAPTCHA in
    most cases". The value never contains the authorization code, the
    refresh token or any other credential.
    """
    payload = {
        "device_user_dictionary": [],
        "device_registration_data": {"software_version": "1"},
        "app_identifier": {
            "app_version": APP_VERSION.rsplit(".", 1)[0],
            "bundle_id": APP_BUNDLE_ID,
        },
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("ascii")
    return base64.b64encode(raw).rstrip(b"=").decode("ascii")


def _start_cookies(serial: str) -> dict[str, str]:
    """Start cookies ``frc`` and ``map-md`` sent with the sign-in GET (R7, step 20)."""
    return {"frc": _build_frc(), "map-md": _build_map_md(serial)}


class AppAuthClient:
    """Login state machine for the Amazon app profile ``alexa_ios``.

    Login steps: ``start_login``, ``submit_otp``, ``resume_after_approval``.
    Token operations: ``register``, ``refresh_access_token``,
    ``exchange_cookies`` (variant A) and ``deregister``. Each token operation
    sends exactly one request (no retry) and raises ``AppAuthFailure``.
    """

    def __init__(
        self,
        http: ClientSession,
        store: str,
        trace: LoginTrace,
        *,
        probe: bool = False,
    ) -> None:
        self.http = http
        self.store = STORES.get(store) or STORES[next(iter(STORES))]
        self.trace = trace
        self.probe = probe
        self._stores = [self.store.store]
        #: Payload of the last successful registration (used by the Phase-0 probe, variant C).
        self.register_response: object = None
        #: Challenge left over when the automatic TOTP failed (manual entry may follow).
        self.last_pending: PendingMfa | None = None
        #: ``frc`` start cookie of this login; registration must send the same value.
        self._start_frc: str | None = None

    # -- public API ------------------------------------------------------

    async def start_login(
        self,
        email: str,
        password: str,
        totp_secret: str | None,
        device_name: str,
    ) -> LoginOutcome:
        """Begin a new login attempt (step 10: ``amazon_login_start``)."""
        self.trace.register_secret(email)
        self.trace.register_secret(password)
        if totp_secret:
            self.trace.register_secret(totp_secret)
        self.trace.event(
            "amazon_login_start",
            profile="alexa_ios",
            stores=1,
            has_totp=bool(totp_secret),
            flow="user",
            probe=self.probe,
        )
        code_verifier = create_code_verifier()
        serial = secrets.token_hex(16).upper()
        url = build_oauth_url(self.store, serial, code_verifier, OAUTH_LANGUAGE)
        headers = self._headers(url, None)
        # Start cookies "frc" and "map-md" (R7): both reference libraries set
        # them on the first sign-in request to prevent a CAPTCHA in most
        # cases. Only the names are ever logged (neither value is a credential).
        start_cookies = _start_cookies(serial)
        self._start_frc = start_cookies["frc"]
        self.trace.register_secret(self._start_frc)
        headers["Cookie"] = _cookie_header(start_cookies)
        query = parse_qs(urlsplit(url).query)
        request_diag: dict[str, object] = {
            "req_headers": sorted(headers),
            "start_cookies": sorted(start_cookies),
            "language": (query.get("language") or ["-"])[0],
            "assoc_handle": (query.get("openid.assoc_handle") or ["-"])[0],
            "query_values": _query_values(query),
            "code_challenge_len": len((query.get("openid.oa2.code_challenge") or [""])[0]),
            "client_id_len": len((query.get("openid.oa2.client_id") or [""])[0]),
        }
        try:
            html, final_url, record = await self._request("GET", url, headers=headers)
        except (ClientError, TimeoutError) as err:
            reason = Reason.UNAVAILABLE
            self.trace.failure(
                "amazon_login_signin_page", reason, error_key=reason_key(reason),
                exc=type(err).__name__,
            )
            raise AppAuthFailure(reason, step=20) from err
        if _is_code_url(final_url, self._stores):
            return self._code_response(
                "amazon_login_signin_page", record, final_url, code_verifier, serial,
            )
        page = classify_login_page(html, final_url)
        status = record.status
        # Step 20 is a GET before any POST with credentials: an error page or a
        # 4xx/5xx without a usable sign-in form can never mean "credentials
        # rejected". A 404 that still carries the form is accepted (the
        # reference library tolerates it for /ap/signin as well).
        if page is PageClass.ERROR_MESSAGE or (
            status is not None and status >= 400 and page not in _SIGNIN_FORM_PAGES
        ):
            reason = classify_response(
                "login", status if status is not None else 200, record.content_type or "",
                None, page.value,
            )
            if reason is None or reason is Reason.CREDENTIALS_REJECTED:
                reason = Reason.UNKNOWN_PAGE
            self.trace.failure(
                "amazon_login_signin_page", reason, error_key=reason_key(reason),
                record=record, page=page.value, forms=self._form_ids(html),
                summary=summarize_html(html, self.trace.secrets), **request_diag,
                **self._form_diag(html, final_url),
            )
            raise AppAuthFailure(reason, step=20, http_status=status)
        self.trace.http(
            "amazon_login_signin_page", record, page=page.value, forms=self._form_ids(html),
            **request_diag, **self._form_diag(html, final_url),
        )
        outcome = await self._handle_page(
            html, final_url, page, code_verifier, serial,
            email=email, password=password, totp_secret=totp_secret,
        )
        return outcome

    async def submit_otp(
        self, pending: PendingMfa, code: str, *, window: str = "manual"
    ) -> LoginOutcome:
        """Submit an OTP/CVF code for a pending challenge (step 42/44)."""
        form = dict(pending.form)
        for key in list(form):
            if key in _OTP_FIELD_CANDIDATES or key.casefold() in {
                c.casefold() for c in _OTP_FIELD_CANDIDATES
            }:
                form[key] = code
        if pending.kind == "cvf":
            form["code"] = code
            event, step = "amazon_login_cvf_code", 44
        else:
            event, step = "amazon_login_otp_submit", 42
        attempt = 1 if window in ("current", "manual") else 2
        headers = self._headers(pending.post_url, pending.referer)
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        if pending.cookies:
            headers["Cookie"] = _cookie_header(pending.cookies)
        try:
            html, final_url, record = await self._request(
                "POST", pending.post_url, headers=headers, data=form,
            )
        except (ClientError, TimeoutError) as err:
            reason = Reason.UNAVAILABLE
            self.trace.failure(event, reason, error_key=reason_key(reason), exc=type(err).__name__)
            raise AppAuthFailure(reason, step=step) from err
        if _is_code_url(final_url, self._stores):
            extra = {"attempt": attempt, "window": window} if step == 42 else {}
            return self._code_response(
                event, record, final_url, pending.code_verifier, pending.serial, **extra,
            )
        page = classify_login_page(html, final_url)
        if (
            record.status is not None and record.status >= 400
            and page not in (PageClass.MFA, PageClass.CVF, PageClass.ERROR_MESSAGE)
        ):
            self._raise_post_failure(
                event, step, html, final_url, record, page, form,
                extra={"attempt": attempt, "window": window} if step == 42 else None,
            )
        diag = self._form_diag(html, final_url)
        if step == 42:
            self.trace.http(
                event, record, attempt=attempt, window=window, page=page.value, **diag,
            )
        else:
            self.trace.http(event, record, page=page.value, **diag)
        if page in (PageClass.MFA, PageClass.CVF, PageClass.ERROR_MESSAGE):
            # Rejected: caller decides on a neighbour-window retry (step 42)
            # or reports amazon_otp_rejected (manual / cvf code).
            reason = Reason.OTP_REJECTED
            if step == 42 and window in ("current", "adjacent"):
                # Intermediate auto-TOTP rejection: DEBUG + trail only; the final
                # failure in _auto_totp writes the single WARNING (req. 17.15).
                self.trace.event(
                    event, "fail", warn=False,
                    reason=reason.value, error_key=reason_key(reason),
                )
            else:
                self.trace.failure(event, reason, error_key=reason_key(reason))
            return LoginOutcome(rejected=True, pending=pending)
        return await self._handle_page(
            html, final_url, page, pending.code_verifier, pending.serial,
            email=None, password=None, totp_secret=None, pending_hint=pending,
            origin_step=step,
        )

    async def resume_after_approval(self, pending: PendingMfa) -> LoginOutcome:
        """Step 46: one GET of the saved page URL, no password resent."""
        headers = self._headers(pending.post_url, pending.referer)
        if pending.cookies:
            headers["Cookie"] = _cookie_header(pending.cookies)
        try:
            html, final_url, record = await self._request("GET", pending.post_url, headers=headers)
        except (ClientError, TimeoutError) as err:
            reason = Reason.UNAVAILABLE
            self.trace.failure(
                "amazon_login_approval_retry", reason, error_key=reason_key(reason),
                exc=type(err).__name__,
            )
            raise AppAuthFailure(reason, step=46) from err
        if _is_code_url(final_url, self._stores):
            return self._code_response(
                "amazon_login_approval_retry", record, final_url,
                pending.code_verifier, pending.serial,
            )
        page = classify_login_page(html, final_url)
        if page is PageClass.APPROVAL_ALERT:
            self.trace.http(
                "amazon_login_approval_retry", record, page=page.value, outcome="still_pending",
                **self._form_diag(html, final_url),
            )
            return LoginOutcome(approval_required=True, pending=pending)
        if page in (
            PageClass.UNKNOWN, PageClass.JS_WALL, PageClass.EMAIL_FORM, PageClass.PASSWORD_FORM,
        ):
            # The saved session is gone (Amazon asks to sign in again). A new
            # login attempt starts from the flow's stored credentials without
            # asking the user for the password again (design "Freigabehinweis").
            self.trace.http(
                "amazon_login_approval_retry", record, page=page.value, outcome="session_lost",
            )
            return LoginOutcome(pending=None, rejected=False)
        self.trace.http(
            "amazon_login_approval_retry", record, page=page.value, outcome="continued",
        )
        return await self._handle_page(
            html, final_url, page, pending.code_verifier, pending.serial,
            email=None, password=None, totp_secret=None, pending_hint=pending,
            origin_step=46,
        )

    # -- token operations (task 3.7) --------------------------------------

    async def register(
        self,
        authorization_code: str,
        code_verifier: str,
        serial: str,
        device_name: str,
    ) -> AppRegistration:
        """Register this installation as a device (steps 60 and 70)."""
        for secret in (authorization_code, code_verifier, serial):
            self.trace.register_secret(secret)
        # Same ``frc`` as the sign-in start cookie (the start cookies are sent
        # as a header and are not in the cookie jar); a fresh value only as last resort.
        frc = self._start_frc or self._cookies().get("frc") or _build_frc()
        body = {
            "requested_token_type": ["bearer", "mac_dms", "website_cookies", "store_authentication_cookie"],
            "cookies": {"website_cookies": [], "domain": self.store.domain},
            "registration_data": {
                "domain": "Device",
                "app_version": APP_VERSION,
                "device_type": DEVICE_TYPE,
                "device_name": device_name,
                "os_version": OS_VERSION,
                "device_serial": serial,
                "device_model": DEVICE_MODEL,
                "app_name": APP_NAME,
                "software_version": "1",
            },
            "auth_data": {
                "client_id": build_client_id(serial),
                "authorization_code": authorization_code,
                "code_verifier": code_verifier,
                "code_algorithm": "SHA-256",
                "client_domain": "DeviceLegacy",
            },
            "requested_extensions": ["device_info", "customer_info"],
            "use_global_authentication": "true",
            "user_context_map": {"frc": frc},
        }
        response = await self._api_post(
            "amazon_register", 60, "register", f"{API_BASE_URL}/auth/register", json_body=body,
        )
        self.register_response = response.payload
        success = _mapping(_mapping(_mapping(response.payload).get("response")).get("success"))
        tokens = _mapping(success.get("tokens"))
        bearer = _mapping(tokens.get("bearer"))
        refresh = bearer.get("refresh_token")
        if not isinstance(refresh, str) or not refresh:
            raise self._failure(
                "amazon_register", 60, Reason.REGISTRATION_FAILED,
                record=response.record, http_status=response.status, payload=response.payload,
            )
        access = bearer.get("access_token")
        access = access if isinstance(access, str) else ""
        self.trace.register_secret(refresh)
        self.trace.register_secret(access)
        mac = _mapping(tokens.get("mac_dms"))
        for key in ("adp_token", "device_private_key"):
            value = mac.get(key)
            if isinstance(value, str):
                self.trace.register_secret(value)
        raw_cookies = tokens.get("website_cookies")
        cookie_items = raw_cookies if isinstance(raw_cookies, list) else []
        for item in cookie_items:
            value = _mapping(item).get("Value")
            if isinstance(value, str):
                self.trace.register_secret(_clean_cookie_value(value))
        store_cookie = tokens.get("store_authentication_cookie")
        for value in (
            [store_cookie] if isinstance(store_cookie, str) else list(_mapping(store_cookie).values())
        ):
            if isinstance(value, str):
                self.trace.register_secret(_clean_cookie_value(value))
        self.trace.http(
            "amazon_register", response.record,
            cookies_in_response=len(cookie_items), token_keys=[str(k) for k in tokens],
        )
        ttl = _seconds(bearer.get("expires_in"))
        self.trace.event(
            "amazon_token_received",
            has_refresh=True, has_access=bool(access), expires_class=_expires_class(ttl),
        )
        now = _time.time()
        return AppRegistration(
            device_serial=serial,
            device_name=device_name,
            refresh_token=refresh,
            access_token=access,
            access_expires_at=now + (ttl or DEFAULT_ACCESS_TTL) if access else 0.0,
            registered_at=now,
            last_token_refresh_ok=None,
        )

    async def refresh_access_token(self, reg: AppRegistration) -> AppRegistration:
        """Renew the access token (step 80) and return an updated copy.

        ``reg`` itself is never modified, so a failure leaves the stored state
        unchanged. A refresh token in the answer replaces the old one; only
        the fact of a rotation is logged (``rotated_refresh``), never a value.
        """
        self.trace.register_secret(reg.refresh_token)
        self.trace.register_secret(reg.access_token)
        form = {
            "app_name": APP_NAME,
            "app_version": APP_VERSION,
            "source_token": reg.refresh_token,
            "source_token_type": "refresh_token",
            "requested_token_type": "access_token",
        }
        response = await self._api_post(
            "amazon_token_refresh", 80, "refresh", f"{API_BASE_URL}/auth/token", form=form,
        )
        data = _mapping(response.payload)
        access = data.get("access_token")
        if not isinstance(access, str) or not access:
            raise self._failure(
                "amazon_token_refresh", 80, Reason.UNKNOWN_PAGE,
                record=response.record, http_status=response.status, payload=response.payload,
            )
        self.trace.register_secret(access)
        new_refresh = data.get("refresh_token")
        rotated = isinstance(new_refresh, str) and bool(new_refresh) and new_refresh != reg.refresh_token
        if rotated:
            self.trace.register_secret(new_refresh)  # type: ignore[arg-type]
        self.trace.http("amazon_token_refresh", response.record, rotated_refresh=rotated)
        now = _time.time()
        return replace(
            reg,
            refresh_token=new_refresh if rotated else reg.refresh_token,  # type: ignore[arg-type]
            access_token=access,
            access_expires_at=now + (_seconds(data.get("expires_in")) or DEFAULT_ACCESS_TTL),
            last_token_refresh_ok=now,
        )

    async def exchange_cookies(
        self, reg: AppRegistration, store: str, *, variant: str = "A",
    ) -> ShopCookies:
        """Exchange the refresh token for website cookies of ``store`` (step 90, variant A).

        Only cookies whose domain belongs to the shop domain are returned
        (Property 9). The result is tagged with this client's home shop as
        ``registration`` key.
        """
        if variant != "A":
            raise ValueError(f"unsupported cookie exchange variant {variant!r}")
        info = self._store_info(store)
        self.trace.register_secret(reg.refresh_token)
        form = {
            "app_name": APP_NAME,
            "app_version": APP_VERSION,
            "source_token": reg.refresh_token,
            "requested_token_type": "auth_cookies",
            "source_token_type": "refresh_token",
            "domain": info.domain,
        }
        response = await self._api_post(
            "amazon_cookie_exchange", 90, "exchange",
            f"https://{info.host}/ap/exchangetoken/cookies", form=form,
            stores=[info.store], fail_fields={"store": info.store, "variant": variant},
        )
        return self._cookies_from_exchange_response(
            response, info, variant=variant, event="amazon_cookie_exchange", step=90,
        )

    async def probe_exchange_cookies_variant_b(
        self, reg: AppRegistration, store: str,
    ) -> ShopCookies:
        """Probe step P0-7 (91, R19): cookie exchange via ``api.amazon.com/auth/token``.

        Only active in ``PROBE_MODE``/``self.probe`` (design "Phase 0").
        Variant B differs from variant A in host and ``domain`` value
        (``www.amazon.<tld>`` instead of the leading-dot cookie domain).
        """
        if not (PROBE_MODE and self.probe):
            raise AppAuthFailure(Reason.UNKNOWN_ERROR, step=91)
        info = self._store_info(store)
        self.trace.register_secret(reg.refresh_token)
        form = {
            "app_name": APP_NAME,
            "app_version": APP_VERSION,
            "source_token": reg.refresh_token,
            "requested_token_type": "auth_cookies",
            "source_token_type": "refresh_token",
            "domain": info.host,
        }
        response = await self._api_post(
            "amazon_probe_cookie_exchange_b", 91, "exchange",
            f"{API_BASE_URL}/auth/token", form=form,
            stores=[info.store], fail_fields={"store": info.store, "variant": "B"},
        )
        return self._cookies_from_exchange_response(
            response, info, variant="B", event="amazon_probe_cookie_exchange_b", step=91,
        )

    def probe_cookies_from_register_response(
        self, reg_response: object, store: str,
    ) -> ShopCookies:
        """Probe step P0-7 (92, R16/R20): cookies already present in the register answer.

        Pure/offline (design table: event 92 carries no HTTP fields). Reads
        ``tokens.website_cookies`` and the session-token/language cookies
        AAD derives from ``store_authentication_cookie`` (R20); the real
        usefulness for the order page is unbelegt (OP-1), hence a probe.
        Only active in ``PROBE_MODE``/``self.probe``.
        """
        if not (PROBE_MODE and self.probe):
            raise AppAuthFailure(Reason.UNKNOWN_ERROR, step=92)
        info = self._store_info(store)
        payload = _mapping(reg_response)
        success = _mapping(_mapping(payload.get("response")).get("success"))
        tokens = _mapping(success.get("tokens"))
        records: list[CookieRecord] = []
        raw_cookies = tokens.get("website_cookies")
        for item in raw_cookies if isinstance(raw_cookies, list) else []:
            entry = _mapping(item)
            name, value = entry.get("Name"), entry.get("Value")
            if isinstance(name, str) and name and isinstance(value, str):
                clean = _clean_cookie_value(value)
                self.trace.register_secret(clean)
                records.append(CookieRecord(name=name, value=clean, domain=info.domain))
        store_cookie = tokens.get("store_authentication_cookie")
        session_value = store_cookie if isinstance(store_cookie, str) else None
        if session_value is None:
            session_value = _mapping(store_cookie).get("cookie")
        if isinstance(session_value, str) and session_value:
            clean = _clean_cookie_value(session_value)
            self.trace.register_secret(clean)
            records.append(CookieRecord(name="session-token", value=clean, domain=info.domain))
        records.append(CookieRecord(name="lc-acbit", value=info.language, domain=info.domain))
        names = list(dict.fromkeys(r.name for r in records))
        self.trace.event("amazon_probe_cookies_from_register", cookie_names=names)
        return ShopCookies(
            registration=self.store.store, obtained_at=_time.time(), variant="C", cookies=tuple(records),
        )

    def _store_info(self, store: str) -> StoreInfo:
        info = STORES.get(store)
        if info is None:
            raise ValueError(f"unknown store {store!r}")
        return info

    def _cookies_from_exchange_response(
        self, response: _ApiResponse, info: StoreInfo, *, variant: str, event: str, step: int,
    ) -> ShopCookies:
        payload = _mapping(response.payload)
        root = _mapping(payload.get("response")) or payload
        by_domain = _mapping(_mapping(root.get("tokens")).get("cookies"))
        records: list[CookieRecord] = []
        malformed = not by_domain
        for domain, items in by_domain.items():
            if not isinstance(items, list):
                malformed = True
                continue
            for item in items:
                entry = _mapping(item)
                name, value = entry.get("Name"), entry.get("Value")
                if not isinstance(name, str) or not name or not isinstance(value, str):
                    malformed = True
                    continue
                clean = _clean_cookie_value(value)
                self.trace.register_secret(clean)
                if not cookie_domain_matches(str(domain), info.domain):
                    continue
                path = entry.get("Path")
                records.append(CookieRecord(
                    name=name, value=clean, domain=str(domain),
                    path=path if isinstance(path, str) and path else "/",
                    secure=_cookie_secure(entry.get("Secure", True)),
                    expires=_cookie_expiry(entry.get("Expires")),
                ))
        if not records:
            # Nothing usable for this shop: structurally broken answer, or
            # only cookies of foreign domains.
            reason = Reason.UNKNOWN_PAGE if malformed else Reason.EXCHANGE_INSUFFICIENT
            raise self._failure(
                event, step, reason,
                record=response.record, http_status=response.status, payload=response.payload,
                store=info.store, variant=variant,
            )
        names = list(dict.fromkeys(r.name for r in records))
        self.trace.http(
            event, response.record,
            store=info.store, variant=variant, cookie_count=len(records), cookie_names=names,
        )
        return ShopCookies(
            registration=self.store.store, obtained_at=_time.time(),
            variant=variant, cookies=tuple(records),
        )

    async def deregister(
        self, reg: AppRegistration, *, purpose: Literal["remove", "cleanup", "replace"] = "remove",
    ) -> None:
        """Remove the device registration (step 98). Raises ``AppAuthFailure`` on any failure.

        The caller must hold a valid access token (``refresh_access_token``
        first). Failures are logged at DEBUG only (event opts out of WARNING).
        """
        self.trace.register_secret(reg.access_token)
        response = await self._api_post(
            "amazon_deregister", 98, "deregister", f"{API_BASE_URL}/auth/deregister",
            json_body={"deregister_all_existing_accounts": False},
            headers_extra={"x-amz-access-token": reg.access_token},
            fail_fields={"purpose": purpose},
        )
        self.trace.http("amazon_deregister", response.record, purpose=purpose)

    # -- probe steps (Phase 0, design "Ablauf des Versuchs") --------------

    async def fetch_orders(
        self, cookies: ShopCookies, store: str, *, path: str = ORDER_HISTORY,
    ) -> tuple[str, bool]:
        """Step 95 (or probe step 96 with the alternative URL): one GET of the order page.

        Applies ``cookies`` as a ``Cookie`` header (no cookie jar write), so
        several variants/URLs can be probed independently without mutating
        shared session state. Returns the HTML and whether it is the
        authenticated order page (``js-yo-main-content``, Property/OP-1).
        ``path`` must start with ``/``.
        """
        event, step = ("amazon_orders_fetch", 95) if path == ORDER_HISTORY else (
            "amazon_probe_orders_alt_url", 96,
        )
        if event == "amazon_probe_orders_alt_url" and not (PROBE_MODE and self.probe):
            raise AppAuthFailure(Reason.UNKNOWN_ERROR, step=step)
        info = self._store_info(store)
        header = _cookie_header({c.name: c.value for c in cookies.matching_cookies(store)})
        headers = self._headers(f"https://{info.host}{path}", None)
        if header:
            headers["Cookie"] = header
        try:
            html, final_url, record = await self._request("GET", f"https://{info.host}{path}", headers=headers)
        except (ClientError, TimeoutError) as err:
            reason = Reason.UNAVAILABLE
            self.trace.failure(event, reason, error_key=reason_key(reason), exc=type(err).__name__)
            raise AppAuthFailure(reason, step=step) from err
        auth_state = detect_auth_state(html, final_url)
        authenticated = auth_state is None
        parcels_ok = True
        parcel_count = 0
        if authenticated:
            try:
                parcel_count = len(parse_orders(html, info.store))
            except Exception:  # noqa: BLE001 - a parser failure must not break the probe
                parcels_ok = False
        self.trace.http(
            event, record, store=info.store,
            auth_state=auth_state or "authenticated", parcels=parcel_count if parcels_ok else 0,
        )
        return html, authenticated and parcels_ok

    async def probe_invalid_token(self, store: str, *, target: Literal["exchange", "refresh"] = "exchange") -> None:
        """Step 97: send a deliberately invalid token, log only status and error codes.

        No secret is involved (the token is a fixed placeholder, never a
        real one), so nothing needs to be registered with the trace. Only
        active in ``PROBE_MODE``/``self.probe``; never raises, because the
        rejection itself is the result (design: "Form der Zurückweisung").
        Bypasses ``_api_post`` (it would raise on the very rejection this
        probe wants to observe) and reads status/error code directly.
        """
        if not (PROBE_MODE and self.probe):
            raise AppAuthFailure(Reason.UNKNOWN_ERROR, step=97)
        info = self._store_info(store)
        placeholder = "Atnr|invalid-probe-token-0000000000000000000000000000"
        if target == "exchange":
            url, form = f"https://{info.host}/ap/exchangetoken/cookies", {
                "app_name": APP_NAME, "app_version": APP_VERSION, "source_token": placeholder,
                "requested_token_type": "auth_cookies", "source_token_type": "refresh_token",
                "domain": info.domain,
            }
        else:
            url, form = f"{API_BASE_URL}/auth/token", {
                "app_name": APP_NAME, "app_version": APP_VERSION, "source_token": placeholder,
                "source_token_type": "refresh_token", "requested_token_type": "access_token",
            }
        if not is_allowed_url(url, [info.store]):
            return
        headers = {
            "Accept": "application/json", "Accept-Language": self.store.language,
            "User-Agent": USER_AGENT, "Content-Type": "application/x-www-form-urlencoded",
        }
        start = _time.monotonic()
        try:
            async with self.http.post(
                url, data=form, headers=headers, timeout=REQUEST_TIMEOUT, allow_redirects=False,
            ) as response:
                status = getattr(response, "status", None)
                status = status if isinstance(status, int) else None
                await response.text()
                try:
                    payload: object | None = await response.json(content_type=None)
                except (ValueError, ClientError):
                    payload = None
        except (ClientError, TimeoutError) as err:
            self.trace.event(
                "amazon_probe_invalid_token", "info", target=target, error_codes=[], exc=type(err).__name__,
            )
            return
        code = _error_code(payload)
        record = HttpRecord(
            method="POST", url=url, status=status, duration=_time.monotonic() - start,
        )
        self.trace.http(
            "amazon_probe_invalid_token", record,
            target=target, error_codes=[code] if code else [],
        )

    async def cleanup_registration(self, reg: AppRegistration) -> None:
        """Step P0-10 (98): best-effort deregistration when the probe found no usable page.

        Never raises: any failure of ``deregister`` is swallowed, because a
        failed cleanup must not hide the probe's real result.
        """
        try:
            await self.deregister(reg, purpose="cleanup")
        except AppAuthFailure:
            pass

    # -- API request core (single attempt, no retry) ----------------------

    def _failure(
        self,
        event: str,
        step: int,
        reason: Reason,
        *,
        record: HttpRecord | None = None,
        http_status: int | None = None,
        payload: object | None = None,
        **fields: object,
    ) -> AppAuthFailure:
        """Write the failure line(s) for ``event`` and return the exception to raise."""
        if payload is not None:
            fields["summary"] = summarize_json(payload, self.trace.secrets)
        self.trace.failure(event, reason, error_key=reason_key(reason), record=record, **fields)
        return AppAuthFailure(reason, step=step, http_status=http_status)

    async def _api_post(  # noqa: PLR0913
        self,
        event: str,
        step: int,
        context: str,
        url: str,
        *,
        json_body: dict[str, object] | None = None,
        form: dict[str, str] | None = None,
        headers_extra: dict[str, str] | None = None,
        stores: list[str] | None = None,
        fail_fields: dict[str, object] | None = None,
    ) -> _ApiResponse:
        """POST once, parse JSON and map any failure through ``classify_response``.

        ``allow_redirects=False``: these endpoints answer directly, a 3xx is a
        failure. Nothing is followed, so no credential header or body is ever
        sent to a redirect target (see the per-hop allowlist decision).
        """
        extra = dict(fail_fields or {})
        if not is_allowed_url(url, stores or self._stores):
            raise self._failure(event, step, Reason.UNKNOWN_ERROR, **extra)
        headers = {
            "Accept": "application/json",
            "Accept-Language": self.store.language,
            "User-Agent": USER_AGENT,
        }
        kwargs: dict[str, object] = {"timeout": REQUEST_TIMEOUT, "allow_redirects": False}
        if json_body is not None:
            headers["Content-Type"] = "application/json"
            kwargs["json"] = json_body
        else:
            kwargs["data"] = form
        headers.update(headers_extra or {})
        kwargs["headers"] = headers
        start = _time.monotonic()
        try:
            async with self.http.post(url, **kwargs) as response:
                raw_status = getattr(response, "status", None)
                status = raw_status if isinstance(raw_status, int) else None
                text = await response.text()
                try:
                    payload: object | None = await response.json(content_type=None)
                except (ValueError, ClientError):
                    payload = None
                content_type = getattr(response, "content_type", None) or (
                    "application/json" if isinstance(payload, (dict, list)) else "text/plain"
                )
                resp_headers = getattr(response, "headers", None) or {}
                retry_after = resp_headers.get("Retry-After")
                location = resp_headers.get("Location")
                set_cookies = list(getattr(response, "cookies", {}) or {})
        except (ClientError, TimeoutError) as err:
            raise self._failure(
                event, step, Reason.UNAVAILABLE, exc=type(err).__name__, **extra,
            ) from err
        record = HttpRecord(
            method="POST", url=url, status=status, duration=_time.monotonic() - start,
            size=len((text or "").encode("utf-8", "ignore")), content_type=content_type,
            redirects=(location,) if isinstance(location, str) and location else (),
            set_cookies=tuple(set_cookies),
            json_keys=tuple(payload.keys()) if isinstance(payload, dict) else (),
        )
        reason = classify_response(context, status, content_type, _error_code(payload), None)  # type: ignore[arg-type]
        if status is not None:
            if 300 <= status < 400:
                reason = Reason.REGISTRATION_FAILED if context == "register" else Reason.UNAVAILABLE
            elif retry_after and status >= 400:
                reason = Reason.RATE_LIMITED
        if reason is not None:
            raise self._failure(
                event, step, reason, record=record, http_status=status, payload=payload, **extra,
            )
        return _ApiResponse(
            status=status or 0, content_type=content_type, payload=payload, record=record,
        )

    # -- page dispatch -----------------------------------------------------

    async def _handle_page(  # noqa: PLR0913
        self,
        html: str,
        url: str,
        page: PageClass,
        code_verifier: str,
        serial: str,
        *,
        email: str | None,
        password: str | None,
        totp_secret: str | None,
        pending_hint: PendingMfa | None = None,
        origin_step: int = 20,
        email_sent: bool = False,
        password_sent: bool = False,
    ) -> LoginOutcome:
        """Act on one classified page.

        ``origin_step`` is the step whose request produced this page. Failures
        that are only recognised here (CAPTCHA, error page, unknown page) are
        logged with that step and its event, not with step 20.
        """
        origin_event = _STEP_EVENTS.get(origin_step, "amazon_login_signin_page")
        if page is PageClass.CAPTCHA:
            reason = Reason.CAPTCHA
            self.trace.failure(origin_event, reason, error_key=reason_key(reason))
            raise AppAuthFailure(reason, step=origin_step)
        if page is PageClass.APPROVAL_ALERT:
            pending = PendingMfa(
                kind="approval", post_url=url, referer=url,
                form=dict(pending_hint.form) if pending_hint else {},
                cookies=self._cookies(), code_verifier=code_verifier, serial=serial,
                delivery=pending_hint.delivery if pending_hint else "unknown",
            )
            reason = Reason.APPROVAL_ALERT
            self.trace.failure(
                "amazon_login_approval_required", reason, error_key=reason_key(reason),
                after_step=0, markers="both",
            )
            return LoginOutcome(pending=pending, approval_required=True)
        if page is PageClass.EMAIL_FORM and password_sent:
            # The password was accepted for submission but Amazon asks for the
            # e-mail again: not a wrong password, an unexpected page.
            return self._unknown_page(html, url, step=31)
        if page is PageClass.EMAIL_FORM and email_sent:
            # Page after the e-mail POST. A password input means the password
            # page (the new flow may keep a visible e-mail field there);
            # anything else means the e-mail was not accepted.
            if _error_box_present(html) or not _asks_for(html, _PASSWORD_NAMES):
                return self._reject_credentials("amazon_login_email_submit", 30)
            page = PageClass.PASSWORD_FORM
        if page is PageClass.EMAIL_FORM:
            if email is None:
                return self._unknown_page(html, url, step=30)
            action, form = self._credential_form(html, url, "email", email)
            html2, url2, page2 = await self._submit(
                action, form, "amazon_login_email_submit", step=30, referer=url,
            )
            if page2 in _CREDENTIAL_PAGES and _error_box_present(html2):
                return self._reject_credentials("amazon_login_email_submit", 30)
            return await self._handle_page(
                html2, url2, page2, code_verifier, serial,
                email=email, password=password, totp_secret=totp_secret,
                origin_step=30, email_sent=True,
            )
        if page is PageClass.PASSWORD_FORM:
            if password is None:
                return self._unknown_page(html, url, step=31)
            action, form = self._credential_form(html, url, "password", password)
            html2, url2, page2 = await self._submit(
                action, form, "amazon_login_password_submit", step=31, referer=url,
            )
            if page2 is PageClass.ERROR_MESSAGE or page2 is PageClass.PASSWORD_FORM:
                return self._reject_credentials("amazon_login_password_submit", 31)
            return await self._handle_page(
                html2, url2, page2, code_verifier, serial,
                email=email, password=password, totp_secret=totp_secret,
                origin_step=31, email_sent=email_sent, password_sent=True,
            )
        if page is PageClass.DEVICE_SELECT:
            action, form, kind = self._prepare_device_select(html, url)
            html2, url2, page2 = await self._submit(
                action, form, "amazon_login_device_select", step=40, referer=url,
                extra_fields={"kind": kind},
            )
            return await self._handle_page(
                html2, url2, page2, code_verifier, serial,
                email=email, password=password, totp_secret=totp_secret,
                origin_step=40, email_sent=email_sent, password_sent=password_sent,
            )
        if page in (PageClass.MFA, PageClass.CVF):
            return await self._start_otp(html, url, page, code_verifier, serial, totp_secret)
        if page is PageClass.CODE_REDIRECT and _is_code_url(url, self._stores):
            return self._authcode_outcome(url, code_verifier, serial)
        if page is PageClass.ERROR_MESSAGE:
            return self._reject_credentials(origin_event, origin_step)
        return self._unknown_page(html, url, step=origin_step)

    def _reject_credentials(self, event: str, step: int) -> LoginOutcome:
        reason = Reason.CREDENTIALS_REJECTED
        self.trace.failure(event, reason, error_key=reason_key(reason))
        raise AppAuthFailure(reason, step=step)

    def _unknown_page(self, html: str, url: str, *, step: int) -> LoginOutcome:
        page = classify_login_page(html, url)
        reason = Reason.JS_WALL if page is PageClass.JS_WALL else Reason.UNKNOWN_PAGE
        event = _STEP_EVENTS.get(step, "amazon_login_signin_page")
        self.trace.failure(
            event, reason, error_key=reason_key(reason),
            summary=summarize_html(html, self.trace.secrets),
            **self._form_diag(html, url),
        )
        raise AppAuthFailure(reason, step=step)

    # -- OTP handling --------------------------------------------------

    async def _start_otp(
        self,
        html: str,
        url: str,
        page: PageClass,
        code_verifier: str,
        serial: str,
        totp_secret: str | None,
    ) -> LoginOutcome:
        kind: Literal["mfa", "cvf"] = "mfa" if page is PageClass.MFA else "cvf"
        action, form = self._prepare_otp_form(html, url, kind)
        delivery = _otp_delivery(kind, page)
        pending = PendingMfa(
            kind=kind, post_url=action, referer=url, form=form,
            cookies=self._cookies(), code_verifier=code_verifier, serial=serial,
            delivery=delivery,
        )
        otp_method = "auto_totp" if (kind == "mfa" and totp_secret) else "manual"
        self.trace.event(
            "amazon_login_otp_detect",
            otp_kind=kind, method=otp_method, delivery=delivery,
        )
        if kind == "cvf":
            html2, url2, page2 = await self._submit(
                action, form, "amazon_login_cvf_start", step=43, referer=url,
            )
            if page2 is PageClass.CODE_REDIRECT:
                return self._authcode_outcome(url2, code_verifier, serial)
            action2, form2 = self._prepare_otp_form(html2, url2, "cvf")
            pending = PendingMfa(
                kind="cvf", post_url=action2, referer=url2, form=form2,
                cookies=self._cookies(), code_verifier=code_verifier, serial=serial,
                delivery=delivery,
            )
            return LoginOutcome(pending=pending)
        if kind == "mfa" and totp_secret:
            return await self._auto_totp(pending, totp_secret)
        return LoginOutcome(pending=pending)

    async def _auto_totp(self, pending: PendingMfa, totp_secret: str) -> LoginOutcome:
        """Exactly one neighbour-window retry, then ``OTP_REJECTED`` (Property 15)."""
        now = _time.time()
        code = generate_totp(totp_secret, now)
        outcome = await self.submit_otp(pending, code, window="current")
        if not outcome.rejected:
            return outcome
        retry_pending = outcome.pending or pending
        adjacent = adjacent_window_code(totp_secret, now)
        outcome2 = await self.submit_otp(retry_pending, adjacent, window="adjacent")
        if outcome2.rejected:
            self.last_pending = outcome2.pending or retry_pending
            reason = Reason.OTP_REJECTED
            self.trace.failure(
                "amazon_login_otp_submit", reason, error_key=reason_key(reason),
            )
            raise AppAuthFailure(reason, step=42)
        return outcome2

    def _code_response(
        self, event: str, record: HttpRecord, url: str, code_verifier: str, serial: str,
        **fields: object,
    ) -> LoginOutcome:
        """Response carrying the authorization code: log without the page, never evaluate it."""
        code = _extract_authcode(url)
        if code:
            self.trace.register_secret(code)
        self.trace.http(event, record, page=PageClass.CODE_REDIRECT.value, **fields)
        return self._authcode_outcome(url, code_verifier, serial)

    def _authcode_outcome(self, url: str, code_verifier: str, serial: str) -> LoginOutcome:
        code = _extract_authcode(url)
        self.trace.event(
            "amazon_login_authcode",
            authcode="present" if code else "absent", source="location",
        )
        if not code:
            reason = Reason.UNKNOWN_PAGE
            self.trace.failure(
                "amazon_login_authcode", reason, error_key=reason_key(reason),
            )
            raise AppAuthFailure(reason, step=50)
        self.trace.register_secret(code)
        return LoginOutcome(state=_AuthCode(code=code, code_verifier=code_verifier, serial=serial))

    # -- form helpers ----------------------------------------------------

    def _form_ids(self, html: str) -> list[str]:
        try:
            forms = _FormParser.parse(html)
        except Exception:  # noqa: BLE001 - never break the login on bad markup
            return []
        return [f.id for f in forms if f.id][:10]

    def _credential_form(
        self, html: str, url: str, kind: Literal["email", "password"], value: str,
    ) -> tuple[str, dict[str, str]]:
        """Action URL and fields for the e-mail or the password POST.

        The action is resolved against the URL of the page (a relative action
        such as ``/ax/claim?arb=...`` keeps its query; an empty action posts
        to the page URL like a browser). All hidden and prefilled fields of
        the form are sent. The e-mail step never carries a password input and
        no unchecked checkbox is sent.
        """
        forms = _FormParser.parse(html)
        form = _select_form(forms)
        names = _EMAIL_NAMES if kind == "email" else _PASSWORD_NAMES
        if form is None:
            return url, {kind: value}
        fields = dict(form.fields)
        for name, (input_type, _value) in form.inputs.items():
            if input_type == "checkbox" or (
                kind == "email"
                and (input_type == "password" or name.casefold() in _PASSWORD_NAMES)
            ):
                fields.pop(name, None)
        field_name = next((n for n in form.inputs if n.casefold() in names), kind)
        fields[field_name] = value
        return urljoin(url, form.action or ""), fields

    def _form_diag(self, html: str, url: str) -> dict[str, object]:
        """Structure of the form to submit: path, query keys, field name:type (no values)."""
        try:
            form = _select_form(_FormParser.parse(html))
        except Exception:  # noqa: BLE001 - diagnostics must never break the login
            form = None
        if form is None:
            return {"form_path": "-", "form_query_keys": [], "form_fields": []}
        target = safe_url(urljoin(url, form.action or ""), self.trace.secrets)
        return {
            "form_path": target.path,
            "form_query_keys": list(target.query_keys),
            "form_fields": [f"{name}:{kind}" for name, (kind, _v) in form.inputs.items()],
        }

    def _raise_post_failure(  # noqa: PLR0913
        self,
        event: str,
        step: int,
        html: str,
        final_url: str,
        record: HttpRecord,
        page: PageClass,
        form: Mapping[str, str],
        *,
        extra: dict[str, object] | None = None,
    ) -> None:
        """Log a POST that answered HTTP >= 400 under its own step, then raise."""
        status = record.status
        reason = classify_response(
            "login", status, record.content_type or "", None, page.value,
        )
        if reason is None or (
            reason is Reason.UNAVAILABLE and status is not None and status < 500
        ):
            # A 4xx on our own form POST is a request/page problem, never an outage.
            reason = Reason.UNKNOWN_PAGE
        self.trace.failure(
            event, reason, error_key=reason_key(reason), record=record, page=page.value,
            summary=summarize_html(html, self.trace.secrets),
            req_fields=sorted(form), **self._form_diag(html, final_url), **(extra or {}),
        )
        raise AppAuthFailure(reason, step=step, http_status=status)

    def _prepare_device_select(self, html: str, url: str) -> tuple[str, dict[str, str], str]:
        forms = _FormParser.parse(html)
        form = next((f for f in forms if f.id == "auth-select-device-form"), None)
        if form is None:
            form = next((f for f in forms if "otpDeviceContext" in f.options), None)
        if form is None:
            return url, {}, "unknown"
        options = [o for o in form.options.get("otpDeviceContext", []) if o]
        chosen = options[0] if options else ""
        kind = _device_kind_token(chosen)
        payload = dict(form.fields)
        payload.pop("undefined", None)
        if chosen:
            payload["otpDeviceContext"] = chosen
        return urljoin(url, form.action or ""), payload, kind

    def _prepare_otp_form(
        self, html: str, url: str, kind: Literal["mfa", "cvf"]
    ) -> tuple[str, dict[str, str]]:
        forms = _FormParser.parse(html)
        if kind == "mfa":
            form = next(
                (
                    f for f in forms
                    if "auth-mfa" in f.id.casefold()
                    or any(name.casefold() in {"otpcode", "auth-mfa-otpcode"} for name in f.inputs)
                ),
                None,
            )
            verify_form = _HiddenParser.parse(html)
            if form is not None:
                verify_form.update(form.fields)
            verify_form.pop("undefined", None)
            verify_form["otpCode"] = ""
            verify_form["mfaSubmit"] = "Submit"  # sent by the reference (aioamazondevices)
            verify_form["rememberDevice"] = "false"
            action = form.action if form is not None else ""
            return urljoin(url, action or ""), verify_form
        form = next(
            (f for f in forms if "/ap/cvf" in (f.action or "").casefold()
             or any(name.casefold() == "code" for name in f.inputs)),
            None,
        )
        verify_form = dict(form.fields) if form is not None else {}
        verify_form.pop("undefined", None)
        verify_form["code"] = ""
        verify_form["action"] = "code"
        action = form.action if form is not None else ""
        return urljoin(url, action or ""), verify_form

    def _cookies(self) -> dict[str, str]:
        jar = self.http.cookie_jar.filter_cookies(f"https://{self.store.signin_host}")
        return {name: morsel.value for name, morsel in jar.items()}

    def _headers(self, base: str, referer: str | None) -> dict[str, str]:
        headers = {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Charset": "utf-8",
            "Accept-Language": self.store.language,
            "User-Agent": BROWSER_USER_AGENT,
        }
        if referer:
            headers["Referer"] = referer
        return headers

    # -- HTTP helpers ------------------------------------------------------

    async def _submit(  # noqa: PLR0913
        self,
        url: str,
        form: dict[str, str],
        event: str,
        *,
        step: int,
        referer: str | None,
        cookies: dict[str, str] | None = None,
        extra_fields: dict[str, object] | None = None,
    ) -> tuple[str, str, PageClass]:
        """POST a form, classify the response and write exactly one trace line."""
        if not is_allowed_url(url, self._stores):
            # Never send credentials or codes to a host outside the allowlist.
            reason = Reason.UNKNOWN_PAGE
            self.trace.failure(
                event, reason, error_key=reason_key(reason), req_fields=sorted(form),
                **(extra_fields or {}),
            )
            raise AppAuthFailure(reason, step=step)
        headers = self._headers(url, referer)
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        if cookies:
            headers["Cookie"] = _cookie_header(cookies)
        try:
            html, final_url, record = await self._request("POST", url, headers=headers, data=form)
        except (ClientError, TimeoutError) as err:
            reason = Reason.UNAVAILABLE
            self.trace.failure(
                event, reason, error_key=reason_key(reason), exc=type(err).__name__,
                req_fields=sorted(form),
            )
            raise AppAuthFailure(reason, step=step) from err
        if _is_code_url(final_url, self._stores):
            # Code before status/page/content (live finding alpha.4: maplanding answers 404).
            code = _extract_authcode(final_url)
            if code:
                self.trace.register_secret(code)
            self.trace.http(
                event, record, page=PageClass.CODE_REDIRECT.value, **(extra_fields or {}),
            )
            return html, final_url, PageClass.CODE_REDIRECT
        page = classify_login_page(html, final_url)
        if record.status is not None and record.status >= 400:
            self._raise_post_failure(
                event, step, html, final_url, record, page, form, extra=extra_fields,
            )
        self.trace.http(
            event, record, page=page.value, **(extra_fields or {}),
            **self._form_diag(html, final_url),
        )
        return html, final_url, page

    async def _request(
        self, method: str, url: str, *, headers: dict[str, str], data: dict[str, str] | None = None,
    ) -> tuple[str, str, HttpRecord]:
        """Send one request (GET or POST) and return html, final URL and a log record.

        The underlying ``aiohttp.ClientSession`` (and the test double
        ``FakeHttp``) already follows HTTP redirects itself and exposes only
        the final ``response.url``; this is the same model ``auth.py`` uses.
        The final URL is checked against the host allowlist (at most
        ``MAX_REDIRECTS`` is aiohttp's own redirect budget, configured on the
        session). The code-bearing target (``/ap/maplanding``) is never
        fetched as a separate step: the caller reads the authorization code
        straight from ``response.url`` once it classifies as a redirect with
        the code parameter (design "Weiterleitungen").
        """
        start = _time.monotonic()
        caller = self.http.get if method == "GET" else self.http.post
        kwargs: dict[str, object] = {
            "headers": headers, "timeout": REQUEST_TIMEOUT, "max_redirects": MAX_REDIRECTS,
        }
        if method != "GET":
            kwargs["data"] = data
        async with caller(url, **kwargs) as response:
            status = getattr(response, "status", None)
            final_url = str(getattr(response, "url", url) or url)
            # The authorization code may sit in the final URL or in any URL of
            # the redirect chain; it wins over status, page class and content.
            code_url = next(
                (
                    candidate
                    for candidate in (
                        *(str(getattr(h, "url", "") or "") for h in getattr(response, "history", ()) or ()),
                        final_url,
                    )
                    if candidate and _is_code_url(candidate, self._stores)
                ),
                None,
            )
            if code_url is not None:
                final_url = code_url
            elif not is_allowed_url(final_url, self._stores):
                final_url = url
            content_type = getattr(response, "content_type", None) or "text/html"
            set_cookie_names = list(getattr(response, "cookies", {}) or {})
            html = await response.text()
            json_keys: tuple[str, ...] = ()
            if "json" in content_type.lower():
                try:
                    payload = await response.json(content_type=None)
                    if isinstance(payload, dict):
                        json_keys = tuple(payload.keys())
                except Exception:  # noqa: BLE001 - diagnostics only, never breaks the flow
                    json_keys = ()
            record = HttpRecord(
                method=method, url=final_url, status=status,
                duration=_time.monotonic() - start, size=len(html.encode("utf-8", "ignore")),
                content_type=content_type, redirects=(),
                set_cookies=tuple(set_cookie_names), json_keys=json_keys,
            )
            return html, final_url, record


@dataclass(frozen=True, slots=True)
class _AuthCode:
    """Authorization code read from the redirect target (never logged)."""

    code: str
    code_verifier: str
    serial: str


@dataclass(frozen=True, slots=True)
class ProbeCombination:
    """One tried (cookie variant, order URL) pair of the Phase-0 probe (P0-7/P0-8)."""

    variant: str  # "A", "B" or "C"
    path: str
    ok: bool
    #: Cookies of this combination (kept for the entry when it is the winner).
    cookies: object | None = field(default=None, compare=False, repr=False)


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """Outcome of ``run_probe`` for one shop: whether any combination worked.

    ``winner`` is the first working combination (design: "Abbruch- und
    Weiter-Kriterien", OP-1 row). ``combinations`` lists every attempt made,
    in order, for the manual evaluation at checkpoint 7.
    """

    store: str
    combinations: tuple[ProbeCombination, ...]

    @property
    def winner(self) -> ProbeCombination | None:
        return next((c for c in self.combinations if c.ok), None)

    @property
    def ok(self) -> bool:
        return self.winner is not None


async def run_probe(
    client: AppAuthClient,
    reg_response: object,
    reg: AppRegistration,
    stores: list[str],
) -> dict[str, ProbeResult]:
    """Run the Phase-0 probe steps P0-7 to P0-10 for every configured shop.

    Tries, per shop, cookie-exchange variant A (R18), B (R19, step 91) and C
    (cookies already in the register response, step 92, R16/R20), each
    against both the regular order URL and the alternative one (step 96).
    Only active in ``PROBE_MODE``/``client.probe``; callers outside the
    probe keep using ``exchange_cookies``/``fetch_orders`` directly (those
    two steps -- 90 and 95 -- stay in the final release, see design
    "Form. Ein Vorab-Release").

    Returns one ``ProbeResult`` per shop. Never raises for a failed
    combination (it is simply recorded as ``ok=False``); only step 97
    (invalid-token probe) and step 98 (cleanup) are also executed here, as
    required by the "Ablauf des Versuchs" table.
    """
    if not (PROBE_MODE and client.probe):
        raise AppAuthFailure(Reason.UNKNOWN_ERROR, step=0)
    results: dict[str, ProbeResult] = {}
    any_ok = False
    for store in stores:
        combos: list[ProbeCombination] = []
        cookie_sets: list[tuple[str, object]] = []
        try:
            cookie_sets.append(("A", await client.exchange_cookies(reg, store, variant="A")))
        except AppAuthFailure:
            pass
        try:
            cookie_sets.append(("B", await client.probe_exchange_cookies_variant_b(reg, store)))
        except AppAuthFailure:
            pass
        try:
            cookie_sets.append(("C", client.probe_cookies_from_register_response(reg_response, store)))
        except AppAuthFailure:
            pass
        for variant, cookies in cookie_sets:
            for path in (ORDER_HISTORY, PROBE_ORDER_HISTORY_URL):
                try:
                    _html, ok = await client.fetch_orders(cookies, store, path=path)
                except AppAuthFailure:
                    ok = False
                combos.append(ProbeCombination(variant=variant, path=path, ok=ok, cookies=cookies))
                if ok:
                    any_ok = True
        results[store] = ProbeResult(store=store, combinations=tuple(combos))
    try:
        await client.probe_invalid_token(store=stores[0] if stores else DEFAULT_STORE, target="exchange")
    except AppAuthFailure:
        pass
    if not any_ok:
        # Design "Ablauf des Versuchs" P0-10: no entry is created, so the
        # fresh device registration is removed again (best effort).
        await client.cleanup_registration(reg)
    return results


def reason_key(reason: Reason) -> str:
    return ERROR_KEYS[reason]
