"""Bridge configuration (issue #3).

The bridge URL and request timeout are configuration, never hard-coded in
library code (see .claude/rules/architecture.md). Defaults are localhost-only
with no auth, per the v1 design.
"""

from __future__ import annotations

import math
import os
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field

from mcp_server.approval_mode import ApprovalMode, parse_approval_mode
from mcp_server.bridge_helpers import redact_url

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
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1", "[::1]")

# Environment overrides.
BRIDGE_URL_ENV = "GODOT_MCP_BRIDGE_URL"
# Opt-in shared secret for the bridge handshake (issue #538). Unset = no auth
# (zero-config local dev); when set, both sides must agree.
BRIDGE_TOKEN_ENV = "GODOT_MCP_BRIDGE_TOKEN"  # pragma: allowlist secret (env var name)
# HTTP Host/Origin protection (issue #636). Unset = "auto" (protect loopback);
# set "false" to opt out, or "true"/"strict" to validate every request.
HOST_ORIGIN_PROTECTION_ENV = "GODOT_MCP_HTTP_HOST_ORIGIN_PROTECTION"
# Remote HTTP transport encryption (#882). A non-loopback bind needs TLS, either
# native (cert + key passed to uvicorn) or declared as terminated in front with
# the explicit insecure opt-out.
HTTP_TLS_CERT_ENV = "GODOT_MCP_HTTP_TLS_CERT"
HTTP_TLS_KEY_ENV = "GODOT_MCP_HTTP_TLS_KEY"
HTTP_ALLOW_INSECURE_ENV = "GODOT_MCP_HTTP_ALLOW_INSECURE"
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

    def validate_auth(self) -> None:
        """Refuse a non-loopback bridge bind without a shared token.

        The bridge is a command/control channel; anything that can connect as the
        editor can spoof responses and push approval-mode changes. Loopback is
        allowed without a token; any other bind requires GODOT_MCP_BRIDGE_TOKEN.
        """
        host = urlparse(self.url).hostname or ""
        if host in LOOPBACK_HOSTS or self.auth_token:
            return
        raise ValueError(
            f"Bridge URL '{redact_url(self.url)}' is non-loopback without "
            "GODOT_MCP_BRIDGE_TOKEN. Set a shared GODOT_MCP_BRIDGE_TOKEN on both "
            "server and editor, or bind a loopback host (127.0.0.1/localhost/::1)."
        )


class ServerConfig(BaseModel):
    """Top-level MCP server configuration.

    Transport defaults to ``stdio`` (the spec'd, auth-free local transport);
    ``http`` exposes the server over Streamable HTTP for clients that want a
    long-lived shared server.

    There is one operator-selected ``approval_mode`` (ADR 0002) over the
    per-tool ``safety_class`` + ``dry_run``/``confirm`` rules (issue #14) and
    the optional :class:`~mcp_server.safety.ApprovalGate` backends below. The
    mode decides how much human friction an approval-gated call gets; every
    other gate (toolset, readiness, containment, dry_run) still runs.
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
    # `default` keeps the pre-mode thresholds; one deliberate exception (ADR
    # 0002): a self-minted consent secret no longer skips an enabled guard.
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
    # Remote HTTP transport encryption (#882): native TLS via uvicorn, or an
    # explicit opt-out when a trusted proxy terminates TLS. A non-loopback bind
    # requires one of the two after the token check; loopback is unchanged.
    http_tls_cert: str | None = None
    http_tls_key: str | None = None
    http_allow_insecure: bool = False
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
            http_tls_cert=os.environ.get(HTTP_TLS_CERT_ENV) or None,
            http_tls_key=os.environ.get(HTTP_TLS_KEY_ENV) or None,
            http_allow_insecure=os.environ.get(HTTP_ALLOW_INSECURE_ENV, "").lower()
            in ("1", "true", "yes"),
            http_host_origin_protection=_parse_host_origin_protection(
                os.environ.get(HOST_ORIGIN_PROTECTION_ENV)
            ),
            check_updates=os.environ.get("GODOT_MCP_CHECK_UPDATES", "").lower()
            in ("1", "true", "yes"),
        )

    @property
    def http_tls_enabled(self) -> bool:
        """True when native TLS has both a certificate and a key (#882)."""
        return bool(self.http_tls_cert and self.http_tls_key)

    @property
    def http_bind_is_loopback(self) -> bool:
        """True for the loopback hosts that need neither a token nor TLS (#882)."""
        return self.host in LOOPBACK_HOSTS

    def validate_http_auth(self) -> None:
        """Refuse an unsafe remote HTTP bind (#226/#882).

        Loopback (127.0.0.1 / localhost / ::1) is the default and needs neither a
        token nor TLS. A non-loopback bind exposes code execution (write_script,
        run_and_capture, export), so it requires a bearer token **and** transport
        encryption: native TLS (cert + key) or an explicit
        ``GODOT_MCP_HTTP_ALLOW_INSECURE=true`` for a trusted TLS-terminating
        proxy. Applies regardless of the configured transport: ``create_server``
        exposes ``http_app()`` / ``run(transport="http")`` to embedders, so a
        non-loopback host must never be left unauthenticated.
        """
        if (self.transport == "http" or not self.http_bind_is_loopback) and bool(
            self.http_tls_cert
        ) != bool(self.http_tls_key):
            raise ValueError(
                "Set both GODOT_MCP_HTTP_TLS_CERT and GODOT_MCP_HTTP_TLS_KEY (or neither)."
            )
        if self.http_bind_is_loopback:
            return
        if not self.auth_token:
            raise ValueError(
                f"HTTP transport bound to {self.host} (non-loopback) without "
                "GODOT_MCP_AUTH_TOKEN. Binding off-loopback exposes unauthenticated "
                "code execution. Set GODOT_MCP_AUTH_TOKEN to a bearer token, then "
                "configure TLS (GODOT_MCP_HTTP_TLS_CERT/KEY) or "
                "GODOT_MCP_HTTP_ALLOW_INSECURE=true, or bind 127.0.0.1."
            )
        if not self.http_tls_enabled and not self.http_allow_insecure:
            raise ValueError(
                f"HTTP transport bound to {self.host} (non-loopback) without TLS. A "
                "bearer token over plain HTTP is exposed on the network. Set "
                "GODOT_MCP_HTTP_TLS_CERT and GODOT_MCP_HTTP_TLS_KEY for native TLS, "
                "terminate TLS at a trusted proxy and set "
                "GODOT_MCP_HTTP_ALLOW_INSECURE=true, or bind 127.0.0.1."
            )
