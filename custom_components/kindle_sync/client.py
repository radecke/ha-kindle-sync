"""Client for the Kindle sync service (``audible.last_heard`` records)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import json
import logging
from typing import Any

import aiohttp
from cryptography.hazmat.primitives.asymmetric import rsa
from yarl import URL

from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .amazon import (
    REQUEST_TIMEOUT,
    AmazonAuthError,
    AmazonConnectionError,
    async_deregister,
    async_refresh_access_token,
    load_private_key,
    sign_request,
)
from .const import LAST_HEARD_RECORD, SIDECAR_TYPE, SIDECAR_URL

_LOGGER = logging.getLogger(__name__)

# Seconds to wait before retry 1, 2 and 3 (tests patch this to zeros).
RETRY_DELAYS: tuple[float, ...] = (1.0, 2.0, 4.0)
# Refresh the access token this long before it expires.
TOKEN_MARGIN = 120


class KindleSyncError(Exception):
    """Base class for client errors."""


class KindleSyncAuthError(KindleSyncError):
    """Amazon revoked the device or the credentials; reauthentication needed."""


class KindleSyncConnectionError(KindleSyncError):
    """The service stayed unreachable or answered with an error after retries."""


class KindleSyncNotFoundError(KindleSyncConnectionError):
    """The service answered 404 on the last attempt (no record, or a sporadic 404)."""


@dataclass(frozen=True)
class Credentials:
    """Device credentials from the registration (stored in the config entry)."""

    marketplace: str
    adp_token: str
    device_private_key: str
    refresh_token: str


def _retryable(status: int) -> bool:
    # The service answers sporadically with 404 for existing records.
    return status == 404 or status >= 500


class KindleSyncClient:
    """Read and write the Kindle ``last_heard`` position of an audiobook."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        credentials: Credentials,
        store: Store[dict[str, Any]],
        on_auth_failed: Callable[[], None] | None = None,
        *,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ) -> None:
        """Initialize the client; ``store`` keeps refreshed tokens."""
        self._session = session
        self._credentials = credentials
        self._store = store
        self._on_auth_failed = on_auth_failed
        self._sleep = sleep
        self._key: rsa.RSAPrivateKey | None = None
        self._token_lock = asyncio.Lock()
        self._auth_failed = False

    @property
    def marketplace(self) -> str:
        """Amazon marketplace (top-level domain)."""
        return self._credentials.marketplace

    @property
    def auth_failed(self) -> bool:
        """True after Amazon rejected the device; no request is sent until reauth."""
        return self._auth_failed

    def validate_key(self) -> None:
        """Load the device key now; raise ``ValueError`` if it is not usable."""
        try:
            self._private_key()
        except Exception as err:  # noqa: BLE001 - every load failure means "unusable"
            raise ValueError("The device key is not a valid RSA key") from err

    def _private_key(self) -> rsa.RSAPrivateKey:
        if self._key is None:
            self._key = load_private_key(self._credentials.device_private_key)
        return self._key

    def _signed_headers(self, method: str, url: URL, body: bytes) -> dict[str, str]:
        return sign_request(
            method,
            url.raw_path_qs,
            body,
            self._credentials.adp_token,
            self._private_key(),
            dt_util.utcnow(),
        )

    def _fail_auth(self) -> KindleSyncAuthError:
        """Trigger reauthentication once and return the error to raise."""
        if not self._auth_failed:
            self._auth_failed = True
            if self._on_auth_failed is not None:
                self._on_auth_failed()
        return KindleSyncAuthError("Amazon rejected the device credentials")

    async def _async_sidecar(
        self, method: str, asin: str, body: bytes | None = None
    ) -> str:
        """Signed request with retries; return the response text."""
        if self._auth_failed:
            raise KindleSyncAuthError("Amazon rejected the device credentials")
        url = URL(SIDECAR_URL).with_query({"type": SIDECAR_TYPE, "key": asin})
        last_error = "unknown error"
        last_status: int | None = None
        for attempt in range(len(RETRY_DELAYS) + 1):
            payload = body or b""
            last_status = None
            headers = self._signed_headers(method, url, payload)
            if body is not None:
                headers["Content-Type"] = "application/x-octet-stream"
            try:
                async with self._session.request(
                    method,
                    url,
                    data=body,
                    headers=headers,
                    timeout=REQUEST_TIMEOUT,
                ) as resp:
                    if resp.status == 200:
                        return await resp.text()
                    if resp.status in (401, 403):
                        raise self._fail_auth()
                    last_error = f"HTTP {resp.status}"
                    last_status = resp.status
                    if not _retryable(resp.status):
                        raise KindleSyncConnectionError(last_error)
            except (aiohttp.ClientError, TimeoutError) as err:
                last_error = type(err).__name__
            if attempt < len(RETRY_DELAYS):
                _LOGGER.debug(
                    "Kindle sync %s failed (%s), retry %d",
                    method,
                    last_error,
                    attempt + 1,
                )
                await self._sleep(RETRY_DELAYS[attempt])
        if last_status == 404:
            raise KindleSyncNotFoundError(last_error)
        raise KindleSyncConnectionError(last_error)

    async def async_get_last_heard(self, asin: str) -> int | None:
        """Return the Kindle ``last_heard`` position in ms, None if there is none."""
        text = await self._async_sidecar("GET", asin)
        try:
            records = json.loads(text)["payload"]["records"]
            if not isinstance(records, list):
                raise TypeError("records is not a list")
            for record in records:
                if not isinstance(record, dict):
                    raise TypeError("record is not a dict")
                if record.get("type") == LAST_HEARD_RECORD:
                    return int(record["startPosition"])
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as err:
            raise KindleSyncConnectionError("Unexpected response format") from err
        return None

    async def async_set_last_heard(self, asin: str, position_ms: int) -> None:
        """Write the ``last_heard`` position (ms) for an audiobook."""
        ts = dt_util.utcnow().strftime("%Y-%m-%dT%H:%M:%S")
        body = (
            '<?xml version="1.0" encoding="UTF-8" ?>'
            f'<annotations timestamp="{ts}" version="1.0">'
            f'<book key="{asin}" type="{SIDECAR_TYPE}" version="0" guid="_LATEST_">'
            f'<last_heard action="modify" begin="{int(position_ms)}" timestamp="{ts}"/>'
            "</book></annotations>"
        )
        await self._async_sidecar("POST", asin, body.encode())

    async def async_get_access_token(self) -> str:
        """Return a valid access token, refreshing it into the Store if needed."""
        async with self._token_lock:
            stored = await self._store.async_load() or {}
            now = dt_util.utcnow().timestamp()
            token = stored.get("access_token")
            if token and stored.get("expires", 0) - TOKEN_MARGIN > now:
                return token
            refresh_token = (
                stored.get("refresh_token") or self._credentials.refresh_token
            )
            try:
                token, expires = await async_refresh_access_token(
                    self._session, self.marketplace, refresh_token, now=now
                )
            except AmazonAuthError as err:
                raise self._fail_auth() from err
            except AmazonConnectionError as err:
                raise KindleSyncConnectionError(str(err)) from err
            await self._store.async_save(
                {**stored, "access_token": token, "expires": expires}
            )
            return token

    async def async_deregister(self) -> None:
        """Remove this device from the Amazon account."""
        token = await self.async_get_access_token()
        try:
            await async_deregister(self._session, self.marketplace, token)
        except AmazonConnectionError as err:
            raise KindleSyncConnectionError(str(err)) from err
