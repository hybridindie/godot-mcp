"""Unit tests for the res:// containment types (issue #637)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from mcp_server.paths import (
    contained_project_path,
    ensure_export_path,
    ensure_res_path,
    escapes_res_root,
)


@pytest.mark.parametrize(
    "bad",
    [
        "scenes/main.tscn",  # no scheme
        "/etc/passwd",  # absolute filesystem path
        "res://../evil.gd",  # escapes the root
        "res://..",
        "res://a/../../b.gd",
        "res:///etc/x.gd",  # scheme + absolute
        "res://..\\..\\evil.gd",  # Windows backslash traversal
        "res://C:/evil.gd",  # Windows drive prefix
        "res://c:evil.gd",
        "res://./C:/evil.gd",  # drive after a harmless component
        "res://a/../C:/evil.gd",
        "res://a/C:/evil.gd",
        "res://ab:c.gd",  # colon/ADS alias component
        "res://.. /evil.gd",  # Win32 trims trailing space to '..'
        "res://a/.. /evil.gd",
        "res://project.godot.",  # trailing dot alias
        "res://dir /evil.gd",  # trailing space alias
        "res://a\x00b.gd",  # NUL byte
        "res://CON.gd",  # Windows reserved device name
        "res://sub/NUL",  # Windows reserved device name
        "res://com1.txt",  # Windows reserved device name (case-insensitive)
    ],
)
def test_ensure_res_path_rejects_non_contained(bad: str) -> None:
    with pytest.raises(ValueError):
        ensure_res_path(bad)


@pytest.mark.parametrize(
    "good",
    [
        "res://scenes/main.tscn",
        "res://a/b/../c.gd",  # uses '..' but stays inside
        "res://",  # project root (valid for a directory)
        "res://.godot/imported/x.png",
        "res://a/..",  # normalises to the project root
    ],
)
def test_ensure_res_path_accepts_contained(good: str) -> None:
    assert ensure_res_path(good) == good


def test_escapes_res_root_matches_route_predicate() -> None:
    assert escapes_res_root("res://../x") is True
    assert escapes_res_root("res://../") is True
    assert escapes_res_root("res:///abs") is True
    assert escapes_res_root("res://..\\x") is True  # Windows separator
    assert escapes_res_root("res://C:/x") is True  # Windows drive
    assert escapes_res_root("res://./C:/x") is True  # embedded drive alias
    assert escapes_res_root("res://a/../C:/x") is True
    assert escapes_res_root("res://.. /x") is True  # Win32 '..' alias
    assert escapes_res_root("res://a/../b") is False
    assert escapes_res_root("res://scenes/main.tscn") is False


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="creating symlinks requires elevated privileges or Developer Mode on Windows",
)
def test_contained_project_path_rejects_symlink_escape(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    outside = tmp_path / "outside.gd"
    outside.write_text("extends Node\n", encoding="utf-8")
    os.symlink(outside, project / "leak.gd")
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    os.symlink(outside_dir, project / "link", target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        contained_project_path(str(project), "res://leak.gd")
    with pytest.raises(ValueError, match="symlink"):
        contained_project_path(str(project), "res://link/x.gd")
    (project / "real.gd").write_text("extends Node\n", encoding="utf-8")
    assert contained_project_path(str(project), "res://real.gd").is_file()


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="creating symlinks requires elevated privileges or Developer Mode on Windows",
)
def test_contained_project_path_rejects_broken_cyclic_and_out_and_back_links(
    tmp_path: Path,
) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    (project / "real.gd").write_text("extends Node\n", encoding="utf-8")
    os.symlink(tmp_path / "missing.gd", project / "broken.gd")
    os.symlink(project / "loop_b.gd", project / "loop_a.gd")
    os.symlink(project / "loop_a.gd", project / "loop_b.gd")
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, project / "out")
    os.symlink(project, outside / "back")
    for bad in ("res://broken.gd", "res://loop_a.gd", "res://out/back/real.gd"):
        with pytest.raises(ValueError, match="symlink"):
            contained_project_path(str(project), bad)


def test_contained_project_path_accepts_contained_relative_paths(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    (project / "sub").mkdir(parents=True)
    (project / "a.gd").write_text("", encoding="utf-8")
    assert contained_project_path(str(project), "res://sub/../a.gd") == (project.resolve() / "a.gd")


def test_contained_project_path_rejects_hardlinked_file_for_read_and_write(
    tmp_path: Path,
) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    outside = tmp_path / "outside.gd"
    outside.write_text("external\n", encoding="utf-8")
    os.link(outside, project / "hard.gd")

    def _read(value: str) -> str:
        return contained_project_path(str(project), value).read_text(encoding="utf-8")

    def _write(value: str, content: str) -> None:
        contained_project_path(str(project), value).write_text(content, encoding="utf-8")

    with pytest.raises(ValueError, match="hardlink"):
        _read("res://hard.gd")
    with pytest.raises(ValueError, match="hardlink"):
        _write("res://hard.gd", "modified\n")
    assert outside.read_text(encoding="utf-8") == "external\n"


def test_contained_project_path_keeps_normal_file_operations_working(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    (project / "sub").mkdir(parents=True)
    normal = contained_project_path(str(project), "res://sub/normal.gd")
    normal.write_text("extends Node\n", encoding="utf-8")
    assert (
        contained_project_path(str(project), "res://sub/normal.gd").read_text(encoding="utf-8")
        == "extends Node\n"
    )
    # A not-yet-existing file is allowed for a write; a directory's nlink > 1 is normal.
    new_path = contained_project_path(str(project), "res://sub/new.gd")
    assert new_path == project.resolve() / "sub" / "new.gd"
    assert contained_project_path(str(project), "res://sub").is_dir()


def test_ensure_export_path_allows_absolute_but_rejects_empty() -> None:
    assert ensure_export_path("/tmp/build/game.x86_64") == "/tmp/build/game.x86_64"
    assert ensure_export_path("build/game.x86_64") == "build/game.x86_64"
    with pytest.raises(ValueError):
        ensure_export_path("")
    with pytest.raises(ValueError):
        ensure_export_path("a\x00b")
