"""Unit tests for the integration suite's self-heal (issue #931, deterministic).

The live-editor e2e tests register autoloads, write project settings and save
scratch files, restoring ``project.godot`` in ``finally``. A
killed run skips that ``finally`` and leaves the checkout dirty. These pin the
session-level heal against a tmp project dir: only the tests' own artifacts go,
a developer's settings, files and tracked files stay, and the session
restores ``project.godot`` byte-for-byte whatever else fails.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.integration._godot import (
    TEST_OWNED_SETTINGS,
    heal_project,
    project_session,
)

_HEADER = """; Engine configuration file.

config_version=5

[application]

config/name="godot-mcp"
"""

_TAIL = """
[editor_plugins]

enabled=PackedStringArray("res://addons/godot_mcp/plugin.cfg")
"""

_DEV_AUTOLOAD = 'Global="*res://global.gd"\n'
_PROBE_AUTOLOAD = 'GodotMcpProbe="*res://addons/godot_mcp/runtime/probe.gd"\n'


def _project(tmp_path: Path, autoloads: str) -> Path:
    godot_dir = tmp_path / "godot"
    godot_dir.mkdir()
    body = _HEADER + (f"\n[autoload]\n\n{autoloads}" if autoloads else "") + _TAIL
    (godot_dir / "project.godot").write_text(body)
    return godot_dir


def _finish(session: object) -> None:
    """Run the session's teardown the way pytest does (``next`` to exhaustion)."""
    with pytest.raises(StopIteration):
        next(session)  # type: ignore[call-overload]


def test_heal_removes_leftover_probe_and_tmp_scenes_only(tmp_path: Path) -> None:
    godot_dir = _project(tmp_path, _DEV_AUTOLOAD + _PROBE_AUTOLOAD)
    (godot_dir / "tmp_e2e_runtime_inspect.tscn").write_text("[gd_scene]\n")
    (godot_dir / "tmp_e2e_runtime_inspect.tscn.uid").write_text("uid://x\n")
    (godot_dir / "tmp_e2e_profiling.tscn").write_text("[gd_scene]\n")
    (godot_dir / "main.tscn").write_text("[gd_scene]\n")  # a developer's scene

    removed = heal_project(godot_dir)

    text = (godot_dir / "project.godot").read_text()
    assert "GodotMcpProbe" not in text
    assert _DEV_AUTOLOAD in text
    assert text == _HEADER + f"\n[autoload]\n\n{_DEV_AUTOLOAD}" + _TAIL
    assert not list(godot_dir.glob("tmp_e2e_*.tscn*"))
    assert (godot_dir / "main.tscn").is_file()
    assert "GodotMcpProbe" in " ".join(removed)
    assert "tmp_e2e_profiling.tscn" in removed


def test_heal_drops_autoload_section_left_empty(tmp_path: Path) -> None:
    godot_dir = _project(tmp_path, _PROBE_AUTOLOAD)

    heal_project(godot_dir)

    text = (godot_dir / "project.godot").read_text()
    assert "[autoload]" not in text
    assert text == _HEADER + _TAIL


def test_heal_is_a_noop_on_a_clean_project(tmp_path: Path) -> None:
    godot_dir = _project(tmp_path, _DEV_AUTOLOAD)
    before = (godot_dir / "project.godot").read_bytes()

    assert heal_project(godot_dir) == []
    assert (godot_dir / "project.godot").read_bytes() == before


def test_session_heals_at_start_and_restores_project_at_end(tmp_path: Path) -> None:
    godot_dir = _project(tmp_path, _DEV_AUTOLOAD + _PROBE_AUTOLOAD)
    (godot_dir / "tmp_e2e_input_sim.tscn").write_text("[gd_scene]\n")
    project = godot_dir / "project.godot"

    session = project_session(godot_dir)
    next(session)  # session start: the heal has run
    assert not (godot_dir / "tmp_e2e_input_sim.tscn").exists()
    healed = project.read_bytes()
    assert b"GodotMcpProbe" not in healed

    # A test mutates the project and leaves a scratch scene, as a killed one would.
    project.write_text(project.read_text() + "\n[autoload]\n\n" + _PROBE_AUTOLOAD)
    (godot_dir / "tmp_e2e_profiling.tscn").write_text("[gd_scene]\n")

    _finish(session)
    assert project.read_bytes() == healed
    assert not (godot_dir / "tmp_e2e_profiling.tscn").exists()


