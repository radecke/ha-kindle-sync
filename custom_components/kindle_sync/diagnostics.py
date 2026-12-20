"""Diagnostics for Kindle Sync (tokens and identifiers redacted)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import KindleSyncConfigEntry
from .const import (
    CONF_ADP_TOKEN,
    CONF_CUSTOMER_ID,
    CONF_DEVICE_PRIVATE_KEY,
    CONF_DEVICE_SERIAL,
    CONF_REFRESH_TOKEN,
)

TO_REDACT = {
    CONF_ADP_TOKEN,
    CONF_CUSTOMER_ID,
    CONF_DEVICE_PRIVATE_KEY,
    CONF_DEVICE_SERIAL,
    CONF_REFRESH_TOKEN,
    "access_token",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: KindleSyncConfigEntry
) -> dict[str, Any]:
    """Entry data and stored token state, secrets redacted."""
    stored = await entry.runtime_data.store.async_load() or {}
    return {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "token_store": async_redact_data(dict(stored), TO_REDACT),
    }
