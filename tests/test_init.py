"""Setup, reauth trigger, removal (deregister) and diagnostics."""

from __future__ import annotations

import logging
from unittest.mock import patch

from cryptography.exceptions import UnsupportedAlgorithm
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.kindle_sync.client import KindleSyncAuthError
from custom_components.kindle_sync.const import (
    CONF_ADP_TOKEN,
    CONF_CUSTOMER_ID,
    CONF_DEVICE_PRIVATE_KEY,
    CONF_DEVICE_SERIAL,
    CONF_MARKETPLACE,
    CONF_REFRESH_TOKEN,
    DOMAIN,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from .const import ADP_TOKEN, ASIN, DEVICE_KEY_PEM, SIDECAR_GET

TOKEN_URL = "https://api.amazon.de/auth/token"
DEREGISTER_URL = "https://api.amazon.de/auth/deregister"
TOKEN_OK = {"json": {"access_token": "Atna|NEW", "expires_in": 3600}}


async def test_setup_and_unload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """The entry loads without any Amazon traffic and unloads."""
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_401_starts_reauth_flow(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    """A revoked device ends in a reauth flow, not in a log flood."""
    aioclient_mock.get(SIDECAR_GET, status=401)
    await hass.config_entries.async_setup(entry.entry_id)
    client = entry.runtime_data.client
    with pytest.raises(KindleSyncAuthError):
        await client.async_get_last_heard(ASIN)
    with pytest.raises(KindleSyncAuthError):
        await client.async_get_last_heard(ASIN)
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == ["reauth"]
    # Credentials in the entry are untouched by the failure.
    assert entry.data[CONF_ADP_TOKEN] == ADP_TOKEN


async def test_unusable_device_key_starts_reauth_once(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """A key that cannot be loaded fails the setup with a reauth, one log line at setup, nothing per tick."""
    bad = MockConfigEntry(
        domain=DOMAIN,
        title="Test User",
        unique_id="BADKEY",
        data={
            CONF_MARKETPLACE: "de",
            CONF_CUSTOMER_ID: "BADKEY",
            CONF_ADP_TOKEN: ADP_TOKEN,
            CONF_DEVICE_PRIVATE_KEY: "not a pem",
            CONF_REFRESH_TOKEN: "Atnr|REFRESH",
            CONF_DEVICE_SERIAL: "SERIAL",
        },
    )
    bad.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(bad.entry_id)
    await hass.async_block_till_done()
    assert bad.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == ["reauth"]
    assert caplog.text.count("could not authenticate") == 1


@pytest.mark.parametrize("key", [12345, None])
async def test_non_string_device_key_starts_reauth(
    hass: HomeAssistant, key: object
) -> None:
    """A key of the wrong type is an unusable key too, not a setup error."""
    bad = MockConfigEntry(
        domain=DOMAIN,
        title="Test User",
        unique_id="BADKEY2",
        data={
            CONF_MARKETPLACE: "de",
            CONF_CUSTOMER_ID: "BADKEY2",
            CONF_ADP_TOKEN: ADP_TOKEN,
            CONF_DEVICE_PRIVATE_KEY: key,
            CONF_REFRESH_TOKEN: "Atnr|REFRESH",
            CONF_DEVICE_SERIAL: "SERIAL",
        },
    )
    bad.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(bad.entry_id)
    await hass.async_block_till_done()
    assert bad.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == ["reauth"]


async def test_unsupported_key_algorithm_starts_reauth(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    """An exception of the crypto library maps to the auth failure too."""
    with patch(
        "custom_components.kindle_sync.client.load_private_key",
        side_effect=UnsupportedAlgorithm("no"),
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == ["reauth"]


async def test_token_refresh_never_writes_entry_data(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    """Refresh results go to the Store; entry data stays as registered."""
    before = dict(entry.data)
    aioclient_mock.post(TOKEN_URL, json=TOKEN_OK["json"])
    await hass.config_entries.async_setup(entry.entry_id)
    assert await entry.runtime_data.client.async_get_access_token() == "Atna|NEW"
    assert dict(entry.data) == before
    assert (await entry.runtime_data.store.async_load())["access_token"] == "Atna|NEW"


async def test_remove_deregisters_and_drops_store(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    hass_storage: dict,
) -> None:
    """Removing the entry signs the device out at Amazon and deletes the Store."""
    aioclient_mock.post(TOKEN_URL, json=TOKEN_OK["json"])
    aioclient_mock.post(DEREGISTER_URL, json={})
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    deregister = [c for c in aioclient_mock.mock_calls if str(c[1]) == DEREGISTER_URL]
    assert len(deregister) == 1
    assert deregister[0][3]["x-amz-access-token"] == "Atna|NEW"
    assert deregister[0][2] == {"deregister_all_existing_accounts": False}
    assert f"{DOMAIN}.{entry.entry_id}" not in hass_storage
    assert f"{DOMAIN}.{entry.entry_id}.writes" not in hass_storage


async def test_remove_survives_deregister_failure(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failing deregister is only logged; the entry is removed anyway."""
    caplog.set_level(logging.WARNING)
    aioclient_mock.post(TOKEN_URL, json=TOKEN_OK["json"])
    aioclient_mock.post(DEREGISTER_URL, status=500)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.config_entries.async_get_entry(entry.entry_id) is None
    assert "Could not deregister" in caplog.text


async def test_remove_with_revoked_device_does_not_start_reauth(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    """A refused refresh token during removal is logged, not turned into reauth."""
    aioclient_mock.post(TOKEN_URL, status=400)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []


async def test_diagnostics_redacts_secrets(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    hass_client,
) -> None:
    """Tokens, key, customer ID and serial never appear in the download."""
    aioclient_mock.post(TOKEN_URL, json=TOKEN_OK["json"])
    await hass.config_entries.async_setup(entry.entry_id)
    await entry.runtime_data.client.async_get_access_token()
    diag = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert diag["entry"]["marketplace"] == "de"
    assert diag["token_store"]["access_token"] == "**REDACTED**"
    text = str(diag)
    for secret in (ADP_TOKEN, DEVICE_KEY_PEM, "Atnr|REFRESH", "Atna|NEW", "SERIAL"):
        assert secret not in text
    assert diag["entry"][CONF_REFRESH_TOKEN] == "**REDACTED**"
