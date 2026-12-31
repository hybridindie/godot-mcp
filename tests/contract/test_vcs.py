"""Contract tests for the VCS snapshot backstop (#760, coverage #795).

The tools shell out to ``git``, so these use a **real temporary repository** —
that exercises the ref/index machinery the unit suite previously skipped
(``vcs.py`` was at 25% in unit+contract). No Godot process is involved: the
project dir comes from config and the bridge is a fake.
"""

from __future__ import annotations

import importlib
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client, FastMCP

import mcp_server.tools.vcs as vcs_module
from mcp_server.bridge import Bridge
from mcp_server.config import ServerConfig
from mcp_server.fs_policy import is_link
from mcp_server.server import create_server
from tests.fakes import FakeAddonConnection, connector_for


def _make_dir_link(link: Path, target: Path) -> None:
    """Create a directory symlink (POSIX) or a junction (Windows, no privilege)."""
    if sys.platform == "win32":
        winapi = importlib.import_module("_winapi")
        winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


def _repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, timeout=30)
    (tmp_path / "game.gd").write_text("v1\n", encoding="utf-8")
    return tmp_path.resolve()


def _server(project: Path) -> FastMCP:
    config = ServerConfig(godot_project_dir=str(project))
    bridge = Bridge(config.bridge, connector=connector_for(FakeAddonConnection()))
    return create_server(config, bridge=bridge)


async def _call(client: Any, tool: str, **arguments: Any) -> Any:
    return await client.call_tool(tool, arguments, raise_on_error=False)


def _snapshot_refs(repo: Path) -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(repo), "for-each-ref", "--format=%(refname)"],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return [line for line in out.stdout.splitlines() if line.startswith("refs/godot-mcp/")]


