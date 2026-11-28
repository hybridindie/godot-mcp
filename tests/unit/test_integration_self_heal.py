"""Unit tests for the integration suite's self-heal (issue #931, deterministic).

The live-editor e2e tests register a ``GodotMcpProbe`` autoload and save
``tmp_e2e_*.tscn`` scratch scenes, restoring ``project.godot`` in ``finally``. A
killed run skips that ``finally`` and leaves the checkout dirty. These pin the
session-level heal against a tmp project dir: only the tests' own artifacts go,
a developer's autoloads and scenes stay, and the session restores
``project.godot`` byte-for-byte.
"""

from __future__ import annotations

from pathlib import Path

from tests.integration._godot import heal_project, project_session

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


def test_heal_removes_leftover_probe_and_tmp_scenes_only(tmp_path: Path) -> None:
    godot_dir = _project(tmp_path, _DEV_AUTOLOAD + _PROBE_AUTOLOAD)
    (godot_dir / "tmp_e2e_runtime_inspect.tscn").write_text("[gd_scene]\n")
    (godot_dir / "tmp_e2e_runtime_inspect.tscn.uid").write_text("uid://x\n")
    (godot_dir / "tmp_e2e_profiling.tscn").write_text("[gd_scene]\n")
    (godot_dir / "main.tscn").write_text("[gd_scene]\n")  # a developer's scene
    (godot_dir / "tmp_e2e_shader.gdshader").write_text("")  # not a scene: out of scope

    removed = heal_project(godot_dir)

    text = (godot_dir / "project.godot").read_text()
    assert "GodotMcpProbe" not in text
    assert _DEV_AUTOLOAD in text
    assert text == _HEADER + f"\n[autoload]\n\n{_DEV_AUTOLOAD}" + _TAIL
    assert not list(godot_dir.glob("tmp_e2e_*.tscn*"))
    assert (godot_dir / "main.tscn").is_file()
    assert (godot_dir / "tmp_e2e_shader.gdshader").is_file()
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

    session.close()  # session teardown (the fixture's finalizer)
    assert project.read_bytes() == healed
    assert not (godot_dir / "tmp_e2e_profiling.tscn").exists()
