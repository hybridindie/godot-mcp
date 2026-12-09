"""Contract: the derived tool surface follows dynamic registration (#879).

Annotations, the optional ``consent`` argument and the fallback ``receipt`` used
to be patched in the server lifespan, which missed tools registered later
(project tools, #761) and any code that listed tools without running the
lifespan. The server-level ``ToolSurfaceTransform`` applies on every list/get.
"""

from __future__ import annotations

from typing import Any

from fastmcp import FastMCP
from fastmcp.tools.function_tool import FunctionTool

from mcp_server.categories import CORE_TAG
from mcp_server.config import ServerConfig
from mcp_server.safety import DESTRUCTIVE, MUTATING, READ_ONLY
from mcp_server.server import create_server
from tests.helpers import list_all_tools


async def _add(
    server: FastMCP,
    name: str,
    meta: dict[str, str],
    *,
    output_schema: dict[str, Any] | None = None,
) -> None:
    async def _run(**kwargs: Any) -> dict[str, Any]:
        return {}

    server.add_tool(
        FunctionTool(
            fn=_run,
            name=name,
            description="dynamic test tool",
            parameters={"type": "object", "properties": {}},
            output_schema=output_schema,
            tags={CORE_TAG},
            meta=meta,
        )
    )


async def test_a_dynamic_destructive_tool_advertises_consent_and_annotations() -> None:
    server = create_server(ServerConfig())
    await _add(server, "godot_dynamic_delete", DESTRUCTIVE)

    tools = {tool.name: tool for tool in await list_all_tools(server)}
    tool = tools["godot_dynamic_delete"]
    assert "consent" in tool.parameters["properties"]
    assert tool.annotations is not None
    assert tool.annotations.destructive_hint is True


async def test_a_dynamic_mutating_tool_gets_the_receipt_schema() -> None:
    server = create_server(ServerConfig())
    await _add(
        server,
        "godot_dynamic_set",
        MUTATING,
        output_schema={"type": "object", "properties": {}},
    )

    tools = {tool.name: tool for tool in await list_all_tools(server)}
    tool = tools["godot_dynamic_set"]
    assert "consent" not in tool.parameters["properties"]
    assert tool.output_schema is not None
    assert "receipt" in tool.output_schema["properties"]


async def test_a_dynamic_read_only_tool_gets_neither() -> None:
    server = create_server(ServerConfig())
    await _add(
        server,
        "godot_dynamic_read",
        READ_ONLY,
        output_schema={"type": "object", "properties": {}},
    )

    tools = {tool.name: tool for tool in await list_all_tools(server)}
    tool = tools["godot_dynamic_read"]
    assert "consent" not in tool.parameters["properties"]
    assert tool.output_schema is not None
    assert "receipt" not in tool.output_schema["properties"]


async def test_get_tool_applies_the_surface_without_a_prior_list() -> None:
    server = create_server(ServerConfig())
    await _add(server, "godot_dynamic_get", DESTRUCTIVE)

    tool = await server.get_tool("godot_dynamic_get")
    assert tool is not None
    assert "consent" in tool.parameters["properties"]
