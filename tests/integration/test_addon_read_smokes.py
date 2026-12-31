"""Integration test: the headless read-helper smoke scripts pass (#467).

Each ``godot/tests/<name>_smoke.gd`` builds real Godot objects, checks one addon helper,
and prints its ``*_TEST_OK`` marker. These scripts were never wired into pytest, so CI
never ran them. A ``SCRIPT ERROR`` also fails the run: a check aborted by a script error
records no failure, so the marker alone can't be trusted.
"""

from __future__ import annotations

import pytest

from tests.integration._godot import GODOT_BIN, run_godot

pytestmark = pytest.mark.skipif(GODOT_BIN is None, reason="Godot binary not installed")

SMOKES = [
    ("animation_read_smoke.gd", "ANIM_READ_TEST_OK"),
    ("audio_bus_capture_smoke.gd", "AUDIO_BUS_CAPTURE_TEST_OK"),
    ("auth_smoke.gd", "AUTH_TEST_OK"),
    ("auto_refresh_smoke.gd", "AUTO_REFRESH_TEST_OK"),
    ("bridge_timing_smoke.gd", "BRIDGE_TIMING_TEST_OK"),
    ("class_info_smoke.gd", "CLASS_INFO_TEST_OK"),
    ("checkpoint_smoke.gd", "CHECKPOINT_TEST_OK"),
    ("csharp_smoke.gd", "CSHARP_TEST_OK"),
    ("double_click_smoke.gd", "DOUBLE_CLICK_TEST_OK"),
    ("extract_smoke.gd", "EXTRACT_TEST_OK"),
    ("history_smoke.gd", "HISTORY_TEST_OK"),
    ("icon_cache_smoke.gd", "ICON_CACHE_TEST_OK"),
    ("input_action_read_smoke.gd", "INPUT_ACTION_READ_TEST_OK"),
    ("input_inject_smoke.gd", "INPUT_INJECT_TEST_OK"),
    ("key_binding_smoke.gd", "KEY_BINDING_TEST_OK"),
    ("move_file_smoke.gd", "MOVE_TEST_OK"),
    ("one_shot_read_smoke.gd", "ONE_SHOT_READ_TEST_OK"),
    ("overwrite_confirm_smoke.gd", "OVERWRITE_CONFIRM_TEST_OK"),
    ("peer_hello_smoke.gd", "PEER_HELLO_TEST_OK"),
    ("particle_read_smoke.gd", "PARTICLE_READ_TEST_OK"),
    ("physics_runtime_read_smoke.gd", "PHYSICS_RUNTIME_READ_TEST_OK"),
    ("probe_change_smoke.gd", "PROBE_CHANGE_TEST_OK"),
    ("probe_pause_smoke.gd", "PROBE_PAUSE_TEST_OK"),
    ("prop_cache_smoke.gd", "PROP_CACHE_TEST_OK"),
    ("run_commands_smoke.gd", "RUN_COMMANDS_TEST_OK"),
    ("save_guard_smoke.gd", "SAVE_GUARD_TEST_OK"),
    ("scene_inspect_smoke.gd", "SCENE_INSPECT_TEST_OK"),
    ("theme_read_smoke.gd", "THEME_READ_TEST_OK"),
    ("threshold_smoke.gd", "THRESHOLD_TEST_OK"),
    ("type_coerce_smoke.gd", "TYPE_COERCE_TEST_OK"),
    ("ui_elements_gate_smoke.gd", "UI_ELEMENTS_GATE_TEST_OK"),
    ("visual_shader_group_smoke.gd", "VISUAL_SHADER_GROUP_TEST_OK"),
    ("visual_shader_read_smoke.gd", "VISUAL_SHADER_READ_TEST_OK"),
]


@pytest.mark.parametrize(("script", "marker"), SMOKES, ids=[s for s, _ in SMOKES])
def test_read_helper_smoke(script: str, marker: str) -> None:
    result = run_godot(["--script", f"res://tests/{script}"])
    output = result.stdout + result.stderr
    assert marker in output, f"{script} did not pass (exit {result.returncode}):\n{output}"
    assert result.returncode == 0, f"{script}: expected exit 0, got {result.returncode}:\n{output}"
    assert "SCRIPT ERROR" not in output, f"{script} raised a script error:\n{output}"