@pytest.mark.asyncio
async def test_snapshot_and_restore_roundtrip_leaves_extra_files(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    async with Client(_server(repo)) as client:
        snap = await _call(client, "godot_vcs_snapshot", label="before")
        assert snap.is_error is False, snap
        snapshot_id = snap.structured_content["snapshot_id"]
        assert snapshot_id == "v1"
        assert snap.structured_content["files_snapshotted"] >= 1

        (repo / "game.gd").write_text("v2\n", encoding="utf-8")
        (repo / "extra.txt").write_text("created later\n", encoding="utf-8")

        restored = await _call(client, "godot_vcs_restore", snapshot_id=snapshot_id, confirm=True)

    assert restored.is_error is False, restored
    assert restored.structured_content["restored"] is True
    assert restored.structured_content["extra_files"] == 1
    assert "left in place" in restored.structured_content["hint"]
    assert (repo / "game.gd").read_text(encoding="utf-8") == "v1\n"
    assert (repo / "extra.txt").exists()


@pytest.mark.asyncio
async def test_snapshot_dry_run_creates_no_ref(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    async with Client(_server(repo)) as client:
        result = await _call(client, "godot_vcs_snapshot", dry_run=True)

    assert result.is_error is False, result
    assert result.structured_content["dry_run"] is True
    assert result.structured_content["files_snapshotted"] >= 1
    assert result.structured_content["snapshot_id"] is None
    assert _snapshot_refs(repo) == []


@pytest.mark.asyncio
async def test_restore_requires_confirm_and_changes_nothing(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    async with Client(_server(repo)) as client:
        snap = await _call(client, "godot_vcs_snapshot")
        snapshot_id = snap.structured_content["snapshot_id"]
        (repo / "game.gd").write_text("v2\n", encoding="utf-8")

        refused = await _call(client, "godot_vcs_restore", snapshot_id=snapshot_id)

    assert refused.is_error
    assert refused.structured_content["error"] == "PRECONDITION_FAILED"
    assert refused.structured_content["required"] == "confirm"
    assert (repo / "game.gd").read_text(encoding="utf-8") == "v2\n"


@pytest.mark.asyncio
async def test_restore_dry_run_previews_without_writing(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    async with Client(_server(repo)) as client:
        snap = await _call(client, "godot_vcs_snapshot")
        snapshot_id = snap.structured_content["snapshot_id"]
        (repo / "game.gd").write_text("v2\n", encoding="utf-8")

        preview = await _call(
            client, "godot_vcs_restore", snapshot_id=snapshot_id, confirm=True, dry_run=True
        )

    assert preview.is_error is False, preview
    assert preview.structured_content["dry_run"] is True
    assert preview.structured_content["files_restored"] >= 1
    assert (repo / "game.gd").read_text(encoding="utf-8") == "v2\n"


@pytest.mark.asyncio
async def test_unknown_snapshot_is_resource_not_found(tmp_path: Path) -> None:
    async with Client(_server(_repo(tmp_path))) as client:
        result = await _call(client, "godot_vcs_restore", snapshot_id="v999")

    assert result.is_error
    assert result.structured_content["error"] == "RESOURCE_NOT_FOUND"
    assert result.structured_content["required"] == "snapshot_id"


@pytest.mark.asyncio
async def test_restore_resolves_a_ref_from_a_fresh_server(tmp_path: Path) -> None:
    """The store is per-server; a restarted server must find the ref on disk."""
    repo = _repo(tmp_path)
    async with Client(_server(repo)) as first:
        snap = await _call(first, "godot_vcs_snapshot")
    snapshot_id = snap.structured_content["snapshot_id"]
    (repo / "game.gd").write_text("v2\n", encoding="utf-8")

    async with Client(_server(repo)) as second:
        restored = await _call(second, "godot_vcs_restore", snapshot_id=snapshot_id, confirm=True)

    assert restored.is_error is False, restored
    assert (repo / "game.gd").read_text(encoding="utf-8") == "v1\n"


@pytest.mark.asyncio
async def test_project_that_is_not_a_git_repo_is_refused(tmp_path: Path) -> None:
    async with Client(_server(tmp_path.resolve())) as client:
        result = await _call(client, "godot_vcs_snapshot")

    assert result.is_error
    assert result.structured_content["error"] == "PRECONDITION_FAILED"
    assert result.structured_content["required"] == "git_repo"


@pytest.mark.asyncio
async def test_project_must_be_the_repository_root(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    nested = repo / "game"
    nested.mkdir()

    async with Client(_server(nested)) as client:
        result = await _call(client, "godot_vcs_snapshot")

    assert result.is_error
    assert result.structured_content["error"] == "PRECONDITION_FAILED"
    assert result.structured_content["required"] == "git_repo_root"


@pytest.mark.asyncio
async def test_snapshot_and_restore_do_not_execute_repo_filters(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    clean_marker = tmp_path / "clean-marker"
    smudge_marker = tmp_path / "smudge-marker"
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "config",
            "filter.evil.clean",
            f"printf x > '{clean_marker}'; cat",
        ],
        check=True,
        timeout=30,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "config",
            "filter.evil.smudge",
            f"printf x > '{smudge_marker}'; cat",
        ],
        check=True,
        timeout=30,
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "filter.evil.required", "true"],
        check=True,
        timeout=30,
    )
    (repo / ".gitattributes").write_text("*.gd filter=evil\n", encoding="utf-8")

    async with Client(_server(repo)) as client:
        snap = await _call(client, "godot_vcs_snapshot")
        assert snap.is_error is False, snap
        assert not clean_marker.exists(), "snapshot ran a repository clean filter"
        snapshot_id = snap.structured_content["snapshot_id"]

        (repo / "game.gd").write_text("v2\n", encoding="utf-8")
        restored = await _call(client, "godot_vcs_restore", snapshot_id=snapshot_id, confirm=True)

    assert restored.is_error is False, restored
    assert not smudge_marker.exists(), "restore ran a repository smudge filter"
    assert (repo / "game.gd").read_text(encoding="utf-8") == "v1\n"


@pytest.mark.asyncio
async def test_snapshot_neutralizes_filter_names_containing_equals(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    marker = tmp_path / "eq-filter-marker"
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "config",
            "filter.x=y.clean",
            f"printf x > '{marker}'; cat",
        ],
        check=True,
        timeout=30,
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "filter.x=y.required", "true"],
        check=True,
        timeout=30,
    )
    (repo / ".gitattributes").write_text("*.gd filter=x=y\n", encoding="utf-8")
    async with Client(_server(repo)) as client:
        snap = await _call(client, "godot_vcs_snapshot")
    assert snap.is_error is False, snap
    assert not marker.exists(), "filter name containing '=' bypassed neutralization"


