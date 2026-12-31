"""One call-policy pipeline for ``tools/call`` (ADR 0001, issue #967).

The tools/call boundary used to cross nine FastMCP middlewares, six of which
called ``ctx.fastmcp.get_tool(name)`` and re-read ``message.arguments``. The
order that made them correct was a comment in ``create_server``; the #872
coercion-order bug came from exactly that.

:class:`CallPolicyMiddleware` is now the only FastMCP middleware on the call
path. It resolves the tool (and its effective safety class) **once** into a
:class:`CallPlan`, then runs one explicit, ordered list of plain async stages
(:data:`STAGES`). Stages are functions over the plan and are unit-testable by
name; the middleware is only the FastMCP adapter and the error-shaping boundary.

The order is the ADR's table: resolve → coerce → toolset → undeclared →
readiness → consent → approval → invoke → receipt. Any error raised by a stage
or by the tool body is shaped into the structured tool-error envelope by the
adapter.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from fastmcp.exceptions import ToolError
from fastmcp.exceptions import ValidationError as FastMCPValidationError
from fastmcp.server.middleware import Middleware, MiddlewareContext

from mcp_server.agent_error_middleware import (
    error_result,
    undeclared_arguments,
    undeclared_result,
    unknown_from_message,
)
from mcp_server.agent_errors import AgentToolError
from mcp_server.approval_middleware import GuardApprover
from mcp_server.approval_mode import ApprovalMode, ApprovalPolicy
from mcp_server.bridge import Bridge
from mcp_server.coercion_middleware import coerce_arguments
from mcp_server.consent import ConsentError, ConsentGrant, ConsentManager, canonical_args
from mcp_server.models.envelope import NextCall
from mcp_server.receipt_middleware import apply_receipt
from mcp_server.resources.context import SCENE_CURRENT_URI, SCENE_TREE_URI
from mcp_server.result_validation_middleware import (
    as_result_validation_error,
    format_result_validation_error,
    model_name,
)
from mcp_server.safety import ApprovalGate, PreconditionError
from mcp_server.subcommand_policy import effective_policy
from mcp_server.suggestions import suggest
from mcp_server.tools.consent import DESCRIBE_TOOL
from mcp_server.toolset_middleware import ToolsetMiddleware

if TYPE_CHECKING:
    from mcp_server.subscriptions import ServerSubscriptionHub

logger = logging.getLogger(__name__)

_READY_MUTATING = ("mutating", "destructive")
_DRY_RUN_TRUE = {"1", "t", "true", "y", "yes", "on"}


def _is_dry_run(args: dict[str, Any]) -> bool:
    """Whether a call is a preview, matching Pydantic's bool coercion.

    Gates run before FastMCP validates/coerces arguments, so a raw falsey
    string (``"0"``/``"no"``/``"off"``) must not read as truthy and skip
    approval. Unknown strings are treated as non-preview (fail closed) so the
    normal validation error still follows the gates.
    """
    value = args.get("dry_run")
    if isinstance(value, str):
        return value.strip().lower() in _DRY_RUN_TRUE
    return bool(value)


@dataclass
class CallPlan:
    """Everything the stages need, resolved once for one ``tools/call``."""

    name: str
    tool: Any | None
    args: dict[str, Any]
    safety_class: str | None
    effective_safety_class: str | None = None
    effective_meta: dict[str, Any] | None = None
    # A consent token already carries the human approval for this exact call.
    precleared: bool = False
    # yolo bypassed approval for this call (audit line + receipt flag).
    auto_approved: bool = False
    # A verified consent token, spent only when the tool actually runs (#977).
    consent_grant: ConsentGrant | None = None


@dataclass(frozen=True)
class CallServices:
    """Per-server dependencies the stages use (no per-call lookups)."""

    toolset: ToolsetMiddleware
    bridge: Bridge
    consent: ConsentManager
    approval: ApprovalGate
    guard: GuardApprover
    # ADR 0002: the one policy shared with godot_get_server_info (and, later,
    # the dock control). Stages ask the policy, never ad-hoc config booleans.
    policy: ApprovalPolicy = field(default_factory=ApprovalPolicy)
    # #880: resource subscribers are notified after a successful mutation.
    resources: ServerSubscriptionHub | None = None


@dataclass
class CallRun:
    """One pass through the pipeline: the context, plan and result slot."""

    context: Any
    call_next: Any
    services: CallServices
    plan: CallPlan | None = None
    result: Any = None
    early: Any = None


async def resolve_stage(run: CallRun) -> None:
    """Stage 1: resolve the tool once (the only ``get_tool`` for this call)."""
    context = run.context
    message = context.message
    name = getattr(message, "name", "")
    args = dict(getattr(message, "arguments", None) or {})
    fctx = getattr(context, "fastmcp_context", None)
    fastmcp = getattr(fctx, "fastmcp", None) if fctx is not None else None

    tool: Any | None = None
    if fastmcp is not None:
        try:
            tool = await fastmcp.get_tool(name)
        except ToolError:
            # FastMCP's own no-such-tool signal; its normal not-found path
            # reports it, so the gates pass through.
            tool = None
        except Exception as exc:
            # Fail closed: without the resolved tool the policy cannot evaluate
            # its toolset, undeclared-arg, consent or approval gates, so refuse
            # the call instead of letting it bypass them.
            logger.error(
                "unexpected error looking up tool %r; refusing the call because "
                "policy gates could not be evaluated",
                name,
                exc_info=True,
            )
            raise AgentToolError(
                "INTERNAL_ERROR",
                f"Could not resolve tool '{name}' to evaluate safety policy; the call was refused. "
                "Retry, or check the server log for the lookup failure.",
                required="tool_lookup",
            ) from exc

    safety_class = (getattr(tool, "meta", None) or {}).get("safety_class") if tool else None
    run.plan = CallPlan(
        name=name,
        tool=tool,
        args=args,
        safety_class=safety_class,
        effective_safety_class=safety_class,
    )


async def coerce_stage(run: CallRun) -> None:
    """Stage 2: repair stringified arguments before any gate reads them (#872)."""
    plan = _plan(run)
    if plan.tool is None or not plan.args:
        return
    try:
        coerced = coerce_arguments(getattr(plan.tool, "parameters", None), plan.args)
    except Exception:
        # Fail-open for coercion itself, but never skip the effective-class
        # escalation below: a coercion failure must not turn a destructive
        # batch into a mutating one.
        logger.debug("argument coercion skipped for %s", plan.name, exc_info=True)
    else:
        if coerced != plan.args:
            plan.args = coerced
            run.context.message.arguments = coerced

    # The batch tool's effective class depends on its (now canonical) entries.
    fctx = getattr(run.context, "fastmcp_context", None)
    fastmcp = getattr(fctx, "fastmcp", None) if fctx is not None else None
    if fastmcp is None:
        return
    try:
        effective, effective_meta = await effective_policy(fastmcp, plan.tool, plan.args)
        plan.effective_safety_class = effective
        plan.effective_meta = effective_meta
    except Exception:
        plan.effective_safety_class = plan.safety_class
        plan.effective_meta = dict(getattr(plan.tool, "meta", None) or {})


async def gate_toolset_stage(run: CallRun) -> None:
    """Stage 3: refuse a tool whose toolset is disabled (#877)."""
    plan = _plan(run)
    if plan.tool is None or run.services.toolset.is_visible(plan.tool):
        return
    tags = set(getattr(plan.tool, "tags", set()) or set()) - {"core"}
    category = next(iter(tags), None)
    raise AgentToolError(
        "PRECONDITION_FAILED",
        f"Tool '{plan.name}' is not enabled. "
        f"Call godot_list_toolsets() to see available toolsets, then "
        f"godot_enable_toolset(category) to expose its tools.",
        required="toolset",
        next_call=(
            NextCall(
                tool="godot_enable_toolset",
                args={"category": category},
                reason=f"enable the '{category}' toolset",
            )
            if category
            else None
        ),
    )


async def gate_undeclared_stage(run: CallRun) -> None:
    """Stage 4: refuse argument names absent from the tool's input schema (#877)."""
    plan = _plan(run)
    if plan.tool is None or not plan.args:
        return
    schema = getattr(plan.tool, "parameters", None)
    if not isinstance(schema, dict) or schema.get("additionalProperties") not in (None, False):
        return
    declared = schema.get("properties") or {}
    undeclared = [name for name in plan.args if name != "consent" and name not in declared]
    if not undeclared:
        return
    accepted = list(declared.keys())
    # Only offer a rename when a single unknown remains; otherwise the suggested
    # call would still carry the other undeclared names and fail again.
    rename = undeclared[0] if len(undeclared) == 1 else ""
    next_call = _renamed_next_call(plan, rename, accepted)
    run.early = undeclared_result(plan.name, undeclared, accepted, next_call)


async def gate_readiness_stage(run: CallRun) -> None:
    """Stage 5: refuse a mutating call while the editor is not ready (#762)."""
    plan = _plan(run)
    if plan.tool is None or plan.safety_class not in _READY_MUTATING:
        return
    if _is_dry_run(plan.args):
        return
    status = run.services.bridge.editor_status
    if status == "stale":
        raise AgentToolError(
            "BRIDGE_DISCONNECTED",
            "The editor stopped responding (no heartbeat within 5s) — re-open Godot "
            "and check the addon's status dock.",
            required="bridge_connected",
            next_call=NextCall(
                tool="godot_health_check",
                args={},
                reason="check whether the editor is reachable",
            ),
        )
    if status in ("importing", "modal", "busy"):
        raise AgentToolError(
            "EDITOR_BUSY",
            f"The editor is {status}; this mutating call was not sent. "
            "Wait for it to finish and retry.",
            required="editor_ready",
            next_call=NextCall(
                tool="godot_health_check",
                args={},
                reason=f"check the editor status (currently {status})",
            ),
        )


async def gate_consent_stage(run: CallRun) -> None:
    """Stage 6a: verify a consent token, or require one (#759, ADR 0002)."""
    plan = _plan(run)
    safety_class = plan.effective_safety_class or plan.safety_class
    if plan.tool is None or safety_class != "destructive":
        return

    policy = run.services.policy
    if policy.mode is ApprovalMode.YOLO:
        # yolo skips the token requirement; the approval stage still injects
        # confirm and records the bypass.
        plan.args.pop("consent", None)
        run.context.message.arguments = plan.args
        return

    if _is_dry_run(plan.args):
        # Previews never mutate; the approval gate short-circuits them too.
        plan.args.pop("consent", None)
        run.context.message.arguments = plan.args
        return

    token = plan.args.pop("consent", None)
    if policy.token_approval:
        if not token:
            run.context.message.arguments = plan.args
            raise _consent_error(plan, _token_approval_hint(run.services))
        try:
            # Do not spend the token here: a call that still has a guard round to
            # survive is replayed after the elicitation, and a spent token would
            # be rejected as a replay on the second round (#977). invoke spends
            # it only when the tool actually runs.
            plan.consent_grant = run.services.consent.verify(
                plan.name, plan.args, str(token), consume=False
            )
        except ConsentError as exc:
            raise _consent_error(plan, exc.hint) from exc
        _inject_confirm(plan)
        run.context.message.arguments = plan.args
        # A webhook-minted token always carries human approval; `default` also
        # keeps the pre-mode rule where any verified token pre-cleared. ask/auto
        # require the webhook because a consent secret alone is not a human.
        plan.precleared = policy.token_preclears
        return

    # No token-based approval: strip a stale token and let the guard or the
    # tool's own confirm gate run.
    run.context.message.arguments = plan.args


async def gate_approval_stage(run: CallRun) -> None:
    """Stage 6b: route the call through the configured approver (ADR 0002)."""
    plan = _plan(run)
    if plan.tool is None or plan.precleared or _is_dry_run(plan.args):
        return

    safety_class = plan.effective_safety_class or plan.safety_class or ""
    meta = (
        plan.effective_meta if plan.effective_meta is not None else getattr(plan.tool, "meta", None)
    )
    policy = run.services.policy

    if policy.auto_approves(safety_class, meta):
        plan.auto_approved = True
        _inject_confirm(plan)
        run.context.message.arguments = plan.args
        _log_yolo_bypass(plan, safety_class)
        await _push_policy_event(run, plan, safety_class)
        return

    if not policy.asks(safety_class, meta):
        return

    approval = run.services.approval
    if approval.webhook_url:
        try:
            await approval.require(plan.name, safety_class, plan.args)
        except PreconditionError as exc:
            raise exc.as_tool_error() from exc
        _inject_confirm(plan)
        run.context.message.arguments = plan.args
        return

    # ask/auto force the guard even when GODOT_MCP_APPROVAL_REQUIRE is unset.
    # `default` relies on the gate's own require_approval, preserving its
    # no-context pass-through; the forced modes fail closed without a context.
    result = await run.services.guard.approve(
        run.context,
        safety_class,
        plan.args,
        force=policy.mode in (ApprovalMode.ASK, ApprovalMode.AUTO),
    )
    if result is not None:
        run.early = result
        return
    # The human approved this exact call; confirm is not a second gate.
    _inject_confirm(plan)
    run.context.message.arguments = plan.args


async def invoke_stage(run: CallRun) -> None:
    """Stage 7: invoke the tool, mapping result-model failures (#567)."""
    plan = _plan(run)
    if plan.consent_grant is not None:
        try:
            run.services.consent.consume(plan.consent_grant)
        except ConsentError as exc:
            # A concurrent call spent the token between verify and invoke.
            raise _consent_error(plan, exc.hint) from exc
    try:
        run.result = await run.call_next(run.context)
    except Exception as exc:
        # pydantic's ValidationError only — FastMCP's request-side
        # ``fastmcp.exceptions.ValidationError`` is a different type. On FastMCP
        # 4.1 a body-side error arrives wrapped as ``_ToolBodyError``; unwrap it.
        validation_exc = as_result_validation_error(exc)
        if validation_exc is None:
            raise
        tool = _plan(run).name
        model = model_name(validation_exc)
        logger.error(
            "result-model validation failed for tool %s (model %s)",
            tool,
            model,
            exc_info=True,
        )
        raise ToolError(format_result_validation_error(tool, model, validation_exc)) from exc


async def receipt_stage(run: CallRun) -> None:
    """Stage 8: fill the coarse receipt on a successful mutation (#756)."""
    run.result = apply_receipt(_plan(run), run.result)


async def notify_stage(run: CallRun) -> None:
    """Stage 9: tell resource subscribers a mutation may have changed them (#880)."""
    plan = _plan(run)
    resources = run.services.resources
    if resources is None or plan.safety_class not in ("mutating", "destructive"):
        return
    if _is_dry_run(plan.args) or getattr(run.result, "is_error", False):
        return
    for uri in (SCENE_CURRENT_URI, SCENE_TREE_URI):
        await resources.publish_resource_updated(uri)


STAGES = (
    resolve_stage,
    coerce_stage,
    gate_toolset_stage,
    gate_undeclared_stage,
    gate_readiness_stage,
    gate_consent_stage,
    gate_approval_stage,
    invoke_stage,
    receipt_stage,
    notify_stage,
)


class CallPolicyMiddleware(Middleware):
    """The single FastMCP adapter around :data:`STAGES`."""

    def __init__(self, services: CallServices) -> None:
        self.services = services

    async def on_list_tools(self, context: MiddlewareContext, call_next: Any) -> Any:
        # Single implementation of the listing filter lives with the state.
        return await self.services.toolset.on_list_tools(context, call_next)

    async def on_call_tool(self, context: MiddlewareContext, call_next: Any) -> Any:
        run = CallRun(context=context, call_next=call_next, services=self.services)
        try:
            for stage in STAGES:
                await stage(run)
                if run.early is not None:
                    return run.early
            return run.result
        except AgentToolError as exc:
            return error_result(str(exc), exc.structured_payload())
        except FastMCPValidationError as exc:
            undeclared = undeclared_arguments(exc)
            if not undeclared:
                raise
            return _request_undeclared_result(run, undeclared)
        except ToolError as exc:
            # FastMCP masks a TransformedTool's plain TypeError into a
            # ToolError; recover the unknown-argument case from the text.
            undeclared = unknown_from_message(str(exc))
            if not undeclared:
                raise
            return _request_undeclared_result(run, undeclared)


def _plan(run: CallRun) -> CallPlan:
    plan = run.plan
    if plan is None:  # pragma: no cover - resolve always runs first
        raise RuntimeError("call-policy plan resolved out of order")
    return plan


def _inject_confirm(plan: CallPlan) -> None:
    props = (getattr(plan.tool, "parameters", None) or {}).get("properties") or {}
    if "confirm" in props:
        plan.args["confirm"] = True


def _args_digest(plan: CallPlan) -> str:
    """A stable hash of the effect args — correlation without leaking values."""
    return hashlib.sha256(canonical_args(plan.args).encode("utf-8")).hexdigest()


def _log_yolo_bypass(plan: CallPlan, safety_class: str) -> None:
    """Record one yolo bypass without leaking arguments (#977, ADR 0002)."""
    logger.info(
        "yolo auto-approved an approval-gated call",
        extra={
            "tool": plan.name,
            "safety_class": safety_class,
            "args_digest": _args_digest(plan),
        },
    )


async def _push_policy_event(run: CallRun, plan: CallPlan, safety_class: str) -> None:
    """Best-effort dock log line for a yolo bypass (#978); never fails the call."""
    try:
        await run.services.bridge.notify(
            "cmd_policy_event",
            {
                "tool": plan.name,
                "safety_class": safety_class,
                "args_digest": _args_digest(plan),
            },
        )
    except Exception:
        logger.debug("policy event push to addon failed", exc_info=True)


def _token_approval_hint(services: CallServices) -> str:
    mechanism = "a webhook" if services.approval.webhook_url else "a consent secret"
    return (
        f"Approval is configured ({mechanism}) for destructive calls. Call "
        f"{DESCRIBE_TOOL}(tool, args) with the exact arguments, then pass its "
        "token as consent. confirm=True alone is not the approval."
    )


def _consent_error(plan: CallPlan, hint: str) -> AgentToolError:
    clean = {k: v for k, v in plan.args.items() if k not in ("consent", "confirm")}
    return AgentToolError(
        "CONSENT_MISMATCH",
        hint,
        required="consent",
        next_call=NextCall(
            tool=DESCRIBE_TOOL,
            args={"tool": plan.name, "args": clean},
            reason="mint a consent token for these exact arguments",
        ),
    )


def _renamed_next_call(plan: CallPlan, undeclared: str, accepted: list[str]) -> NextCall | None:
    if not accepted or not undeclared:
        return None
    closest = suggest(undeclared, accepted, n=1)
    if not closest:
        return None
    args = dict(plan.args)
    value = args.pop(undeclared, None)
    if value is None:
        return None
    args[closest[0]] = value
    return NextCall(
        tool=plan.name,
        args=args,
        reason=f"rename '{undeclared}' to '{closest[0]}'",
    )


def _request_undeclared_result(run: CallRun, undeclared: list[str]) -> Any:
    plan = run.plan
    name = plan.name if plan is not None else getattr(run.context.message, "name", "<unknown>")
    schema = getattr(plan.tool, "parameters", None) if plan and plan.tool else None
    accepted = list(((schema or {}).get("properties") or {}).keys())
    rename = undeclared[0] if len(undeclared) == 1 else ""
    next_call = _renamed_next_call(plan, rename, accepted) if plan is not None else None
    return undeclared_result(name, undeclared, accepted, next_call)
