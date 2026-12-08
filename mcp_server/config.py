"""Bridge configuration (issue #3).

The bridge URL and request timeout are configuration, never hard-coded in
library code (see .claude/rules/architecture.md). Defaults are localhost-only
with no auth, per the v1 design.
"""

from __future__ import annotations

import math
import os
from typing import Literal

from pydantic import BaseModel, Field

from mcp_server.approval_mode import ApprovalMode, parse_approval_mode

DEFAULT_BRIDGE_URL = "ws://localhost:9080"
DEFAULT_REQUEST_TIMEOUT = 10.0
# #875: task-enabled tools (e.g. a navigation bake) can outlast the default
# request timeout; their bridge command waits this long instead.
DEFAULT_LONG_REQUEST_TIMEOUT = 120.0
# #563: websockets' default inbound max_size is 1 MiB — a full 3D gameplay
# screenshot (base64 PNG) exceeds it and the listener would drop the frame.
# 32 MiB mirrors the addon's WebSocketPeer buffer raise in mcp_bridge.gd.
DEFAULT_MAX_INBOUND_MESSAGE_BYTES = 32 * 1024 * 1024

# MCP HTTP transport defaults (distinct from Godot's bridge port 9080).
DEFAULT_HTTP_HOST = "127.0.0.1"
DEFAULT_HTTP_PORT = 9090

# Environment overrides.
BRIDGE_URL_ENV = "GODOT_MCP_BRIDGE_URL"
# Opt-in shared secret for the bridge handshake (issue #538). Unset = no auth
# (zero-config local dev); when set, both sides must agree.
BRIDGE_TOKEN_ENV = "GODOT_MCP_BRIDGE_TOKEN"  # pragma: allowlist secret (env var name)
# HTTP Host/Origin protection (issue #636). Unset = "auto" (protect loopback);
# set "false" to opt out, or "true"/"strict" to validate every request.
HOST_ORIGIN_PROTECTION_ENV = "GODOT_MCP_HTTP_HOST_ORIGIN_PROTECTION"
LONG_REQUEST_TIMEOUT_ENV = "GODOT_MCP_LONG_REQUEST_TIMEOUT"
# Operator approval mode (ADR 0002, #976). One stated choice over the ADR 0001
# approval stage; unset follows the pre-mode configuration.
APPROVAL_MODE_ENV = "GODOT_MCP_APPROVAL_MODE"

Transport = Literal["stdio", "http"]
HostOriginProtection = bool | Literal["auto"]


def long_request_timeout() -> float:
    """Bridge timeout (seconds) for long, task-enabled operations (#875).

    Read at call time so an env override applies without threading it through
    ``ServerConfig``. A missing, non-numeric, non-finite or non-positive value falls back to
    ``DEFAULT_LONG_REQUEST_TIMEOUT``.
    """
    raw = os.environ.get(LONG_REQUEST_TIMEOUT_ENV)
    if not raw:
        return DEFAULT_LONG_REQUEST_TIMEOUT
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_LONG_REQUEST_TIMEOUT
    # A non-finite value (inf, 1e999) would make the bridge wait forever.
    return value if math.isfinite(value) and value > 0 else DEFAULT_LONG_REQUEST_TIMEOUT


def _parse_transport(value: str | None) -> Transport:
    """Validate and narrow a transport string to the supported literal."""
    if value == "stdio":
        return "stdio"
    if value == "http":
        return "http"
    return "stdio"


def _parse_host_origin_protection(value: str | None) -> HostOriginProtection:
    """Parse the HTTP Host/Origin protection setting (issue #636).

    Unset / empty / ``auto`` → ``"auto"`` (the safe default: validate a
    loopback-bound server). ``false``/``0``/``no``/``off`` → ``False`` (opt out).
    ``true``/``1``/``yes``/``on``/``strict`` → ``True`` (validate every request).
    An unrecognized value falls back to the safe default rather than failing.
    """
    if value is None:
        return "auto"
    normalized = value.strip().lower()
    if normalized in ("", "auto"):
        return "auto"
    if normalized in ("false", "0", "no", "off"):
        return False
    if normalized in ("true", "1", "yes", "on", "strict"):
        return True
    return "auto"


