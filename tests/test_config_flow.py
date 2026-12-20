"""Config flow: setup, wrong URL, failed registration, duplicates, reauth."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.kindle_sync.const import (
    CONF_ADP_TOKEN,
    CONF_CUSTOMER_ID,
    CONF_MARKETPLACE,
    CONF_REDIRECT_URL,
    CONF_REFRESH_TOKEN,
    DOMAIN,
    MARKETPLACES,
)
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .const import ADP_TOKEN, CUSTOMER_ID, REGISTER_RESPONSE
from .helpers import queue

REGISTER_URL = "https://api.amazon.de/auth/register"
REDIRECT = "https://www.amazon.de/ap/maplanding?openid.oa2.authorization_code=CODE1"


async def _to_auth_step(hass: HomeAssistant) -> dict:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_MARKETPLACE: "de"}
    )
    assert result["step_id"] == "auth"
    assert (
        "https://www.amazon.de/ap/signin?"
        in result["description_placeholders"]["signin_url"]
    )
    return result


async def test_flow_success(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Marketplace, sign-in, pasted URL: one entry per Amazon account."""
    aioclient_mock.post(REGISTER_URL, json=REGISTER_RESPONSE)
    result = await _to_auth_step(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_REDIRECT_URL: REDIRECT}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Test User"
    assert result["data"][CONF_MARKETPLACE] == "de"
    assert result["data"][CONF_ADP_TOKEN] == ADP_TOKEN
    assert result["data"][CONF_REFRESH_TOKEN] == "Atnr|REFRESH"
    assert result["result"].unique_id == CUSTOMER_ID
    # The registration carries the code, the verifier and the device identity.
    body = aioclient_mock.mock_calls[0][2]
    assert body["auth_data"]["authorization_code"] == "CODE1"
    assert body["auth_data"]["code_algorithm"] == "SHA-256"
    assert body["registration_data"]["device_type"] == "AGZZ1ST63LKBW"
    assert body["registration_data"]["device_name"].endswith(
        "Home Assistant Kindle Sync"
    )
    await hass.async_block_till_done()


async def test_flow_wrong_url(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A URL without authorization code is rejected before any request."""
    result = await _to_auth_step(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_REDIRECT_URL: "https://www.amazon.de/ap/maplanding?x=1"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_url"}
    assert aioclient_mock.call_count == 0


async def test_flow_registration_fails_then_succeeds(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A refused registration shows an error; the form can be sent again."""
    queue(
        aioclient_mock,
        "post",
        REGISTER_URL,
        {"status": 400},
        {"json": REGISTER_RESPONSE},
    )
    result = await _to_auth_step(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_REDIRECT_URL: REDIRECT}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "registration_failed"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_REDIRECT_URL: REDIRECT}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()


async def test_flow_cannot_connect(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A network failure is reported separately."""
    aioclient_mock.post(REGISTER_URL, exc=TimeoutError())
    result = await _to_auth_step(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_REDIRECT_URL: REDIRECT}
    )
    assert result["errors"] == {"base": "cannot_connect"}


async def test_flow_already_configured(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    """The same Amazon account cannot be added twice."""
    aioclient_mock.post(REGISTER_URL, json=REGISTER_RESPONSE)
    result = await _to_auth_step(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_REDIRECT_URL: REDIRECT}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def _start_reauth(hass: HomeAssistant, entry: MockConfigEntry) -> dict:
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "auth"
    return result


async def test_reauth_success(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    """Reauth replaces the device credentials and keeps the entry."""
    new = {
        "response": {
            "success": {
                **REGISTER_RESPONSE["response"]["success"],
                "tokens": {
                    "mac_dms": {"adp_token": "NEWADP", "device_private_key": "PEM"},
                    "bearer": {
                        "access_token": "a",
                        "refresh_token": "NEWREFRESH",
                        "expires_in": "3600",
                    },
                },
            }
        }
    }
    aioclient_mock.post(REGISTER_URL, json=new)
    # Do not set the entry up (no Amazon traffic besides the registration).
    result = await _start_reauth(hass, entry)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_REDIRECT_URL: REDIRECT}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_ADP_TOKEN] == "NEWADP"
    assert entry.data[CONF_REFRESH_TOKEN] == "NEWREFRESH"
    assert entry.data[CONF_CUSTOMER_ID] == CUSTOMER_ID
    await hass.async_block_till_done()


async def test_reauth_wrong_account(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    """Signing in with another Amazon account aborts the reauth."""
    other = {
        "response": {
            "success": {
                **REGISTER_RESPONSE["response"]["success"],
                "extensions": {
                    "customer_info": {"user_id": "amzn1.account.OTHER", "name": "X"}
                },
            }
        }
    }
    aioclient_mock.post(REGISTER_URL, json=other)
    result = await _start_reauth(hass, entry)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_REDIRECT_URL: REDIRECT}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert entry.data[CONF_ADP_TOKEN] == ADP_TOKEN


@pytest.mark.parametrize(
    ("country", "expected"),
    [
        ("DE", "de"),
        ("AT", "de"),
        ("GB", "co_uk"),
        ("AU", "com_au"),
        ("NL", "com"),
        (None, "com"),
    ],
)
async def test_marketplace_selector_is_translated_and_preselected(
    hass: HomeAssistant, country: str | None, expected: str
) -> None:
    """The form uses translated option labels; the home country picks the default."""
    hass.config.country = country
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    schema = result["data_schema"].schema
    (key,) = schema
    assert key.default() == expected
    config = schema[key].config
    assert config["translation_key"] == "marketplace"
    assert set(config["options"]) == {m.replace(".", "_") for m in MARKETPLACES}


@pytest.mark.parametrize(
    "name", ["strings.json", "translations/en.json", "translations/de.json"]
)
def test_every_marketplace_has_a_label(name: str) -> None:
    """strings.json and both translations label each marketplace."""
    path = Path(__file__).parents[1] / "custom_components" / DOMAIN / name
    options = json.loads(path.read_text())["selector"]["marketplace"]["options"]
    assert set(options) == {m.replace(".", "_") for m in MARKETPLACES}
    assert all(label.startswith("amazon.") for label in options.values())


async def test_dotted_marketplace_is_chosen_by_its_option_key(
    hass: HomeAssistant,
) -> None:
    """The option key ``co_uk`` selects the marketplace ``co.uk`` (sign-in link)."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_MARKETPLACE: "co_uk"}
    )
    assert (
        "https://www.amazon.co.uk/ap/signin?"
        in (result["description_placeholders"]["signin_url"])
    )
