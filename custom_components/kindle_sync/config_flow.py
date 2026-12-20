"""Config flow for Kindle Sync for Music Assistant."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .amazon import (
    AmazonAuthError,
    AmazonConnectionError,
    PkceContext,
    Registration,
    async_register,
    build_signin_url,
    parse_authorization_code,
)
from .const import (
    CONF_ADP_TOKEN,
    CONF_CUSTOMER_ID,
    CONF_DEVICE_PRIVATE_KEY,
    CONF_DEVICE_SERIAL,
    CONF_MARKETPLACE,
    CONF_REDIRECT_URL,
    CONF_REFRESH_TOKEN,
    COUNTRY_MARKETPLACE,
    DOMAIN,
    MARKETPLACES,
    STORAGE_VERSION,
)

_LOGGER = logging.getLogger(__name__)


def _entry_data(registration: Registration, marketplace: str) -> dict[str, Any]:
    return {
        CONF_MARKETPLACE: marketplace,
        CONF_CUSTOMER_ID: registration.customer_id,
        CONF_ADP_TOKEN: registration.adp_token,
        CONF_DEVICE_PRIVATE_KEY: registration.device_private_key,
        CONF_REFRESH_TOKEN: registration.refresh_token,
        CONF_DEVICE_SERIAL: registration.device_serial,
    }


class KindleSyncConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the Amazon sign-in (PKCE) and registration of the device."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize; the PKCE verifier lives only in this flow."""
        self._pkce: PkceContext | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the Amazon marketplace."""
        if user_input is not None:
            # Option keys cannot contain dots (translation keys): co_uk -> co.uk
            self._pkce = PkceContext.create(
                user_input[CONF_MARKETPLACE].replace("_", ".")
            )
            return await self.async_step_auth()
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_MARKETPLACE,
                        default=COUNTRY_MARKETPLACE.get(
                            self.hass.config.country or "", "com"
                        ).replace(".", "_"),
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=[m.replace(".", "_") for m in MARKETPLACES],
                            mode=SelectSelectorMode.DROPDOWN,
                            translation_key="marketplace",
                        )
                    )
                }
            ),
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start reauthentication in the marketplace of the entry."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Explain the reauthentication, then show the sign-in link."""
        if user_input is not None:
            self._pkce = PkceContext.create(
                self._get_reauth_entry().data[CONF_MARKETPLACE]
            )
            return await self.async_step_auth()
        return self.async_show_form(step_id="reauth_confirm")

    async def async_step_auth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the sign-in link and register with the pasted redirect URL."""
        assert self._pkce is not None
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                code = parse_authorization_code(user_input[CONF_REDIRECT_URL])
            except ValueError:
                errors["base"] = "invalid_url"
            else:
                try:
                    registration = await async_register(
                        async_get_clientsession(self.hass),
                        self._pkce,
                        code,
                        now=dt_util.utcnow().timestamp(),
                    )
                except AmazonAuthError:
                    errors["base"] = "registration_failed"
                except AmazonConnectionError:
                    errors["base"] = "cannot_connect"
                else:
                    return await self._async_finish(registration)
        return self.async_show_form(
            step_id="auth",
            data_schema=vol.Schema({vol.Required(CONF_REDIRECT_URL): str}),
            description_placeholders={"signin_url": build_signin_url(self._pkce)},
            errors=errors,
        )

    async def _async_finish(self, registration: Registration) -> ConfigFlowResult:
        assert self._pkce is not None
        marketplace = self._pkce.marketplace
        await self.async_set_unique_id(registration.customer_id)
        data = _entry_data(registration, marketplace)
        if self.source == "reauth":
            entry = self._get_reauth_entry()
            self._abort_if_unique_id_mismatch(reason="wrong_account")
            # Drop tokens refreshed with the old device identity.
            await Store(
                self.hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
            ).async_remove()
            return self.async_update_reload_and_abort(entry, data_updates=data)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=registration.customer_name or f"Amazon ({marketplace})",
            data=data,
        )