class BridgeConfig(BaseModel):
    """Connection settings for the Godot addon bridge."""

    url: str = DEFAULT_BRIDGE_URL
    request_timeout: float = DEFAULT_REQUEST_TIMEOUT
    # Opt-in shared secret (issue #538): when set, the addon must send a matching
    # token as its first message after connecting or the peer is refused at the
    # handshake. None = no auth (zero-config local dev, byte-identical path).
    auth_token: str | None = None
    # #563: inbound message cap for the listener (websockets ``max_size``).
    # The 1 MiB library default drops large screenshot frames the addon sends.
    max_inbound_message_bytes: int = DEFAULT_MAX_INBOUND_MESSAGE_BYTES

    @classmethod
    def from_env(cls) -> BridgeConfig:
        """Build config from the environment, falling back to localhost defaults."""
        return cls(
            url=os.environ.get(BRIDGE_URL_ENV, DEFAULT_BRIDGE_URL),
            auth_token=os.environ.get(BRIDGE_TOKEN_ENV) or None,
        )


class ServerConfig(BaseModel):
    """Top-level MCP server configuration.

    Transport defaults to ``stdio`` (the spec'd, auth-free local transport);
    ``http`` exposes the server over Streamable HTTP for clients that want a
    long-lived shared server.

    There is one operator-selected ``approval_mode`` (ADR 0002) over the
    per-tool ``safety_class`` + ``dry_run``/``confirm`` rules (issue #14) and
    the optional :class:`~mcp_server.safety.ApprovalGate` backends below. The
    mode decides how much human friction an approval-gated call gets; #976
    ships the configuration/reporting half, #977 wires the call-policy stages.
    """

    bridge: BridgeConfig = Field(default_factory=BridgeConfig)
    transport: Transport = "stdio"
    host: str = DEFAULT_HTTP_HOST
    port: int = DEFAULT_HTTP_PORT
    log_level: str = "INFO"
    # Runtime loop (issue #13): path to the Godot binary and the project directory.
    # Both optional — the binary is auto-discovered and the project dir falls back to
    # the connected editor's project.
    godot_bin: str | None = None
    godot_project_dir: str | None = None
    # Human-in-the-loop approval (issue #14/#153). Opt-in: with no webhook,
    # destructive tools run as before (so evals/headless are never blocked).
    # ``fail_open`` decides whether an unreachable webhook approves or denies;
    # it defaults to **False** (fail closed) per issue #638 — set
    # GODOT_MCP_APPROVAL_FAIL_OPEN=true to opt into fail-open.
    approval_webhook: str | None = None
    approval_timeout: float = 30.0
    approval_fail_open: bool = False
    # Guard-pattern approval (issue #346). Opt-in: with no webhook, a
    # mutating/destructive tool returns an InputRequiredResult (an elicitation
    # the client fulfils and re-calls) instead of raising. Durable + stateless;
    # see .claude/rules/async-patterns.md. Ignored when a webhook is set
    # (the webhook path keeps its existing raise-on-deny behavior). Deprecated
    # as policy by ADR 0002: unset approval_mode maps it to `ask`.
    approval_require: bool = False
    # Operator approval mode (ADR 0002, #976): ask / default / auto / yolo.
    # `default` preserves the pre-mode behavior; the mode changes approval only
    # (toolset, readiness, containment and dry_run gates always run).
    approval_mode: ApprovalMode = ApprovalMode.DEFAULT
    # Where the mode came from, for the startup log: an explicit CLI flag, the
    # env var, the deprecated APPROVAL_REQUIRE mapping, or the built-in default.
    approval_mode_source: Literal["cli", "env", "legacy_require", "default"] = "default"
    # Consent-token HMAC key (#759). Unset → a random per-process key (tokens do
    # not survive a restart; fine for a short-lived local token).
    consent_secret: str | None = None
    # HTTP transport auth (issue #226). Opt-in: loopback HTTP is allowed without a
    # token; a non-loopback bind requires a token or the server refuses to start.
    auth_token: str | None = None
    # HTTP DNS-rebinding protection (issue #636). FastMCP's HostOriginGuardMiddleware
    # ships off; default "auto" validates the Host header (and a browser Origin) for
    # a loopback-bound server — a foreign Host yields 421, a foreign Origin 403,
    # before any code-executing tool is reachable. ``False`` opts out; ``True``
    # validates every request ("strict"). See HOST_ORIGIN_PROTECTION_ENV.
    http_host_origin_protection: HostOriginProtection = "auto"
    # Opt-in update check (issue #629). Off by default — no silent phone-home; when
    # set, the server may query the release feed to tell the agent it is behind.
    check_updates: bool = False

    @classmethod
    def from_env(cls) -> ServerConfig:
        """Build full server config from the environment."""
        approval_require = os.environ.get("GODOT_MCP_APPROVAL_REQUIRE", "").lower() in (
            "1",
            "true",
            "yes",
        )
        raw_mode = os.environ.get(APPROVAL_MODE_ENV)
        if raw_mode:
            approval_mode = parse_approval_mode(raw_mode)
            approval_mode_source: Literal["env", "legacy_require", "default"] = "env"
        elif approval_require:
            # ADR 0002: the deprecated guard flag keeps its behaviour by
            # mapping to `ask`; an explicit mode always wins.
            approval_mode = ApprovalMode.ASK
            approval_mode_source = "legacy_require"
        else:
            approval_mode = ApprovalMode.DEFAULT
            approval_mode_source = "default"
        return cls(
            bridge=BridgeConfig.from_env(),
            transport=_parse_transport(os.environ.get("GODOT_MCP_TRANSPORT", "stdio")),
            host=os.environ.get("GODOT_MCP_HTTP_HOST", DEFAULT_HTTP_HOST),
            port=int(os.environ.get("GODOT_MCP_HTTP_PORT", DEFAULT_HTTP_PORT)),
            log_level=os.environ.get("GODOT_MCP_LOG_LEVEL", "INFO"),
            godot_bin=os.environ.get("GODOT_MCP_GODOT_BIN"),
            godot_project_dir=os.environ.get("GODOT_MCP_PROJECT_DIR"),
            approval_webhook=os.environ.get("GODOT_MCP_APPROVAL_WEBHOOK"),
            approval_timeout=float(os.environ.get("GODOT_MCP_APPROVAL_TIMEOUT", 30.0)),
            approval_fail_open=os.environ.get("GODOT_MCP_APPROVAL_FAIL_OPEN", "false").lower()
            in ("1", "true", "yes"),
            approval_require=approval_require,
            approval_mode=approval_mode,
            approval_mode_source=approval_mode_source,
            consent_secret=os.environ.get("GODOT_MCP_CONSENT_SECRET") or None,
            auth_token=os.environ.get("GODOT_MCP_AUTH_TOKEN"),
            http_host_origin_protection=_parse_host_origin_protection(
                os.environ.get(HOST_ORIGIN_PROTECTION_ENV)
            ),
            check_updates=os.environ.get("GODOT_MCP_CHECK_UPDATES", "").lower()
            in ("1", "true", "yes"),
        )

    def validate_http_auth(self) -> None:
        """Refuse a non-loopback HTTP bind unless an auth token is configured.

        Loopback (127.0.0.1 / localhost) is the default and safe without auth.
        Binding off-loopback exposes unauthenticated code execution (write_script,
        run_and_capture, export) — require a token or fail fast with a clear error.
        stdio is never gated (local subprocess).
        """
        if self.transport != "http":
            return
        if self.auth_token:
            return
        host = self.host
        if host not in ("127.0.0.1", "localhost", "::1", "[::1]"):
            raise ValueError(
                f"HTTP transport bound to {host} (non-loopback) without GODOT_MCP_AUTH_TOKEN. "
                "Binding off-loopback exposes unauthenticated code execution. "
                "Set GODOT_MCP_AUTH_TOKEN to a bearer token, or bind 127.0.0.1."
            )
