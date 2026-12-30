"""Contract tests for HTTP transport auth (#226/#882)."""

from __future__ import annotations

import hmac
import os

import pytest

from mcp_server.config import ServerConfig
from mcp_server.http_auth import ConstantTimeStaticTokenVerifier
from mcp_server.main import http_run_kwargs


def test_loopback_http_allowed_without_token_or_tls() -> None:
    """Loopback HTTP (127.0.0.1) is allowed without a token — localhost-only is the default."""
    config = ServerConfig(transport="http", host="127.0.0.1")
    assert config.auth_token is None
    config.validate_http_auth()  # should not raise


def test_http_bind_is_loopback_recognizes_the_four_hosts() -> None:
    for host in ("127.0.0.1", "localhost", "::1", "[::1]"):
        assert ServerConfig(host=host).http_bind_is_loopback is True
    assert ServerConfig(host="0.0.0.0").http_bind_is_loopback is False


def test_create_server_enforces_valid_http_auth() -> None:
    from mcp_server.server import create_server

    with pytest.raises(ValueError, match="GODOT_MCP_AUTH_TOKEN"):
        create_server(ServerConfig(transport="http", host="0.0.0.0"))


def test_create_server_validates_http_auth_regardless_of_configured_transport() -> None:
    """Embedders can serve create_server() over HTTP even with transport='stdio'."""
    from mcp_server.server import create_server

    with pytest.raises(ValueError, match="GODOT_MCP_AUTH_TOKEN"):
        create_server(ServerConfig(host="0.0.0.0"))


def test_non_loopback_http_without_token_raises() -> None:
    """Non-loopback HTTP without a token is refused — unauthenticated RCE surface."""
    config = ServerConfig(transport="http", host="0.0.0.0")
    assert config.auth_token is None
    with pytest.raises(ValueError, match="GODOT_MCP_AUTH_TOKEN"):
        config.validate_http_auth()


def test_non_loopback_http_with_a_token_but_no_tls_raises() -> None:
    """#882: a bearer token over plain HTTP is not enough for a remote bind."""
    config = ServerConfig(transport="http", host="0.0.0.0", auth_token="secret-token")
    with pytest.raises(ValueError, match="without TLS"):
        config.validate_http_auth()


def test_non_loopback_http_with_native_tls_allowed() -> None:
    config = ServerConfig(
        transport="http",
        host="0.0.0.0",
        auth_token="secret-token",
        http_tls_cert="/tmp/cert.pem",
        http_tls_key="/tmp/key.pem",
    )
    assert config.http_tls_enabled is True
    config.validate_http_auth()  # should not raise


def test_non_loopback_http_with_the_explicit_insecure_opt_out_allowed() -> None:
    """A trusted TLS-terminating proxy is the other supported remote shape."""
    config = ServerConfig(
        transport="http",
        host="0.0.0.0",
        auth_token="secret-token",
        http_allow_insecure=True,
    )
    config.validate_http_auth()  # should not raise


def test_a_half_configured_tls_pair_is_a_configuration_error() -> None:
    config = ServerConfig(
        transport="http",
        host="127.0.0.1",
        http_tls_cert="/tmp/cert.pem",
    )
    with pytest.raises(ValueError, match="both"):
        config.validate_http_auth()


def test_non_loopback_bind_requires_auth_even_with_stdio_transport() -> None:
    """HTTP auth rules apply to the config because http_app() can still be served."""
    config = ServerConfig(transport="stdio", host="0.0.0.0")
    with pytest.raises(ValueError, match="GODOT_MCP_AUTH_TOKEN"):
        config.validate_http_auth()


def test_stdio_loopback_default_needs_no_auth() -> None:
    config = ServerConfig(transport="stdio")
    config.validate_http_auth()  # should not raise


def test_stdio_loopback_ignores_stray_tls_pair() -> None:
    """A stdio loopback deployment never serves HTTP, so a stray TLS env is inert."""
    config = ServerConfig(
        transport="stdio",
        host="127.0.0.1",
        http_tls_cert="/tmp/cert.pem",
    )
    config.validate_http_auth()  # should not raise


def test_non_loopback_bridge_requires_token() -> None:
    from mcp_server.config import BridgeConfig
    from mcp_server.server import create_server

    with pytest.raises(ValueError, match="GODOT_MCP_BRIDGE_TOKEN"):
        BridgeConfig(url="ws://example.test:9080").validate_auth()
    BridgeConfig(url="ws://example.test:9080", auth_token="tok").validate_auth()
    BridgeConfig(url="ws://localhost:9080").validate_auth()
    with pytest.raises(ValueError, match="GODOT_MCP_BRIDGE_TOKEN"):
        create_server(ServerConfig(bridge=BridgeConfig(url="ws://example.test:9080")))


def test_http_run_kwargs_passes_native_tls_to_uvicorn() -> None:
    assert http_run_kwargs(ServerConfig()) == {}
    config = ServerConfig(
        transport="http",
        http_tls_cert="/tmp/cert.pem",
        http_tls_key="/tmp/key.pem",
    )
    assert http_run_kwargs(config) == {
        "uvicorn_config": {"ssl_certfile": "/tmp/cert.pem", "ssl_keyfile": "/tmp/key.pem"}
    }


@pytest.mark.asyncio
async def test_constant_time_verifier_accepts_and_rejects() -> None:
    verifier = ConstantTimeStaticTokenVerifier(
        tokens={"secret-token": {"client_id": "godot-mcp-client"}}
    )
    accepted = await verifier.verify_token("secret-token")
    assert accepted is not None
    assert accepted.client_id == "godot-mcp-client"
    assert await verifier.verify_token("wrong-token") is None
    # A non-ASCII bearer value must be rejected without compare_digest raising.
    assert await verifier.verify_token("sécrét-token") is None


@pytest.mark.asyncio
async def test_constant_time_verifier_does_not_short_circuit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#882: a match on the first candidate must not stop the scan."""
    verifier = ConstantTimeStaticTokenVerifier(
        tokens={
            "first-secret": {"client_id": "first"},
            "second-secret": {"client_id": "second"},
        }
    )
    calls: list[tuple[bytes, bytes]] = []
    real = hmac.compare_digest

    def spy(a: bytes, b: bytes) -> bool:
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(hmac, "compare_digest", spy)
    matched = await verifier.verify_token("first-secret")
    assert matched is not None
    assert matched.client_id == "first"
    assert len(calls) == 2, "the scan must compare every candidate, not break on a match"


def test_auth_token_from_env() -> None:
    """GODOT_MCP_AUTH_TOKEN sets the token."""

    os.environ["GODOT_MCP_AUTH_TOKEN"] = "env-token-123"
    try:
        config = ServerConfig.from_env()
    finally:
        del os.environ["GODOT_MCP_AUTH_TOKEN"]
    assert config.auth_token == "env-token-123"
