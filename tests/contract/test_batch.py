"""Contract tests for batch / refactor tools (issue #48)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastmcp import Client, FastMCP

from mcp_server.bridge import Bridge
from mcp_server.config import ServerConfig
from mcp_server.models.envelope import CommandEnvelope, ResponseEnvelope
from mcp_server.server import create_server
from tests.fakes import FakeAddonConnection, connector_for

pytestmark = pytest.mark.asyncio


ESCAPE_HINT = "Path escapes the project root (res://). Got: 'res://../escape.tscn'"


def _cross_scene_entry(scene: str) -> dict[str, object]:
    # Mirrors batch.gd::_cross_scene_one: an escaping entry is refused per scene
    # with the containment guard's reason in `hint` (#909).
    if ".." in scene:
        return {
            "scene": scene,
            "modified": 0,
            "error": "not a res:// scene file",
            "hint": ESCAPE_HINT,
        }
    return {"scene": scene, "modified": 1, "error": ""}


def _responder(cmd: CommandEnvelope) -> ResponseEnvelope | None:
    p = cmd.params
    match cmd.command:
        case "cmd_get_active_scene":  # require_active_scene precondition
            return ResponseEnvelope.success(cmd.id, {"is_open": True})
        case "cmd_find_nodes_by_type":
            return ResponseEnvelope.success(
                cmd.id,
                {
                    "type": p["type"],
                    "nodes": [
                        {"path": "Sprite", "name": "Sprite", "type": "Sprite2D"},
                        {"path": "UI/Icon", "name": "Icon", "type": "Sprite2D"},
                    ],
                    "count": 2,
                },
            )
        case "cmd_batch_set_property":
            return ResponseEnvelope.success(
                cmd.id,
                {
                    "property": p["property"],
                    "applied": ["Sprite", "UI/Icon"],
                    "skipped": [{"path": "Plain", "reason": "no such property"}],
                    "count": 2,
                    "dry_run": p.get("dry_run", False),
                },
            )
        case "cmd_cross_scene_set_property":
            return ResponseEnvelope.success(
                cmd.id,
                {
                    "results": [_cross_scene_entry(s) for s in p["scenes"]],
                    "total_modified": len(p["scenes"]),
                    "scenes": len(p["scenes"]),
                    "dry_run": p.get("dry_run", False),
                },
            )
        case "cmd_get_dependencies":
            return ResponseEnvelope.success(
                cmd.id,
                {
                    "path": p["path"],
                    "dependencies": [
                        {
                            "raw": "uid://abc::res://icon.png::Texture2D",
                            "path": "res://icon.png",
                            "type": "Texture2D",
                        }
                    ],
                    "count": 1,
                },
            )
    return ResponseEnvelope.failure(cmd.id, "VALIDATION_ERROR", "unexpected")


def _build() -> tuple[FastMCP, FakeAddonConnection]:
    conn = FakeAddonConnection(responder=_responder)
    bridge = Bridge(ServerConfig().bridge, connector=connector_for(conn))
    return create_server(ServerConfig(), bridge=bridge), conn


def _commands(conn: FakeAddonConnection) -> list[str]:
    return [CommandEnvelope.model_validate_json(s).command for s in conn.sent]


async def test_gated_with_safety_classes() -> None:
    server, _ = _build()
    async with Client(server, mode="legacy") as client:
        assert "godot_batch_set_property" not in {t.name for t in await client.list_tools()}
        await client.call_tool("godot_enable_toolset", {"category": "batch"})
        tools = {t.name: t for t in await client.list_tools()}
    expected = {
        "godot_batch_find_nodes_by_type",
        "godot_batch_set_property",
        "godot_batch_cross_scene_set_property",
        "godot_batch_get_dependencies",
    }
    assert expected <= set(tools)
    assert tools["godot_batch_set_property"].meta["safety_class"] == "mutating"
    assert tools["godot_batch_cross_scene_set_property"].meta["safety_class"] == "destructive"
    assert tools["godot_batch_find_nodes_by_type"].meta["safety_class"] == "read_only"
    assert tools["godot_batch_get_dependencies"].meta["safety_class"] == "read_only"


async def test_find_and_batch_set() -> None:
    server, _ = _build()
    async with Client(server) as client:
        await client.call_tool("godot_enable_toolset", {"category": "batch"})
        found = await client.call_tool("godot_batch_find_nodes_by_type", {"node_type": "Sprite2D"})
        result = await client.call_tool(
            "godot_batch_set_property",
            {"property": "visible", "value": False, "node_type": "Sprite2D"},
        )
    assert found.structured_content["count"] == 2
    assert found.structured_content["nodes"][0]["type"] == "Sprite2D"
    assert result.structured_content["count"] == 2
    assert result.structured_content["skipped"][0]["reason"] == "no such property"


async def test_cross_scene_and_dependencies() -> None:
    server, _ = _build()
    async with Client(server) as client:
        await client.call_tool("godot_enable_toolset", {"category": "batch"})
        cross = await client.call_tool(
            "godot_batch_cross_scene_set_property",
            {
                "scenes": ["res://a.tscn", "res://b.tscn"],
                "node_type": "Camera2D",
                "property": "enabled",
                "value": True,
                "confirm": True,
            },
        )
        deps = await client.call_tool("godot_batch_get_dependencies", {"path": "res://main.tscn"})
    assert cross.structured_content["total_modified"] == 2
    assert cross.structured_content["results"][0]["scene"] == "res://a.tscn"
    assert deps.structured_content["dependencies"][0]["path"] == "res://icon.png"


async def test_cross_scene_escaping_entry_delivers_hint() -> None:
    """The addon's per-scene containment hint reaches the client (#909 review)."""
    server, _ = _build()
    async with Client(server) as client:
        await client.call_tool("godot_enable_toolset", {"category": "batch"})
        cross = await client.call_tool(
            "godot_batch_cross_scene_set_property",
            {
                "scenes": ["res://../escape.tscn", "res://a.tscn"],
                "node_type": "Camera2D",
                "property": "enabled",
                "value": True,
                "confirm": True,
            },
        )
    escaped, contained = cross.structured_content["results"]
    assert escaped["error"] == "not a res:// scene file"
    assert escaped["hint"] == ESCAPE_HINT
    assert contained["hint"] is None