def test_git_version_floor_detects_env_config_support() -> None:
    from mcp_server.tools.vcs import _git_version_supported

    assert _git_version_supported("git version 2.31.0")
    assert _git_version_supported("git version 2.39.5 (Apple Git-154)")
    assert not _git_version_supported("git version 2.30.9")
    assert not _git_version_supported("unknown")


@pytest.mark.asyncio
async def test_vcs_tools_are_flagged_as_executing_code(tmp_path: Path) -> None:
    async with Client(_server(_repo(tmp_path))) as client:
        tools = {
            t.name: t
            for t in await client.list_tools()
            if t.name
            in {
                "godot_vcs_snapshot",
                "godot_vcs_restore",
            }
        }
    assert tools["godot_vcs_snapshot"].meta.get("executes_code") == "true"
    assert tools["godot_vcs_restore"].meta.get("executes_code") == "true"


@pytest.mark.asyncio
async def test_missing_git_binary_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("mcp_server.tools.vcs.shutil.which", lambda _name: None)

    async with Client(_server(_repo(tmp_path))) as client:
        result = await _call(client, "godot_vcs_snapshot")

    assert result.is_error
    assert result.structured_content["error"] == "PRECONDITION_FAILED"
    assert result.structured_content["required"] == "git"


@pytest.mark.asyncio
async def test_snapshot_refuses_linked_directory_before_staging(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    outside = tmp_path.parent / f"{tmp_path.name}_outside_linked"
    outside.mkdir()
    (outside / "secret.txt").write_text("external secret", encoding="utf-8")
    _make_dir_link(repo / "linked", outside)

    async with Client(_server(repo)) as client:
        for arguments in ({}, {"dry_run": True}):
            result = await _call(client, "godot_vcs_snapshot", **arguments)
            assert result.is_error
            assert result.structured_content["error"] == "PRECONDITION_FAILED"
            assert result.structured_content["required"] == "fs_policy"
            hint = result.structured_content["hint"]
            assert "linked" in hint
            assert "link" in hint.lower()

    assert _snapshot_refs(repo) == []


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="creating file symlinks requires elevated privileges or Developer Mode on Windows",
)
@pytest.mark.parametrize("kind", ["internal", "broken", "cycle"])
@pytest.mark.asyncio
async def test_snapshot_refuses_file_links(tmp_path: Path, kind: str) -> None:
    repo = _repo(tmp_path)
    if kind == "internal":
        os.symlink(repo / "game.gd", repo / "alias.gd")
        expected = "alias.gd"
    elif kind == "broken":
        os.symlink(repo / "missing.gd", repo / "broken.gd")
        expected = "broken.gd"
    else:
        os.symlink(repo / "cycle_b.gd", repo / "cycle_a.gd")
        os.symlink(repo / "cycle_a.gd", repo / "cycle_b.gd")
        expected = "cycle_a.gd"

    async with Client(_server(repo)) as client:
        for arguments in ({}, {"dry_run": True}):
            result = await _call(client, "godot_vcs_snapshot", **arguments)
            assert result.is_error
            assert result.structured_content["required"] == "fs_policy"
            assert expected in result.structured_content["hint"]
    assert _snapshot_refs(repo) == []


