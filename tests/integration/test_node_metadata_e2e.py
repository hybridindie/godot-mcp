"""E2E: node metadata is exposed and survives an editor save (#600).

Node metadata (`Node.set_meta`) is written as ``metadata/<key>`` lines after the
node in a ``.tscn`` and round-trips through a save on every supported engine.
The node detail and tree views report it (never in ``properties``, which is
script variables only).

Godot reverted ``PackedScene``-level metadata (godotengine/godot#126014) before
4.8-stable, so this test deliberately covers node metadata, not scene-resource
metadata.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
from typing import Any

import pytest

from mcp_server.bridge import Bridge
from mcp_server.config import BridgeConfig
from tests.integration._godot import (
    GODOT_BIN,
    GODOT_PROJECT,
    e2e_bridge_url,
    serve_and_await_editor,
    wait_for_active_scene,
)

pytestmark = [pytest.mark.skipif(GODOT_BIN is None, reason="Godot binary not installed")]

BRIDGE_URL = e2e_bridge_url()
SCENE = "res://__node_meta_roundtrip.tscn"
SCENE_FILE = GODOT_PROJECT / "__node_meta_roundtrip.tscn"

# Node metadata is a plain `metadata/<key>` line after the node (format 3).
FIXTURE = """[gd_scene format=3]

[node name="Root" type="Node2D"]
metadata/author = "e2e"
metadata/tier = 3
"""


async def _ok(bridge: Bridge, command: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    response = await bridge.send(command, params or {})
    assert response.ok and response.result is not None, (
        f"{command}: {response.error} {response.hint}"
    )
    return response.result


async def _run_roundtrip() -> None:
    bridge = Bridge(BridgeConfig(url=BRIDGE_URL))
    if not await serve_and_await_editor(bridge):
        raise AssertionError("the addon never connected to the bridge")
    try:
        await _ok(bridge, "cmd_open_scene", {"scene_path": SCENE})
        await wait_for_active_scene(bridge, SCENE)

        info = await _ok(bridge, "cmd_get_node_properties", {"node_path": "."})
        assert info["metadata"] == {"author": "e2e", "tier": 3}, info

        tree = await _ok(bridge, "cmd_get_scene_tree")
        assert tree["tree"]["metadata"] == {"author": "e2e", "tier": 3}, tree

        # Mutate the scene, save, and confirm the metadata survived the rewrite.
        await _ok(
            bridge,
            "cmd_create_node",
            {"parent_path": ".", "node_type": "Node2D", "name": "Child"},
        )
        await _ok(bridge, "cmd_save_all_scenes")

        saved = SCENE_FILE.read_text(encoding="utf-8")
        assert "metadata/author" in saved and "metadata/tier" in saved, saved
        assert "e2e" in saved, saved
        assert '[node name="Child"' in saved, saved
    finally:
        await bridge.close()


def test_node_metadata_roundtrips_through_editor_save() -> None:
    assert GODOT_BIN is not None
    SCENE_FILE.write_text(FIXTURE, encoding="utf-8")
    editor = subprocess.Popen(
        [GODOT_BIN, "--headless", "--editor", "--path", str(GODOT_PROJECT)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={**os.environ, "GODOT_MCP_BRIDGE_URL": BRIDGE_URL},
    )
    try:
        asyncio.run(_run_roundtrip())
    finally:
        editor.terminate()
        try:
            editor.wait(timeout=10)
        except subprocess.TimeoutExpired:
            editor.kill()
        for suffix in ("", ".uid"):
            (GODOT_PROJECT / f"__node_meta_roundtrip.tscn{suffix}").unlink(missing_ok=True)
