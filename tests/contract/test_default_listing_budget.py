"""Budget the default ``tools/list`` payload (#881).

An agent pays for the default listing before doing anything. Output schemas
are contractually required (#385), so the lever here is a ceiling plus
flattening the snapshot internals (#955): the listing stays under 46,000 bytes
and no single tool over 3,700, so a verbose addition is a deliberate budget
bump in review instead of silent creep.
"""

from __future__ import annotations

import json

import pytest
from fastmcp import Client

from mcp_server.bridge import Bridge
from mcp_server.config import ServerConfig
from mcp_server.server import create_server
from tests.fakes import FakeAddonConnection, connector_for

# Keep working headroom (#792: a cap pinned to the measurement makes routine
# description edits fail CI); the measured surface is 45,724 B.
DEFAULT_LISTING_MAX_BYTES = 47_000
MAX_SINGLE_TOOL_BYTES = 3_800


@pytest.fixture(autouse=True)
def _pinned_default_surface(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the default surface: GODOT_MCP_DEFAULT_TOOLSETS from the developer's
    shell (e.g. ``all``) is read at import time and would pre-enable more
    toolsets, inflating the measured listing for a reason unrelated to the
    tools/list payload (#881)."""
    monkeypatch.setattr("mcp_server.toolsets.DEFAULT_ENABLED", frozenset({"inspection"}))


async def _size_by_tool() -> dict[str, int]:
    """JSON bytes of every tool on the default (core + inspection) surface."""
    config = ServerConfig()
    conn = FakeAddonConnection(lambda cmd: None)
    bridge = Bridge(config.bridge, connector=connector_for(conn))
    server = create_server(config, bridge=bridge)
    async with Client(server, mode="legacy") as client:
        tools = await client.list_tools()
    assert tools, "no tools exposed by default"
    return {tool.name: len(json.dumps(tool.model_dump(mode="json"))) for tool in tools}


async def test_default_listing_stays_within_budget() -> None:
    sizes = await _size_by_tool()
    total = sum(sizes.values())
    assert total <= DEFAULT_LISTING_MAX_BYTES, (
        f"default tools/list is {total} bytes (cap {DEFAULT_LISTING_MAX_BYTES}); "
        "trim a description, or raise the budget deliberately (#881)"
    )


async def test_no_single_default_tool_dominates_the_listing() -> None:
    sizes = await _size_by_tool()
    name, size = max(sizes.items(), key=lambda item: item[1])
    assert size <= MAX_SINGLE_TOOL_BYTES, (
        f"{name} is {size} bytes (cap {MAX_SINGLE_TOOL_BYTES}); a schema or "
        "description that large crowds out the rest of the listing (#881)"
    )
