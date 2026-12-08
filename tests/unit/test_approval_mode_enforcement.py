"""Unit: the approval stage follows the operator mode (ADR 0002, #977).

The mode is the decision; this file pins the stage wiring for every
mode × safety class × backend cell, plus the two edge cases the ADR calls out:
a consent secret alone never satisfies ``ask``/``auto``, and a token is spent
only when the tool actually runs (so the guard round-trip can replay it).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from mcp_server.agent_errors import AgentToolError
from mcp_server.approval_middleware import GuardApprover
from mcp_server.approval_mode import ApprovalMode, ApprovalPolicy
from mcp_server.call_policy import (
    CallPlan,
    CallRun,
    CallServices,
    gate_approval_stage,
    gate_consent_stage,
    invoke_stage,
)
from mcp_server.config import ServerConfig
from mcp_server.consent import ConsentManager
from mcp_server.models.approval import ApprovalResponse
from mcp_server.receipt_middleware import apply_receipt
from mcp_server.safety import ApprovalGate
from mcp_server.toolset_middleware import ToolsetMiddleware


class _Tool:
    """The minimum a tool needs for the policy stages."""

    def __init__(self, safety_class: str, meta: dict[str, str] | None = None) -> None:
        self.name = "godot_test_tool"
        self.meta = {"safety_class": safety_class, **(meta or {})}
        self.tags = {"core"}
        # Mirror the real surface: destructive and gated runtime tools declare
        # `confirm`; mutating tools do not.
        declares_confirm = safety_class == "destructive" or bool(
            (meta or {}).get("writes_disk") or (meta or {}).get("executes_code")
        )
        self.parameters = {
            "type": "object",
            "properties": {"confirm": {"type": "boolean"}} if declares_confirm else {},
        }


def _poster(seen: list[Any]) -> Any:
    async def poster(url: str, request: Any, timeout: float) -> ApprovalResponse:
        seen.append(request)
        return ApprovalResponse(approved=True)

    return poster


def _services(mode: str, backend: str) -> tuple[CallServices, ConsentManager, list[Any]]:
    return _services_with(
        mode,
        webhook=backend == "webhook",
        secret=backend in ("token", "webhook"),
        guard=backend == "guard",
    )


def _services_with(
    mode: str, *, webhook: bool = False, secret: bool = False, guard: bool = False
) -> tuple[CallServices, ConsentManager, list[Any]]:
    seen: list[Any] = []
    webhook_url = "http://hook" if webhook else None
    approval = ApprovalGate(
        webhook_url=webhook_url,
        poster=_poster(seen),
        require_approval=guard,
    )
    config = ServerConfig(
        approval_mode=ApprovalMode(mode),
        approval_webhook=webhook_url,
        consent_secret="s" if secret else None,
        approval_require=guard,
    )
    policy = ApprovalPolicy.from_config(config, approval)
    manager = ConsentManager(secret=b"test-secret")
    services = CallServices(
        toolset=ToolsetMiddleware(),
        bridge=SimpleNamespace(editor_status="ready"),  # type: ignore[arg-type]
        consent=manager,
        approval=approval,
        guard=GuardApprover(approval),
        policy=policy,
    )
    return services, manager, seen


def _run(
    services: CallServices,
    safety_class: str,
    *,
    meta: dict[str, str] | None = None,
    args: dict[str, Any] | None = None,
    fctx: bool = True,
) -> CallRun:
    arguments = dict(args or {})
    plan = CallPlan(
        name="godot_test_tool",
        tool=_Tool(safety_class, meta),
        args=arguments,
        safety_class=safety_class,
        effective_safety_class=safety_class,
    )
    context = SimpleNamespace(
        message=SimpleNamespace(name=plan.name, arguments=arguments),
        fastmcp_context=(
            SimpleNamespace(input_responses=None, request_state=None) if fctx else None
        ),
    )
    return CallRun(context=context, call_next=None, services=services, plan=plan)


_CLASSES: list[tuple[str, dict[str, str] | None]] = [
    ("read_only", None),
    ("mutating", None),
    ("destructive", None),
    ("runtime", {"writes_disk": "true"}),
    ("runtime", None),
]
_BACKENDS = ("none", "token", "webhook", "guard")


def _gated(safety_class: str, meta: dict[str, str] | None) -> bool:
    return safety_class in ("mutating", "destructive") or bool(
        (meta or {}).get("writes_disk") or (meta or {}).get("executes_code")
    )


@pytest.mark.parametrize("mode", list(ApprovalMode))
@pytest.mark.parametrize(("safety_class", "meta"), _CLASSES)
@pytest.mark.parametrize("backend", _BACKENDS)
async def test_stage_follows_the_mode_matrix(
    mode: ApprovalMode,
    safety_class: str,
    meta: dict[str, str] | None,
    backend: str,
) -> None:
    gated = _gated(safety_class, meta)
    if mode is ApprovalMode.ASK:
        asks = gated
    elif mode is ApprovalMode.AUTO:
        asks = gated and safety_class != "mutating"
    elif mode is ApprovalMode.DEFAULT:
        asks = gated and backend in ("webhook", "guard")
    else:
        asks = False
    token_required = (
        safety_class == "destructive"
        and backend in ("token", "webhook")
        and mode is not ApprovalMode.YOLO
    )

    services, manager, seen = _services(mode.value, backend)
    args: dict[str, Any] = {}
    if token_required:
        token, _ = manager.mint("godot_test_tool", {})
        args["consent"] = token
    run = _run(services, safety_class, meta=meta, args=args)

    await gate_consent_stage(run)
    await gate_approval_stage(run)

    if mode is ApprovalMode.YOLO:
        assert run.plan is not None
        assert run.plan.auto_approved is gated
        assert run.early is None and seen == []
        if gated and safety_class in ("destructive", "runtime"):
            # Destructive and gated runtime tools declare confirm; yolo injects it.
            assert run.plan.args["confirm"] is True
        else:
            # Mutating/read-only tools must not receive a stray confirm argument.
            assert "confirm" not in run.plan.args
        return

    assert run.plan is not None
    assert (run.plan.consent_grant is not None) is token_required
    if safety_class == "destructive" and backend == "webhook":
        # The webhook mints the token at describe time, so the call is precleared
        # and must not ask a second time.
        assert run.plan.precleared is True
        assert seen == []
        assert run.early is None
        return
    if asks:
        if backend == "webhook":
            assert len(seen) == 1
        else:
            assert run.early is not None
    else:
        assert run.early is None and seen == []


async def test_ask_forces_the_guard_with_no_approval_config() -> None:
    services, _, _ = _services("ask", "none")
    run = _run(services, "mutating")
    await gate_approval_stage(run)
    assert run.early is not None


async def test_ask_without_a_context_fails_closed() -> None:
    services, _, _ = _services("ask", "none")
    run = _run(services, "mutating", fctx=False)
    with pytest.raises(AgentToolError) as exc:
        await gate_approval_stage(run)
    assert exc.value.code == "APPROVAL_DENIED"


async def test_default_guard_without_a_context_keeps_the_pass_through() -> None:
    """Only the forced modes fail closed; `default` keeps the #346 behavior."""
    services, _, _ = _services("default", "guard")
    run = _run(services, "mutating", fctx=False)
    await gate_approval_stage(run)
    assert run.early is None


