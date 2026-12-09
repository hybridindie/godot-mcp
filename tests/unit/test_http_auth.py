"""Contract tests for HTTP transport auth (#226/#882)."""

from __future__ import annotations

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


def test_stdio_transport_never_requires_token_or_tls() -> None:
    """stdio never needs auth — it's a local subprocess."""
    config = ServerConfig(transport="stdio", host="0.0.0.0")
    config.validate_http_auth()  # should not raise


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


def test_auth_token_from_env() -> None:
    """GODOT_MCP_AUTH_TOKEN sets the token."""

    os.environ["GODOT_MCP_AUTH_TOKEN"] = "env-token-123"
    try:
        config = ServerConfig.from_env()
    finally:
        del os.environ["GODOT_MCP_AUTH_TOKEN"]
    assert config.auth_token == "env-token-123"
