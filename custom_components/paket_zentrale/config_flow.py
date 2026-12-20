"""Config flow for Paket-Zentrale."""

from __future__ import annotations

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback

from .const import (
    CONF_ACCOUNT_NAME,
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
            return self.async_show_form(
                step_id="credentials",
                data_schema=vol.Schema(
                    {
                        vol.Optional(CONF_USERNAME, default=""): str,
                        vol.Optional(CONF_PASSWORD, default=""): vol.All(str, vol.Length(max=512)),
                        vol.Optional(CONF_TOKEN, default=""): vol.All(str, vol.Length(max=2048)),
                    }
                ),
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
                CONF_USERNAME: user_input.get(CONF_USERNAME),
                CONF_PASSWORD: user_input.get(CONF_PASSWORD),
                CONF_TOKEN: user_input.get(CONF_TOKEN),
            },
            options={
                "poll_interval": DEFAULT_POLL_INTERVAL,
                "archive_days": DEFAULT_ARCHIVE_DAYS,
            },
        )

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
