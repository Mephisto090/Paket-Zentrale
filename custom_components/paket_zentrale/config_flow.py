"""Config flow for Paket-Zentrale."""

from __future__ import annotations

import asyncio
import json
import logging

import aiohttp
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback

from .amazon_flow import generate_totp
from .providers.amazon.app_auth import (
    AppAuthClient,
    PendingMfa,
    _AuthCode,
)
from .providers.amazon.app_errors import ERROR_KEYS, AppAuthFailure, Reason
from .providers.amazon.app_models import (
    AUTH_METHOD_APP,
    AUTH_METHOD_BROWSER,
    DEFAULT_STORE,
    AppRegistration,
    AppState,
    ShopCookies,
    build_device_name,
    normalize_stores,
)
from .providers.amazon.auth import AmazonAuth, AmazonSession
from .providers.amazon.diagnostics_log import LoginTrace
from .providers.base import ProviderAuthError, ProviderUnavailable

from .const import (
    CONF_ACCOUNT_NAME,
    CONF_AMAZON_APP,
    CONF_AUTH_METHOD,
    CONF_AMAZON_STORES,
    CONF_AMAZON_TOTP_SECRET,
    CONF_AMAZON_OTP,
    CONF_AMAZON_OTP_NOT_RECEIVED,
    CONF_DHL_CLIENT_ID,
    CONF_DHL_CLIENT_SECRET,
    CONF_DHL_CODE_VERIFIER,
    CONF_DHL_LETTERS,
    CONF_DHL_LOGIN_CODE,
    CONF_DHL_ACCOUNT_TYPE,
    CONF_DEBUG_LOGGING,
    DHL_ACCOUNT_BUSINESS,
    DHL_ACCOUNT_PRIVATE,
    DHL_PRIVATE_CLIENT_ID,
    DHL_PRIVATE_CODE_VERIFIER,
    CONF_PASSWORD,
    CONF_PROVIDER,
    CONF_TOKEN,
    CONF_USERNAME,
    DEFAULT_ARCHIVE_DAYS,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    PROVIDERS,
    PROVIDER_LABELS,
)

_LOGGER = logging.getLogger(__name__)

# Causes for which the credentials form is shown again together with a hint
# on the browser-cookie import (design "Abbildung auf Fehlerschlüssel").
_APP_FALLBACK_KEYS = frozenset(
    ERROR_KEYS[reason]
    for reason in (
        Reason.CAPTCHA,
        Reason.JS_WALL,
        Reason.UNKNOWN_PAGE,
        Reason.REGISTRATION_FAILED,
        Reason.EXCHANGE_INSUFFICIENT,
    )
)
# The browser-import hint is part of the translated error texts of these
# causes (strings.json / translations), so no hard-coded text is appended.
_APP_FALLBACK_HINT = ""
_APP_DELIVERY_TEXT = {
    "totp": "Delivery: authenticator app.",
    "sms": "Delivery: SMS.",
    "voice": "Delivery: voice call.",
    "email": "Delivery: e-mail.",
}


class PaketZentraleConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Set up one provider account."""

    VERSION = 1
    MINOR_VERSION = 2

    def __init__(self) -> None:
        self._provider: str | None = None
        self._dhl_data: dict = {}
        self._dhl_code_verifier: str | None = None
        self._dhl_auth_url: str | None = None
        self._dhl_account_type: str | None = None
        self._app_trace: LoginTrace | None = None
        self._app_pending: PendingMfa | None = None
        self._app_stores: list[str] = [DEFAULT_STORE]
        self._app_device_name = ""
        self._app_entry_data: dict | None = None

    async def async_step_user(self, user_input=None):
        if user_input is None:
            return self.async_show_form(
                step_id="user",
                data_schema=vol.Schema(
                    {
                        vol.Required(CONF_ACCOUNT_NAME): str,
                        vol.Required(CONF_PROVIDER): vol.In(
                            {provider: PROVIDER_LABELS[provider] for provider in PROVIDERS}
                        ),
                    }
                ),
            )
        self._provider = user_input[CONF_PROVIDER]
        self._account_name = user_input[CONF_ACCOUNT_NAME]
        if self._provider == "dhl":
            return await self.async_step_dhl_type()
        return await self.async_step_credentials()

    async def async_step_dhl_type(self, user_input=None):
        """Choose the DHL account type before showing its credentials."""
        if user_input is None:
            return self.async_show_form(
                step_id="dhl_type",
                data_schema=vol.Schema(
                    {
                        vol.Required(CONF_DHL_ACCOUNT_TYPE): vol.In(
                            {
                                DHL_ACCOUNT_PRIVATE: "Private customer (available)",
                            }
                        )
                    }
                ),
            )
        self._dhl_account_type = user_input[CONF_DHL_ACCOUNT_TYPE]
        return await self.async_step_credentials()

    def _provider_description(self) -> str:
        """Return instructions specific to the selected provider."""
        if self._provider == "dhl":
            return (
                "For DHL private customers, follow the browser-login instructions "
                "shown in the next step."
            )
        if self._provider == "amazon":
            return (
                "For Amazon, enter your Amazon e-mail address and password. Leave "
                "“Token or browser code” empty initially. Amazon may require SMS, "
                "e-mail, 2FA, or CAPTCHA confirmation."
            )
        return "Use the credentials of your own provider account."

    def _reauth_description(self) -> str:
        """Return reauthentication instructions specific to the provider."""
        if self._provider == "dhl":
            return (
                "The DHL session has expired. Open the DHL login URL below in a "
                "normal browser, complete the sign-in, and paste the returned "
                "dhllogin:// URL here.\n\n"
                f"DHL login URL:\n{self._dhl_auth_url or ''}"
            )
        if self._provider == "amazon":
            return (
                "The Amazon session has expired. The saved username, password, "
                "marketplace, and authenticator secret are kept automatically. "
                "Leave the fields empty to sign in again with them. Alternatively, "
                "paste a browser session into “Token or browser code” and leave "
                "the password empty. Complete any SMS, e-mail, or approval step; "
                "a CAPTCHA must be solved manually."
            )
        return "The provider session has expired. Enter your credentials again."

    async def async_step_credentials(self, user_input=None):
        if user_input is None:
            if self._provider == "dhl":
                if self._dhl_account_type == DHL_ACCOUNT_BUSINESS:
                    schema = vol.Schema(
                        {
                            vol.Required(CONF_DHL_CLIENT_ID): vol.All(str, vol.Length(max=256)),
                            vol.Required(CONF_DHL_CLIENT_SECRET): vol.All(str, vol.Length(max=512)),
                            vol.Optional(CONF_USERNAME, default=""): str,
                            vol.Optional(CONF_PASSWORD, default=""): vol.All(str, vol.Length(max=512)),
                            vol.Optional(CONF_TOKEN, default=""): vol.All(str, vol.Length(max=8192)),
                            vol.Required(CONF_DHL_LETTERS, default=True): bool,
                        }
                    )
                else:
                    schema = vol.Schema(
                        {
                            vol.Optional(CONF_DHL_CLIENT_ID, default=DHL_PRIVATE_CLIENT_ID): vol.All(str, vol.Length(max=256)),
                            vol.Optional(CONF_DHL_CLIENT_SECRET, default=""): vol.All(str, vol.Length(max=512)),
                            vol.Optional(CONF_DHL_CODE_VERIFIER, default=DHL_PRIVATE_CODE_VERIFIER): vol.All(str, vol.Length(max=256)),
                            vol.Optional(CONF_TOKEN, default=""): vol.All(str, vol.Length(max=8192)),
                            vol.Required(CONF_DHL_LETTERS, default=True): bool,
                        }
                    )
            elif self._provider == "amazon":
                schema = vol.Schema(
                    {
                        vol.Optional(CONF_USERNAME, default=""): str,
                        vol.Optional(CONF_PASSWORD, default=""): vol.All(str, vol.Length(max=512)),
                        vol.Optional(CONF_TOKEN, default=""): vol.All(str, vol.Length(max=32768)),
                        vol.Optional(CONF_AMAZON_TOTP_SECRET, default=""): vol.All(str, vol.Length(max=128)),
                        vol.Optional(CONF_AMAZON_STORES, default="amazon.de"): vol.All(str, vol.Length(max=256)),
                    }
                )
            else:
                schema = vol.Schema(
                    {
                        vol.Optional(CONF_USERNAME, default=""): str,
                        vol.Optional(CONF_PASSWORD, default=""): vol.All(str, vol.Length(max=512)),
                        vol.Optional(CONF_TOKEN, default=""): vol.All(str, vol.Length(max=2048)),
                    }
                )
            return self.async_show_form(
                step_id="credentials",
                data_schema=schema,
                description_placeholders={
                    "provider": PROVIDER_LABELS[self._provider],
                    "provider_description": self._provider_description(),
                },
            )

        if self._provider == "dhl":
            self._dhl_data = dict(user_input)
            self._dhl_data[CONF_DHL_ACCOUNT_TYPE] = self._dhl_account_type or DHL_ACCOUNT_PRIVATE
            if self._dhl_data.get(CONF_TOKEN):
                return await self._async_create_entry(self._dhl_data)
            if not self._dhl_data.get(CONF_DHL_CLIENT_ID):
                return self.async_show_form(
                    step_id="credentials",
                    data_schema=vol.Schema({
                        vol.Optional(CONF_DHL_CLIENT_ID, default=""): vol.All(str, vol.Length(max=256)),
                        vol.Optional(CONF_DHL_CLIENT_SECRET, default=""): vol.All(str, vol.Length(max=512)),
                        vol.Optional(CONF_DHL_CODE_VERIFIER, default=DHL_PRIVATE_CODE_VERIFIER): vol.All(str, vol.Length(max=256)),
                        vol.Optional(CONF_TOKEN, default=""): vol.All(str, vol.Length(max=8192)),
                        vol.Required(CONF_DHL_LETTERS, default=True): bool,
                    }),
                    errors={"base": "dhl_client_id_required"},
                    description_placeholders={
                    "provider": PROVIDER_LABELS[self._provider],
                    "provider_description": self._provider_description(),
                },
                )
            from .dhl_flow import build_authorization_url, create_pkce_pair

            verifier = (
                self._dhl_data.get(CONF_DHL_CODE_VERIFIER)
                or (DHL_PRIVATE_CODE_VERIFIER if self._dhl_account_type == DHL_ACCOUNT_PRIVATE else create_pkce_pair()[0])
            )
            self._dhl_code_verifier = verifier
            self._dhl_auth_url = build_authorization_url(
                self._dhl_data[CONF_DHL_CLIENT_ID], verifier
            )
            return await self.async_step_dhl_browser()

        self._amazon_data = dict(user_input)
        return await self._async_amazon_credentials()

    async def async_step_amazon_2fa_confirm(self, user_input=None):
        """Confirm that the user is ready for the Amazon 2FA/login step."""
        if user_input is None:
            return self.async_show_form(
                step_id="amazon_2fa_confirm",
                data_schema=vol.Schema({}),
                description_placeholders={
                    "provider": PROVIDER_LABELS[self._provider],
                    "provider_description": self._provider_description(),
                },
            )
        data = self._reauth_data if hasattr(self, "_reauth_entry") else self._amazon_data
        return await self._async_amazon_login(
            otp=data.get(CONF_AMAZON_OTP),
            reauth=hasattr(self, "_reauth_entry"),
        )

    async def _async_amazon_login(self, otp: str | None = None, reauth: bool = False):
        """Start Amazon login and continue with OTP only when Amazon requests it."""
        data = dict(self._amazon_data if not reauth else self._reauth_data)
        stores = str(data.get(CONF_AMAZON_STORES, "amazon.de")).split(",")
        store = next(
            (
                f"www.{item.strip().lower()}"
                for item in stores
                if item.strip()
            ),
            "www.amazon.de",
        )
        auth = AmazonAuth(
            AmazonSession({}),
            data.get(CONF_USERNAME, ""),
            data.get(CONF_PASSWORD, ""),
            data.get(CONF_AMAZON_TOTP_SECRET),
        )
        pending_otp = getattr(self, "_amazon_pending_otp", None)
        if pending_otp and otp:
            auth.restore_pending_otp(pending_otp)
        try:
            timeout = aiohttp.ClientTimeout(total=60)
            async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as http:
                if pending_otp and otp:
                    session = await auth.async_submit_pending_otp(http, otp)
                else:
                    session = await auth.async_ensure_session(http, store, otp=otp)
        except ProviderAuthError as err:
            self._amazon_challenge = getattr(auth, "auth_challenge", "Amazon verification")
            pending = auth.pending_otp_data()
            if pending:
                self._amazon_pending_otp = pending
            message = str(err).casefold()
            # With a stored TOTP secret the code is generated automatically;
            # when that fails, show the concrete cause instead of asking the
            # user to type a code manually.
            if auth.totp_secret and auth.auth_stage in {
                "unknown_page",
                "otp_rejected",
            }:
                return self._show_amazon_login_error(
                    data, reauth, self._amazon_error_key(auth, err)
                )
            if (
                auth.auth_stage in {"otp_requested", "otp_rejected"}
                or "otp" in message
                or "2sv" in message
                or "verification" in message
                or "sicherheitscode" in message
            ):
                return self._show_amazon_otp_form(
                    errors={"base": "amazon_otp_required"}
                )
            return self._show_amazon_login_error(
                data, reauth, self._amazon_error_key(auth, err)
            )
        except ProviderUnavailable as err:
            self._amazon_challenge = getattr(auth, "auth_challenge", "Amazon verification")
            return self._show_amazon_login_error(
                data, reauth, self._amazon_error_key(auth, err)
            )
        except (aiohttp.ClientError, TimeoutError):
            return self._show_amazon_login_error(data, reauth, "amazon_unavailable")

        data[CONF_TOKEN] = json.dumps(session.as_dict())
        data.pop(CONF_AMAZON_OTP, None)
        self._amazon_pending_otp = None
        if reauth:
            self.hass.config_entries.async_update_entry(self._reauth_entry, data=data)
            return self.async_abort(reason="reauth_successful")
        return await self._async_create_entry(data)

    @staticmethod
    def _amazon_error_key(auth: AmazonAuth, err: Exception) -> str:
        """Map the secret-free auth stage to a concrete error key."""
        stage = getattr(auth, "auth_stage", "")
        if stage == "captcha_required":
            return "amazon_captcha_required"
        if stage == "unknown_page":
            return "amazon_unknown_page"
        if stage == "otp_rejected":
            return "amazon_otp_rejected"
        if isinstance(err, ProviderUnavailable):
            return "amazon_unavailable"
        return "amazon_credentials_rejected"

    def _show_amazon_login_error(
        self, data: dict, reauth: bool, error_key: str, fallback_hint: str = ""
    ):
        """Show the credentials form again with a concrete error."""
        errors = {"base": error_key}
        if reauth:
            return self._show_amazon_reauth_form(errors=errors, fallback_hint=fallback_hint)
        return self.async_show_form(
            step_id="credentials",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_USERNAME, default=data.get(CONF_USERNAME, "")): str,
                    vol.Optional(CONF_PASSWORD, default=""): vol.All(
                        str, vol.Length(max=512)
                    ),
                    vol.Optional(CONF_TOKEN, default=""): vol.All(
                        str, vol.Length(max=32768)
                    ),
                    vol.Optional(CONF_AMAZON_TOTP_SECRET, default=""): vol.All(
                        str, vol.Length(max=128)
                    ),
                    vol.Optional(
                        CONF_AMAZON_STORES,
                        default=data.get(CONF_AMAZON_STORES, "amazon.de"),
                    ): vol.All(str, vol.Length(max=256)),
                }
            ),
            errors=errors,
            description_placeholders={
                "provider": PROVIDER_LABELS[self._provider],
                "provider_description": self._provider_description() + fallback_hint,
            },
        )

    def _show_amazon_otp_form(self, errors=None):
        """Ask for the one-time password sent by Amazon."""
        return self.async_show_form(
            step_id="amazon_otp",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_AMAZON_OTP, default=""): vol.All(
                        str, vol.Length(max=32)
                    ),
                    vol.Optional(
                        CONF_AMAZON_OTP_NOT_RECEIVED, default=False
                    ): bool,
                }
            ),
            errors=errors or {},
            description_placeholders={
                "provider": PROVIDER_LABELS[self._provider],
                "amazon_challenge": getattr(self, "_amazon_challenge", "Amazon verification"),
                "delivery": getattr(self, "_amazon_delivery_text", ""),
            },
        )

    def _show_amazon_reauth_form(self, errors=None, fallback_hint: str = ""):
        """Show the Amazon reauth form (stored values act as defaults).

        E-mail and shops are prefilled. Password and authenticator secret are
        never echoed into the form; leaving them empty keeps the stored value.
        ``token`` is the optional browser-cookie import.
        """
        stored = getattr(self, "_reauth_data", None) or dict(self._reauth_entry.data)
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_USERNAME, default=str(stored.get(CONF_USERNAME) or "")
                    ): str,
                    vol.Optional(CONF_PASSWORD, default=""): vol.All(
                        str, vol.Length(max=512)
                    ),
                    vol.Optional(CONF_TOKEN, default=""): vol.All(
                        str, vol.Length(max=32768)
                    ),
                    vol.Optional(CONF_AMAZON_TOTP_SECRET, default=""): vol.All(
                        str, vol.Length(max=128)
                    ),
                    vol.Optional(
                        CONF_AMAZON_STORES,
                        default=str(stored.get(CONF_AMAZON_STORES) or "amazon.de"),
                    ): vol.All(str, vol.Length(max=256)),
                }
            ),
            errors=errors or {},
            description_placeholders={
                "provider": PROVIDER_LABELS[self._provider],
                "reauth_description": self._reauth_description() + fallback_hint,
            },
        )

    async def async_step_amazon_otp(self, user_input=None):
        """Continue the pending Amazon login with the received one-time password."""
        if self._app_pending is not None:
            return await self._async_app_otp_step(user_input)
        if user_input is None:
            return self._show_amazon_otp_form()
        if user_input.get(CONF_AMAZON_OTP_NOT_RECEIVED):
            self._amazon_pending_otp = None
            if hasattr(self, "_reauth_entry"):
                return self._show_amazon_reauth_form(
                    errors={"base": "amazon_otp_not_received"}
                )
            return await self.async_step_amazon_2fa_confirm()

        otp = str(user_input.get(CONF_AMAZON_OTP, "")).strip()
        if not otp:
            return self._show_amazon_otp_form(
                errors={"base": "amazon_otp_required"}
            )
        if hasattr(self, "_reauth_entry"):
            self._reauth_data[CONF_AMAZON_OTP] = otp
            return await self._async_amazon_login(otp=otp, reauth=True)
        self._amazon_data[CONF_AMAZON_OTP] = otp
        return await self._async_amazon_login(otp=otp)

    async def async_step_amazon_totp(self, user_input=None):
        """Show the current Amazon OTP for authenticator activation."""
        from .amazon_flow import generate_totp

        secret = self._amazon_data.get(CONF_AMAZON_TOTP_SECRET, "")
        try:
            otp = generate_totp(secret)
        except (ValueError, TypeError):
            return self.async_show_form(
                step_id="amazon_totp",
                data_schema=vol.Schema(
                    {vol.Required(CONF_AMAZON_OTP): vol.All(str, vol.Length(min=6, max=6))}
                ),
                errors={"base": "invalid_amazon_totp_secret"},
                description_placeholders={"amazon_otp": "------"},
            )
        if user_input is None:
            return self.async_show_form(
                step_id="amazon_totp",
                data_schema=vol.Schema(
                    {vol.Required(CONF_AMAZON_OTP, default=otp): vol.All(str, vol.Length(min=6, max=6))}
                ),
                description_placeholders={"amazon_otp": otp},
            )
        return await self.async_step_amazon_2fa_confirm()

    # ------------------------------------------------------------------
    # Amazon app login (Phase 0)
    # ------------------------------------------------------------------

    async def _async_amazon_credentials(self):
        """Route the submitted Amazon credentials (design "Config-Flow")."""
        data = self._amazon_data
        username = str(data.get(CONF_USERNAME, "")).strip()
        password = str(data.get(CONF_PASSWORD, ""))
        secret = str(data.get(CONF_AMAZON_TOTP_SECRET, "")).strip()
        self._app_trace = LoginTrace()
        # (1) An invalid authenticator secret is rejected before any request.
        if secret:
            try:
                generate_totp(secret)
            except (ValueError, TypeError):
                return self._app_show_error("amazon_totp_secret_invalid", 0)
        # (2) Only a token: browser-cookie import.
        if data.get(CONF_TOKEN) and not username and not password:
            return await self._async_create_entry(
                {**data, CONF_AUTH_METHOD: AUTH_METHOD_BROWSER}
            )
        # (3) Otherwise app login. A token next to credentials is ignored.
        if not username or not password:
            return self._app_show_error("amazon_credentials_rejected", 0)
        await self.async_set_unique_id(
            f"{self._provider}:{self._account_name.strip().casefold()}"
        )
        self._abort_if_unique_id_configured()
        self._app_stores = (
            normalize_stores(data.get(CONF_AMAZON_STORES) or DEFAULT_STORE)
            or [DEFAULT_STORE]
        )
        self._app_device_name = build_device_name(
            self._account_name,
            multiple_entries=bool(self._async_current_entries()),
        )
        self._app_pending = None
        return await self._async_app_login("start")

    async def _async_app_login(self, action: str, code: str | None = None):
        """Run one login operation and turn its result into a flow result."""
        data = self._amazon_data
        trace = self._app_trace or LoginTrace()
        self._app_trace = trace
        client: AppAuthClient | None = None
        try:
            timeout = aiohttp.ClientTimeout(total=30, connect=10, sock_read=20)
            async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as http:
                client = AppAuthClient(http, self._app_stores[0], trace)
                secret = str(data.get(CONF_AMAZON_TOTP_SECRET, "")).strip() or None
                if action == "otp" and self._app_pending is not None:
                    outcome = await client.submit_otp(self._app_pending, code or "")
                elif action == "approval" and self._app_pending is not None:
                    outcome = await client.resume_after_approval(self._app_pending)
                    if (
                        outcome.state is None
                        and outcome.pending is None
                        and not outcome.approval_required
                    ):
                        # Session lost: new attempt with the stored credentials.
                        trace = self._app_trace = LoginTrace()
                        client = AppAuthClient(http, self._app_stores[0], trace)
                        outcome = await client.start_login(
                            data.get(CONF_USERNAME, ""),
                            data.get(CONF_PASSWORD, ""),
                            secret,
                            self._app_device_name,
                        )
                else:
                    outcome = await client.start_login(
                        data.get(CONF_USERNAME, ""),
                        data.get(CONF_PASSWORD, ""),
                        secret,
                        self._app_device_name,
                    )
                result = await self._async_app_advance(client, outcome)
        except AppAuthFailure as err:
            pending = client.last_pending if client is not None else None
            if err.reason is Reason.OTP_REJECTED and pending is not None:
                self._app_pending = pending
                return self._app_show_otp(err.error_key, err.step)
            return self._app_show_error(err.error_key, err.step)
        except Exception as err:  # noqa: BLE001 - flow boundary, never leak a traceback
            _LOGGER.warning(
                "Amazon app login failed unexpectedly: %s", type(err).__name__
            )
            return self._app_show_error("amazon_unknown_error", 0)

        kind = result[0]
        if kind == "approval":
            self._app_pending = result[1]
            return self._app_show_approval()
        if kind == "otp":
            self._app_pending = result[1]
            self._amazon_delivery_text = _APP_DELIVERY_TEXT.get(result[1].delivery, "")
            if result[2]:
                return self._app_show_otp("amazon_otp_rejected", 42)
            return self._app_show_otp(None, 41)
        self._app_pending = None
        return await self._async_app_create_entry(result[1])

    async def _async_app_advance(self, client: AppAuthClient, outcome):
        """Classify a login outcome; complete registration and cookie exchange on success."""
        if outcome.approval_required and outcome.pending is not None:
            return ("approval", outcome.pending)
        if outcome.pending is not None:
            return ("otp", outcome.pending, outcome.rejected)
        authcode = outcome.state
        if not isinstance(authcode, _AuthCode):
            raise AppAuthFailure(Reason.UNKNOWN_PAGE, step=20)
        reg = await client.register(
            authcode.code, authcode.code_verifier, authcode.serial, self._app_device_name
        )
        home = self._app_stores[0]
        shops: dict[str, ShopCookies] = {}
        try:
            for store in self._app_stores:
                cookies = await client.exchange_cookies(reg, store)
                _html, ok = await client.fetch_orders(cookies, store)
                if ok:
                    shops[store] = cookies
            if not shops:
                await client.cleanup_registration(reg)
        except Exception:
            await client.cleanup_registration(reg)
            raise
        if not shops:
            raise AppAuthFailure(Reason.EXCHANGE_INSUFFICIENT, step=95)
        return ("entry", AppState(registrations={home: reg}, shops=shops))

    async def _async_app_create_entry(self, state: AppState):
        """Create the entry with ``auth_method = "app"`` and the ``amazon_app`` block."""
        data = {
            key: value
            for key, value in self._amazon_data.items()
            if key not in (CONF_TOKEN, CONF_AMAZON_OTP)
        }
        data[CONF_AUTH_METHOD] = AUTH_METHOD_APP
        data[CONF_AMAZON_APP] = state.to_dict()
        if hasattr(self, "_reauth_entry"):
            return await self._async_app_finish_reauth(state)
        if self._app_trace is not None:
            self._app_trace.event("amazon_entry_created", "ok", stores=len(state.shops))
        # Completion step (Anforderung 10.3): show the device name first; the
        # entry is created when the user confirms.
        self._app_entry_data = data
        return self._app_show_registered()

    def _reauth_old_state(self) -> AppState | None:
        """Stored app registration of the entry being reauthenticated, if any."""
        entry = getattr(self, "_reauth_entry", None)
        if entry is None:
            return None
        return AppState.from_dict(entry.data.get(CONF_AMAZON_APP))

    async def _async_deregister_old(self, old: AppState | None) -> None:
        """Best-effort removal of the replaced registration (never raises)."""
        if old is None or not old.registrations:
            return
        trace = self._app_trace or LoginTrace()
        try:
            async with asyncio.timeout(10):
                timeout = aiohttp.ClientTimeout(total=30, connect=10, sock_read=20)
                async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as http:
                    for store, reg in old.registrations.items():
                        client = AppAuthClient(http, store, trace)
                        try:
                            fresh: AppRegistration = await client.refresh_access_token(reg)
                            await client.deregister(fresh, purpose="replace")
                        except AppAuthFailure:
                            continue
        except Exception:  # noqa: BLE001 - replacing must not depend on the old device
            return

    async def _async_app_finish_reauth(self, state: AppState):
        """Replace the registration of the reauth entry after a full success."""
        entry = self._reauth_entry
        data = dict(self._reauth_data)
        data.pop(CONF_TOKEN, None)
        data.pop(CONF_AMAZON_OTP, None)
        data[CONF_AUTH_METHOD] = AUTH_METHOD_APP
        data[CONF_AMAZON_APP] = state.to_dict()
        await self._async_deregister_old(self._reauth_old_state())
        if self._app_trace is not None:
            self._app_trace.event("amazon_entry_created", "ok", stores=len(state.shops))
        self.hass.config_entries.async_update_entry(entry, data=data)
        return self.async_abort(reason="reauth_successful")

    async def _async_amazon_reauth(self, user_input: dict):
        """Reauth submit: browser import (token only) or a new app login."""
        entry = self._reauth_entry
        merged = dict(entry.data)
        merged.pop(CONF_AMAZON_OTP, None)
        for key in (CONF_USERNAME, CONF_PASSWORD, CONF_AMAZON_STORES):
            if user_input.get(key):
                merged[key] = user_input[key]
        new_secret = str(user_input.get(CONF_AMAZON_TOTP_SECRET, "")).strip()
        if new_secret:
            merged[CONF_AMAZON_TOTP_SECRET] = new_secret
        token = str(user_input.get(CONF_TOKEN, "")).strip()
        self._app_trace = LoginTrace()
        self._app_pending = None
        self._reauth_data = merged

        secret = str(merged.get(CONF_AMAZON_TOTP_SECRET, "")).strip()
        if secret:
            try:
                generate_totp(secret)
            except (ValueError, TypeError):
                return self._app_show_error("amazon_totp_secret_invalid", 0)

        # Token without a newly typed password: browser-cookie import.
        if token and not user_input.get(CONF_PASSWORD):
            data = dict(merged)
            data.pop(CONF_AMAZON_APP, None)
            data[CONF_TOKEN] = token
            data[CONF_AUTH_METHOD] = AUTH_METHOD_BROWSER
            await self._async_deregister_old(self._reauth_old_state())
            self.hass.config_entries.async_update_entry(entry, data=data)
            return self.async_abort(reason="reauth_successful")

        merged.pop(CONF_TOKEN, None)  # the stored/entered token is not used for the app login
        if not str(merged.get(CONF_USERNAME, "")).strip() or not merged.get(CONF_PASSWORD):
            return self._app_show_error("amazon_credentials_rejected", 0)
        self._amazon_data = merged
        self._app_stores = (
            normalize_stores(merged.get(CONF_AMAZON_STORES) or DEFAULT_STORE)
            or [DEFAULT_STORE]
        )
        old = self._reauth_old_state()
        old_name = next(
            (reg.device_name for reg in (old.registrations.values() if old else ()) if reg.device_name),
            "",
        )
        self._app_device_name = old_name or build_device_name(
            self._account_name,
            multiple_entries=len(self._async_current_entries()) > 1,
        )
        return await self._async_app_login("start")

    def _app_show_registered(self):
        return self.async_show_form(
            step_id="amazon_registered",
            data_schema=vol.Schema({}),
            description_placeholders={
                "provider": PROVIDER_LABELS[self._provider],
                "device_name": self._app_device_name,
            },
        )

    async def async_step_amazon_registered(self, user_input=None):
        """Completion step: device name and revoke hint, then create the entry."""
        data = getattr(self, "_app_entry_data", None)
        if data is None:
            return self.async_abort(reason="unknown")
        if user_input is None:
            return self._app_show_registered()
        self._app_entry_data = None
        return await self._async_create_entry(data)

    def _app_log_error_shown(self, error_key: str, step: int) -> None:
        trace = self._app_trace
        if trace is None:
            return
        try:
            trace.event(
                "amazon_error_shown",
                "fail",
                reason=error_key.removeprefix("amazon_"),
                error_key=error_key,
                from_step=max(0, min(int(step), 99)),
            )
        except Exception:  # noqa: BLE001 - logging must never break the flow
            pass

    def _app_show_error(self, error_key: str, step: int):
        """Show the credentials form again with a concrete cause (step 99)."""
        self._app_log_error_shown(error_key, step)
        if error_key == "amazon_approval_required":
            return self._app_show_approval(log=False)
        hint = _APP_FALLBACK_HINT if error_key in _APP_FALLBACK_KEYS else ""
        return self._show_amazon_login_error(
            self._amazon_data,
            hasattr(self, "_reauth_entry"),
            error_key,
            fallback_hint=hint,
        )

    def _app_show_otp(self, error_key: str | None, step: int):
        if error_key:
            self._app_log_error_shown(error_key, step)
        return self._show_amazon_otp_form(
            errors={"base": error_key} if error_key else None
        )

    def _app_show_approval(self, *, log: bool = True):
        """Approval step without an input field (the submit button is "OK")."""
        if log:
            self._app_log_error_shown("amazon_approval_required", 45)
        return self.async_show_form(
            step_id="amazon_approval",
            data_schema=vol.Schema({}),
            errors={"base": "amazon_approval_required"},
            description_placeholders={"provider": PROVIDER_LABELS[self._provider]},
        )

    async def async_step_amazon_approval(self, user_input=None):
        """Wait for the approval in the Amazon app or e-mail, then continue (step 46)."""
        if user_input is None or self._app_pending is None:
            return self._app_show_approval()
        return await self._async_app_login("approval")

    async def _async_app_otp_step(self, user_input):
        if user_input is None:
            return self._show_amazon_otp_form()
        if user_input.get(CONF_AMAZON_OTP_NOT_RECEIVED):
            # Restart with a new correlation id.
            self._app_pending = None
            self._app_trace = LoginTrace()
            return await self._async_app_login("start")
        otp = str(user_input.get(CONF_AMAZON_OTP, "")).strip()
        if not otp:
            return self._show_amazon_otp_form(errors={"base": "amazon_otp_required"})
        return await self._async_app_login("otp", otp)

    async def async_step_dhl_browser(self, user_input=None):
        if user_input is None:
            return self.async_show_form(
                step_id="dhl_browser",
                data_schema=vol.Schema(
                    {vol.Required(CONF_DHL_LOGIN_CODE): vol.All(str, vol.Length(max=4096))}
                ),
                description_placeholders={"dhl_auth_url": self._dhl_auth_url or ""},
            )
        if not str(user_input[CONF_DHL_LOGIN_CODE]).startswith("dhllogin://"):
            return self.async_show_form(
                step_id="dhl_browser",
                data_schema=vol.Schema(
                    {vol.Required(CONF_DHL_LOGIN_CODE): vol.All(str, vol.Length(max=4096))}
                ),
                errors={"base": "invalid_dhl_code"},
                description_placeholders={"dhl_auth_url": self._dhl_auth_url or ""},
            )
        self._dhl_data[CONF_DHL_LOGIN_CODE] = user_input[CONF_DHL_LOGIN_CODE]
        self._dhl_data[CONF_DHL_CODE_VERIFIER] = self._dhl_code_verifier
        if hasattr(self, "_reauth_entry"):
            data = dict(self._reauth_entry.data)
            data.pop(CONF_TOKEN, None)
            data.pop(CONF_DHL_LOGIN_CODE, None)
            data.update(self._dhl_data)
            self.hass.config_entries.async_update_entry(self._reauth_entry, data=data)
            return self.async_abort(reason="reauth_successful")
        return await self._async_create_entry(self._dhl_data)

    async def _async_create_entry(self, credentials: dict):
        unique_id = f"{self._provider}:{self._account_name.strip().casefold()}"
        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=f"{PROVIDER_LABELS[self._provider]} – {self._account_name}",
            data={
                CONF_ACCOUNT_NAME: self._account_name,
                CONF_PROVIDER: self._provider,
                **credentials,
            },
            options={
                "poll_interval": DEFAULT_POLL_INTERVAL,
                "archive_days": DEFAULT_ARCHIVE_DAYS,
                CONF_DEBUG_LOGGING: False,
            },
        )

    async def async_step_reauth(self, user_input=None):
        entry_id = self.context.get("entry_id") or self.context.get("source_entry_id")
        self._reauth_entry = self.hass.config_entries.async_get_entry(entry_id) if entry_id else None
        if self._reauth_entry is None:
            return self.async_abort(reason="reauth_failed")
        self._provider = self._reauth_entry.data.get(CONF_PROVIDER)
        self._account_name = self._reauth_entry.data.get(CONF_ACCOUNT_NAME, "")
        self._dhl_account_type = self._reauth_entry.data.get(
            CONF_DHL_ACCOUNT_TYPE, DHL_ACCOUNT_PRIVATE
        )
        if self._provider == "dhl":
            from .dhl_flow import build_authorization_url, create_pkce_pair

            client_id = self._reauth_entry.data.get(CONF_DHL_CLIENT_ID)
            if not client_id:
                return self.async_abort(reason="reauth_failed")
            self._dhl_data = {CONF_DHL_CLIENT_ID: client_id}
            if self._reauth_entry.data.get(CONF_DHL_CLIENT_SECRET):
                self._dhl_data[CONF_DHL_CLIENT_SECRET] = self._reauth_entry.data[CONF_DHL_CLIENT_SECRET]
            verifier = (
                self._reauth_entry.data.get(CONF_DHL_CODE_VERIFIER)
                or (DHL_PRIVATE_CODE_VERIFIER if self._dhl_account_type == DHL_ACCOUNT_PRIVATE else create_pkce_pair()[0])
            )
            self._dhl_code_verifier = verifier
            self._dhl_auth_url = build_authorization_url(client_id, verifier)
            return await self.async_step_reauth_confirm()
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None):
        if self._provider == "dhl":
            if user_input is None:
                return await self.async_step_dhl_browser()
            return await self.async_step_dhl_browser(user_input)

        if user_input is None:
            self._reauth_data = dict(self._reauth_entry.data)
            return self._show_amazon_reauth_form()

        return await self._async_amazon_reauth(user_input)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return PaketZentraleOptionsFlow(config_entry)


class PaketZentraleOptionsFlow(config_entries.OptionsFlow):
    """Edit polling and retention settings."""

    def __init__(self, config_entry) -> None:
        self._entry = config_entry

    async def async_step_init(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        "poll_interval",
                        default=self._entry.options.get("poll_interval", DEFAULT_POLL_INTERVAL),
                    ): vol.All(vol.Coerce(int), vol.Range(min=5, max=1440)),
                    vol.Required(
                        "archive_days",
                        default=self._entry.options.get("archive_days", DEFAULT_ARCHIVE_DAYS),
                    ): vol.All(vol.Coerce(int), vol.Range(min=0, max=3650)),
                    vol.Required(
                        CONF_DEBUG_LOGGING,
                        default=self._entry.options.get(CONF_DEBUG_LOGGING, False),
                    ): bool,
                }
            ),
        )
