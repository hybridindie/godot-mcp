"""End-to-end save honesty + containment tests against a live editor (#1056-#1064).

Covers the real addon save paths over the bridge:
- preflight refusal of a replaced scene directory and an escaping/symlinked
  resource path (#1056/#1057) without writing anything;
- save_scene/composite/extract_scene reporting a failed save honestly, naming
  the scene and stating the edit remains unsaved (#1060);
- save_all_scenes partial and complete failures + count semantics (#1063);
- post-save redirect detection via a controlled pre-save swap trigger (#1064);
- play target validation for unset/missing/corrupt/valid main scenes (#1061).
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import pytest

from mcp_server.bridge import Bridge
from mcp_server.config import BridgeConfig
from tests.integration._godot import (
    GODOT_BIN,
    GODOT_PROJECT,
    e2e_bridge_url,
    needs_display,
    serve_and_await_editor,
)

pytestmark = [
    pytest.mark.skipif(GODOT_BIN is None, reason="Godot binary not installed"),
]

PROJECT_GODOT = GODOT_PROJECT / "project.godot"
ARM_FILE = GODOT_PROJECT / "tmp_e2e_save_arm.txt"
SWAP_SCRIPT = "res://tmp_e2e_save_swap.gd"
SWAP_SCRIPT_FILE = GODOT_PROJECT / "tmp_e2e_save_swap.gd"
TRIGGER_SCRIPT = "res://tmp_e2e_save_trigger.gd"
TRIGGER_SCRIPT_FILE = GODOT_PROJECT / "tmp_e2e_save_trigger.gd"

SWAP_SCRIPT_SRC = """@tool
extends Node

func _notification(what: int) -> void:
\tif what != NOTIFICATION_EDITOR_PRE_SAVE:
\t\treturn
\tif not FileAccess.file_exists("res://tmp_e2e_save_arm.txt"):
\t\treturn
\tvar path := scene_file_path
\tif path.is_empty() or not path.begins_with("res://"):
\t\treturn
\tvar abs := ProjectSettings.globalize_path(path)
\tif FileAccess.file_exists(abs) and not DirAccess.dir_exists_absolute(abs):
\t\tvar bak := abs + ".bak"
\t\tif FileAccess.file_exists(bak):
\t\t\tDirAccess.remove_absolute(bak)
\t\tDirAccess.rename_absolute(abs, bak)
\t\tDirAccess.make_dir_recursive_absolute(abs)
"""


def _trigger_src(external_dir: str) -> str:
    return f"""@tool
extends Node

func _notification(what: int) -> void:
\tif what != NOTIFICATION_EDITOR_PRE_SAVE:
\t\treturn
\tif not FileAccess.file_exists("res://tmp_e2e_save_arm.txt"):
\t\treturn
\tvar dir_abs := ProjectSettings.globalize_path("res://tmp_e2e_save_swapdir")
\tvar moved_abs := ProjectSettings.globalize_path("res://tmp_e2e_save_swapdir_moved")
\tif DirAccess.dir_exists_absolute(dir_abs) and not DirAccess.dir_exists_absolute(moved_abs):
\t\tDirAccess.rename_absolute(dir_abs, moved_abs)
\t\tvar root_dir := DirAccess.open("res://")
\t\tif root_dir != null:
\t\t\troot_dir.create_link("{external_dir}", "tmp_e2e_save_swapdir")
"""


def _arm() -> None:
    ARM_FILE.write_text("arm\n")


def _disarm() -> None:
    ARM_FILE.unlink(missing_ok=True)


def _restore_swapped_file(scene_file: Path) -> None:
    """Undo the swap script's file->directory replacement for one scene."""
    bak = scene_file.with_name(scene_file.name + ".bak")
    if scene_file.is_dir():
        shutil.rmtree(scene_file)
    if bak.exists():
        bak.replace(scene_file)


