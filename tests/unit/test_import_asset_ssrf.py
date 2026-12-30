"""Unit: import_asset URL downloads pin the validated DNS address."""

from __future__ import annotations

import os
import socket
from collections.abc import AsyncIterator
from typing import Any

import httpx2
import pytest

from mcp_server.tools.import_asset import _download_url

pytestmark = pytest.mark.asyncio


class _FakeResponse:
    status_code = 200
    headers: dict[str, str] = {}

    def raise_for_status(self) -> None:
        return None

    async def aiter_bytes(self, chunk_size: int = 65536) -> AsyncIterator[bytes]:
        yield b"payload"

    async def __aenter__(self) -> _FakeResponse:
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False


class _FakeClient:
    requests: list[tuple[str, str, dict[str, Any]]] = []
    init_kwargs: dict[str, Any] = {}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        _FakeClient.init_kwargs = dict(kwargs)

    async def __aenter__(self) -> _FakeClient:
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False

    def stream(self, method: str, url: str, **kwargs: Any) -> _FakeResponse:
        self.requests.append((method, url, kwargs))
        return _FakeResponse()


async def test_download_connects_to_the_validated_ip_with_original_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _FakeClient.requests = []

    def fake_getaddrinfo(host: str, port: int, **kwargs: Any) -> list[Any]:
        assert host == "cdn.example.com"
        assert port == 443
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    monkeypatch.setattr(httpx2, "AsyncClient", _FakeClient)
    monkeypatch.setattr("mcp_server.tools.import_asset.socket.getaddrinfo", fake_getaddrinfo)

    path = await _download_url("https://cdn.example.com/assets/a.png")
    try:
        assert _FakeClient.init_kwargs.get("trust_env") is False
        assert [method for method, _url, _kwargs in _FakeClient.requests] == ["GET"]
        _method, url, kwargs = _FakeClient.requests[0]
        assert url == "https://93.184.216.34/assets/a.png"
        assert kwargs["headers"]["Host"] == "cdn.example.com"
        assert kwargs["extensions"]["sni_hostname"] == "cdn.example.com"
    finally:
        os.unlink(path)
