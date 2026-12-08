"""Contract: the dock can read and change the approval mode (ADR 0002, #978).

The mode is runtime state in the server. The addon receives it on connect and
after every change; the dock's control is an addon→server control message that
the server validates, applies, logs and echoes. No tool reaches it.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest
from fastmcp import Client

from mcp_server.approval_mode import ApprovalMode
from mcp_server.bridge import Bridge
from mcp_server.config import ServerConfig
from mcp_server.models.envelope import CommandEnvelope
from mcp_server.server import create_server
from tests.fakes import FakeAddonConnection, connector_for

pytestmark = pytest.mark.asyncio


def _build(
    config: ServerConfig | None = None,
) -> tuple[Any, FakeAddonConnection]:
    config = config or ServerConfig()
    conn = FakeAddonConnection()
    bridge = Bridge(config.bridge, connector=connector_for(conn))
    return create_server(config, bridge=bridge), conn


def _last_mode_payload(conn: FakeAddonConnection) -> dict[str, Any] | None:
    for raw in reversed(conn.sent):
        command = CommandEnvelope.model_validate_json(raw)
        if command.command == "cmd_approval_mode_update":
            return command.params
    return None


async def _wait_for_mode(
    conn: FakeAddonConnection, mode: str, *, timeout: float = 3.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        payload = _last_mode_payload(conn)
        if payload is not None and payload.get("mode") == mode:
            return payload
        await asyncio.sleep(0.02)
    raise AssertionError(f"the server never pushed approval mode {mode!r}")


async def _push_mode(
    conn: FakeAddonConnection, mode: str, *, focused: bool, source: str = "dock"
) -> None:
    await conn.push(
        {
            "command": "cmd_set_approval_mode",
            "params": {"mode": mode, "source": source, "window_focused": focused},
        }
    )


async def _wait_marker_processed(client: Client[Any], status: str) -> None:
    """Wait until the bridge's FIFO queue has drained past a status marker."""
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        info = await client.call_tool("godot_get_server_info", {})
        assert info.structured_content is not None
        bridge = info.structured_content["bridge"]
        if str(bridge.get("editor_status")) == status:
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"the bridge never processed the {status!r} marker")


async def _reported_mode(client: Client[Any]) -> str:
    info = await client.call_tool("godot_get_server_info", {})
    assert info.structured_content is not None
    return str(info.structured_content["approval"]["mode"])


async def test_connect_pushes_the_mode_and_its_requirements() -> None:
    server, conn = _build()
    async with Client(server):
        payload = await _wait_for_mode(conn, "default")
    assert payload["confirm_required"] is True
    assert payload["token_required"] is False


async def test_dock_change_applies_logs_and_echoes(
    caplog: pytest.LogCaptureFixture,
) -> None:
    server, conn = _build()
    async with Client(server) as client:
        await _wait_for_mode(conn, "default")
        with caplog.at_level("INFO", logger="mcp_server.server"):
            await _push_mode(conn, "auto", focused=True, source="dock-test")
            await _wait_for_mode(conn, "auto")
        assert await _reported_mode(client) == "auto"

    changed = [r for r in caplog.records if r.message == "approval_mode_changed"]
    assert len(changed) == 1
    assert changed[0].__dict__["from_mode"] == "default"
    assert changed[0].__dict__["to_mode"] == "auto"
    assert changed[0].__dict__["source"] == "dock-test"


async def test_loosening_without_focus_is_refused() -> None:
    server, conn = _build()
    async with Client(server) as client:
        await _wait_for_mode(conn, "default")
        await _push_mode(conn, "auto", focused=True)
        await _wait_for_mode(conn, "auto")

        await _push_mode(conn, "yolo", focused=False)
        # FIFO barrier: the fake's queue is drained in order, so once this later
        # status marker is processed, any echo of the refused change has landed.
        await conn.push({"command": "cmd_editor_status", "params": {"status": "busy"}})
        await _wait_marker_processed(client, "busy")
        payload = _last_mode_payload(conn)
        assert payload is not None
        assert payload["mode"] == "auto"
        assert await _reported_mode(client) == "auto"


async def test_tightening_without_focus_is_allowed() -> None:
    server, conn = _build(ServerConfig(approval_mode=ApprovalMode.YOLO))
    async with Client(server) as client:
        await _wait_for_mode(conn, "yolo")
        await _push_mode(conn, "ask", focused=False)
        await _wait_for_mode(conn, "ask")
        assert await _reported_mode(client) == "ask"


async def test_an_invalid_mode_is_ignored() -> None:
    server, conn = _build()
    async with Client(server) as client:
        await _wait_for_mode(conn, "default")
        await _push_mode(conn, "bypass", focused=True)
        await conn.push({"command": "cmd_editor_status", "params": {"status": "busy"}})
        await _wait_marker_processed(client, "busy")
        payload = _last_mode_payload(conn)
        assert payload is not None
        assert payload["mode"] == "default"
        assert await _reported_mode(client) == "default"


async def test_no_tool_or_batch_path_sets_the_mode() -> None:
    server, conn = _build()
    async with Client(server) as client:
        await _wait_for_mode(conn, "default")
        names = {tool.name for tool in await client.list_tools()}
        assert "godot_set_approval_mode" not in names

        await client.call_tool("godot_enable_toolset", {"category": "composite"})
        result = await client.call_tool(
            "godot_composite_run_commands",
            {
                "commands": [
                    {
                        "command": "cmd_set_approval_mode",
                        "params": {"mode": "yolo", "window_focused": True},
                    }
                ]
            },
            raise_on_error=False,
        )

    assert result.is_error
    assert "unknown command" in str(result.content)
    assert "cmd_set_approval_mode" not in [
        command.command for command in map(CommandEnvelope.model_validate_json, conn.sent)
    ]
    payload = _last_mode_payload(conn)
    assert payload is not None
    assert payload["mode"] == "default"
