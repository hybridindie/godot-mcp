"""Unit tests for the project filesystem policy helpers (#1054, #1055, #1058, #1059)."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from mcp_server.fs_policy import (
    FsPolicyError,
    collect_project_files_strict,
    is_junction,
    is_junction_stat,
    is_link,
    link_kind,
    validate_existing_target,
    validate_relative_target,
)


def test_is_junction_stat_uses_windows_reparse_attributes() -> None:
    mount = SimpleNamespace(st_file_attributes=0x400, st_reparse_tag=0xA0000003)
    symlink = SimpleNamespace(st_file_attributes=0x400, st_reparse_tag=0xA000000C)
    regular = SimpleNamespace(st_file_attributes=0x0, st_reparse_tag=0)
    absent = SimpleNamespace()
    assert is_junction_stat(mount) is True
    assert is_junction_stat(symlink) is False
    assert is_junction_stat(regular) is False
    assert is_junction_stat(absent) is False


def test_is_junction_false_for_normal_file_and_posix_symlink(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    assert is_junction(tmp_path) is False
    link = tmp_path / "link"
    if sys.platform == "win32":
        return
    os.symlink(target, link, target_is_directory=True)
    assert is_junction(link) is False
    assert is_link(link) is True
    assert link_kind(link) == "symbolic link"


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "/etc/passwd",
        "../outside",
        "a/../b",
        "a\\b",
        ".git/config",
        "sub/.git/HEAD",
        "a//b",
        "a/./b",
        "a\x00b",
    ],
)
def test_validate_relative_target_rejects_unsafe_paths(bad: str) -> None:
    with pytest.raises(FsPolicyError):
        validate_relative_target(bad)


def test_validate_relative_target_accepts_normal_paths() -> None:
    assert validate_relative_target("a/b.txt") == ("a", "b.txt")
    assert validate_relative_target("file.gd") == ("file.gd",)


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="creating symlinks requires elevated privileges or Developer Mode on Windows",
)
def test_collect_strict_files_rejects_links_and_hardlinks(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    (project / "ok.gd").write_text("extends Node\n", encoding="utf-8")
    assert collect_project_files_strict(project) == {"ok.gd"}

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    os.symlink(outside, project / "linked", target_is_directory=True)
    with pytest.raises(FsPolicyError, match="linked"):
        collect_project_files_strict(project)
    (project / "linked").unlink()

    outside_file = tmp_path / "outside.txt"
    outside_file.write_text("outside", encoding="utf-8")
    os.link(outside_file, project / "hard.txt")
    with pytest.raises(FsPolicyError, match="hardlink"):
        collect_project_files_strict(project)
    (project / "hard.txt").unlink()

    os.symlink(tmp_path / "missing", project / "broken")
    with pytest.raises(FsPolicyError, match="broken"):
        collect_project_files_strict(project)


def test_validate_existing_target_allows_missing_trailing_path(tmp_path: Path) -> None:
    validate_existing_target(tmp_path, "new/dir/file.txt", require_file=True)


def test_validate_existing_target_rejects_directory_for_file(tmp_path: Path) -> None:
    (tmp_path / "slot").mkdir()
    with pytest.raises(FsPolicyError, match="directory"):
        validate_existing_target(tmp_path, "slot", require_file=True)


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="creating hard links requires elevated privileges or Developer Mode on Windows",
)
def test_validate_existing_target_rejects_hardlink(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    project = tmp_path / "proj"
    project.mkdir()
    os.link(outside, project / "hard.txt")
    with pytest.raises(FsPolicyError, match="hardlink"):
        validate_existing_target(project, "hard.txt", require_file=True)
    assert outside.read_text(encoding="utf-8") == "outside"
