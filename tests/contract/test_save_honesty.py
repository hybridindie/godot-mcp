"""Contract tests for honest save responses (#1060, #1062, #1063).

The live addon save paths are exercised by
``tests/integration/test_save_honesty_e2e.py``; these pin the server-side
pass-through: failed saves surface as tool errors naming the scene/edit, and
remaining unsaved scripts/resources are reported in typed results instead of
implying everything was saved.
"""

from __future__ import annotations

import pytest
from fastmcp import Client, FastMCP

from mcp_server.bridge import Bridge
from mcp_server.config import ServerConfig
from mcp_server.models.envelope import CommandEnvelope, ResponseEnvelope
from mcp_server.server import create_server
from tests.fakes import FakeAddonConnection, connector_for

pytestmark = pytest.mark.asyncio


def _scaffold(cmd: CommandEnvelope) -> ResponseEnvelope:
    p = cmd.params
    match cmd.command:
        case "cmd_get_active_scene":
            return ResponseEnvelope.success(cmd.id, {"is_open": True, "path": "res://m.tscn"})
        case "cmd_node_exists":
            return ResponseEnvelope.success(cmd.id, {"exists": True})
        case "cmd_node_persistence":
            return ResponseEnvelope.success(
                cmd.id, {"node_path": p.get("node_path", ""), "persisted": True}
            )
    return ResponseEnvelope.failure(cmd.id, "VALIDATION_ERROR", "unexpected command")


def _build(extra: dict[str, ResponseEnvelope]) -> tuple[FastMCP, FakeAddonConnection]:
    def responder(cmd: CommandEnvelope) -> ResponseEnvelope:
        if cmd.command in extra:
            reply = extra[cmd.command]
            return reply.model_copy(update={"id": cmd.id})
        return _scaffold(cmd)

    conn = FakeAddonConnection(responder=responder)
    bridge = Bridge(ServerConfig().bridge, connector=connector_for(conn))
    return create_server(ServerConfig(), bridge=bridge), conn


async def test_save_scene_reports_remaining_unsaved_content() -> None:
    server, _ = _build(
        {
            "cmd_save_scene": ResponseEnvelope.success(
                "x",
                {
                    "path": "res://m.tscn",
                    "saved": True,
                    "unsaved_scripts": ["res://scripts/player.gd"],
                    "unsaved_resources": ["res://data/level.tres"],
                    "hint": "Saved the scene, but remaining unsaved editor content was detected.",
                },
            )
        }
    )
    async with Client(server) as client:
        await client.call_tool("godot_enable_toolset", {"category": "scene_edit"})
        result = await client.call_tool("godot_scene_edit_save_scene")
    data = result.structured_content
    assert data["saved"] is True
    assert data["unsaved_scripts"] == ["res://scripts/player.gd"]
    assert data["unsaved_resources"] == ["res://data/level.tres"]
    assert "remaining unsaved" in data["hint"]


async def test_save_scene_failure_is_error_naming_scene() -> None:
    server, _ = _build(
        {
            "cmd_save_scene": ResponseEnvelope.failure(
                "x",
                "INTERNAL_ERROR",
                "Saving scene 'res://m.tscn' failed: the file on disk was not updated. "
                "Changes remain in the editor as unsaved.",
            )
        }
    )
    async with Client(server) as client:
        await client.call_tool("godot_enable_toolset", {"category": "scene_edit"})
        result = await client.call_tool("godot_scene_edit_save_scene", {}, raise_on_error=False)
    assert result.is_error
    text = str(result.content)
    assert "res://m.tscn" in text and "unsaved" in text


async def test_save_all_scenes_success_fields() -> None:
    server, _ = _build(
        {
            "cmd_save_all_scenes": ResponseEnvelope.success(
                "x",
                {
                    "saved": True,
                    "count": 1,
                    "saved_scenes": ["res://a.tscn"],
                    "unsaved_scenes": [],
                    "unsaved_scripts": ["res://s.gd"],
                    "unsaved_resources": [],
                    "hint": "Saved the scene, but remaining unsaved editor content was detected.",
                },
            )
        }
    )
    async with Client(server) as client:
        await client.call_tool("godot_enable_toolset", {"category": "scene_edit"})
        result = await client.call_tool("godot_scene_edit_save_all_scenes")
    data = result.structured_content
    assert data["saved"] is True and data["count"] == 1
    assert data["saved_scenes"] == ["res://a.tscn"]
    assert data["unsaved_scripts"] == ["res://s.gd"]


