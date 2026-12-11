"""Contract tests for the threaded, deferred navmesh bake (issue #906).

``cmd_bake_navigation_mesh`` used to bake synchronously inside an UndoRedo
do-method, freezing the editor (and the readiness heartbeat) for the whole
bake. It now starts the bake with ``on_thread=true``, returns the router's
deferred marker, and completes the request when the region's ``bake_finished``
fires: exactly one response, heartbeats keep flowing, a second bake of the same
region is refused with ``EDITOR_BUSY``, and undo restores the previous mesh.

The behaviour is pinned inside Godot by ``godot/tests/deferred_bake_smoke.gd``;
the router's deferred bookkeeping (one completion, the TIMEOUT path) is pinned
by ``deferred_response_smoke.gd`` (``test_deferred_response.py``). The source
checks are tripwires only: they keep the handler on the deferred, threaded path
and keep the order of its completion steps visible where Godot is absent.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.integration._godot import GODOT_BIN, run_godot

REPO_ROOT = Path(__file__).resolve().parents[2]
NAVIGATION_GD = REPO_ROOT / "godot" / "addons" / "godot_mcp" / "handlers" / "navigation.gd"
SMOKE = "deferred_bake_smoke.gd"


@pytest.mark.skipif(GODOT_BIN is None, reason="Godot binary not installed")
def test_deferred_bake_smoke() -> None:
    """The headless smoke bakes a NavigationRegion3D on a thread through the router."""
    result = run_godot(["--script", f"res://tests/{SMOKE}"])
    output = result.stdout + result.stderr
    assert "DEFERRED_BAKE_TEST_OK" in output, (
        f"deferred bake smoke did not pass (exit {result.returncode}):\n{output}"
    )
    assert result.returncode == 0, f"expected exit 0, got {result.returncode}:\n{output}"
    assert "SCRIPT ERROR" not in output


def test_bake_runs_on_a_thread() -> None:
    """No synchronous bake is left: both region types bake with on_thread=true."""
    src = NAVIGATION_GD.read_text()
    assert not re.search(r"bake_navigation_(mesh|polygon)\b[^\n]*\bfalse\b", src), (
        "navigation.gd still bakes synchronously (on_thread=false)"
    )
    assert "bake_navigation_mesh(true)" in src
    assert "bake_navigation_polygon(true)" in src


def test_bake_answers_through_the_deferred_response() -> None:
    """The handler defers, completes on bake_finished, and refuses a concurrent bake."""
    src = NAVIGATION_GD.read_text()
    for needle in ("_router.defer()", "_router.is_deferred(", "_router.complete(", "bake_finished"):
        assert needle in src, f"navigation.gd missing {needle!r}"
    assert '"EDITOR_BUSY"' in src, "a second bake on a busy region must be refused"


def _func_body(src: str, name: str) -> list[str]:
    """The code lines of GDScript function ``name``, comments and blanks stripped."""
    lines = src.splitlines()
    header = re.compile(rf"(static )?func {re.escape(name)}\(")
    start = next((i for i, line in enumerate(lines) if header.match(line)), None)
    assert start is not None, f"{NAVIGATION_GD.name} has no func {name}"
    body: list[str] = []
    for line in lines[start + 1 :]:
        if line and not line[0].isspace():
            break
        code = line.split("#", 1)[0].strip()
        if code:
            body.append(code)
    return body


def _first_index(body: list[str], needle: str) -> int:
    return next((i for i, line in enumerate(body) if needle in line), -1)


def test_bake_completion_checks_for_drift_first() -> None:
    """Tripwire: completion compares the property before answering or registering undo.

    The behaviour (a mid-bake edit is kept, baked:false, no undo step) is pinned
    by the smoke's drift case; this keeps the order visible without Godot.
    """
    body = _func_body(NAVIGATION_GD.read_text(), "_on_bake_finished")
    check = _first_index(body, "region.get(prop) != working")
    assert check >= 0, "_on_bake_finished no longer compares the property to the working copy"
    for later in ("_router.complete(", "create_action("):
        index = _first_index(body, later)
        assert index > check, f"_on_bake_finished reaches {later!r} before the drift check"


def test_releasing_a_lock_drops_its_bake_finished_connection() -> None:
    """Tripwire: a released lock disconnects its callable (smoke case 10 pins it)."""
    body = _func_body(NAVIGATION_GD.read_text(), "_release_lock")
    assert _first_index(body, '.disconnect("bake_finished"') >= 0, body


def test_shared_source_is_locked_and_answers_release_locks() -> None:
    """Tripwire: the lock covers the source resource, and answers clear locks."""
    src = NAVIGATION_GD.read_text()
    assert '"resources": [source_id, working.get_instance_id()]' in src
    init = _func_body(src, "_init")
    assert any("deferred_completed.connect(_on_request_answered)" in line for line in init)


def test_node_path_echo_uses_the_empty_default() -> None:
    """A missing node_path echoes "" (as resolved), never the string of a null."""
    src = NAVIGATION_GD.read_text()
    assert not re.search(r'params\.get\("node_path"\)', src), (
        'navigation.gd reads params.get("node_path") without the "" default'
    )
