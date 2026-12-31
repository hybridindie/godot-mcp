"""Contract: a tool-lookup failure fails closed, never silently (#369).

The gates that used to each look the tool up now read one resolved
:class:`~mcp_server.call_policy.CallPlan`. An unexpected lookup failure means
the toolset/undeclared-arg/consent/approval gates cannot be evaluated, so
``resolve_stage`` logs the failure at ERROR and refuses the call with a
structured INTERNAL_ERROR. A genuine ``ToolError`` is FastMCP's not-found
signal and passes through to its normal error path.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastmcp.exceptions import ToolError

from mcp_server.agent_errors import AgentToolError
from mcp_server.approval_middleware import GuardApprover
from mcp_server.call_policy import (
    CallRun,
    CallServices,
    gate_approval_stage,
    gate_toolset_stage,
    resolve_stage,
)
from mcp_server.consent import ConsentManager
from mcp_server.safety import ApprovalGate
from mcp_server.toolset_middleware import ToolsetMiddleware


def _services() -> CallServices:
    return CallServices(
        toolset=ToolsetMiddleware(),
        bridge=SimpleNamespace(editor_status="ready"),  # type: ignore[arg-type]
        consent=ConsentManager(),
        approval=ApprovalGate(),
        guard=GuardApprover(ApprovalGate()),
    )


class _FakeFastMCP:
    """Stand-in whose ``get_tool`` raises a non-ToolError exception."""

    async def get_tool(self, _name: str) -> Any:
        raise RuntimeError("simulated FastMCP internal lookup failure")


class _ToolErrorFastMCP:
    async def get_tool(self, _name: str) -> Any:
        raise ToolError("no such tool")


def _run(fastmcp: Any, *, with_context: bool = True) -> CallRun:
    fctx = SimpleNamespace(fastmcp=fastmcp) if with_context else None
    context = SimpleNamespace(
        message=SimpleNamespace(name="godot_scene_edit_delete_node", arguments={}),
        fastmcp_context=fctx,
    )
    return CallRun(context=context, call_next=None, services=_services())


@pytest.mark.asyncio
async def test_lookup_error_is_logged_and_refused(
    caplog: pytest.LogCaptureFixture,
) -> None:
    run = _run(_FakeFastMCP())
    with caplog.at_level("ERROR", logger="mcp_server.call_policy"):
        with pytest.raises(AgentToolError) as exc_info:
            await resolve_stage(run)

    assert exc_info.value.code == "INTERNAL_ERROR"
    assert exc_info.value.required == "tool_lookup"
    assert run.plan is None
    errors = [r for r in caplog.records if r.levelno >= 40]
    assert len(errors) == 1
    assert "unexpected error looking up tool" in errors[0].message


@pytest.mark.asyncio
async def test_toolerror_is_quiet_and_passes_through(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A genuine ToolError is FastMCP's own not-found signal; its normal path
    reports it, so the policy does not log an ERROR."""
    run = _run(_ToolErrorFastMCP())
    with caplog.at_level("ERROR", logger="mcp_server.call_policy"):
        await resolve_stage(run)
        await gate_toolset_stage(run)
        await gate_approval_stage(run)

    assert run.plan is not None and run.plan.tool is None
    assert not [r for r in caplog.records if r.levelno >= 40]


@pytest.mark.asyncio
async def test_no_bound_context_is_a_quiet_pass_through(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A direct/programmatic call has no FastMCP context; the gates pass."""
    run = _run(None, with_context=False)
    with caplog.at_level("ERROR", logger="mcp_server.call_policy"):
        await resolve_stage(run)
        await gate_toolset_stage(run)
        await gate_approval_stage(run)

    assert run.plan is not None and run.plan.tool is None
    assert not [r for r in caplog.records if r.levelno >= 40]
