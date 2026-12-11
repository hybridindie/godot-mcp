"""Durable guard-pattern approval (issues #346, #876, ADR 0001).

The guard is a **backend of the approval stage** in the call-policy pipeline
(:mod:`mcp_server.call_policy`), not an independent middleware. When approval is
configured as ``require_approval`` and no token was presented, the stage calls
:class:`GuardApprover`:

- first round: return an ``InputRequiredResult`` (an elicitation the client
  fulfils and re-calls);
- second round: inspect the answer in ``ctx.input_responses`` to either allow
  the tool or deny it.

This is durable (no server-side state beyond used nonces — the tool name +
params + safety class round-trip through ``request_state``) and works on the
sessionless protocol Godot Editor MCP uses by design (see
``.claude/rules/async-patterns.md``).

Issue #876 binds the approval to the call it approved: ``request_state`` is
sealed with an HMAC-SHA256 under a per-process key, and the continuation round
is denied unless the state is present, verifies, and names the same tool and
canonical params as the call being continued. Without that, one "approve"
answer authorized any arguments the client chose to send with it. The state
also seals an ``exp`` and a ``nonce`` (mirroring ``consent.ConsentManager``),
so an approval expires and can be spent only once.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import time
from collections.abc import Callable
from typing import Any

from fastmcp.server.middleware import MiddlewareContext
from fastmcp.tools.base import InputRequiredToolResult
from mcp.types import ElicitRequest, ElicitRequestFormParams, InputRequiredResult

from mcp_server.consent import canonical_args
from mcp_server.models.envelope import ErrorCode
from mcp_server.safety import ApprovalGate, PreconditionError

# The elicitation key the guard uses for the approve/deny ask. The client's
# answer arrives in ``ctx.input_responses[APPROVE_KEY]`` on the next round.
APPROVE_KEY = "approve"

# JSON Schema for the elicitation: a single boolean "approve" field. The
# client renders this as a yes/no form (or, for a programmatic handler, a
# typed ElicitResult(approve=bool)).
_APPROVE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"approve": {"type": "boolean", "title": "Approve"}},
    "required": ["approve"],
}


# The field in ``request_state`` holding the HMAC over the other fields.
_SIG_KEY = "sig"

# A well-formed ``sig``: SHA-256 hexdigest. Checked before any comparison so a
# client-controlled value (non-ASCII, lone surrogate) can only fail closed.
_SIG_RE = re.compile(r"[0-9a-f]{64}")

# How long an approval may sit before its continuation is refused (matches the
# consent token TTL in ``consent.py``).
_DEFAULT_TTL_SECONDS = 120.0


def _canonical(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")


def _sign(key: bytes, payload: dict[str, Any]) -> str:
    return hmac.new(key, _canonical(payload), hashlib.sha256).hexdigest()


def seal_request_state(key: bytes, payload: dict[str, Any]) -> str:
    """Seal ``payload`` as JSON plus an HMAC-SHA256 ``sig`` over its canonical form.

    The state stays readable JSON (clients may show it), but any edit to the
    tool, class or params breaks the signature.
    """
    normalized: dict[str, Any] = json.loads(_canonical(payload))
    return json.dumps({**normalized, _SIG_KEY: _sign(key, normalized)}, sort_keys=True)


def unseal_request_state(key: bytes, state: str | None) -> dict[str, Any] | None:
    """Return the sealed payload, or ``None`` when absent, malformed or tampered."""
    if not state or not isinstance(state, str):
        return None
    try:
        payload = json.loads(state)
    except (ValueError, RecursionError):
        # RecursionError: a deeply nested client-supplied state.
        return None
    if not isinstance(payload, dict):
        return None
    signature = payload.pop(_SIG_KEY, None)
    if not isinstance(signature, str) or not _SIG_RE.fullmatch(signature):
        return None
    try:
        # Re-serializing the client-controlled payload can hit the encoder's
        # recursion budget even though it parsed (#918).
        expected = _sign(key, payload)
    except (ValueError, RecursionError):
        return None
    if not hmac.compare_digest(expected, signature):
        return None
    return payload


def _build_input_required(
    tool_name: str,
    safety_class: str,
    params: dict[str, Any],
    *,
    key: bytes,
    expires_at: float,
) -> InputRequiredToolResult:
    """Build the guard's first-round result: an elicitation asking the client
    to approve or deny the call. The tool name + params + safety_class, an
    expiry and a fresh nonce are sealed into ``request_state`` under ``key`` so
    the second round can check the continuation is the call that was approved,
    still fresh and not yet spent, without server-side state beyond used nonces.
    """
    message = f"Approve {tool_name} ({safety_class})? params={json.dumps(params, default=str)}"
    request_state = seal_request_state(
        key,
        {
            "tool": tool_name,
            "safety_class": safety_class,
            "params": params,
            "exp": expires_at,
            "nonce": secrets.token_urlsafe(12),
        },
    )
    elicitation = ElicitRequest(
        method="elicitation/create",
        params=ElicitRequestFormParams(
            mode="form", message=message, requested_schema=_APPROVE_SCHEMA
        ),
    )
    return InputRequiredToolResult(
        InputRequiredResult(
            input_requests={APPROVE_KEY: elicitation},
            request_state=request_state,
        )
    )


class GuardApprover:
    """One round of the durable guard-pattern approval (issues #346/#876).

    Returns an ``InputRequiredResult`` on the first round, ``None`` when the
    continuation approves this exact call, and raises a structured
    ``ToolError(APPROVAL_DENIED)`` for a decline, cancel or binding mismatch.
    """

    # Cap the spent-nonce set so a flood of approvals cannot grow it without
    # bound; expired entries are pruned first, and a still-full set denies the
    # continuation rather than evicting a live nonce (which could be replayed).
    _MAX_USED = 10_000

    def __init__(
        self,
        approval: ApprovalGate,
        *,
        ttl_seconds: float = _DEFAULT_TTL_SECONDS,
        clock: Callable[[], float] = time.time,
        max_used: int = _MAX_USED,
    ) -> None:
        self._approval = approval
        # Per-process key: a restart invalidates in-flight approvals, which
        # fails closed (the client is asked again).
        self._state_key = secrets.token_bytes(32)
        self._ttl = ttl_seconds
        self._clock = clock
        self._max_used = max_used
        # nonce -> exp of each approval already spent (replay prevention).
        self._used: dict[str, float] = {}

    async def approve(
        self,
        context: MiddlewareContext[Any],
        safety_class: str,
        args: dict[str, Any],
        *,
        force: bool = False,
    ) -> Any | None:
        """Run one guard round; ``None`` means the call may proceed.

        ``force`` is set by the ``ask``/``auto`` modes, where the mode itself
        requires a human even when ``GODOT_MCP_APPROVAL_REQUIRE`` is unset
        (ADR 0002).
        """
        if not (force or self._approval.require_approval):
            return None
        fctx = getattr(context, "fastmcp_context", None)
        if fctx is None:
            if force:
                # ask/auto require a human; a call with no context to elicit from
                # must fail closed rather than run unapproved (ADR 0002).
                raise PreconditionError(
                    "This approval mode needs a client that can fulfil an "
                    "elicitation request; the call was not executed.",
                    required="human_approval",
                    error=ErrorCode.APPROVAL_DENIED,
                ).as_tool_error()
            return None
        responses = fctx.input_responses
        name = getattr(context.message, "name", "<unknown>")

        # First round: no answers yet → ask the client to approve.
        if responses is None:
            return _build_input_required(
                name,
                safety_class,
                args,
                key=self._state_key,
                expires_at=self._clock() + self._ttl,
            )

        # Continuation round: the client has answered. Read the approve field.
        answer = responses.get(APPROVE_KEY)
        approved = False
        if answer is not None and getattr(answer, "action", None) == "accept":
            content = getattr(answer, "content", None) or {}
            approved = bool(content.get("approve", False))

        # #876: the answer only counts for the exact call it was asked about.
        if approved and not self._state_matches(context, fctx, safety_class):
            raise PreconditionError(
                f"'{name}' continuation does not match the approved "
                "call (missing, tampered, expired, already used, approval store full, or "
                "different tool/params/safety class). Call the tool "
                "again without input responses to request a fresh approval.",
                required="human_approval",
                error=ErrorCode.APPROVAL_DENIED,
            ).as_tool_error()

        if not approved:
            # Decline, cancel, or an explicit "approve: false" all deny. The
            # error is a structured PreconditionError → ToolError so the agent
            # gets an actionable message instead of a stack trace.
            raise PreconditionError(
                f"'{name}' was denied by the human approver.",
                required="human_approval",
                error=ErrorCode.APPROVAL_DENIED,
            ).as_tool_error()

        # Approved — the pipeline invokes the tool. The tool's own
        # ``confirm``/precondition gates still run in its body.
        return None

    def _state_matches(self, context: Any, fctx: Any, safety_class: str) -> bool:
        """True when the sealed ``request_state`` names this tool, params and
        safety class, has not expired, and its nonce is unspent. Spends the
        nonce on success, so the same approval cannot run the tool twice.
        """
        payload = unseal_request_state(self._state_key, getattr(fctx, "request_state", None))
        if payload is None:
            return False
        params = payload.get("params")
        if payload.get("tool") != context.message.name or not isinstance(params, dict):
            return False
        if payload.get("safety_class") != safety_class:
            return False
        try:
            sealed_args = canonical_args(params)
            called_args = canonical_args(context.message.arguments or {})
        except (ValueError, RecursionError):
            return False
        if not hmac.compare_digest(sealed_args, called_args):
            return False
        exp = payload.get("exp")
        nonce = payload.get("nonce")
        # bool is an int subclass; a sealed True is not an expiry.
        if isinstance(exp, bool) or not isinstance(exp, (int, float)):
            return False
        if not isinstance(nonce, str) or not nonce:
            return False
        now = self._clock()
        if exp < now or nonce in self._used:
            return False
        self._prune(now)
        if len(self._used) >= self._max_used:
            # Fail closed (#918): every spent nonce is still live, and evicting
            # one would let its approval be replayed.
            return False
        self._used[nonce] = float(exp)
        return True

    def _prune(self, now: float) -> None:
        """Drop spent nonces whose approval has expired (it can't verify anyway)."""
        for nonce in [n for n, exp in self._used.items() if exp < now]:
            self._used.pop(nonce, None)