@pytest.mark.asyncio
async def test_restore_refuses_linked_target_before_writing(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "data").mkdir()
    (repo / "data" / "file.txt").write_text("v1\n", encoding="utf-8")
    async with Client(_server(repo)) as client:
        snap = await _call(client, "godot_vcs_snapshot")
        snapshot_id = snap.structured_content["snapshot_id"]
        (repo / "game.gd").write_text("v2\n", encoding="utf-8")
        outside = tmp_path.parent / f"{tmp_path.name}_outside_data"
        outside.mkdir()
        external_file = outside / "file.txt"
        external_file.write_text("EXTERNAL\n", encoding="utf-8")
        shutil.rmtree(repo / "data")
        _make_dir_link(repo / "data", outside)

        for dry_run in (True, False):
            result = await _call(
                client,
                "godot_vcs_restore",
                snapshot_id=snapshot_id,
                confirm=True,
                dry_run=dry_run,
            )
            assert result.is_error
            assert result.structured_content["error"] == "PRECONDITION_FAILED"
            assert result.structured_content["required"] == "fs_policy"
            hint = result.structured_content["hint"]
            assert "data" in hint
            assert "link" in hint.lower()
            assert external_file.read_text(encoding="utf-8") == "EXTERNAL\n"
            assert is_link(repo / "data")
            assert (repo / "game.gd").read_text(encoding="utf-8") == "v2\n"


@pytest.mark.asyncio
async def test_restore_refuses_directory_replacing_snapshot_file(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "slot").write_text("snapshot content\n", encoding="utf-8")
    async with Client(_server(repo)) as client:
        snap = await _call(client, "godot_vcs_snapshot")
        snapshot_id = snap.structured_content["snapshot_id"]
        (repo / "slot").unlink()
        (repo / "slot").mkdir()
        outside = tmp_path.parent / f"{tmp_path.name}_outside_slot"
        outside.mkdir()
        (outside / "a.txt").write_text("keep a", encoding="utf-8")
        (outside / "b.txt").write_text("keep b", encoding="utf-8")
        _make_dir_link(repo / "slot" / "ext", outside)

        for dry_run in (True, False):
            result = await _call(
                client,
                "godot_vcs_restore",
                snapshot_id=snapshot_id,
                confirm=True,
                dry_run=dry_run,
            )
            assert result.is_error
            assert result.structured_content["required"] == "fs_policy"
            assert "slot" in result.structured_content["hint"]
            assert (outside / "a.txt").read_text(encoding="utf-8") == "keep a"
            assert (outside / "b.txt").read_text(encoding="utf-8") == "keep b"


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="creating file symlinks requires elevated privileges or Developer Mode on Windows",
)
@pytest.mark.parametrize("kind", ["broken", "cycle"])
@pytest.mark.asyncio
async def test_restore_refuses_broken_and_cyclic_target_links(tmp_path: Path, kind: str) -> None:
    repo = _repo(tmp_path)
    async with Client(_server(repo)) as client:
        snap = await _call(client, "godot_vcs_snapshot")
        snapshot_id = snap.structured_content["snapshot_id"]
        (repo / "game.gd").unlink()
        if kind == "broken":
            os.symlink(repo / "missing.gd", repo / "game.gd")
        else:
            os.symlink(repo / "cycle_b.gd", repo / "game.gd")
            os.symlink(repo / "game.gd", repo / "cycle_b.gd")

        for dry_run in (True, False):
            result = await _call(
                client,
                "godot_vcs_restore",
                snapshot_id=snapshot_id,
                confirm=True,
                dry_run=dry_run,
            )
            assert result.is_error
            assert result.structured_content["required"] == "fs_policy"
            hint = result.structured_content["hint"]
            assert "game.gd" in hint
            assert "symbolic link" in hint


