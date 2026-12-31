"""Contract tests for honest, contained scene saves (#1056, #1057, #1060, #1062-#1064).

The behavioral addon guard runs in the headless smoke
(``godot/tests/save_guard_smoke.gd`` via ``test_addon_read_smokes.py``); the live
save round-trip is covered by ``tests/integration/test_save_honesty_e2e.py``.
Here we pin the source wiring so a handler cannot silently bypass the shared
preflight/verification, and pin the server-side response models for the new
fields.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from mcp_server.models.composite import (
    ApplyNodeEditsResult,
    BatchCreateNodesResult,
    ComposeNodeResult,
)
from mcp_server.models.mutation import ExtractSceneResult, SaveSceneResult
from mcp_server.models.scene_session import SaveAllScenesResult
from mcp_server.models.testing import ScenarioResult

REPO_ROOT = Path(__file__).resolve().parents[2]
ADDON = REPO_ROOT / "godot" / "addons" / "godot_mcp"


def test_save_guard_is_split_into_leaf_paths_and_transaction() -> None:
    paths = (ADDON / "mcp_save_paths.gd").read_text()
    guard = (ADDON / "mcp_save_guard.gd").read_text()
    helpers = (ADDON / "mcp_helpers.gd").read_text()
    assert "class_name MCPSavePaths" in paths
    assert 'preload("./mcp_paths.gd")' in paths
    assert "static func project_link_error()" in paths
    assert "static func begin_dispatch()" in paths
    assert 'const Paths := preload("./mcp_save_paths.gd")' in guard
    assert "static func preflight_scene_save(" in guard
    assert "static func verify_scene_save(" in guard
    # Handlers call the two focused leaves directly; helpers keeps no thin
    # SaveGuard delegation layer.
    assert "mcp_save_guard" not in helpers
    assert "func preflight_scene_save(" not in helpers
    assert "func project_link_error(" not in helpers


def test_every_scene_save_path_uses_the_shared_guard() -> None:
    mutation = (ADDON / "handlers" / "mutation.gd").read_text()
    save_fn = mutation.split("func _cmd_save_scene", 1)[1].split("\nfunc ", 1)[0]
    assert "preflight_scene_save(" in save_fn
    assert "verify_scene_save(" in save_fn
    assert "EditorInterface.save_scene()" in save_fn

    session = (ADDON / "handlers" / "scene_session.gd").read_text()
    save_all_fn = session.split("func _cmd_save_all_scenes", 1)[1].split("\nfunc ", 1)[0]
    assert "preflight_scene_save(" in save_all_fn
    assert "verify_scene_save(" in save_all_fn
    assert "EditorInterface.save_all_scenes()" in save_all_fn
    extract_fn = session.split("func _cmd_extract_scene", 1)[1].split("\nfunc ", 1)[0]
    assert "preflight_scene_save(" in extract_fn
    assert "verify_scene_save(" in extract_fn
    assert "post_save_target_error(" in extract_fn
    # extract_scene no longer copies save_current straight into saved.
    assert '"saved": save_current' not in extract_fn
    assert '"saved": saved_current' in extract_fn

    composite = (ADDON / "handlers" / "composite.gd").read_text()
    maybe_save = composite.split("func _maybe_save", 1)[1].split("\nfunc ", 1)[0]
    assert "preflight_scene_save(" in maybe_save
    assert "verify_scene_save(" in maybe_save
    assert "EditorInterface.save_scene() == OK" not in maybe_save
    for handler in ("_cmd_compose_node", "_cmd_batch_create_nodes", "_cmd_apply_node_edits"):
        body = composite.split(f"func {handler}", 1)[1].split("\nfunc ", 1)[0]
        assert "_maybe_save(" in body, f"{handler} must route through _maybe_save"


def test_save_models_carry_unsaved_and_count_fields() -> None:
    save = SaveSceneResult(saved=True)
    assert save.unsaved_scripts == [] and save.unsaved_resources == []
    extract = ExtractSceneResult(node_path="A", scene_path="res://a.tscn", extracted=True)
    assert extract.unsaved_scripts == [] and extract.unsaved_resources == []
    compose = ComposeNodeResult(node_path="A", created=True)
    assert compose.unsaved_scripts == [] and compose.unsaved_resources == []
    batch = BatchCreateNodesResult()
    assert batch.unsaved_scripts == [] and batch.unsaved_resources == []
    apply = ApplyNodeEditsResult()
    assert apply.unsaved_scripts == [] and apply.unsaved_resources == []
    all_scenes = SaveAllScenesResult(
        saved=True, count=2, saved_scenes=["res://a.tscn", "res://b.tscn"]
    )
    assert all_scenes.count == 2 and all_scenes.unsaved_scenes == []


def test_scenario_result_distinguishes_launched_and_loaded() -> None:
    loaded = ScenarioResult(played=True, launched=True, scene_loaded=True, load_state="loaded")
    unconfirmed = ScenarioResult(
        played=False, launched=True, scene_loaded=None, load_state="unconfirmed"
    )
    assert loaded.played and loaded.scene_loaded is True
    assert not unconfirmed.played and unconfirmed.launched
    assert unconfirmed.scene_loaded is None and unconfirmed.load_state == "unconfirmed"
    with pytest.raises(ValidationError):
        ScenarioResult(played=True, launched=True, scene_loaded=None, load_state="unconfirmed")
    with pytest.raises(ValidationError):
        ScenarioResult(played=False, launched=True, scene_loaded=None, load_state="loaded")
    with pytest.raises(ValidationError):
        ScenarioResult(played=True, launched=False, scene_loaded=True, load_state="loaded")
