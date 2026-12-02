"""Contract tests for the project-tool scan cache and run() boundary (issue #908).

``MCPProjectTools.scan()`` used to re-read every ``.gd`` under ``res://`` on the
main thread after each debounced ``filesystem_changed``; it now caches per-file
results keyed by (modified time, size) and re-reads only changed scripts.
``run()`` used to ``callv`` any function in any script; it now refuses, with
``VALIDATION_ERROR``, a path that escapes ``res://``, a script under a skipped
root (``res://addons``, ``res://.godot``) and a function that is not a tagged
``@mcp_tool`` in that script. The behavioral check is the headless smoke
``godot/tests/project_tools_scan_smoke.gd``.
"""

from __future__ import annotations

import pytest

from tests.integration._godot import GODOT_BIN, run_godot

SMOKE = "project_tools_scan_smoke.gd"


@pytest.mark.skipif(GODOT_BIN is None, reason="Godot binary not installed")
def test_project_tools_scan_smoke_cache_and_run_boundary() -> None:
    """Only changed scripts are re-read; untagged/addon/traversal runs are refused."""
    result = run_godot(["--script", f"res://tests/{SMOKE}"])
    output = result.stdout + result.stderr
    assert "PROJECT_TOOLS_SCAN_TEST_OK" in output, (
        f"project tools scan smoke did not pass (exit {result.returncode}):\n{output}"
    )
    assert result.returncode == 0, f"expected exit 0, got {result.returncode}:\n{output}"
    assert "SCRIPT ERROR" not in output
