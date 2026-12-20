"""Test helpers."""

from __future__ import annotations

from typing import Any

from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)


def queue(
    mocker: AiohttpClientMocker, method: str, url: str, *responses: dict[str, Any]
) -> None:
    """Answer successive requests with the given responses; the last one repeats."""
    pending = list(responses)

    async def side_effect(
        req_method: str, req_url: Any, data: Any
    ) -> AiohttpClientMockResponse:
        spec = pending.pop(0) if len(pending) > 1 else pending[0]
        return AiohttpClientMockResponse(req_method, req_url, **spec)

    mocker.request(method, url, side_effect=side_effect)