# Every artifact the e2e suites create (enumerated from tests/integration/*.py),
# by kind: a killed run can leave any of them, with the editor's sidecars.
_SCRATCH_FILES = (
    "tmp_e2e_auto.gd",
    "tmp_e2e_auto.gd.uid",
    "tmp_e2e_shape.tres",
    "tmp_e2e_shader.gdshader",
    "tmp_e2e_shader.gdshader.uid",
    "tmp_e2e_import.png",
    "tmp_e2e_import.png.import",
    "tmp_e2e_autorefresh.txt",
    "tmp_e2e_sub/tex.tres",
    "tmp_rename_refusal_base.tscn",
    "tmp_inspection_norm_1a2b3c4d.tscn",
    "e2e_scratch.tscn",
    "e2e_scratch_dir/deep/created.tscn",
    "e2e_obj_prop.tscn",
    "e2e_obj_prop_mat.tres.uid",
    "e2e_physics3d_scratch.tscn",
    "e2e_project_tools.gd",
    "session_a.tscn",
    "__node_meta_roundtrip.tscn",
    "__node_meta_roundtrip.tscn.uid",
    ".mcp/validators/e2e_validator.gd",
    "scenes/main.tscn/keep.gd",
)

_INPUT_ACTION = """mcp_e2e_input_action={
"deadzone": 0.3,
"events": []
}
"""


def test_heal_removes_every_suite_artifact_and_keeps_developer_files(tmp_path: Path) -> None:
    godot_dir = _project(tmp_path, _DEV_AUTOLOAD)
    for rel in _SCRATCH_FILES:
        (godot_dir / rel).parent.mkdir(parents=True, exist_ok=True)
        (godot_dir / rel).write_text("x")
    keep = ("main.tscn", "scenes/level.tscn", ".mcp/validators/mine.gd", "e2e_notes.md")
    for rel in keep:
        (godot_dir / rel).parent.mkdir(parents=True, exist_ok=True)
        (godot_dir / rel).write_text("dev")

    removed = heal_project(godot_dir)

    for rel in _SCRATCH_FILES:
        assert not (godot_dir / rel).exists(), rel
    for rel in keep:
        assert (godot_dir / rel).is_file(), rel
    assert not (godot_dir / "tmp_e2e_sub").exists()
    assert not (godot_dir / "e2e_scratch_dir").exists()
    assert not (godot_dir / "scenes" / "main.tscn").exists()
    assert "tmp_e2e_auto.gd" in removed


def test_heal_strips_every_test_owned_setting(tmp_path: Path) -> None:
    godot_dir = _project(tmp_path, "")
    project = godot_dir / "project.godot"
    clean = _HEADER + f"\n[autoload]\n\n{_DEV_AUTOLOAD}" + _TAIL
    dev_input = '\n[input]\n\nui_dev={\n"deadzone": 0.5,\n"events": []\n}\n'
    dirty = (
        clean.replace(
            'config/name="godot-mcp"\n',
            'config/name="godot-mcp"\nconfig/description="e2e test description"\n',
        ).replace(
            _DEV_AUTOLOAD, _DEV_AUTOLOAD + _PROBE_AUTOLOAD + 'E2EAuto="*res://tmp_e2e_auto.gd"\n'
        )
        + "\n[godot_mcp_e2e]\n\ncustom_key=42\n"
        + dev_input
        + _INPUT_ACTION
    )
    project.write_text(dirty)

    removed = heal_project(godot_dir)

    text = project.read_text()
    assert text == clean + dev_input
    joined = " ".join(removed)
    for name in (
        "GodotMcpProbe",
        "E2EAuto",
        "mcp_e2e_input_action",
        "custom_key",
        "config/description",
    ):
        assert name in joined


def test_heal_keeps_a_developer_value_of_a_shared_setting(tmp_path: Path) -> None:
    godot_dir = _project(tmp_path, _DEV_AUTOLOAD)
    project = godot_dir / "project.godot"
    mine = project.read_text().replace(
        'config/name="godot-mcp"\n', 'config/name="godot-mcp"\nconfig/description="my game"\n'
    )
    project.write_text(mine)

    assert heal_project(godot_dir) == []
    assert project.read_text() == mine


def test_owned_settings_name_both_test_autoloads() -> None:
    owned = {(section, key) for section, key, _ in TEST_OWNED_SETTINGS}
    assert {("autoload", "GodotMcpProbe"), ("autoload", "E2EAuto")} <= owned


