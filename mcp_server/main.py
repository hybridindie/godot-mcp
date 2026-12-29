"""stdio (and optional Streamable HTTP) entrypoint for the Godot Editor MCP server.

Run with ``uv run godot-editor-mcp`` (or ``python -m mcp_server.main``). Transport
defaults to stdio; set ``GODOT_MCP_TRANSPORT=http`` (with ``GODOT_MCP_HTTP_HOST`` /
``GODOT_MCP_HTTP_PORT``) for a long-lived HTTP server. The FastMCP runtime owns
the event loop — we never call ``asyncio.run`` here
(see .claude/rules/async-patterns.md).

``--approval-mode <ask|default|auto|yolo>`` sets the operator approval mode
(ADR 0002); it takes precedence over ``GODOT_MCP_APPROVAL_MODE``. No tool can
change the mode.
"""

from __future__ import annotations

import logging
import sys
from typing import Any

from mcp_server.approval_mode import parse_approval_mode
from mcp_server.config import ServerConfig
from mcp_server.logging_setup import configure_logging
from mcp_server.server import create_server

logger = logging.getLogger(__name__)

_APPROVAL_MODE_FLAG = "--approval-mode"


def _approval_mode_flag(argv: list[str]) -> str | None:
    """Extract ``--approval-mode`` from server argv, ignoring everything else.

    The entrypoint historically ignores unknown arguments; keeping that
    tolerance avoids breaking clients that append their own flags.
    """
    for index, arg in enumerate(argv):
        if arg == _APPROVAL_MODE_FLAG:
            if index + 1 >= len(argv):
                raise ValueError(f"{_APPROVAL_MODE_FLAG} needs a value")
            return argv[index + 1]
        if arg.startswith(f"{_APPROVAL_MODE_FLAG}="):
            value = arg.split("=", 1)[1]
            if not value:
                raise ValueError(f"{_APPROVAL_MODE_FLAG} needs a value")
            return value
    return None


def apply_approval_mode(config: ServerConfig, cli_value: str | None) -> ServerConfig:
    """Apply the CLI mode over the env/default config (CLI > env > default)."""
    if cli_value is None:
        return config
    return config.model_copy(
        update={
            "approval_mode": parse_approval_mode(cli_value),
            "approval_mode_source": "cli",
        }
    )


def log_startup(config: ServerConfig) -> None:
    """Log the one startup line that makes the session's approval posture visible."""
    if config.approval_require:
        logger.warning(
            "GODOT_MCP_APPROVAL_REQUIRE is deprecated; use "
            "GODOT_MCP_APPROVAL_MODE=ask (an explicit mode wins when both are set)"
        )
    logger.info(
        "starting godot-mcp",
        extra={
            "transport": config.transport,
            "approval_mode": config.approval_mode.value,
            "approval_mode_source": config.approval_mode_source,
        },
    )


def http_run_kwargs(config: ServerConfig) -> dict[str, Any]:
    """The uvicorn TLS settings for the HTTP transport (#882).

    Native TLS is used when both a certificate and a key are configured; a
    reverse proxy is the other supported shape (with the explicit insecure
    opt-out checked by ``validate_http_auth``).
    """
    cert, key = config.http_tls_cert, config.http_tls_key
    if cert is None or key is None:
        return {}
    return {"uvicorn_config": {"ssl_certfile": cert, "ssl_keyfile": key}}


def main() -> None:
    """Run the MCP server, or dispatch a ``config``/``doctor`` subcommand."""
    argv = sys.argv[1:]
    if argv and argv[0] in ("config", "doctor"):
        from mcp_server.cli import main as cli_main

        raise SystemExit(cli_main(argv))
    try:
        config = apply_approval_mode(ServerConfig.from_env(), _approval_mode_flag(argv))
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(2) from None
    configure_logging(config.log_level)
    try:
        config.validate_http_auth()
        config.bridge.validate_auth()
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(2) from None
    if (
        config.transport == "http"
        and config.http_allow_insecure
        and not config.http_tls_enabled
        and not config.http_bind_is_loopback
    ):
        logger.warning(
            "HTTP transport is bound without TLS (GODOT_MCP_HTTP_ALLOW_INSECURE=true); "
            "only use this behind a trusted TLS-terminating proxy"
        )
    log_startup(config)

    server = create_server(config)
    try:
        if config.transport == "http":
            # #636: pass the Host/Origin guard explicitly so the live server does
            # not depend on the global default having been set in create_server.
            server.run(
                transport="http",
                host=config.host,
                port=config.port,
                host_origin_protection=config.http_host_origin_protection,
                **http_run_kwargs(config),
            )
        else:
            server.run(transport="stdio")
    except KeyboardInterrupt:
        # Ctrl-C is the ordinary way to stop a long-lived server; exit quietly rather
        # than dumping the runtime's shutdown traceback to the console.
        logger.info("godot-mcp interrupted; shutting down")


if __name__ == "__main__":
    main()
