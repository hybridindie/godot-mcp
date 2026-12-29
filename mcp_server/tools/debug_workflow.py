"""Debug workflow tool: thin delegator to the debug-workflow service.

Aggregates diagnostics into one call (including a headless project run that
executes project code). All logic lives in
``mcp_server.debug_workflow`` (per .claude/rules/architecture.md — tool bodies
are delegation only); this module just registers and wires the tool.
"""

from __future__ import annotations

from fastmcp import FastMCP

from mcp_server.bridge import Bridge
from mcp_server.categories import CORE_TAG
from mcp_server.config import ServerConfig
from mcp_server.constraints import TimeoutSeconds
from mcp_server.debug_workflow import run_debug_workflow
from mcp_server.models.debug_workflow import DebugWorkflowResult
from mcp_server.paths import ResPath
from mcp_server.runtime import Runner
from mcp_server.safety import RUNTIME_EXECUTES_CODE


def register_debug_workflow(
    mcp: FastMCP, bridge: Bridge, config: ServerConfig, runner: Runner
) -> None:
    """Register the debug_workflow aggregator tool."""

    @mcp.tool(meta=RUNTIME_EXECUTES_CODE, tags={CORE_TAG})
    async def debug_workflow(
        scene: ResPath = "",
        timeout_seconds: TimeoutSeconds = 5.0,
        expected_timeout: bool = False,
    ) -> DebugWorkflowResult:
        """One-call debug report: GDScript parse errors, the active scene tree, a
        headless run's errors/warnings, and bridge/version state. Use it instead of
        calling the individual diagnostics first.

        ``scene`` focuses the headless run on a res:// scene.
        ``expected_timeout=True`` is for games that legitimately run until killed, so
        a timeout is not reported as a finding.
        """
        return await run_debug_workflow(
            bridge, config, runner, scene, timeout_seconds, expected_timeout
        )
