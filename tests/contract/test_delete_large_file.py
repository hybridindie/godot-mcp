"""Contract tests for the delete undo byte cap (issue #910).

``cmd_delete_resource_file`` keeps a deleted file's bytes in the UndoRedo action so
undo can restore it. A huge asset would pin those bytes in the editor's history for
the session, so a file over the cap (``GODOT_MCP_UNDO_MAX_BYTES``, 16 MiB default)
is deleted without a byte snapshot and reported honestly: ``undoable: false``,
``reversible_by: "vcs"`` and a hint pointing at the VCS snapshot backstop (#760).
The live behavior is ``godot/tests/delete_large_file_smoke.gd``, run headless here.
"""

from __future__ import annotations

import pytest

from mcp_server.models.project_fs import DeleteResourceFileResult
from tests.integration._godot import GODOT_BIN, run_godot

SMOKE = "delete_large_file_smoke.gd"


@pytest.mark.skipif(GODOT_BIN is None, reason="Godot binary not installed")
def test_delete_large_file_smoke() -> None:
    """Over the cap: deleted, no undo action, undoable=false + VCS hint."""
    result = run_godot(["--script", f"res://tests/{SMOKE}"])
    output = result.stdout + result.stderr
    assert "DELETE_LARGE_TEST_OK" in output, (
        f"delete-large smoke did not pass (exit {result.returncode}):\n{output}"
    )
    assert result.returncode == 0, f"expected exit 0, got {result.returncode}:\n{output}"
    assert "SCRIPT ERROR" not in output


def test_server_result_carries_the_large_delete_fields() -> None:
    """The addon's over-cap fields survive the server model unchanged."""
    result = DeleteResourceFileResult(
        path="res://big.ogv",
        deleted=True,
        undoable=False,
        reversible_by="vcs",
        hint="over the undo byte cap; restore it with the vcs snapshot",
    )
    dumped = result.model_dump()
    assert dumped["undoable"] is False
    assert dumped["reversible_by"] == "vcs"
    assert "vcs" in (dumped["hint"] or "")


def test_server_result_defaults_to_undoable_for_small_files() -> None:
    """A normal (under-cap) delete result stays undo-reversible by default."""
    result = DeleteResourceFileResult(path="res://small.gd", deleted=True)
    assert result.undoable is True
    assert result.reversible_by == "undo"