async def test_batch_set_dry_run_forwards_flag() -> None:
    server, conn = _build()
    async with Client(server) as client:
        await client.call_tool("godot_enable_toolset", {"category": "batch"})
        result = await client.call_tool(
            "godot_batch_set_property",
            {"property": "visible", "value": False, "node_type": "Sprite2D", "dry_run": True},
        )
    assert result.structured_content["dry_run"] is True
    # dry_run is forwarded to the addon (which computes the plan), not short-circuited
    assert "cmd_batch_set_property" in _commands(conn)


async def test_batch_set_reports_undoable_true_within_threshold() -> None:
    """A small batch is undo-tracked — the result says so explicitly (#461)."""
    server, _ = _build()
    async with Client(server) as client:
        await client.call_tool("godot_enable_toolset", {"category": "batch"})
        result = await client.call_tool(
            "godot_batch_set_property",
            {"property": "visible", "value": False, "node_type": "Sprite2D"},
        )
    data = result.structured_content
    assert data["undoable"] is True
    assert not data.get("hint")


async def test_batch_set_reports_non_undoable_over_threshold() -> None:
    """>20 applied nodes bypasses UndoRedo for perf — the result must say
    ``undoable: false`` with the threshold in the hint, or the agent believes
    undo covers the whole batch (#461, silent-failure class)."""
    server, _ = _build()

    def big_batch_responder(cmd: CommandEnvelope) -> ResponseEnvelope | None:
        if cmd.command == "cmd_batch_set_property":
            applied = [f"Node{i}" for i in range(25)]
            return ResponseEnvelope.success(
                cmd.id,
                {
                    "property": cmd.params["property"],
                    "applied": applied,
                    "skipped": [],
                    "count": len(applied),
                    "dry_run": cmd.params.get("dry_run", False),
                    "undoable": False,
                    "hint": (
                        "25 nodes exceeds the 20-node UndoRedo threshold: this batch "
                        "was applied directly without undo support. Undo will not revert it."
                    ),
                },
            )
        return _responder(cmd)

    conn = FakeAddonConnection(responder=big_batch_responder)
    bridge = Bridge(ServerConfig().bridge, connector=connector_for(conn))
    server = create_server(ServerConfig(), bridge=bridge)
    async with Client(server) as client:
        await client.call_tool("godot_enable_toolset", {"category": "batch"})
        result = await client.call_tool(
            "godot_batch_set_property", {"property": "visible", "value": False}
        )
    data = result.structured_content
    assert data["undoable"] is False
    assert "20-node UndoRedo threshold" in data["hint"]
    assert "Undo will not revert" in data["hint"]


