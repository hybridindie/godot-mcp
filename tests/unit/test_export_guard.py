"""Unit tests for export output containment (issue #1013)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastmcp.exceptions import ToolError

from mcp_server.tools.export import _guard_export_output


@pytest.mark.parametrize(
    "alias",
    [
        ".. \\outside.exe",  # Win32 trims the trailing space to '..'
        "build\\.. \\outside.exe",
        "C:..\\outside.exe",  # drive-relative alias
        "build\\game.exe:stream",  # ADS
        "project.godot.",  # trailing dot alias
        "build /game.exe",  # trailing space alias
        "CON.exe",  # Windows reserved device name
    ],
)
def test_export_guard_rejects_windows_alias_segments(tmp_path: Path, alias: str) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    with pytest.raises(ToolError, match="Windows path alias"):
        _guard_export_output(str(project), alias, confirm=False)


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="creating symlinks requires elevated privileges or Developer Mode on Windows",
)
def test_export_guard_resolves_symlinks_inside_the_project(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    link = project / "link"
    os.symlink(outside, link, target_is_directory=True)

    with pytest.raises(ToolError, match="outside the project dir"):
        _guard_export_output(str(project), "link/game.x86_64", confirm=False)
    _guard_export_output(str(project), "link/game.x86_64", confirm=True)


def test_export_guard_allows_contained_paths(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    _guard_export_output(str(project), "build/game.x86_64", confirm=False)
    _guard_export_output(str(project), "./build/game.x86_64", confirm=False)
