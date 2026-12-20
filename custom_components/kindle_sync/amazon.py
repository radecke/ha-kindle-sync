"""Amazon device registration, token refresh and ADP request signing.

Implemented with ``cryptography`` and ``aiohttp`` only (both ship with Home
Assistant). The signing scheme and the registration flow follow the ones used
by Kindle and Audible apps.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
import secrets
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse
import uuid

import aiohttp
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from .const import (
    APP_NAME,
    APP_VERSION,
    DEVICE_MODEL,
    DEVICE_NAME_TEMPLATE,
    DEVICE_TYPE,
    MARKETPLACES,
    OS_VERSION,
    SOFTWARE_VERSION,
    TOKEN_APP_NAME,
    TOKEN_APP_VERSION,
)

AUTH_CODE_PARAM = "openid.oa2.authorization_code"
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=20)


class AmazonAuthError(Exception):
    """Amazon rejected the credentials, the code or the refresh token."""


class AmazonConnectionError(Exception):
    """Amazon could not be reached or answered unexpectedly."""


@dataclass(frozen=True)
class PkceContext:
    """Per-flow data for the PKCE sign-in; lives only in the config flow."""

    marketplace: str
    serial: str
    client_id: str
    verifier: str

    @classmethod
    def create(cls, marketplace: str) -> PkceContext:
        """Create a fresh device identity and PKCE verifier."""
        serial = uuid.uuid4().hex.upper()
        client_id = (serial.encode() + b"#" + DEVICE_TYPE.encode()).hex()
        verifier = (
            base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
        )
        return cls(marketplace, serial, client_id, verifier)


def build_signin_url(ctx: PkceContext) -> str:
    """Return the Amazon sign-in URL for the Kindle-for-iOS device identity."""
    locale = MARKETPLACES[ctx.marketplace]
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(ctx.verifier.encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    params = {
        "openid.return_to": f"https://www.amazon.{ctx.marketplace}/ap/maplanding",
        "openid.assoc_handle": f"amzn_kindle_for_ios_{locale}",
        "openid.identity": "http://specs.openid.net/auth/2.0/identifier_select",
        "pageId": "amzn_kindle_for_ios_branded",
        "accountStatusPolicy": "P1",
        "openid.claimed_id": "http://specs.openid.net/auth/2.0/identifier_select",
        "openid.mode": "checkid_setup",
        "openid.ns.oa2": "http://www.amazon.com/ap/ext/oauth/2",
        "openid.oa2.client_id": f"device:{ctx.client_id}",
        "openid.ns.pape": "http://specs.openid.net/extensions/pape/1.0",
        "openid.oa2.response_type": "code",
        "openid.oa2.code_challenge": challenge,
        "openid.oa2.code_challenge_method": "S256",
        "openid.ns": "http://specs.openid.net/auth/2.0",
        "openid.pape.max_auth_age": 0,
        "openid.oa2.scope": "device_auth_access",
    }
    return f"https://www.amazon.{ctx.marketplace}/ap/signin?{urlencode(params)}"


def parse_authorization_code(redirect_url: str) -> str:
    """Extract the authorization code from the pasted redirect URL."""
    try:
        query = parse_qs(urlparse(redirect_url.strip()).query)
        return query[AUTH_CODE_PARAM][0]
    except (KeyError, IndexError, ValueError) as err:
        raise ValueError("No authorization code in the redirect URL") from err


@dataclass(frozen=True)
class Registration:
    """Result of a device registration."""

    adp_token: str
    device_private_key: str
    access_token: str
    refresh_token: str
    expires: float
    customer_id: str
    customer_name: str | None
    device_serial: str


def _registration_body(ctx: PkceContext, code: str) -> dict[str, Any]:
    return {
        "requested_token_type": [
            "bearer",
            "mac_dms",
            "website_cookies",
            "store_authentication_cookie",
        ],
        "cookies": {"website_cookies": [], "domain": f".amazon.{ctx.marketplace}"},
        "registration_data": {
            "domain": "Device",
            "app_version": APP_VERSION,
            "device_serial": ctx.serial,
            "device_type": DEVICE_TYPE,
            "device_name": DEVICE_NAME_TEMPLATE,
            "os_version": OS_VERSION,
            "software_version": SOFTWARE_VERSION,
            "device_model": DEVICE_MODEL,
            "app_name": APP_NAME,
        },
        "auth_data": {
            "client_id": ctx.client_id,
            "authorization_code": code,
            "code_verifier": ctx.verifier,
            "code_algorithm": "SHA-256",
            "client_domain": "DeviceLegacy",
        },
        "requested_extensions": ["device_info", "customer_info"],
    }


async def async_register(
    session: aiohttp.ClientSession, ctx: PkceContext, code: str, *, now: float
) -> Registration:
    """Register the device; raise AmazonAuthError when Amazon refuses."""
    url = f"https://api.amazon.{ctx.marketplace}/auth/register"
    try:
        async with session.post(
            url, json=_registration_body(ctx, code), timeout=REQUEST_TIMEOUT
        ) as resp:
            if resp.status != 200:
                raise AmazonAuthError(f"Registration failed: HTTP {resp.status}")
            data = await resp.json(content_type=None)
    except (aiohttp.ClientError, TimeoutError) as err:
        raise AmazonConnectionError(str(err)) from err
    try:
        success = data["response"]["success"]
        tokens = success["tokens"]
        customer = success["extensions"]["customer_info"]
        return Registration(
            adp_token=tokens["mac_dms"]["adp_token"],
            device_private_key=tokens["mac_dms"]["device_private_key"],
            access_token=tokens["bearer"]["access_token"],
            refresh_token=tokens["bearer"]["refresh_token"],
            expires=now + int(tokens["bearer"]["expires_in"]),
            customer_id=str(customer["user_id"]),
            customer_name=customer.get("name") or customer.get("given_name"),
            device_serial=ctx.serial,
        )
    except (KeyError, TypeError, ValueError) as err:
        raise AmazonAuthError("Unexpected registration response") from err


async def async_refresh_access_token(
    session: aiohttp.ClientSession, marketplace: str, refresh_token: str, *, now: float
) -> tuple[str, float]:
    """Exchange the refresh token for a new access token and its expiry."""
    url = f"https://api.amazon.{marketplace}/auth/token"
    body = {
        "app_name": TOKEN_APP_NAME,
        "app_version": TOKEN_APP_VERSION,
        "source_token": refresh_token,
        "requested_token_type": "access_token",
        "source_token_type": "refresh_token",
    }
    try:
        async with session.post(url, data=body, timeout=REQUEST_TIMEOUT) as resp:
            if resp.status in (400, 401, 403):
                raise AmazonAuthError(f"Token refresh refused: HTTP {resp.status}")
            if resp.status != 200:
                raise AmazonConnectionError(f"Token refresh: HTTP {resp.status}")
            data = await resp.json(content_type=None)
    except (aiohttp.ClientError, TimeoutError) as err:
        raise AmazonConnectionError(str(err)) from err
    try:
        return data["access_token"], now + int(data["expires_in"])
    except (KeyError, TypeError, ValueError) as err:
        raise AmazonConnectionError("Unexpected token response") from err


async def async_deregister(
    session: aiohttp.ClientSession, marketplace: str, access_token: str
) -> None:
    """Deregister this device at Amazon; raise on any failure."""
    url = f"https://api.amazon.{marketplace}/auth/deregister"
    try:
        async with session.post(
            url,
            json={"deregister_all_existing_accounts": False},
            headers={"x-amz-access-token": access_token},
            timeout=REQUEST_TIMEOUT,
        ) as resp:
            if resp.status != 200:
                raise AmazonConnectionError(f"Deregister: HTTP {resp.status}")
    except (aiohttp.ClientError, TimeoutError) as err:
        raise AmazonConnectionError(str(err)) from err


def load_private_key(pem: str) -> rsa.RSAPrivateKey:
    """Load the device RSA key (PKCS#1 or PKCS#8 PEM)."""
    key = serialization.load_pem_private_key(pem.encode(), password=None)
    if not isinstance(key, rsa.RSAPrivateKey):
        raise ValueError("Device key is not an RSA key")
    return key


def signing_date(now: datetime) -> str:
    """Timestamp in the format accepted by the Kindle sync service."""
    return now.astimezone(UTC).isoformat("T") + "Z"


def sign_request(
    method: str,
    path_and_query: str,
    body: bytes,
    adp_token: str,
    key: rsa.RSAPrivateKey,
    now: datetime,
) -> dict[str, str]:
    """Return the ADP signature headers (RSA PKCS#1 v1.5 with SHA-256)."""
    date = signing_date(now)
    data = f"{method}\n{path_and_query}\n{date}\n{body.decode('utf-8')}\n{adp_token}"
    signature = key.sign(data.encode(), padding.PKCS1v15(), hashes.SHA256())
    return {
        "x-adp-token": adp_token,
        "x-adp-alg": "SHA256withRSA:1.0",
        "x-adp-signature": f"{base64.b64encode(signature).decode()}:{date}",
    }
