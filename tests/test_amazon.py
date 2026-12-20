"""Signing, sign-in URL and redirect parsing (no Home Assistant needed)."""

from __future__ import annotations

import base64
from datetime import UTC, datetime
import hashlib
from urllib.parse import parse_qs, urlparse

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
import pytest

from custom_components.kindle_sync.amazon import (
    PkceContext,
    build_signin_url,
    load_private_key,
    parse_authorization_code,
    sign_request,
)

from .const import ADP_TOKEN, ASIN, DEVICE_KEY_PEM, GOLDEN_SIGNATURE

NOW = datetime(2026, 12, 20, 12, 0, 0, 123456, tzinfo=UTC)
PATH = f"/FionaCDEServiceEngine/sidecar?type=AUDI&key={ASIN}"


def test_sign_request_golden() -> None:
    """Fixed key and time give a fixed, byte-exact signature."""
    headers = sign_request(
        "GET", PATH, b"", ADP_TOKEN, load_private_key(DEVICE_KEY_PEM), NOW
    )
    assert headers == {
        "x-adp-token": ADP_TOKEN,
        "x-adp-alg": "SHA256withRSA:1.0",
        "x-adp-signature": GOLDEN_SIGNATURE,
    }


def test_sign_request_verifies_against_public_key() -> None:
    """The signature covers method, path, date, body and token."""
    key = load_private_key(DEVICE_KEY_PEM)
    body = '{"a": "ü"}'.encode()
    headers = sign_request("POST", PATH, body, ADP_TOKEN, key, NOW)
    signature, date = headers["x-adp-signature"].split(":", 1)
    assert date == "2026-12-20T12:00:00.123456+00:00Z"
    signed = f"POST\n{PATH}\n{date}\n{body.decode()}\n{ADP_TOKEN}".encode()
    key.public_key().verify(
        base64.b64decode(signature), signed, padding.PKCS1v15(), hashes.SHA256()
    )


def test_sign_request_changes_with_body() -> None:
    """A different body gives a different signature."""
    key = load_private_key(DEVICE_KEY_PEM)
    a = sign_request("POST", PATH, b"a", ADP_TOKEN, key, NOW)
    b = sign_request("POST", PATH, b"b", ADP_TOKEN, key, NOW)
    assert a["x-adp-signature"] != b["x-adp-signature"]


def test_signin_url_carries_pkce_challenge() -> None:
    """The challenge is the SHA-256 of the verifier; the locale follows the market."""
    ctx = PkceContext.create("co.uk")
    url = urlparse(build_signin_url(ctx))
    query = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert url.netloc == "www.amazon.co.uk"
    assert query["openid.assoc_handle"] == "amzn_kindle_for_ios_uk"
    assert query["openid.oa2.client_id"] == f"device:{ctx.client_id}"
    expected = (
        base64.urlsafe_b64encode(hashlib.sha256(ctx.verifier.encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    assert query["openid.oa2.code_challenge"] == expected
    assert bytes.fromhex(ctx.client_id).endswith(b"#AGZZ1ST63LKBW")


def test_parse_authorization_code() -> None:
    """The code is taken from the maplanding redirect."""
    url = (
        " https://www.amazon.de/ap/maplanding?openid.oa2.authorization_code=ABC123&x=1 "
    )
    assert parse_authorization_code(url) == "ABC123"


@pytest.mark.parametrize(
    "url", ["", "nonsense", "https://www.amazon.de/ap/maplanding?a=b"]
)
def test_parse_authorization_code_missing(url: str) -> None:
    """Anything without a code is rejected."""
    with pytest.raises(ValueError):
        parse_authorization_code(url)