def _remove_scene_and_sidecars(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.is_dir():
        shutil.rmtree(path, ignore_errors=True)
    for suffix in (".uid", ".bak"):
        Path(str(path) + suffix).unlink(missing_ok=True)


async def _ok(bridge: Bridge, command: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    response = await bridge.send(command, params or {})
    assert response.ok and response.result is not None, (
        f"{command}: {response.error} {response.hint}"
    )
    return response.result


async def _wait_active(bridge: Bridge, scene_path: str) -> None:
    for _ in range(80):
        r = await bridge.send("cmd_get_active_scene")
        if r.ok and (r.result or {}).get("path") == scene_path:
            return
        await asyncio.sleep(0.1)
    raise AssertionError(f"scene {scene_path} never became active")


async def _create_scene(bridge: Bridge, path: str) -> Path:
    await _ok(bridge, "cmd_create_scene", {"root_type": "Node2D", "scene_path": path})
    await _wait_active(bridge, path)
    return GODOT_PROJECT / path.removeprefix("res://")


async def _run_save_honesty(bridge: Bridge) -> None:
    outside_dir = Path(tempfile.mkdtemp(prefix="godot_mcp_save_outside_"))
    symlink_dir = GODOT_PROJECT / "tmp_e2e_save_reslink"
    swap_dir = GODOT_PROJECT / "tmp_e2e_save_swapdir"
    swap_dir_moved = GODOT_PROJECT / "tmp_e2e_save_swapdir_moved"
    scene_files = [
        GODOT_PROJECT / name
        for name in (
            "tmp_e2e_save_main.tscn",
            "tmp_e2e_save_fail.tscn",
            "tmp_e2e_save_dir.tscn",
            "tmp_e2e_save_extract_host.tscn",
            "tmp_e2e_save_swapdir.tscn",
        )
    ]
    try:
        # 1. Normal save + unchanged save both succeed.
        main_file = await _create_scene(bridge, "res://tmp_e2e_save_main.tscn")
        await _ok(
            bridge, "cmd_create_node", {"parent_path": ".", "node_type": "Node2D", "name": "Saved"}
        )
        saved = await _ok(bridge, "cmd_save_scene")
        assert saved["saved"] is True and saved["path"] == "res://tmp_e2e_save_main.tscn"
        assert "Saved" in main_file.read_text()
        assert saved["unsaved_scripts"] == [] and saved["unsaved_resources"] == []
        unchanged = await _ok(bridge, "cmd_save_scene")
        assert unchanged["saved"] is True

        # 2. #1057: replaced directory target refused before any write.
        dir_file = await _create_scene(bridge, "res://tmp_e2e_save_dir.tscn")
        await _ok(
            bridge, "cmd_create_node", {"parent_path": ".", "node_type": "Node2D", "name": "Kept"}
        )
        bak = dir_file.with_name(dir_file.name + ".bak")
        dir_file.replace(bak)
        dir_file.mkdir()
        refused = await bridge.send("cmd_save_scene", {})
        assert not refused.ok, f"directory target should be refused: {refused}"
        assert "res://tmp_e2e_save_dir.tscn" in str(refused.hint)
        assert "directory" in str(refused.hint).lower()
        assert dir_file.is_dir() and not (dir_file / "scene.tscn").exists()
        shutil.rmtree(dir_file)
        bak.replace(dir_file)

        # 3. #1057 extract_scene save_current refuses current scene target before
        # writing the prefab or changing the tree.
        host_file = await _create_scene(bridge, "res://tmp_e2e_save_extract_host.tscn")
        await _ok(
            bridge, "cmd_create_node", {"parent_path": ".", "node_type": "Node2D", "name": "Gun"}
        )
        await _ok(bridge, "cmd_save_scene")
        host_bak = host_file.with_name(host_file.name + ".bak")
        host_file.replace(host_bak)
        host_file.mkdir()
        prefab_file = GODOT_PROJECT / "tmp_e2e_save_prefab.tscn"
        extract_refused = await bridge.send(
            "cmd_extract_scene",
            {
                "node_path": "Gun",
                "scene_path": "res://tmp_e2e_save_prefab.tscn",
                "save_current": True,
            },
        )
        assert not extract_refused.ok
        assert "res://tmp_e2e_save_extract_host.tscn" in str(extract_refused.hint)
        assert not prefab_file.exists(), "prefab must not be written when current scene is refused"
        tree = await _ok(bridge, "cmd_get_scene_tree", {})
        child_names = [c["name"] for c in tree["tree"].get("children", [])]
        assert "Gun" in child_names, "scene tree must not change when save_current is refused"
        shutil.rmtree(host_file)
        host_bak.replace(host_file)

        # 4. #1056: a symlinked resource path is refused before the scene write.
        outside_dir.mkdir(exist_ok=True)
        (outside_dir / "evil.gd").write_text("extends Node\n")
        os.symlink(outside_dir, symlink_dir, target_is_directory=True)
        res_scene = GODOT_PROJECT / "tmp_e2e_save_res.tscn"
        res_scene_text = (
            "[gd_scene load_steps=2 format=3]\n\n"
            f'[ext_resource type="Script" path="res://{symlink_dir.name}/evil.gd" id="1_x"]\n\n'
            '[node name="Root" type="Node"]\n'
            'script = ExtResource("1_x")\n'
        )
        res_scene.write_text(res_scene_text)
        await _ok(bridge, "cmd_open_scene", {"scene_path": "res://tmp_e2e_save_res.tscn"})
        await _wait_active(bridge, "res://tmp_e2e_save_res.tscn")
        res_refused = await bridge.send("cmd_save_scene", {})
        assert not res_refused.ok, f"symlinked resource should be refused: {res_refused}"
        assert "tmp_e2e_save_res.tscn" in str(res_refused.hint)
        assert "evil.gd" in str(res_refused.hint)
        assert res_scene.read_text() == res_scene_text
        assert (outside_dir / "evil.gd").read_text() == "extends Node\n"
        await _ok(
            bridge,
            "cmd_close_scene",
            {"confirm": True, "scene_path": "res://tmp_e2e_save_res.tscn"},
        )

        # 5. #1060/#1064 on a single-file scene: a save-time swap to a directory
        # makes compose_node(save=True) and save_scene fail honestly; the edit
        # remains in the editor and the error says so.
        SWAP_SCRIPT_FILE.write_text(SWAP_SCRIPT_SRC)
        fail_file = await _create_scene(bridge, "res://tmp_e2e_save_fail.tscn")
        await _ok(bridge, "cmd_attach_script", {"node_path": ".", "script_path": SWAP_SCRIPT})
        await _ok(bridge, "cmd_save_scene")  # unarmed: persists the script in the scene
        _arm()
        composed = await bridge.send(
            "cmd_compose_node",
            {
                "parent_path": ".",
                "node_type": "Node2D",
                "name": "Applied",
                "save": True,
            },
        )
        assert not composed.ok, f"failed save must be an error: {composed}"
        assert "res://tmp_e2e_save_fail.tscn" in str(composed.hint)
        assert "Applied" in str(composed.hint) and "unsaved" in str(composed.hint)
        tree = await _ok(bridge, "cmd_get_scene_tree", {})
        assert "Applied" in [c["name"] for c in tree["tree"].get("children", [])]
        assert fail_file.is_dir(), (
            "controlled swap trigger should replace the file with a directory"
        )
        _disarm()
        _restore_swapped_file(fail_file)
        _arm()
        save_failed = await bridge.send("cmd_save_scene", {})
        assert not save_failed.ok
        assert "res://tmp_e2e_save_fail.tscn" in str(save_failed.hint)
        assert "unsaved" in str(save_failed.hint)
        _disarm()
        _restore_swapped_file(fail_file)
        # Extract with save_current: prefab is written, then the current save fails.
        _arm()
        extract_failed = await bridge.send(
            "cmd_extract_scene",
            {
                "node_path": "Applied",
                "scene_path": "res://tmp_e2e_save_extract_failed.tscn",
                "save_current": True,
            },
        )
        assert not extract_failed.ok
        assert "res://tmp_e2e_save_fail.tscn" in str(extract_failed.hint)
        assert "prefab was written" in str(extract_failed.hint)
        assert "unsaved" in str(extract_failed.hint)
        assert (GODOT_PROJECT / "tmp_e2e_save_extract_failed.tscn").is_file()
        _disarm()
        _restore_swapped_file(fail_file)
        _remove_scene_and_sidecars(GODOT_PROJECT / "tmp_e2e_save_extract_failed.tscn")

        # 6. #1064 detection via a controlled pre-save directory -> symlink swap:
        # the save writes outside; the post-save containment check returns an
        # error that says a file may have been written outside.
        TRIGGER_SCRIPT_FILE.write_text(_trigger_src(str(outside_dir).replace("\\", "/")))
        await _ok(
            bridge,
            "cmd_create_scene",
            {"root_type": "Node2D", "scene_path": "res://tmp_e2e_save_swapdir/scene.tscn"},
        )
        await _wait_active(bridge, "res://tmp_e2e_save_swapdir/scene.tscn")
        await _ok(bridge, "cmd_attach_script", {"node_path": ".", "script_path": TRIGGER_SCRIPT})
        # unarmed save persists the trigger script into the scene
        await _ok(bridge, "cmd_save_scene")
        await _ok(
            bridge,
            "cmd_create_node",
            {"parent_path": ".", "node_type": "Node2D", "name": "Redirected"},
        )
        _arm()
        redirected = await bridge.send("cmd_save_scene", {})
        assert not redirected.ok, f"redirected save must fail: {redirected}"
        assert "may have been written outside" in str(redirected.hint)
        assert (outside_dir / "scene.tscn").is_file(), "redirected write should land outside"
        _disarm()
        if swap_dir.is_symlink():
            swap_dir.unlink()
        shutil.rmtree(swap_dir, ignore_errors=True)
        if swap_dir_moved.exists() and not swap_dir.exists():
            swap_dir_moved.rename(swap_dir)
        _remove_scene_and_sidecars(swap_dir / "scene.tscn")
    finally:
        _disarm()
        if symlink_dir.is_symlink():
            symlink_dir.unlink()
        else:
            shutil.rmtree(symlink_dir, ignore_errors=True)
        if swap_dir.is_symlink():
            swap_dir.unlink()
        shutil.rmtree(swap_dir, ignore_errors=True)
        shutil.rmtree(swap_dir_moved, ignore_errors=True)
        shutil.rmtree(outside_dir, ignore_errors=True)
        for f in scene_files + [
            GODOT_PROJECT / "tmp_e2e_save_res.tscn",
            GODOT_PROJECT / "tmp_e2e_save_prefab.tscn",
            GODOT_PROJECT / "tmp_e2e_save_extract_failed.tscn",
            SWAP_SCRIPT_FILE,
            TRIGGER_SCRIPT_FILE,
            ARM_FILE,
        ]:
            _remove_scene_and_sidecars(f)


async def _run_save_all_honesty(bridge: Bridge) -> None:
    s1_file = GODOT_PROJECT / "tmp_e2e_save_s1.tscn"
    s2_file = GODOT_PROJECT / "tmp_e2e_save_s2.tscn"
    c1_file = GODOT_PROJECT / "tmp_e2e_save_c1.tscn"
    c2_file = GODOT_PROJECT / "tmp_e2e_save_c2.tscn"
    d1_file = GODOT_PROJECT / "tmp_e2e_save_d1.tscn"
    d2_file = GODOT_PROJECT / "tmp_e2e_save_d2.tscn"
    try:
        SWAP_SCRIPT_FILE.write_text(SWAP_SCRIPT_SRC)
        # #1063: save_all_scenes refuses all if any target is invalid.
        await _create_scene(bridge, "res://tmp_e2e_save_s1.tscn")
        await _ok(bridge, "cmd_save_scene")
        await _create_scene(bridge, "res://tmp_e2e_save_s2.tscn")
        await _ok(bridge, "cmd_save_scene")
        await _ok(
            bridge, "cmd_create_node", {"parent_path": ".", "node_type": "Node2D", "name": "S2Node"}
        )
        await _ok(bridge, "cmd_open_scene", {"scene_path": "res://tmp_e2e_save_s1.tscn"})
        await _wait_active(bridge, "res://tmp_e2e_save_s1.tscn")
        await _ok(
            bridge, "cmd_create_node", {"parent_path": ".", "node_type": "Node2D", "name": "S1Node"}
        )
        s1_before = s1_file.read_text()
        s2_bak = s2_file.with_name(s2_file.name + ".bak")
        s2_file.replace(s2_bak)
        s2_file.mkdir()
        refused_all = await bridge.send("cmd_save_all_scenes", {})
        assert not refused_all.ok
        assert "res://tmp_e2e_save_s2.tscn" in str(refused_all.hint)
        assert "nothing" in str(refused_all.hint).lower()
        assert s1_file.read_text() == s1_before, "a refused save_all must write nothing"
        shutil.rmtree(s2_file)
        s2_bak.replace(s2_file)
        saved_all = await _ok(bridge, "cmd_save_all_scenes")
        assert saved_all["saved"] is True and saved_all["count"] == 2
        assert set(saved_all["saved_scenes"]) == {
            "res://tmp_e2e_save_s1.tscn",
            "res://tmp_e2e_save_s2.tscn",
        }
        assert "S1Node" in s1_file.read_text() and "S2Node" in s2_file.read_text()
        await _ok(
            bridge, "cmd_close_scene", {"confirm": True, "scene_path": "res://tmp_e2e_save_s2.tscn"}
        )
        await _ok(
            bridge, "cmd_close_scene", {"confirm": True, "scene_path": "res://tmp_e2e_save_s1.tscn"}
        )

        # #1063 partial failure: one scene swaps itself to a directory during
        # save; the error names the saved and unsaved scenes.
        await _create_scene(bridge, "res://tmp_e2e_save_c1.tscn")
        await _ok(bridge, "cmd_save_scene")
        await _ok(
            bridge, "cmd_create_node", {"parent_path": ".", "node_type": "Node2D", "name": "C1Node"}
        )
        await _create_scene(bridge, "res://tmp_e2e_save_c2.tscn")
        await _ok(bridge, "cmd_attach_script", {"node_path": ".", "script_path": SWAP_SCRIPT})
        await _ok(bridge, "cmd_save_scene")
        await _ok(
            bridge, "cmd_create_node", {"parent_path": ".", "node_type": "Node2D", "name": "C2Node"}
        )
        _arm()
        partial = await bridge.send("cmd_save_all_scenes", {})
        assert not partial.ok
        assert "res://tmp_e2e_save_c1.tscn" in str(partial.hint)
        assert "res://tmp_e2e_save_c2.tscn" in str(partial.hint)
        assert "Saved scenes" in str(partial.hint) and "Unsaved scenes" in str(partial.hint)
        assert "C1Node" in c1_file.read_text()
        _disarm()
        _restore_swapped_file(c2_file)
        await _ok(
            bridge, "cmd_close_scene", {"confirm": True, "scene_path": "res://tmp_e2e_save_c2.tscn"}
        )
        await _ok(
            bridge, "cmd_close_scene", {"confirm": True, "scene_path": "res://tmp_e2e_save_c1.tscn"}
        )

        # #1063 complete failure: both scenes swap to directories; none saved.
        await _create_scene(bridge, "res://tmp_e2e_save_d1.tscn")
        await _ok(bridge, "cmd_attach_script", {"node_path": ".", "script_path": SWAP_SCRIPT})
        await _ok(bridge, "cmd_save_scene")
        await _ok(
            bridge, "cmd_create_node", {"parent_path": ".", "node_type": "Node2D", "name": "D1"}
        )
        await _create_scene(bridge, "res://tmp_e2e_save_d2.tscn")
        await _ok(bridge, "cmd_attach_script", {"node_path": ".", "script_path": SWAP_SCRIPT})
        await _ok(bridge, "cmd_save_scene")
        await _ok(
            bridge, "cmd_create_node", {"parent_path": ".", "node_type": "Node2D", "name": "D2"}
        )
        _arm()
        complete = await bridge.send("cmd_save_all_scenes", {})
        assert not complete.ok
        assert "Saved scenes: []" in str(complete.hint)
        assert "res://tmp_e2e_save_d1.tscn" in str(complete.hint)
        assert "res://tmp_e2e_save_d2.tscn" in str(complete.hint)
        _disarm()
        _restore_swapped_file(d1_file)
        _restore_swapped_file(d2_file)
    finally:
        _disarm()
        for f in (s1_file, s2_file, c1_file, c2_file, d1_file, d2_file, SWAP_SCRIPT_FILE, ARM_FILE):
            _remove_scene_and_sidecars(f)


def _unsaved_trigger_src(edit_script: bool, mark_resource: bool) -> str:
    edit_call = "\t\t_edit_script()\n" if edit_script else ""
    mark_call = (
        "\t\tif data != null:\n"
        '\t\t\tdata.resource_name = "dirty-post-save"\n'
        "\t\t\tEditorInterface.set_object_edited(data, true)\n"
        if mark_resource
        else ""
    )
    return f"""@tool
extends Node
@export var data: Resource

func _edit_script() -> void:
\tvar path := "res://tmp_e2e_save_other.gd"
\tvar scr: Script = load(path)
\tif scr == null:
\t\treturn
\tEditorInterface.edit_script(scr)
\tvar se := EditorInterface.get_script_editor()
\tif se == null:
\t\treturn
\tvar cur = se.get_current_editor()
\tif cur == null:
\t\treturn
\tvar ed = cur.get_base_editor()
\tif ed == null:
\t\treturn
\ted.text = ed.text + "# unsaved edit\\n"
\ted.emit_signal("text_changed")

func _notification(what: int) -> void:
\tif what == NOTIFICATION_EDITOR_POST_SAVE and FileAccess.file_exists("res://tmp_e2e_save_arm.txt"):
{edit_call}{mark_call}"""


async def _run_unsaved_report(bridge: Bridge, mode: str) -> None:
    scene_path = "res://tmp_e2e_save_unsaved.tscn"
    scene_file = GODOT_PROJECT / "tmp_e2e_save_unsaved.tscn"
    trigger = GODOT_PROJECT / "tmp_e2e_save_unsaved_trigger.gd"
    other = GODOT_PROJECT / "tmp_e2e_save_other.gd"
    data = GODOT_PROJECT / "tmp_e2e_save_data.tres"
    try:
        other.write_text("extends Node\n")
        data.write_text(
            '[gd_resource type="Resource" format=3]\n\n[resource]\nresource_name = "original"\n'
        )
        trigger.write_text(
            _unsaved_trigger_src(edit_script=mode == "script", mark_resource=mode == "resource")
        )
        await _create_scene(bridge, scene_path)
        await _ok(
            bridge,
            "cmd_attach_script",
            {"node_path": ".", "script_path": "res://tmp_e2e_save_unsaved_trigger.gd"},
        )
        await _ok(
            bridge,
            "cmd_set_node_property",
            {"node_path": ".", "property": "data", "value": "res://tmp_e2e_save_data.tres"},
        )
        await _ok(bridge, "cmd_save_scene")
        # Arm the post-save hook, then save: the scene is saved but the hook
        # leaves unsaved editor content behind, which the response must report
        # honestly instead of implying everything was saved.
        _arm()
        saved = await _ok(bridge, "cmd_save_scene")
        assert saved["saved"] is True
        if mode == "script":
            assert "res://tmp_e2e_save_other.gd" in saved["unsaved_scripts"], saved
            assert saved["unsaved_resources"] == [], saved
            assert "remaining unsaved" in saved["hint"].lower(), saved
            assert "tmp_e2e_save_other.gd" in saved["hint"], saved
            # The script editor change was NOT written to disk by the scene save.
            assert other.read_text() == "extends Node\n"
        else:
            assert "res://tmp_e2e_save_data.tres" in saved["unsaved_resources"], saved
            assert saved["unsaved_scripts"] == [], saved
            assert "remaining unsaved" in saved["hint"].lower(), saved
            assert "tmp_e2e_save_data.tres" in saved["hint"], saved
            assert 'resource_name = "original"' in data.read_text()
    finally:
        _disarm()
        for f in (scene_file, trigger, other, data):
            _remove_scene_and_sidecars(f)


async def _run_play_validation(bridge: Bridge) -> None:
    snapshot = PROJECT_GODOT.read_text()
    corrupt = GODOT_PROJECT / "tmp_e2e_save_corrupt_main.tscn"
    valid = GODOT_PROJECT / "tmp_e2e_save_valid_main.tscn"
    try:
        # unset main scene
        await _ok(bridge, "cmd_set_setting", {"name": "application/run/main_scene", "value": ""})
        unset = await bridge.send("cmd_play_scene", {})
        assert not unset.ok and unset.error == "PRECONDITION_FAILED"
        assert "No main scene" in str(unset.hint)
        # missing main scene file
        await _ok(
            bridge,
            "cmd_set_setting",
            {"name": "application/run/main_scene", "value": "res://tmp_e2e_save_missing_main.tscn"},
        )
        missing = await bridge.send("cmd_play_scene", {})
        assert not missing.ok and missing.error == "RESOURCE_NOT_FOUND"
        assert "res://tmp_e2e_save_missing_main.tscn" in str(missing.hint)
        # corrupt main scene: refused before launch, names the scene, not played
        corrupt.write_text("this is not a godot scene\n")
        await _ok(
            bridge,
            "cmd_set_setting",
            {"name": "application/run/main_scene", "value": "res://tmp_e2e_save_corrupt_main.tscn"},
        )
        bad = await bridge.send("cmd_play_scene", {})
        assert not bad.ok and bad.error == "VALIDATION_ERROR"
        assert "res://tmp_e2e_save_corrupt_main.tscn" in str(bad.hint)
        state = await _ok(bridge, "cmd_is_playing")
        assert state["playing"] is False
        # valid main scene starts normally
        valid.write_text('[gd_scene format=3]\n\n[node name="Root" type="Node2D"]\n')
        await _ok(
            bridge,
            "cmd_set_setting",
            {"name": "application/run/main_scene", "value": "res://tmp_e2e_save_valid_main.tscn"},
        )
        started = await _ok(bridge, "cmd_play_scene", {})
        assert started["playing"] is True
        assert started["scene"] == "res://tmp_e2e_save_valid_main.tscn"
        await asyncio.sleep(0.5)
        assert (await _ok(bridge, "cmd_is_playing"))["playing"] is True
        await _ok(bridge, "cmd_stop_scene")
    finally:
        try:
            await bridge.send("cmd_stop_scene", {})
        except Exception:
            pass
        corrupt.unlink(missing_ok=True)
        valid.unlink(missing_ok=True)
        PROJECT_GODOT.write_text(snapshot)


def _run_with_editor(coro_fn: Any) -> None:
    assert GODOT_BIN is not None
    bridge_url = e2e_bridge_url()
    editor = subprocess.Popen(
        [GODOT_BIN, "--headless", "--editor", "--path", str(GODOT_PROJECT)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={**os.environ, "GODOT_MCP_BRIDGE_URL": bridge_url},
    )

    async def _main() -> None:
        bridge = Bridge(BridgeConfig(url=bridge_url))
        if not await serve_and_await_editor(bridge):
            raise AssertionError("the addon never connected to the bridge")
        try:
            await coro_fn(bridge)
        finally:
            await bridge.close()

    try:
        asyncio.run(_main())
    finally:
        editor.terminate()
        try:
            editor.wait(timeout=10)
        except subprocess.TimeoutExpired:
            editor.kill()


def test_live_save_honesty_and_containment() -> None:
    assert GODOT_BIN is not None
    _run_with_editor(_run_save_honesty)


def test_live_save_all_honesty() -> None:
    assert GODOT_BIN is not None
    _run_with_editor(_run_save_all_honesty)


def test_live_unsaved_script_report() -> None:
    assert GODOT_BIN is not None
    _run_with_editor(lambda bridge: _run_unsaved_report(bridge, "script"))


def test_live_unsaved_resource_report() -> None:
    assert GODOT_BIN is not None
    _run_with_editor(lambda bridge: _run_unsaved_report(bridge, "resource"))


@needs_display
def test_live_play_scene_validation() -> None:
    assert GODOT_BIN is not None
    _run_with_editor(_run_play_validation)
