"""Config flow for carelink integration."""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import selector

from .api import CarelinkClient
from .nightscout_uploader import NightscoutUploader
from .const import (
    CONF_FALLBACK_HIGH_LIMIT_ENTITY,
    CONF_FALLBACK_HIGH_SNOOZE_ENTITY,
    CONF_FALLBACK_HIGH_SNOOZE_MINUTES,
    CONF_FALLBACK_LOW_LIMIT_ENTITY,
    CONF_FALLBACK_LOW_SNOOZE_ENTITY,
    CONF_FALLBACK_LOW_SNOOZE_MINUTES,
    CONF_FALLBACK_SIMULATE_ENTITY,
    CONF_FALLBACK_STALE_MINUTES,
    CONF_PHONE_ACTIVE_NOTIFICATIONS_ENTITY,
    CONF_PHONE_HYBRID_MODE,
    CONF_PHONE_NOTIFICATION_ENTITY,
    DEFAULT_FALLBACK_STALE_MINUTES,
    DOMAIN,
    FALLBACK_LIMIT_ENTITY_DOMAINS,
    FALLBACK_SNOOZE_ENTITY_DOMAINS,
    MAX_FALLBACK_HIGH_SNOOZE_MINUTES,
    MAX_FALLBACK_LOW_SNOOZE_MINUTES,
    MAX_FALLBACK_STALE_MINUTES,
    MIN_FALLBACK_HIGH_SNOOZE_MINUTES,
    MIN_FALLBACK_LOW_SNOOZE_MINUTES,
    MIN_FALLBACK_STALE_MINUTES,
    SCAN_INTERVAL,
)
from .phone_fallback import FallbackSettings, clean_fallback_options, fallback_settings

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Optional("cl_token"): str,
        vol.Optional("cl_refresh_token"): str,
        vol.Optional("cl_client_id"): str,
        vol.Optional("cl_client_secret"): str,
        vol.Optional("cl_mag_identifier"): str,
        vol.Optional("patientId"): str,
        vol.Optional("nightscout_url"): str,
        vol.Optional("nightscout_api"): str,
        vol.Required(SCAN_INTERVAL, default=60): vol.All(vol.Coerce(int), vol.Range(min=30, max=300)),
    }
)


def build_fallback_schema(current: FallbackSettings | None = None) -> vol.Schema:
    """Schema for the optional phone-notification fallback settings.

    Validators stay limited to types, voluptuous helpers, and Home Assistant
    selectors. Home Assistant cannot serialize a custom function into the
    options form.
    """
    current = current or fallback_settings({}, {})
    return vol.Schema(
        {
            vol.Optional(
                CONF_PHONE_NOTIFICATION_ENTITY,
                default=current.phone_notification_entity,
            ): str,
            vol.Optional(
                CONF_PHONE_ACTIVE_NOTIFICATIONS_ENTITY,
                default=current.phone_active_notifications_entity,
            ): str,
            vol.Optional(
                CONF_FALLBACK_STALE_MINUTES,
                default=current.stale_minutes or DEFAULT_FALLBACK_STALE_MINUTES,
            ): vol.All(
                vol.Coerce(int),
                vol.Range(min=MIN_FALLBACK_STALE_MINUTES, max=MAX_FALLBACK_STALE_MINUTES),
            ),
            vol.Optional(
                CONF_FALLBACK_HIGH_LIMIT_ENTITY,
                default=current.high_limit_entity,
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(
                    domain=list(FALLBACK_LIMIT_ENTITY_DOMAINS)
                )
            ),
            vol.Optional(
                CONF_FALLBACK_LOW_LIMIT_ENTITY,
                default=current.low_limit_entity,
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(
                    domain=list(FALLBACK_LIMIT_ENTITY_DOMAINS)
                )
            ),
            vol.Optional(
                CONF_FALLBACK_SIMULATE_ENTITY,
                default=current.simulate_entity,
            ): str,
            vol.Optional(
                CONF_FALLBACK_HIGH_SNOOZE_ENTITY,
                default=current.high_snooze_entity,
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(
                    domain=list(FALLBACK_SNOOZE_ENTITY_DOMAINS)
                )
            ),
            vol.Optional(
                CONF_FALLBACK_LOW_SNOOZE_ENTITY,
                default=current.low_snooze_entity,
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(
                    domain=list(FALLBACK_SNOOZE_ENTITY_DOMAINS)
                )
            ),
            vol.Optional(
                CONF_FALLBACK_HIGH_SNOOZE_MINUTES,
                default=current.high_snooze_minutes,
            ): vol.All(
                vol.Coerce(int),
                vol.Range(
                    min=MIN_FALLBACK_HIGH_SNOOZE_MINUTES,
                    max=MAX_FALLBACK_HIGH_SNOOZE_MINUTES,
                ),
            ),
            vol.Optional(
                CONF_FALLBACK_LOW_SNOOZE_MINUTES,
                default=current.low_snooze_minutes,
            ): vol.All(
                vol.Coerce(int),
                vol.Range(
                    min=MIN_FALLBACK_LOW_SNOOZE_MINUTES,
                    max=MAX_FALLBACK_LOW_SNOOZE_MINUTES,
                ),
            ),
            vol.Optional(
                CONF_PHONE_HYBRID_MODE,
                default=current.phone_hybrid_mode,
            ): bool,
        }
    )


