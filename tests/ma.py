"""Test harness: a fake Music Assistant integration and MA player states."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

from music_assistant_models.media_items import ProviderMapping
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

BOOK_URI = "library://audiobook/12"
BOOK_ASIN = "B0TESTBK01"
BOOK2_URI = "library://audiobook/34"
BOOK2_ASIN = "B0123456789"
TRACK_URI = "library://track/7"


def audiobook(
    asin: str | None, name: str, *, domain: str = "audible"
) -> SimpleNamespace:
    """An MA item with real ``ProviderMapping`` objects (shape checked in contract tests)."""
    mappings = (
        set()
        if asin is None
        else {
            ProviderMapping(
                item_id=asin, provider_domain=domain, provider_instance=f"{domain}--x"
            )
        }
    )
    return SimpleNamespace(name=name, provider_mappings=mappings)


class FakeMA:
    """Stands in for the HA ``music_assistant`` config entry with its client."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.items: dict[str, Any] = {
            BOOK_URI: audiobook(BOOK_ASIN, "Book One"),
            BOOK2_URI: audiobook(BOOK2_ASIN, "Book Two"),
        }
        self.lookup = AsyncMock(side_effect=self._lookup)
        self.mass = SimpleNamespace(music=SimpleNamespace(get_item_by_uri=self.lookup))
        self.entry = MockConfigEntry(domain="music_assistant", title="MA")
        self._added = False

    def add_entry(self) -> None:
        """Add the MA config entry (state stays NOT_LOADED)."""
        if not self._added:
            self.entry.add_to_hass(self.hass)
            self._added = True

    async def _lookup(self, uri: str) -> Any:
        return self.items[uri]

    def load(self) -> None:
        """Make Music Assistant look loaded."""
        self.add_entry()
        self.entry.runtime_data = SimpleNamespace(mass=self.mass)
        self.entry.mock_state(self.hass, ConfigEntryState.LOADED)

    def add_player(self, name: str) -> str:
        """Register a media_player entity of the music_assistant platform."""
        self.add_entry()
        reg = er.async_get(self.hass).async_get_or_create(
            "media_player",
            "music_assistant",
            f"uid_{name}",
            config_entry=self.entry,
            suggested_object_id=name,
        )
        return reg.entity_id


def set_player(
    hass: HomeAssistant,
    entity_id: str,
    state: str,
    *,
    uri: str | None = BOOK_URI,
    position: float | None = 100.0,
    queue: str | None = "queue_1",
    duration: float = 36000.0,
    updated: datetime | None = None,
) -> None:
    """Write an MA player state like the real integration (attributes as live)."""
    attrs: dict[str, Any] = {
        "app_id": "music_assistant",
        "media_content_id": uri,
        "media_duration": duration,
        "active_queue": queue,
    }
    if position is not None:
        attrs["media_position"] = position
        attrs["media_position_updated_at"] = updated or dt_util.utcnow()
    hass.states.async_set(entity_id, state, attrs)
