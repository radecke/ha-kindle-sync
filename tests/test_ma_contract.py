"""The Music Assistant access path exists with the same shape at both HA versions."""

from __future__ import annotations

import ast
import dataclasses
import importlib.util
import inspect

from music_assistant_client import MusicAssistantClient
from music_assistant_client.music import Music
from music_assistant_models.media_items import ProviderMapping


def test_entry_runtime_data_has_mass() -> None:
    """``entry.runtime_data.mass`` is the MA client.

    Read from the source: importing the component pulls in packages the test
    environments do not need.
    """
    spec = importlib.util.find_spec("homeassistant.components.music_assistant")
    assert spec is not None and spec.origin is not None
    tree = ast.parse(open(spec.origin, encoding="utf-8").read())
    cls = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.ClassDef) and n.name == "MusicAssistantEntryData"
    )
    fields = {
        n.target.id: ast.unparse(n.annotation)
        for n in cls.body
        if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)
    }
    assert fields["mass"] == "MusicAssistantClient"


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
