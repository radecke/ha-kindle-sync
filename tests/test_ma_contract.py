"""The Music Assistant access path exists with the same shape at both HA versions."""

from __future__ import annotations

import annotationlib
import dataclasses
import inspect

from music_assistant_client import MusicAssistantClient
from music_assistant_client.music import Music
from music_assistant_models.media_items import ProviderMapping
import pytest

from homeassistant.components.music_assistant.helpers import get_music_assistant_client
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from .ma import FakeMA


def test_client_helper_signature() -> None:
    """``get_music_assistant_client(hass, config_entry_id)`` is a sync function."""
    assert not inspect.iscoroutinefunction(get_music_assistant_client)
    # FORWARDREF: the return type only exists for type checkers.
    signature = inspect.signature(
        get_music_assistant_client, annotation_format=annotationlib.Format.FORWARDREF
    )
    assert list(signature.parameters) == ["hass", "config_entry_id"]


async def test_client_helper_returns_the_client_of_a_loaded_entry(
    hass: HomeAssistant,
) -> None:
    """The helper gives the client; an entry that is not loaded is a validation error."""
    fake = FakeMA(hass)
    fake.load()
    assert get_music_assistant_client(hass, fake.entry.entry_id) is fake.mass
    fake.entry.mock_state(hass, ConfigEntryState.NOT_LOADED)
    with pytest.raises(ServiceValidationError):
        get_music_assistant_client(hass, fake.entry.entry_id)


def test_client_exposes_music_with_get_item_by_uri() -> None:
    """``mass.music.get_item_by_uri(uri)`` exists and takes ``uri`` first."""
    assert isinstance(MusicAssistantClient.music, property)
    method = Music.get_item_by_uri
    assert inspect.iscoroutinefunction(method)
    assert list(inspect.signature(method).parameters)[:2] == ["self", "uri"]


def test_provider_mapping_fields() -> None:
    """Provider mappings carry the provider domain and the item ID (the ASIN)."""
    names = {f.name for f in dataclasses.fields(ProviderMapping)}
    assert {"item_id", "provider_domain"} <= names
