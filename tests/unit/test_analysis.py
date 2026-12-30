"""Unit tests for static analysis (issue #49) over a synthetic project tree."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from mcp_server import analysis


def _make_project(root: Path) -> None:
    (root / "project.godot").write_text(
        'config_version=5\n[application]\nrun/main_scene="res://main.tscn"\n'
        '[autoload]\nGame="*res://game.gd"\n',
        encoding="utf-8",
    )
    # main.tscn references an icon, the game script, and declares a connection
    (root / "main.tscn").write_text(
        "[gd_scene load_steps=3 format=3]\n"
        '[ext_resource type="Texture2D" path="res://used.png" id="1"]\n'
        '[ext_resource type="Script" path="res://game.gd" id="2"]\n'
        '[node name="Main" type="Node2D"]\n'
        '[node name="Button" type="Button" parent="."]\n'
        '[connection signal="pressed" from="Button" to="." method="_on_pressed"]\n',
        encoding="utf-8",
    )
    (root / "used.png").write_bytes(b"\x89PNG\r\n")  # content irrelevant
    (root / "unused.png").write_bytes(b"\x89PNG\r\n")
    (root / "game.gd").write_text(
        'extends Node\nconst A = preload("res://a.gd")\n', encoding="utf-8"
    )
    # a.gd <-> b.gd form a cycle
    (root / "a.gd").write_text('extends Node\nconst B = preload("res://b.gd")\n', encoding="utf-8")
    (root / "b.gd").write_text('extends Node\nconst A = preload("res://a.gd")\n', encoding="utf-8")
    (root / "lonely.gd").write_text("extends Node\n", encoding="utf-8")


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="creating symlinks requires elevated privileges or Developer Mode on Windows",
)
def test_scan_skips_symlinks_outside_the_project(tmp_path: Path) -> None:
    _make_project(tmp_path)
    outside = tmp_path.parent / f"{tmp_path.name}_outside.gd"
    outside.write_text('extends Node\nconst X = preload("res://a.gd")\n', encoding="utf-8")
    os.symlink(outside, tmp_path / "leak.gd")
    index = analysis.scan(tmp_path)
    assert "res://leak.gd" not in index.resources
    assert "res://leak.gd" not in index.texts


def test_find_unused_resources(tmp_path: Path) -> None:
    _make_project(tmp_path)
    index = analysis.scan(tmp_path)
    result = analysis.find_unused_resources(index)
    assert "res://unused.png" in result["unused"]
    assert "res://used.png" not in result["unused"]
    assert "res://main.tscn" not in result["unused"]  # entry point (main scene)
    assert "res://game.gd" not in result["unused"]  # entry point (autoload)


def test_analyze_signal_flow(tmp_path: Path) -> None:
    _make_project(tmp_path)
    index = analysis.scan(tmp_path)
    flow = analysis.analyze_signal_flow(index)
    assert flow["count"] == 1
    conn = flow["connections"][0]
    assert conn["scene"] == "res://main.tscn"
    assert conn["signal"] == "pressed" and conn["method"] == "_on_pressed"
    # scoping to a non-matching scene yields nothing
    assert analysis.analyze_signal_flow(index, "res://other.tscn")["count"] == 0


def test_signal_connection_serializes_with_wire_aliases() -> None:
    # Regression test for the FastMCP 4.0.0b2+ structured-content regression
    # (issue #353): FastMCP's `_serialize_to_jsonable` calls
    # `TypeAdapter.dump_python(data, mode="json")` with the default
    # `by_alias=False`, so Pydantic `Field(alias=...)` no longer reaches the
    # wire. SignalConnection's contract is the alias keys `from`/`to`
    # (see the `analyze_signal_flow` tool docstring), so a wrap serializer
    # remaps the snake_case field names to the aliases regardless of the
    # `by_alias` flag FastMCP passes. This pins that contract.
    from pydantic import TypeAdapter

    from mcp_server.models.analysis import SignalConnection

    # `from`/`to` are Python keywords, so construct via the aliases.
    sc = SignalConnection.model_validate(
        {
            "scene": "res://main.tscn",
            "signal": "pressed",
            "from": "Button",
            "to": ".",
            "method": "_on_pressed",
        }
    )
    ta = TypeAdapter(SignalConnection)
    # FastMCP 4.0.0b2+ path: by_alias=False (the default).
    wire = ta.dump_python(sc, mode="json")
    assert wire["from"] == "Button", f"alias 'from' lost on wire: {wire!r}"
    assert wire["to"] == ".", f"alias 'to' lost on wire: {wire!r}"
    # The explicit by_alias=True path must still work too.
    wire_alias = ta.dump_python(sc, mode="json", by_alias=True)
    assert wire_alias["from"] == "Button" and wire_alias["to"] == "."


def test_detect_circular_dependencies(tmp_path: Path) -> None:
    _make_project(tmp_path)
    index = analysis.scan(tmp_path)
    result = analysis.detect_circular_dependencies(index)
    assert result["count"] == 1
    cycle_list = result["cycles"][0]
    assert len(cycle_list) == len(set(cycle_list))  # no duplicated closing node
    assert set(cycle_list) == {"res://a.gd", "res://b.gd"}


def test_plugin_cfg_script_is_an_entry_point(tmp_path: Path) -> None:
    addon = tmp_path / "addons" / "demo"
    addon.mkdir(parents=True)
    # relative script= (the common form) and an absolute one both resolve to res:// paths
    (addon / "plugin.cfg").write_text('[plugin]\nscript="demo.gd"\n', encoding="utf-8")
    (addon / "demo.gd").write_text("@tool\nextends EditorPlugin\n", encoding="utf-8")
    abs_addon = tmp_path / "addons" / "abs"
    abs_addon.mkdir(parents=True)
    (abs_addon / "plugin.cfg").write_text(
        '[plugin]\nscript="res://addons/abs/abs.gd"\n', encoding="utf-8"
    )
    (abs_addon / "abs.gd").write_text("@tool\nextends EditorPlugin\n", encoding="utf-8")
    index = analysis.scan(tmp_path)
    unused = analysis.find_unused_resources(index)["unused"]
    assert "res://addons/demo/demo.gd" not in unused
    assert "res://addons/abs/abs.gd" not in unused


def test_project_stats(tmp_path: Path) -> None:
    _make_project(tmp_path)
    index = analysis.scan(tmp_path)
    stats = analysis.project_stats(index)
    assert stats["scenes"] == 1
    assert stats["scripts"] == 4  # game, a, b, lonely
    assert stats["total_nodes"] == 2  # Main + Button
    assert stats["connections"] == 1
    assert stats["by_extension"][".png"] == 2
    assert stats["busiest_scenes"][0]["scene"] == "res://main.tscn"


def test_project_structure(tmp_path: Path) -> None:
    _make_project(tmp_path)
    index = analysis.scan(tmp_path)
    structure = analysis.project_structure(index)
    # Buckets are sorted, non-overlapping, and cover every indexed file.
    assert structure["scenes"] == ["res://main.tscn"]
    assert structure["scripts"] == [
        "res://a.gd",
        "res://b.gd",
        "res://game.gd",
        "res://lonely.gd",
    ]
    assert structure["resources"] == ["res://unused.png", "res://used.png"]
    # main scene + autoload script are entry points.
    assert set(structure["entry_points"]) == {"res://main.tscn", "res://game.gd"}


def test_scan_skips_godot_cache(tmp_path: Path) -> None:
    _make_project(tmp_path)
    (tmp_path / ".godot").mkdir()
    (tmp_path / ".godot" / "cached.png").write_bytes(b"x")
    index = analysis.scan(tmp_path)
    assert "res://.godot/cached.png" not in index.resources


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="creating symlinks requires elevated privileges or Developer Mode on Windows",
)
def test_scan_does_not_follow_link_dirs_or_duplicate_internal_links(tmp_path: Path) -> None:
    _make_project(tmp_path)
    outside = tmp_path.parent / f"{tmp_path.name}_outside_dir"
    outside.mkdir()
    (outside / "secret.gd").write_text(
        'extends Node\nconst MARKER = "EXTERNAL_SECRET"\n', encoding="utf-8"
    )
    os.symlink(outside, tmp_path / "linked_out", target_is_directory=True)
    # Internal directory symlink to the project root (would loop/duplicate).
    os.symlink(tmp_path, tmp_path / "loop", target_is_directory=True)
    # Internal file symlink: canonical path (game.gd) wins, alias skipped.
    os.symlink(tmp_path / "game.gd", tmp_path / "alias.gd")
    # Broken and cyclic links are skipped.
    os.symlink(tmp_path / "missing.gd", tmp_path / "broken.gd")
    os.symlink(tmp_path / "cycle_b.gd", tmp_path / "cycle_a.gd")
    os.symlink(tmp_path / "cycle_a.gd", tmp_path / "cycle_b.gd")

    index = analysis.scan(tmp_path)

    assert "res://game.gd" in index.texts
    for skipped in (
        "res://linked_out/secret.gd",
        "res://loop/game.gd",
        "res://alias.gd",
        "res://broken.gd",
        "res://cycle_a.gd",
        "res://cycle_b.gd",
    ):
        assert skipped not in index.resources
        assert skipped not in index.texts
    assert not any("EXTERNAL_SECRET" in text for text in index.texts.values())
    # Deterministic and no duplicates across runs.
    resources = sorted(index.resources)
    assert len(resources) == len(set(resources))
    again = analysis.scan(tmp_path)
    assert sorted(again.resources) == resources
    assert sorted(again.texts) == sorted(index.texts)


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="creating hard links requires elevated privileges or Developer Mode on Windows",
)
def test_scan_skips_hardlinked_files(tmp_path: Path) -> None:
    _make_project(tmp_path)
    outside = tmp_path.parent / f"{tmp_path.name}_outside_hard.gd"
    outside.write_text('extends Node\nconst MARKER = "EXTERNAL_HARD"\n', encoding="utf-8")
    os.link(outside, tmp_path / "hard.gd")
    index = analysis.scan(tmp_path)
    assert "res://hard.gd" not in index.resources
    assert "res://hard.gd" not in index.texts
    assert not any("EXTERNAL_HARD" in text for text in index.texts.values())
