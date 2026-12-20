"""Kindle Sync for Music Assistant."""

from __future__ import annotations

from dataclasses import dataclass
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store

from .client import Credentials, KindleSyncClient, KindleSyncError
from .const import (
    CONF_ADP_TOKEN,
    CONF_DEVICE_PRIVATE_KEY,
    CONF_MARKETPLACE,
    CONF_REFRESH_TOKEN,
    DOMAIN,
    STORAGE_VERSION,
)
from .sync import SyncManager

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.SENSOR]

type KindleSyncConfigEntry = ConfigEntry[KindleSyncData]


@dataclass
class KindleSyncData:
    """Runtime data of a config entry."""

    client: KindleSyncClient
    store: Store
    positions: Store
    sync: SyncManager


def _build(
    hass: HomeAssistant, entry: ConfigEntry, *, reauth: bool = True
) -> KindleSyncData:
    """Create store and client for an entry (also used when removing it)."""
    store: Store = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")
    positions: Store = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}.writes")
    client = KindleSyncClient(
        async_get_clientsession(hass),
        Credentials(
            marketplace=entry.data[CONF_MARKETPLACE],
            adp_token=entry.data[CONF_ADP_TOKEN],
            device_private_key=entry.data[CONF_DEVICE_PRIVATE_KEY],
            refresh_token=entry.data[CONF_REFRESH_TOKEN],
        ),
        store,
        on_auth_failed=(lambda: entry.async_start_reauth(hass)) if reauth else None,
    )
    return KindleSyncData(
        client, store, positions, SyncManager(hass, entry, client, positions)
    )


async def async_setup_entry(hass: HomeAssistant, entry: KindleSyncConfigEntry) -> bool:
    """Set up one Amazon account."""
    data = _build(hass, entry)
    try:
        data.client.validate_key()
    except ValueError as err:
        # A key that cannot be loaded never works: sign in again.
        raise ConfigEntryAuthFailed("The stored device key is not usable") from err
    entry.runtime_data = data
    await data.sync.async_load()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.runtime_data.sync.async_start()
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: KindleSyncConfigEntry
) -> bool:
    """Unload an entry: stop watching, cancel timers, remove the platforms."""
    entry.runtime_data.sync.async_stop()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Deregister the device at Amazon (errors are only logged), drop the store."""
    data = _build(hass, entry, reauth=False)
    try:
        await data.client.async_deregister()
    except KindleSyncError as err:
        _LOGGER.warning("Could not deregister the device at Amazon: %s", err)
    except Exception:
        _LOGGER.warning("Could not deregister the device at Amazon", exc_info=True)
    await data.store.async_remove()
    await data.positions.async_remove()
