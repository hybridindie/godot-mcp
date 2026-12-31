"""Contract: one call-policy pipeline resolves the tool once (ADR 0001, #967).

The ``tools/call`` boundary is one FastMCP middleware running one explicit,
ordered list of stages. The tool and its effective safety class are resolved
once, then every stage reads that plan instead of calling ``get_tool`` again.
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from mcp_server.agent_errors import AgentToolError
from mcp_server.approval_middleware import GuardApprover
from mcp_server.call_policy import (
    STAGES,
    CallPlan,
    CallPolicyMiddleware,
    CallRun,
    CallServices,
    coerce_stage,
    gate_approval_stage,
    gate_consent_stage,
    gate_readiness_stage,
    gate_toolset_stage,
    notify_stage,
    resolve_stage,
)
from mcp_server.config import ServerConfig
from mcp_server.consent import ConsentManager
from mcp_server.safety import ApprovalGate
from mcp_server.server import create_server
from mcp_server.toolset_middleware import ToolsetMiddleware


def test_only_one_middleware_owns_the_call_path() -> None:
    server = create_server(ServerConfig())
    ours = [m for m in server.middleware if type(m).__module__.startswith("mcp_server.")]
    assert [type(m) for m in ours] == [CallPolicyMiddleware]


def test_stages_are_one_explicit_ordered_list() -> None:
    assert [stage.__name__ for stage in STAGES] == [
        "resolve_stage",
        "coerce_stage",
        "gate_toolset_stage",
        "gate_undeclared_stage",
        "gate_readiness_stage",
        "gate_consent_stage",
        "gate_approval_stage",
        "invoke_stage",
        "receipt_stage",
        "notify_stage",
    ]


class _CountingFastMCP:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def get_tool(self, name: str) -> Any:
        self.calls.append(name)
        return SimpleNamespace(
            name=name,
            meta={"safety_class": "read_only"},
            tags={"core"},
            parameters={"type": "object", "properties": {}},
        )


def _services() -> CallServices:
    return CallServices(
        toolset=ToolsetMiddleware(),
        bridge=SimpleNamespace(editor_status="ready"),  # type: ignore[arg-type]
        consent=ConsentManager(),
        approval=ApprovalGate(),
        guard=GuardApprover(ApprovalGate()),
    )


@pytest.mark.asyncio
async def test_pipeline_looks_the_tool_up_exactly_once() -> None:
    fake = _CountingFastMCP()
    context = SimpleNamespace(
        message=SimpleNamespace(name="godot_inspection_get_scene_tree", arguments={}),
        fastmcp_context=SimpleNamespace(fastmcp=fake),
    )
    run = CallRun(context=context, call_next=None, services=_services())

    for stage in (
        resolve_stage,
        coerce_stage,
        gate_toolset_stage,
        gate_readiness_stage,
        gate_consent_stage,
        gate_approval_stage,
    ):
        await stage(run)

    assert fake.calls == ["godot_inspection_get_scene_tree"]
    assert run.plan is not None
    assert run.plan.safety_class == "read_only"


@pytest.mark.asyncio
async def test_lookup_failure_is_logged_and_fails_closed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class _BrokenFastMCP:
        async def get_tool(self, _name: str) -> Any:
            raise RuntimeError("simulated lookup failure")

    context = SimpleNamespace(
        message=SimpleNamespace(name="godot_inspection_get_scene_tree", arguments={}),
        fastmcp_context=SimpleNamespace(fastmcp=_BrokenFastMCP()),
    )
    run = CallRun(context=context, call_next=None, services=_services())

    with caplog.at_level("ERROR", logger="mcp_server.call_policy"):
        with pytest.raises(AgentToolError) as exc_info:
            await resolve_stage(run)

    assert exc_info.value.code == "INTERNAL_ERROR"
    assert exc_info.value.required == "tool_lookup"
    assert run.plan is None
    errors = [r for r in caplog.records if r.levelno >= 40]
    assert len(errors) == 1
    assert "unexpected error looking up tool" in errors[0].message


def test_call_services_share_one_approval_policy() -> None:
    """#976: the pipeline reads the same policy the diagnostics report."""
    server = create_server(ServerConfig(consent_secret="s"))
    middleware = next(m for m in server.middleware if isinstance(m, CallPolicyMiddleware))
    assert middleware.services.policy.token_approval is True
    assert middleware.services.policy.mode.value == "default"


class _ResourceRecorder:
    def __init__(self) -> None:
        self.uris: list[str] = []

    async def publish_resource_updated(self, uri: str) -> None:
        self.uris.append(uri)


def _mutation_run(
    services: CallServices,
    *,
    safety_class: str = "mutating",
    dry_run: bool = False,
    is_error: bool = False,
) -> CallRun:
    plan = CallPlan(
        name="godot_test_tool",
        tool=SimpleNamespace(meta={}, tags={"core"}, parameters={}),
        args={"dry_run": True} if dry_run else {},
        safety_class=safety_class,
        effective_safety_class=safety_class,
    )
    context = SimpleNamespace(
        message=SimpleNamespace(name=plan.name, arguments=plan.args),
        fastmcp_context=None,
    )
    return CallRun(
        context=context,
        call_next=None,
        services=services,
        plan=plan,
        result=SimpleNamespace(is_error=is_error),
    )


@pytest.mark.asyncio
async def test_notify_stage_publishes_scene_resources_after_a_mutation() -> None:
    recorder = _ResourceRecorder()
    services = replace(_services(), resources=recorder)  # type: ignore[arg-type]
    await notify_stage(_mutation_run(services))
    assert recorder.uris == ["godot://scene/current", "godot://scene/tree"]


@pytest.mark.parametrize(
    ("safety_class", "dry_run", "is_error"),
    [("read_only", False, False), ("mutating", True, False), ("mutating", False, True)],
)
@pytest.mark.asyncio
async def test_notify_stage_skips_non_mutations_dry_runs_and_failures(
    safety_class: str, dry_run: bool, is_error: bool
) -> None:
    recorder = _ResourceRecorder()
    services = replace(_services(), resources=recorder)  # type: ignore[arg-type]
    await notify_stage(
        _mutation_run(services, safety_class=safety_class, dry_run=dry_run, is_error=is_error)
    )
    assert recorder.uris == []