async def validate_input(hass: HomeAssistant, data: dict[str, Any]) -> dict[str, Any]:
    """Validate the user input allows us to connect.

    Data has the keys from STEP_USER_DATA_SCHEMA with values provided by the user.
    """

    client = CarelinkClient(
        data.setdefault("cl_refresh_token", None),
        data.setdefault("cl_token", None),
        data.setdefault("cl_client_id", None),
        data.setdefault("cl_client_secret", None),
        data.setdefault("cl_mag_identifier", None),
        data.setdefault("patientId", None)
    )

    if not await client.login():
        raise InvalidAuth

    nightscout_url = data.setdefault("nightscout_url", None)
    nightscout_api = data.setdefault("nightscout_api", None)
    if nightscout_api and nightscout_url:
        uploader = NightscoutUploader(
            nightscout_url, nightscout_api
        )
        if not await uploader.reachServer():
            raise ConnectionError

    return {"title": "Carelink"}


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for carelink."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        self._setup_data: dict[str, Any] = {}

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        """Return the options flow.

        The config entry is available later as the read-only OptionsFlow.config_entry
        property. It must not be assigned here.
        """
        return CarelinkOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle the initial step."""
        if user_input is None:
            return self.async_show_form(
                step_id="user", data_schema=STEP_USER_DATA_SCHEMA
            )

        errors = {}

        try:
            await validate_input(self.hass, user_input)
        except CannotConnect:
            errors["base"] = "cannot_connect"
        except InvalidAuth:
            errors["base"] = "invalid_auth"
        except Exception:  # pylint: disable=broad-except
            _LOGGER.exception("Unexpected exception")
            errors["base"] = "unknown"
        else:
            self._setup_data = user_input
            return await self.async_step_fallback()

        return self.async_show_form(
            step_id="user", data_schema=STEP_USER_DATA_SCHEMA, errors=errors
        )

    async def async_step_fallback(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Optional phone notification fallback. Leave the phone entity empty to skip."""
        if user_input is None:
            return self.async_show_form(
                step_id="fallback",
                data_schema=build_fallback_schema(),
            )

        data = dict(self._setup_data)
        data.update(clean_fallback_options(user_input))
        return self.async_create_entry(title="Carelink", data=data)


class CarelinkOptionsFlow(config_entries.OptionsFlow):
    """Change the optional phone notification fallback without touching credentials."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Manage fallback options."""
        if user_input is not None:
            return self.async_create_entry(
                title="",
                data=clean_fallback_options(user_input),
            )

        entry = self.config_entry
        current = fallback_settings(entry.data, entry.options)
        return self.async_show_form(
            step_id="init",
            data_schema=build_fallback_schema(current),
        )


class CannotConnect(HomeAssistantError):
    """Error to indicate we cannot connect."""


class InvalidAuth(HomeAssistantError):
    """Error to indicate there is invalid auth."""