async def test_default_with_a_secret_keeps_the_precleared_token() -> None:
    """`default` keeps the pre-mode rule: any verified token pre-clears the guard."""
    services, manager, _ = _services_with("default", secret=True, guard=True)
    token, _ = manager.mint("godot_test_tool", {})
    run = _run(services, "destructive", args={"consent": token})
    await gate_consent_stage(run)
    await gate_approval_stage(run)
    assert run.plan is not None
    assert run.plan.precleared is True
    assert run.early is None


async def test_ask_with_a_secret_and_guard_still_asks() -> None:
    """ask does not treat a consent secret as a human, even with the guard enabled."""
    services, manager, _ = _services_with("ask", secret=True, guard=True)
    token, _ = manager.mint("godot_test_tool", {})
    run = _run(services, "destructive", args={"consent": token})
    await gate_consent_stage(run)
    await gate_approval_stage(run)
    assert run.plan is not None
    assert run.plan.precleared is False
    assert run.early is not None


async def test_auto_does_not_ask_for_mutating_even_with_a_webhook() -> None:
    services, _, seen = _services("auto", "webhook")
    run = _run(services, "mutating")
    await gate_approval_stage(run)
    assert run.early is None
    assert seen == []


async def test_default_with_a_webhook_still_asks_for_mutating() -> None:
    services, _, seen = _services("default", "webhook")
    run = _run(services, "mutating")
    await gate_approval_stage(run)
    assert len(seen) == 1


