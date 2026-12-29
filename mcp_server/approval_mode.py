"""Operator approval modes (ADR 0002, #903).

The mode is one operator choice over the single approval stage ADR 0001 built.
This module owns the enum and the derived policy; the call-policy stages consult
it. ``default`` keeps the pre-mode thresholds and ``confirm`` fallback; ADR 0002
records the one deliberate exception (a self-minted consent secret no longer
skips an enabled guard).

The policy has no FastMCP or bridge dependency: it answers questions about a
call from configuration plus the tool's safety class/meta.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from mcp_server.config import ServerConfig
    from mcp_server.safety import ApprovalGate


class ApprovalMode(StrEnum):
    """How much human friction an approval-gated call gets (ADR 0002)."""

    ASK = "ask"
    DEFAULT = "default"
    AUTO = "auto"
    YOLO = "yolo"


def parse_approval_mode(value: str) -> ApprovalMode:
    """Parse an operator-supplied mode, failing with the valid set in the message."""
    try:
        return ApprovalMode(value.strip().lower())
    except ValueError:
        valid = ", ".join(mode.value for mode in ApprovalMode)
        raise ValueError(f"Invalid approval mode {value!r}; choose one of: {valid}.") from None


# Least → most restrictive-bypassing. A dock change to a higher rank is a
# loosening and needs a focused editor (ADR 0002 §6); it is a stray-click guard,
# not a security boundary.
_MODE_RANK = {
    ApprovalMode.ASK: 0,
    ApprovalMode.DEFAULT: 1,
    ApprovalMode.AUTO: 2,
    ApprovalMode.YOLO: 3,
}


def is_loosening(current: ApprovalMode, requested: ApprovalMode) -> bool:
    """True when ``requested`` lets more calls through than ``current``."""
    return _MODE_RANK[requested] > _MODE_RANK[current]


def _approval_gated(safety_class: str, meta: dict[str, Any] | None) -> bool:
    # Imported lazily: safety imports the bridge, the bridge imports config, and
    # config imports this module. A module-level import would cycle.
    from mcp_server.safety import approval_gated

    return approval_gated(safety_class, meta)


@dataclass
class ApprovalPolicy:
    """The effective approval policy for one server process.

    Mutable by design: the dock changes ``mode`` at runtime (#978) and both the
    call-policy stages and ``godot_get_server_info`` must see the same object.
    """

    mode: ApprovalMode = ApprovalMode.DEFAULT
    webhook: bool = False
    # GODOT_MCP_APPROVAL_REQUIRE, the pre-mode guard backend.
    guard: bool = False
    # A consent secret or a webhook makes the token the approval (ADR 0001).
    token_approval: bool = False

    @classmethod
    def from_config(
        cls,
        config: ServerConfig,
        approval: ApprovalGate | None = None,
    ) -> ApprovalPolicy:
        """Build the policy from config, preferring an injected gate's backends.

        ``create_server`` accepts an injected ``ApprovalGate`` (tests and
        embedders). Reading its fields, not only the config, keeps the derived
        booleans correct when the two differ.
        """
        webhook = (
            bool(approval.webhook_url) if approval is not None else bool(config.approval_webhook)
        )
        guard = (
            bool(approval.require_approval)
            if approval is not None
            else bool(config.approval_require)
        )
        return cls(
            mode=config.approval_mode,
            webhook=webhook,
            guard=guard,
            token_approval=bool(config.consent_secret or webhook),
        )

    @property
    def asks_mutating(self) -> bool:
        if self.mode is ApprovalMode.ASK:
            return True
        if self.mode is ApprovalMode.DEFAULT:
            return self.webhook or self.guard
        return False

    @property
    def asks_destructive(self) -> bool:
        if self.mode in (ApprovalMode.ASK, ApprovalMode.AUTO):
            return True
        if self.mode is ApprovalMode.DEFAULT:
            return self.webhook or self.guard
        return False

    @property
    def requires_token(self) -> bool:
        return self.token_approval and self.mode is not ApprovalMode.YOLO

    @property
    def token_preclears(self) -> bool:
        """True when a verified token carries a human approval.

        Only a webhook-minted token does. A consent secret alone binds the args
        but is not a human, so it never pre-clears the guard — including under
        `default`, whose pre-mode shortcut let a self-minted token skip an
        explicitly enabled guard (#977). `default` otherwise keeps the pre-mode
        thresholds and `confirm` fallback.
        """
        return self.webhook

    @property
    def confirm_required(self) -> bool:
        # `confirm` is the no-approval accident guard only (ADR 0001).
        return self.mode is ApprovalMode.DEFAULT and not (
            self.token_approval or self.webhook or self.guard
        )

    def asks(self, safety_class: str, meta: dict[str, Any] | None) -> bool:
        """Whether this call must reach a human backend under the current mode."""
        if not _approval_gated(safety_class, meta):
            return False
        if self.mode is ApprovalMode.ASK:
            return True
        if self.mode is ApprovalMode.AUTO:
            # acceptEdits: reversible edits flow; destructive, gated runtime, and
            # code-executing mutating tools (e.g. project tools) ask.
            return safety_class != "mutating" or bool((meta or {}).get("executes_code"))
        if self.mode is ApprovalMode.DEFAULT:
            return self.webhook or self.guard
        return False

    def auto_approves(self, safety_class: str, meta: dict[str, Any] | None) -> bool:
        """Whether yolo bypasses approval for this call (it never bypasses validation)."""
        return self.mode is ApprovalMode.YOLO and _approval_gated(safety_class, meta)