def test_heal_never_deletes_a_tracked_file(tmp_path: Path) -> None:
    godot_dir = _project(tmp_path, "")
    tracked = godot_dir / "tmp_e2e_rescan.gd.uid"
    tracked.write_text("uid://tracked\n")
    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "godot/tmp_e2e_rescan.gd.uid"], check=True)
    subprocess.run([*git, "commit", "-qm", "seed"], check=True)
    (godot_dir / "tmp_e2e_rescan.gd").write_text("extends Node\n")

    heal_project(godot_dir)
    assert tracked.is_file()
    assert not (godot_dir / "tmp_e2e_rescan.gd").exists()

    session = project_session(godot_dir)
    next(session)
    _finish(session)
    assert tracked.is_file()


def test_session_snapshot_excludes_test_autoloads_from_a_killed_run(tmp_path: Path) -> None:
    # Killed mid-test_resource_files_e2e: E2EAuto left in project.godot.
    godot_dir = _project(tmp_path, _DEV_AUTOLOAD + 'E2EAuto="*res://tmp_e2e_auto.gd"\n')
    project = godot_dir / "project.godot"

    session = project_session(godot_dir)
    next(session)
    _finish(session)

    assert b"E2EAuto" not in project.read_bytes()


def test_heal_tolerates_a_file_vanishing_mid_heal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    godot_dir = _project(tmp_path, "")
    victim = godot_dir / "tmp_e2e_race.tscn"
    victim.write_text("[gd_scene]\n")
    real_unlink = Path.unlink

    def racing_unlink(self: Path, missing_ok: bool = False) -> None:
        if self == victim and self.exists():
            real_unlink(self)  # a concurrent cleanup wins the race after the glob
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", racing_unlink)
    heal_project(godot_dir)  # must not raise FileNotFoundError
    assert not victim.exists()


def test_heal_leaves_a_torn_project_godot_alone_and_warns(tmp_path: Path) -> None:
    godot_dir = _project(tmp_path, "")
    project = godot_dir / "project.godot"
    torn = project.read_bytes() + b'\n[autoload]\n\nGodotMcpProbe="*res://\xe2\x82'
    project.write_bytes(torn)
    (godot_dir / "tmp_e2e_scene.tscn").write_text("[gd_scene]\n")

    with pytest.warns(UserWarning, match="UTF-8"):
        heal_project(godot_dir)

    assert project.read_bytes() == torn
    assert not (godot_dir / "tmp_e2e_scene.tscn").exists()


def test_teardown_cleans_scratch_even_if_project_godot_vanished(tmp_path: Path) -> None:
    godot_dir = _project(tmp_path, _DEV_AUTOLOAD)
    project = godot_dir / "project.godot"
    snapshot = project.read_bytes()

    session = project_session(godot_dir)
    next(session)
    project.unlink()
    (godot_dir / "tmp_e2e_left.gd").write_text("extends Node\n")
    _finish(session)

    assert not (godot_dir / "tmp_e2e_left.gd").exists()
    assert project.read_bytes() == snapshot


def test_teardown_restore_failure_does_not_skip_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    godot_dir = _project(tmp_path, _DEV_AUTOLOAD)
    project = godot_dir / "project.godot"

    session = project_session(godot_dir)
    next(session)
    project.write_text("changed\n")
    (godot_dir / "tmp_e2e_left.gd").write_text("extends Node\n")
    real_write = Path.write_bytes

    def failing_write(self: Path, data: bytes) -> int:
        if self.name == "project.godot":
            raise PermissionError("read-only checkout")
        return real_write(self, data)

    monkeypatch.setattr(Path, "write_bytes", failing_write)
    with pytest.raises(PermissionError):
        _finish(session)
    assert not (godot_dir / "tmp_e2e_left.gd").exists()


def test_teardown_failure_does_not_shadow_the_sessions_own_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    godot_dir = _project(tmp_path, _DEV_AUTOLOAD)
    project = godot_dir / "project.godot"
    session = project_session(godot_dir)
    next(session)
    project.write_text("changed\n")
    monkeypatch.setattr(
        Path, "write_bytes", lambda self, data: (_ for _ in ()).throw(PermissionError("ro"))
    )

    with pytest.warns(UserWarning, match="teardown"), pytest.raises(RuntimeError, match="the test"):
        session.throw(RuntimeError("the test failed"))


def test_teardown_removes_a_project_godot_created_mid_session(tmp_path: Path) -> None:
    godot_dir = tmp_path / "godot"
    godot_dir.mkdir()
    session = project_session(godot_dir)
    next(session)
    (godot_dir / "project.godot").write_text("created by a test\n")
    _finish(session)

    assert not (godot_dir / "project.godot").exists()