async def test_save_all_scenes_failure_names_saved_and_unsaved() -> None:
    server, _ = _build(
        {
            "cmd_save_all_scenes": ResponseEnvelope.failure(
                "x",
                "INTERNAL_ERROR",
                "save_all_scenes saved ['res://a.tscn'] but could not save ['res://b.tscn']. "
                "Saved scenes: ['res://a.tscn']. Unsaved scenes: ['res://b.tscn'].",
                "scene_path",
            )
        }
    )
    async with Client(server) as client:
        await client.call_tool("godot_enable_toolset", {"category": "scene_edit"})
        result = await client.call_tool(
            "godot_scene_edit_save_all_scenes", {}, raise_on_error=False
        )
    assert result.is_error
    text = str(result.content)
    assert "res://a.tscn" in text and "res://b.tscn" in text
    assert "Saved scenes" in text and "Unsaved scenes" in text


async def test_extract_scene_save_failure_names_scene_and_partial_work() -> None:
    server, _ = _build(
        {
            "cmd_extract_scene": ResponseEnvelope.failure(
                "x",
                "INTERNAL_ERROR",
                "Saving scene 'res://host.tscn' failed: the file was not written. "
                "The prefab was written to 'res://part.tscn'; the current-scene changes "
                "remain unsaved.",
                "scene_path",
            )
        }
    )
    async with Client(server) as client:
        await client.call_tool("godot_enable_toolset", {"category": "scene_edit"})
        result = await client.call_tool(
            "godot_scene_edit_extract_scene",
            {"node_path": "Gun", "scene_path": "res://part.tscn", "save_current": True},
            raise_on_error=False,
        )
    assert result.is_error
    text = str(result.content)
    assert "res://host.tscn" in text and "prefab was written" in text
    assert "unsaved" in text


async def test_compose_save_failure_names_scene_and_edit_remains() -> None:
    server, _ = _build(
        {
            "cmd_compose_node": ResponseEnvelope.failure(
                "x",
                "INTERNAL_ERROR",
                "Failed to save scene 'res://m.tscn' (error 19). The edit was applied in "
                "the editor and remains unsaved: composed node 'Hero'.",
                "scene_path",
            )
        }
    )
    async with Client(server) as client:
        await client.call_tool("godot_enable_toolset", {"category": "composite"})
        result = await client.call_tool(
            "godot_composite_compose_node",
            {"parent_path": ".", "node_type": "Node2D", "node_name": "Hero", "save": True},
            raise_on_error=False,
        )
    assert result.is_error
    text = str(result.content)
    assert "res://m.tscn" in text and "Hero" in text and "unsaved" in text


async def test_compose_save_reports_remaining_unsaved() -> None:
    server, _ = _build(
        {
            "cmd_compose_node": ResponseEnvelope.success(
                "x",
                {
                    "node_path": "Hero",
                    "created": True,
                    "children": [],
                    "script_attached": False,
                    "properties_set": [],
                    "saved": True,
                    "persisted": True,
                    "unsaved_scripts": ["res://scripts/hero.gd"],
                    "unsaved_resources": [],
                    "hint": "Saved the scene, but remaining unsaved editor content was detected.",
                },
            )
        }
    )
    async with Client(server) as client:
        await client.call_tool("godot_enable_toolset", {"category": "composite"})
        result = await client.call_tool(
            "godot_composite_compose_node",
            {"parent_path": ".", "node_type": "Node2D", "node_name": "Hero", "save": True},
        )
    data = result.structured_content
    assert data["saved"] is True
    assert data["unsaved_scripts"] == ["res://scripts/hero.gd"]
    assert "remaining unsaved" in data["hint"]
