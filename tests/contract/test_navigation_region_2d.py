"""Contract tests for reading a NavigationRegion2D (issue #929).

``cmd_get_navigation_region`` called ``NavigationPolygon.get_vertex_count()``,
which Godot does not define, so any 2D region with a polygon answered with a
script error. The read counts ``get_vertices()`` instead (the bake path's fix
in #926). The behaviour is pinned inside Godot by
``godot/tests/navigation_region_2d_smoke.gd``; the source check is a tripwire
that keeps the missing method from coming back where Godot is absent.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.integration._godot import GODOT_BIN, run_godot

REPO_ROOT = Path(__file__).resolve().parents[2]
ADDON_DIR = REPO_ROOT / "godot" / "addons" / "godot_mcp"
SMOKE = "navigation_region_2d_smoke.gd"


@pytest.mark.skipif(GODOT_BIN is None, reason="Godot binary not installed")
def test_navigation_region_2d_smoke() -> None:
    """A NavigationRegion2D with a polygon reads a positive vertex_count, no script error."""
    result = run_godot(["--script", f"res://tests/{SMOKE}"])
    output = result.stdout + result.stderr
    assert "NAVIGATION_REGION_2D_TEST_OK" in output, (
        f"navigation region 2D smoke did not pass (exit {result.returncode}):\n{output}"
    )
    assert result.returncode == 0, f"expected exit 0, got {result.returncode}:\n{output}"
    assert "SCRIPT ERROR" not in output


def test_no_get_vertex_count_call_remains() -> None:
    """NavigationPolygon has no get_vertex_count(); the addon must not call it."""
    offenders = [
        f"{path.relative_to(REPO_ROOT)}:{lineno}"
        for path in sorted(ADDON_DIR.rglob("*.gd"))
        for lineno, line in enumerate(path.read_text().splitlines(), start=1)
        if "get_vertex_count(" in line.split("#", 1)[0]
    ]
    assert not offenders, f"get_vertex_count() still called: {offenders}"