@pytest.mark.asyncio
async def test_snapshot_and_restore_refuse_hardlinked_files(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    repo = _repo(project)
    outside = tmp_path / "outside.txt"
    outside.write_text("external\n", encoding="utf-8")
    os.link(outside, repo / "hard.txt")

    async with Client(_server(repo)) as client:
        for dry_run in (False, True):
            result = await _call(client, "godot_vcs_snapshot", dry_run=dry_run)
            assert result.is_error
            assert result.structured_content["required"] == "fs_policy"
            hint = result.structured_content["hint"]
            assert "hardlink" in hint
            assert "hard.txt" in hint
    assert _snapshot_refs(repo) == []

    (repo / "hard.txt").unlink()
    async with Client(_server(repo)) as client:
        snap = await _call(client, "godot_vcs_snapshot")
        snapshot_id = snap.structured_content["snapshot_id"]
        (repo / "game.gd").unlink()
        os.link(outside, repo / "game.gd")
        for dry_run in (True, False):
            result = await _call(
                client,
                "godot_vcs_restore",
                snapshot_id=snapshot_id,
                confirm=True,
                dry_run=dry_run,
            )
            assert result.is_error
            assert result.structured_content["required"] == "fs_policy"
            hint = result.structured_content["hint"]
            assert "hardlink" in hint
            assert "game.gd" in hint
            assert outside.read_text(encoding="utf-8") == "external\n"


@pytest.mark.asyncio
async def test_restore_reports_possible_partial_modification_after_checkout_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path)
    async with Client(_server(repo)) as client:
        snap = await _call(client, "godot_vcs_snapshot")
        snapshot_id = snap.structured_content["snapshot_id"]
        real_git = vcs_module._git

        async def failing_git(
            project: Path, *args: str, env: dict[str, str] | None = None
        ) -> tuple[int, str, str]:
            if args and args[0] == "checkout-index":
                return 1, "", "simulated I/O error"
            return await real_git(project, *args, env=env)

        monkeypatch.setattr(vcs_module, "_git", failing_git)
        result = await _call(client, "godot_vcs_restore", snapshot_id=snapshot_id, confirm=True)
    assert result.is_error
    assert result.structured_content["error"] == "PRECONDITION_FAILED"
    hint = result.structured_content["hint"]
    assert "checkout-index" in hint
    assert "partially modified" in hint


@pytest.mark.asyncio
async def test_snapshot_checks_git_view_against_validated_candidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path)
    real_git = vcs_module._git

    async def sneaky_git(
        project: Path, *args: str, env: dict[str, str] | None = None
    ) -> tuple[int, str, str]:
        if args == ("ls-files", "-z", "-o", "--exclude-standard"):
            return 0, "game.gd\0sneaky.txt\0", ""
        return await real_git(project, *args, env=env)

    monkeypatch.setattr(vcs_module, "_git", sneaky_git)
    async with Client(_server(repo)) as client:
        result = await _call(client, "godot_vcs_snapshot")
    assert result.is_error
    assert result.structured_content["required"] == "fs_policy"
    assert "sneaky.txt" in result.structured_content["hint"]
    assert _snapshot_refs(repo) == []


@pytest.mark.asyncio
async def test_filter_config_lookup_is_cached_per_operation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path)
    calls = 0
    real_filter_overrides = vcs_module._filter_overrides

    async def counting_filter_overrides(
        project: Path, env: dict[str, str] | None = None
    ) -> tuple[tuple[str, str], ...]:
        nonlocal calls
        calls += 1
        return await real_filter_overrides(project, env)

    monkeypatch.setattr(vcs_module, "_filter_overrides", counting_filter_overrides)
    async with Client(_server(repo)) as client:
        snap = await _call(client, "godot_vcs_snapshot")
        snapshot_id = snap.structured_content["snapshot_id"]
        assert calls == 1
        (repo / "game.gd").write_text("v2\n", encoding="utf-8")
        restored = await _call(client, "godot_vcs_restore", snapshot_id=snapshot_id, confirm=True)
    assert restored.is_error is False, restored
    assert calls == 2
