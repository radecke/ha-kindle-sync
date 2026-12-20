"""Client: reads, writes, retries, reauth trigger, token refresh into the Store."""

from __future__ import annotations

import base64
from unittest.mock import AsyncMock, MagicMock

import aiohttp
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.kindle_sync.amazon import load_private_key
from custom_components.kindle_sync.client import (
    RETRY_DELAYS,
    Credentials,
    KindleSyncAuthError,
    KindleSyncClient,
    KindleSyncConnectionError,
    KindleSyncNotFoundError,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store

from .const import (
    ADP_TOKEN,
    ASIN,
    DEVICE_KEY_PEM,
    LAST_HEARD_RESPONSE,
    SIDECAR,
    SIDECAR_GET,
)
from .helpers import queue


@pytest.fixture
def sleep() -> AsyncMock:
    """Record backoff delays instead of waiting."""
    return AsyncMock()


@pytest.fixture
def on_auth_failed() -> MagicMock:
    """Reauth trigger."""
    return MagicMock()


@pytest.fixture
async def client(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    sleep: AsyncMock,
    on_auth_failed: MagicMock,
) -> KindleSyncClient:
    """A client with the shared session and a stub Store."""
    store: Store = Store(hass, 1, "kindle_sync.test")
    return KindleSyncClient(
        async_get_clientsession(hass),
        Credentials("de", ADP_TOKEN, DEVICE_KEY_PEM, "Atnr|REFRESH"),
        store,
        on_auth_failed,
        sleep=sleep,
    )


async def test_get_last_heard(
    client: KindleSyncClient, aioclient_mock: AiohttpClientMocker
) -> None:
    """The position in ms is read; the request is ADP-signed."""
    aioclient_mock.get(SIDECAR_GET, json=LAST_HEARD_RESPONSE)
    assert await client.async_get_last_heard(ASIN) == 37716092
    headers = aioclient_mock.mock_calls[0][3]
    assert headers["x-adp-token"] == ADP_TOKEN
    assert headers["x-adp-alg"] == "SHA256withRSA:1.0"
    assert ":" in headers["x-adp-signature"]


async def test_get_last_heard_no_record(
    client: KindleSyncClient, aioclient_mock: AiohttpClientMocker
) -> None:
    """No last_heard record is None, not an error."""
    aioclient_mock.get(SIDECAR_GET, json={"payload": {"records": []}})
    assert await client.async_get_last_heard(ASIN) is None


async def test_get_last_heard_bad_payload(
    client: KindleSyncClient, aioclient_mock: AiohttpClientMocker
) -> None:
    """A malformed answer is a connection error."""
    aioclient_mock.get(SIDECAR_GET, text="<html/>")
    with pytest.raises(KindleSyncConnectionError):
        await client.async_get_last_heard(ASIN)


@pytest.mark.parametrize(
    "payload",
    [
        {"payload": {"records": "oops"}},
        {"payload": {"records": None}},
        {"payload": ["not", "a", "dict"]},
        {"payload": {"records": ["not a dict", 5]}},
        {"payload": {"records": [{"type": "audible.last_heard"}]}},
        {"payload": {"records": [{"type": "audible.last_heard", "startPosition": "abc"}]}},
        {"payload": {"records": [{"type": "audible.last_heard", "startPosition": None}]}},
        {"payload": {"records": [{"type": "audible.last_heard", "startPosition": [1]}]}},
    ],
)
async def test_get_last_heard_unexpected_shape(
    client: KindleSyncClient, aioclient_mock: AiohttpClientMocker, payload: dict
) -> None:
    """An unexpected response shape is a connection error, whatever the field."""
    aioclient_mock.get(SIDECAR_GET, json=payload)
    with pytest.raises(KindleSyncConnectionError):
        await client.async_get_last_heard(ASIN)


async def test_get_retries_on_404(
    client: KindleSyncClient, aioclient_mock: AiohttpClientMocker, sleep: AsyncMock
) -> None:
    """A sporadic 404 is retried with backoff, then succeeds."""
    queue(
        aioclient_mock,
        "get",
        SIDECAR_GET,
        {"status": 404},
        {"status": 404},
        {"json": LAST_HEARD_RESPONSE},
    )
    assert await client.async_get_last_heard(ASIN) == 37716092
    assert aioclient_mock.call_count == 3
    assert [c.args[0] for c in sleep.await_args_list] == [1.0, 2.0]


async def test_get_gives_up_after_three_retries(
    client: KindleSyncClient,
    aioclient_mock: AiohttpClientMocker,
    sleep: AsyncMock,
    on_auth_failed: MagicMock,
) -> None:
    """Persistent 404 ends in a connection error after 1 + 3 attempts."""
    aioclient_mock.get(SIDECAR_GET, status=404)
    with pytest.raises(KindleSyncConnectionError):
        await client.async_get_last_heard(ASIN)
    assert aioclient_mock.call_count == 4
    assert [c.args[0] for c in sleep.await_args_list] == list(RETRY_DELAYS)
    on_auth_failed.assert_not_called()


@pytest.mark.parametrize(
    "failure",
    [{"status": 503}, {"exc": TimeoutError()}, {"exc": aiohttp.ClientError()}],
)
async def test_get_retries_on_5xx_and_network_errors(
    client: KindleSyncClient,
    aioclient_mock: AiohttpClientMocker,
    failure: dict,
) -> None:
    """5xx, timeouts and connection errors are retried as well."""
    queue(aioclient_mock, "get", SIDECAR_GET, failure, {"json": LAST_HEARD_RESPONSE})
    assert await client.async_get_last_heard(ASIN) == 37716092
    assert aioclient_mock.call_count == 2


async def test_other_4xx_is_not_retried(
    client: KindleSyncClient, aioclient_mock: AiohttpClientMocker
) -> None:
    """A 400 will not change on retry."""
    aioclient_mock.get(SIDECAR_GET, status=400)
    with pytest.raises(KindleSyncConnectionError):
        await client.async_get_last_heard(ASIN)
    assert aioclient_mock.call_count == 1


@pytest.mark.parametrize("status", [401, 403])
async def test_auth_failure_triggers_reauth_once(
    client: KindleSyncClient,
    aioclient_mock: AiohttpClientMocker,
    on_auth_failed: MagicMock,
    status: int,
) -> None:
    """401/403 raise at once (no retry) and start reauth only once."""
    aioclient_mock.get(SIDECAR_GET, status=status)
    with pytest.raises(KindleSyncAuthError):
        await client.async_get_last_heard(ASIN)
    with pytest.raises(KindleSyncAuthError):
        await client.async_get_last_heard(ASIN)
    assert aioclient_mock.call_count == 1  # the second call sends nothing
    on_auth_failed.assert_called_once_with()


async def test_no_requests_while_auth_failed(
    client: KindleSyncClient, aioclient_mock: AiohttpClientMocker
) -> None:
    """After a 401 neither reads nor writes reach Amazon until reauth reloads the entry."""
    aioclient_mock.get(SIDECAR_GET, status=401)
    aioclient_mock.post(SIDECAR_GET, text="")
    with pytest.raises(KindleSyncAuthError):
        await client.async_get_last_heard(ASIN)
    assert client.auth_failed is True
    for _ in range(3):
        with pytest.raises(KindleSyncAuthError):
            await client.async_get_last_heard(ASIN)
        with pytest.raises(KindleSyncAuthError):
            await client.async_set_last_heard(ASIN, 1000)
    assert aioclient_mock.call_count == 1


async def test_persistent_404_raises_not_found(
    client: KindleSyncClient, aioclient_mock: AiohttpClientMocker
) -> None:
    """A final 404 is told apart from timeouts and 5xx (the start counts it)."""
    aioclient_mock.get(SIDECAR_GET, status=404)
    with pytest.raises(KindleSyncNotFoundError):
        await client.async_get_last_heard(ASIN)
    aioclient_mock.clear_requests()
    queue(aioclient_mock, "get", SIDECAR_GET, {"status": 404}, {"status": 503})
    with pytest.raises(KindleSyncConnectionError) as err:
        await client.async_get_last_heard(ASIN)
    assert not isinstance(err.value, KindleSyncNotFoundError)


def test_validate_key_rejects_garbage(client: KindleSyncClient) -> None:
    """A key that cannot be loaded is reported as ValueError."""
    client.validate_key()  # the test key is fine
    bad = KindleSyncClient(
        None,  # type: ignore[arg-type]
        Credentials("de", ADP_TOKEN, "not a pem", "Atnr|REFRESH"),
        None,  # type: ignore[arg-type]
    )
    with pytest.raises(ValueError):
        bad.validate_key()


async def test_post_signature_covers_the_real_body(
    client: KindleSyncClient, aioclient_mock: AiohttpClientMocker
) -> None:
    """The signature header of a POST verifies against the body that was sent."""
    aioclient_mock.post(SIDECAR_GET, text="")
    await client.async_set_last_heard(ASIN, 37716092)
    _, url, data, headers = aioclient_mock.mock_calls[0]
    body = data.decode() if isinstance(data, bytes) else data
    assert "37716092" in body
    signature, date = headers["x-adp-signature"].split(":", 1)
    signed = f"POST\n{url.raw_path_qs}\n{date}\n{body}\n{ADP_TOKEN}".encode()
    load_private_key(DEVICE_KEY_PEM).public_key().verify(
        base64.b64decode(signature), signed, padding.PKCS1v15(), hashes.SHA256()
    )


async def test_set_last_heard_body_and_headers(
    client: KindleSyncClient, aioclient_mock: AiohttpClientMocker
) -> None:
    """The XML record matches the verified write format."""
    aioclient_mock.post(SIDECAR_GET, text="")
    await client.async_set_last_heard(ASIN, 37716092)
    _, url, data, headers = aioclient_mock.mock_calls[0]
    assert headers["Content-Type"] == "application/x-octet-stream"
    assert headers["x-adp-token"] == ADP_TOKEN
    body = data.decode() if isinstance(data, bytes) else data
    assert body.startswith(
        '<?xml version="1.0" encoding="UTF-8" ?><annotations timestamp="'
    )
    assert (
        f'<book key="{ASIN}" type="AUDI" version="0" guid="_LATEST_">'
        '<last_heard action="modify" begin="37716092" timestamp="'
    ) in body
    assert body.endswith("/></book></annotations>")
    assert str(url).startswith(SIDECAR)


async def test_set_retries_on_404(
    client: KindleSyncClient, aioclient_mock: AiohttpClientMocker
) -> None:
    """Writes use the same retry policy."""
    queue(aioclient_mock, "post", SIDECAR_GET, {"status": 404}, {"text": ""})
    await client.async_set_last_heard(ASIN, 1000)
    assert aioclient_mock.call_count == 2


async def test_access_token_refresh_goes_to_store(
    hass: HomeAssistant,
    client: KindleSyncClient,
    aioclient_mock: AiohttpClientMocker,
    hass_storage: dict,
) -> None:
    """A refreshed token lands in the Store and is reused until it nears expiry."""
    aioclient_mock.post(
        "https://api.amazon.de/auth/token",
        json={"access_token": "Atna|NEW", "expires_in": 3600},
    )
    assert await client.async_get_access_token() == "Atna|NEW"
    assert await client.async_get_access_token() == "Atna|NEW"
    assert aioclient_mock.call_count == 1
    assert hass_storage["kindle_sync.test"]["data"]["access_token"] == "Atna|NEW"
    body = aioclient_mock.mock_calls[0][2]
    assert body["source_token"] == "Atnr|REFRESH"
    assert body["source_token_type"] == "refresh_token"


async def test_refresh_refused_triggers_reauth(
    client: KindleSyncClient,
    aioclient_mock: AiohttpClientMocker,
    on_auth_failed: MagicMock,
) -> None:
    """A refused refresh token means the device is gone: reauth."""
    aioclient_mock.post("https://api.amazon.de/auth/token", status=400)
    with pytest.raises(KindleSyncAuthError):
        await client.async_get_access_token()
    on_auth_failed.assert_called_once_with()
