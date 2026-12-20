"""Config flow for Paket-Zentrale."""

from __future__ import annotations

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback

from .const import (
    CONF_ACCOUNT_NAME,
    CONF_DHL_CLIENT_ID,
    CONF_DHL_CLIENT_SECRET,
    CONF_DHL_CODE_VERIFIER,
    CONF_DHL_LETTERS,
    CONF_DHL_LOGIN_CODE,
    CONF_AMAZON_STORES,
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


class PaketZentraleConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Set up one provider account."""

    VERSION = 1

    def __init__(self) -> None:
        self._provider: str | None = None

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
        return await self.async_step_credentials()

    async def async_step_credentials(self, user_input=None):
        if user_input is None:
            if self._provider == "dhl":
                schema = vol.Schema(
                    {
                        vol.Optional(CONF_DHL_LOGIN_CODE, default=""): vol.All(str, vol.Length(max=4096)),
                        vol.Optional(CONF_DHL_CLIENT_ID, default=""): vol.All(str, vol.Length(max=256)),
                        vol.Optional(CONF_DHL_CLIENT_SECRET, default=""): vol.All(str, vol.Length(max=512)),
                        vol.Optional(CONF_DHL_CODE_VERIFIER, default=""): vol.All(str, vol.Length(max=256)),
                        vol.Optional(CONF_USERNAME, default=""): str,
                        vol.Optional(CONF_PASSWORD, default=""): vol.All(str, vol.Length(max=512)),
                        vol.Optional(CONF_TOKEN, default=""): vol.All(str, vol.Length(max=8192)),
                        vol.Required(CONF_DHL_LETTERS, default=True): bool,
                    }
                )
            elif self._provider == "amazon":
                schema = vol.Schema({
                    vol.Optional(CONF_USERNAME, default=""): str,
                    vol.Optional(CONF_PASSWORD, default=""): vol.All(str, vol.Length(max=512)),
                    vol.Optional(CONF_TOKEN, default=""): vol.All(str, vol.Length(max=32768)),
                    vol.Optional(CONF_AMAZON_STORES, default="amazon.de"): vol.All(str, vol.Length(max=256)),
                })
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
                description_placeholders={"provider": PROVIDER_LABELS[self._provider]},
            )
        unique_id = f"{self._provider}:{self._account_name.strip().casefold()}"
        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=f"{PROVIDER_LABELS[self._provider]} – {self._account_name}",
            data={
                CONF_ACCOUNT_NAME: self._account_name,
                CONF_PROVIDER: self._provider,
                **user_input,
            },
            options={
                "poll_interval": DEFAULT_POLL_INTERVAL,
                "archive_days": DEFAULT_ARCHIVE_DAYS,
            },
        )

    async def async_step_reauth(self, user_input=None):
        entry_id = self.context.get("entry_id")
        self._reauth_entry = self.hass.config_entries.async_get_entry(entry_id)
        if self._reauth_entry is None:
            return self.async_abort(reason="reauth_failed")
        self._provider = self._reauth_entry.data.get(CONF_PROVIDER)
        return await self.async_step_reauth_confirm(user_input)

    async def async_step_reauth_confirm(self, user_input=None):
        if user_input is None:
            return self.async_show_form(
                step_id="reauth_confirm",
                data_schema=vol.Schema(
                    ({
                        vol.Optional(CONF_DHL_LOGIN_CODE, default=""): vol.All(str, vol.Length(max=4096)),
                        vol.Optional(CONF_TOKEN, default=""): vol.All(str, vol.Length(max=32768)),
                    } if self._provider == "dhl" else {
                        vol.Optional(CONF_USERNAME, default=""): str,
                        vol.Optional(CONF_PASSWORD, default=""): vol.All(str, vol.Length(max=512)),
                        vol.Optional(CONF_TOKEN, default=""): vol.All(str, vol.Length(max=32768)),
                        vol.Optional(CONF_AMAZON_STORES, default="amazon.de"): vol.All(str, vol.Length(max=256)),
                    })
                ),
                description_placeholders={"provider": PROVIDER_LABELS[self._provider]},
            )
        data = dict(self._reauth_entry.data)
        for key in (CONF_DHL_LOGIN_CODE, CONF_USERNAME, CONF_PASSWORD, CONF_TOKEN, CONF_AMAZON_STORES):
            if user_input.get(key):
                data[key] = user_input[key]
        self.hass.config_entries.async_update_entry(self._reauth_entry, data=data)
        return self.async_abort(reason="reauth_successful")

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return PaketZentraleOptionsFlow(config_entry)


class PaketZentraleOptionsFlow(config_entries.OptionsFlow):
    """Edit polling and retention settings."""

    def __init__(self, config_entry) -> None:
        self.config_entry = config_entry

    async def async_step_init(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        "poll_interval",
                        default=self.config_entry.options.get("poll_interval", DEFAULT_POLL_INTERVAL),
                    ): vol.All(vol.Coerce(int), vol.Range(min=5, max=1440)),
                    vol.Required(
                        "archive_days",
                        default=self.config_entry.options.get("archive_days", DEFAULT_ARCHIVE_DAYS),
                    ): vol.All(vol.Coerce(int), vol.Range(min=0, max=3650)),
                }
            ),
        )
