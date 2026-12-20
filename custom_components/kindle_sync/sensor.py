"""Diagnostic sensor: time and details of the last sync."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import KindleSyncConfigEntry
from .const import DOMAIN
from .sync import SyncManager, signal_name


async def async_setup_entry(
    hass: HomeAssistant,
    entry: KindleSyncConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the "last sync" sensor."""
    async_add_entities([LastSyncSensor(entry)])


class LastSyncSensor(SensorEntity):
    """Timestamp of the last sync with attributes about it."""

    _attr_has_entity_name = True
    _attr_translation_key = "last_sync"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_should_poll = False

    def __init__(self, entry: KindleSyncConfigEntry) -> None:
        """Initialize."""
        self._sync: SyncManager = entry.runtime_data.sync
        self._entry_id = entry.entry_id
        self._attr_unique_id = f"{entry.entry_id}_last_sync"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_added_to_hass(self) -> None:
        """Follow the sync manager."""
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, signal_name(self._entry_id), self._handle_update
            )
        )

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()

    @property
    def native_value(self):
        """Time of the last sync."""
        record = self._sync.last_sync
        return record.at if record else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Details of the last sync."""
        record = self._sync.last_sync
        if record is None:
            return None
        return {
            "asin": record.asin,
            "title": record.title,
            "position_ms": record.position_ms,
            "direction": record.direction,
        }