async def test_batch_undoable_flag_addon_source_pins_gate_order() -> None:
    """Structural pin: the undoable flag is computed from the shared threshold
    decision (_helpers.undoable_for_count), so the addon cannot silently regress to
    always-true (#461; decision single-sourced in #523)."""
    addon_dir = Path(__file__).resolve().parents[2] / "godot" / "addons" / "godot_mcp"
    source = (addon_dir / "handlers" / "batch.gd").read_text()
    fn = source[source.index("func _cmd_batch_set_property") :]
    assert '"undoable"' in fn
    # The flag is derived from the shared decision (declared before the branch
    # that consumes it) — the addon cannot silently regress to always-true.
    declare_line = fn.index("var undoable := true")
    decision_line = fn.index("_helpers.undoable_for_count(to_apply.size())")
    assert declare_line < decision_line
    # And the decision site itself stays threshold-derived (no always-true):
    # since #522 the decision lives in mcp_helpers.gd (the router delegates).
    helpers = (addon_dir / "mcp_helpers.gd").read_text()
    decision = helpers[helpers.index("func undoable_for_count") :]
    decision = decision[: decision.index("\nfunc ", 1)]
    assert "UNDO_THRESHOLD" in decision
    assert "return count <= UNDO_THRESHOLD" in decision


async def test_batch_set_property_per_target_persistence() -> None:
    """#477: batch targets inside instanced subtrees are individually
    non-persistent — applied[] entries carry their own verdict, never one
    aggregate ok hiding a lost target."""
    server, _ = _build()

    def per_target_responder(cmd: CommandEnvelope) -> ResponseEnvelope | None:
        if cmd.command == "cmd_batch_set_property":
            applied = ["Local", "Instanced"]
            return ResponseEnvelope.success(
                cmd.id,
                {
                    "property": cmd.params["property"],
                    "applied": applied,
                    "skipped": [],
                    "count": len(applied),
                    "undoable": True,
                    "persistence": [
                        {"node_path": "Local", "persisted": True},
                        {
                            "node_path": "Instanced/Child",
                            "persisted": False,
                            "reason": "instanced_child_not_editable",
                            "hint": "Enable Editable Children on 'Instanced' or exclude it.",
                        },
                    ],
                },
            )
        return _responder(cmd)

    conn = FakeAddonConnection(responder=per_target_responder)
    bridge = Bridge(ServerConfig().bridge, connector=connector_for(conn))
    server = create_server(ServerConfig(), bridge=bridge)
    async with Client(server) as client:
        await client.call_tool("godot_enable_toolset", {"category": "batch"})
        result = await client.call_tool(
            "godot_batch_set_property", {"property": "visible", "value": False}
        )
    data = result.structured_content
    entries = data["persistence"]
    assert len(entries) == 2
    lost = [e for e in entries if not e["persisted"]]
    assert len(lost) == 1 and lost[0]["reason"] == "instanced_child_not_editable"
