"""Regression tests for production security hardening upgrades."""

from __future__ import annotations

import pytest
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from backend.app.config import Settings
from backend.app.deps import is_allowed_ws_origin
from backend.app.security import MaxBodySizeMiddleware


@pytest.mark.asyncio
async def test_max_body_size_middleware_blocks_oversized_content_length_and_stream() -> None:
    app = FastAPI()
    app.add_middleware(MaxBodySizeMiddleware, max_bytes=32)

    @app.post("/echo")
    async def echo(request: Request) -> dict[str, int]:
        body = await request.body()
        return {"size": len(body)}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ok = await client.post("/echo", content=b"a" * 16)
        assert ok.status_code == 200
        assert ok.json()["size"] == 16

        too_big = await client.post("/echo", content=b"a" * 64)
        assert too_big.status_code == 413
        assert too_big.json()["code"] == "payload_too_large"


def test_cookie_samesite_none_requires_secure() -> None:
    with pytest.raises(ValueError, match="COOKIE_SECURE=true"):
        Settings(cookie_samesite="none", cookie_secure=False)

    valid = Settings(cookie_samesite="none", cookie_secure=True, trust_proxy=True)
    assert valid.cookie_samesite == "none"
    assert valid.trust_proxy is True


def test_websocket_origin_allowlist_blocks_cswsh() -> None:
    allowed = ["https://app.example.com", "http://localhost:5173"]
    assert is_allowed_ws_origin("https://app.example.com", allowed) is True
    assert is_allowed_ws_origin("http://localhost:5173/", allowed) is True
    assert is_allowed_ws_origin(None, allowed) is True  # CLI/non-browser client
    assert is_allowed_ws_origin("https://evil.example.net", allowed) is False
    assert (
        is_allowed_ws_origin(
            "https://my-app.clawcloudrun.com",
            allowed,
            same_origin="https://my-app.clawcloudrun.com",
        )
        is True
    )
    assert (
        is_allowed_ws_origin(
            "https://evil.example.net",
            allowed,
            same_origin="https://my-app.clawcloudrun.com",
        )
        is False
    )