async def test_bare_confirm_does_not_satisfy_ask() -> None:
    services, _, _ = _services("ask", "none")
    run = _run(services, "destructive", args={"confirm": True})
    await gate_approval_stage(run)
    assert run.early is not None, "ask must still elicit; confirm is self-set"


async def test_missing_token_under_ask_is_a_consent_mismatch() -> None:
    services, _, _ = _services("ask", "token")
    run = _run(services, "destructive")
    with pytest.raises(AgentToolError) as exc:
        await gate_consent_stage(run)
    assert exc.value.code == "CONSENT_MISMATCH"
    assert exc.value.next_call is not None
    assert exc.value.next_call.tool == "godot_describe_tool"


async def test_yolo_logs_one_bypass_and_only_for_gated_calls(
    caplog: pytest.LogCaptureFixture,
) -> None:
    services, _, _ = _services("yolo", "none")
    with caplog.at_level("INFO", logger="mcp_server.call_policy"):
        await gate_approval_stage(_run(services, "read_only"))
        await gate_approval_stage(_run(services, "destructive"))

    records = [
        r for r in caplog.records if r.message == "yolo auto-approved an approval-gated call"
    ]
    assert len(records) == 1
    assert records[0].__dict__["safety_class"] == "destructive"
    digest = records[0].__dict__["args_digest"]
    assert isinstance(digest, str) and len(digest) == 64


async def test_consent_grant_is_spent_at_invoke_not_at_verify() -> None:
    services, manager, _ = _services("ask", "token")
    token, _ = manager.mint("godot_test_tool", {})

    # Two guard rounds may replay the same token without it being spent.
    for _ in range(2):
        run = _run(services, "destructive", args={"consent": token})
        await gate_consent_stage(run)
        assert run.plan is not None and run.plan.consent_grant is not None

    async def call_next(_context: Any) -> Any:
        return SimpleNamespace(structured_content={}, is_error=False, content=[])

    run = _run(services, "destructive", args={"consent": token})
    await gate_consent_stage(run)
    run.call_next = call_next
    await invoke_stage(run)

    replay = _run(services, "destructive", args={"consent": token})
    with pytest.raises(AgentToolError) as exc:
        await gate_consent_stage(replay)
    assert exc.value.code == "CONSENT_MISMATCH"


def test_yolo_stamps_a_synthesized_receipt() -> None:
    plan = CallPlan(
        name="godot_test_tool",
        tool=_Tool("destructive"),
        args={"node_path": "Player"},
        safety_class="destructive",
        auto_approved=True,
    )
    result = SimpleNamespace(structured_content={"deleted": True}, is_error=False, content=[])
    apply_receipt(plan, result)
    assert result.structured_content["receipt"]["auto_approved"] is True


def test_yolo_stamps_an_existing_receipt_without_mutating_the_original() -> None:
    plan = CallPlan(
        name="godot_test_tool",
        tool=_Tool("destructive"),
        args={"node_path": "Player"},
        safety_class="destructive",
        auto_approved=True,
    )
    original = {"status": "updated", "changes": [], "truncated": False}
    result = SimpleNamespace(
        structured_content={"deleted": True, "receipt": original},
        is_error=False,
        content=[],
    )
    apply_receipt(plan, result)
    assert result.structured_content["receipt"]["auto_approved"] is True
    assert "auto_approved" not in original


def test_a_normal_receipt_has_no_auto_approved_flag() -> None:
    plan = CallPlan(
        name="godot_test_tool",
        tool=_Tool("destructive"),
        args={"node_path": "Player"},
        safety_class="destructive",
    )
    result = SimpleNamespace(structured_content={"deleted": True}, is_error=False, content=[])
    apply_receipt(plan, result)
    assert "auto_approved" not in result.structured_content["receipt"]
