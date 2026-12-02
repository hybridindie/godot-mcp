"""Contract tests for deferred command responses (issue #906).

A handler that cannot answer within the frame (a threaded navmesh bake) returns
the router's deferred marker; the router remembers the request ``id`` and the
handler later calls ``complete(id, body)``. ``MCPBridge`` sends the response
when the router's completion signal fires — same ``id``, same envelope shape,
one ``command_completed`` with the real exec_ms. Exactly one response per
``id``: a request that never completes is failed with ``TIMEOUT`` by an
addon-side timer set a little under the server's long-request timeout (#875),
and ``dispose()``, ``stop()``, a dropped connection or a ``PEER_REPLACED``
notice fails anything still pending (server ids restart per instance, so a
reply must not outlive its session). A re-dispatch of a still-pending id is
refused with one ``VALIDATION_ERROR``.

The behaviour is pinned inside Godot by ``godot/tests/deferred_response_smoke.gd``;
the source checks pin the timeout budget against the server's default and that
each session-ending function calls ``_end_session`` in its own body.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from mcp_server.config import DEFAULT_LONG_REQUEST_TIMEOUT
from tests.integration._godot import GODOT_BIN, run_godot

REPO_ROOT = Path(__file__).resolve().parents[2]
ADDON_DIR = REPO_ROOT / "godot" / "addons" / "godot_mcp"
ROUTER_GD = ADDON_DIR / "command_router.gd"
BRIDGE_GD = ADDON_DIR / "mcp_bridge.gd"
SMOKE = "deferred_response_smoke.gd"


@pytest.mark.skipif(GODOT_BIN is None, reason="Godot binary not installed")
def test_deferred_response_smoke() -> None:
    """The headless smoke drives defer → complete / timeout / dispose in Godot."""
    result = run_godot(["--script", f"res://tests/{SMOKE}"])
    output = result.stdout + result.stderr
    assert "DEFERRED_RESPONSE_TEST_OK" in output, (
        f"deferred response smoke did not pass (exit {result.returncode}):\n{output}"
    )
    assert result.returncode == 0, f"expected exit 0, got {result.returncode}:\n{output}"
    assert "SCRIPT ERROR" not in output


def test_router_owns_the_deferred_api() -> None:
    """The router exposes the marker, completion and its signal."""
    src = ROUTER_GD.read_text()
    for needle in (
        "const DEFERRED_KEY",
        "signal deferred_completed(",
        "func defer() -> Dictionary",
        "func complete(id: String, body: Dictionary) -> bool",
        "func has_pending(id: String) -> bool",
    ):
        assert needle in src, f"{ROUTER_GD.name} missing {needle!r}"


def test_addon_timeout_is_just_under_the_server_long_timeout() -> None:
    """The addon fails a deferred request before the server gives up on it."""
    src = ROUTER_GD.read_text()
    match = re.search(r"const DEFAULT_DEFERRED_TIMEOUT_SEC := ([0-9.]+)", src)
    assert match, "router must declare DEFAULT_DEFERRED_TIMEOUT_SEC"
    addon_timeout = float(match.group(1))
    assert DEFAULT_LONG_REQUEST_TIMEOUT - 15.0 <= addon_timeout < DEFAULT_LONG_REQUEST_TIMEOUT
    # An operator who raises the server's long timeout raises the addon's too.
    # Pin the resolver body (not just the env name somewhere in the file): it must
    # read the env and clamp just under the server value (#938).
    body = "\n".join(_func_body(src, "_resolve_deferred_timeout"))
    assert "_LONG_REQUEST_TIMEOUT_ENV" in body, "_resolve_deferred_timeout must read the env"
    assert "server_timeout - 5.0" in body, "the addon timeout must stay 5s under the server's"
    assert "server_timeout * 0.9" in body, "and under 0.9x it, above the default"


def test_bridge_sends_on_completion() -> None:
    """The bridge listens for completions instead of only replying inline."""
    src = BRIDGE_GD.read_text()
    assert "deferred_completed.connect(" in src


def _func_body(src: str, name: str) -> list[str]:
    """The code lines of GDScript function ``name``, comments and blanks stripped.

    A body runs from its ``func`` line to the next top-level statement, so a
    call is credited to the function that actually makes it, never to a comment
    or a neighbour.
    """
    lines = src.splitlines()
    header = re.compile(rf"(static )?func {re.escape(name)}\(")
    start = next((i for i, line in enumerate(lines) if header.match(line)), None)
    assert start is not None, f"{BRIDGE_GD.name} has no func {name}"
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


def test_end_session_fails_pending_deferred_requests() -> None:
    """``_end_session`` itself fails pending requests (not a mention elsewhere)."""
    body = _func_body(BRIDGE_GD.read_text(), "_end_session")
    assert any("fail_pending_deferred(" in line for line in body), body


@pytest.mark.parametrize(
    ("func", "before"),
    [
        # Fail while the old peer can still carry the failures, then close it.
        ("stop", "_peer.close()"),
        ("_open", "_peer = WebSocketPeer.new()"),
        ("_promote_probe", "_peer = peer"),
        # PEER_REPLACED: the peer is still open when the notice arrives, and once
        # the probe starts _process never polls it again (round-2 review).
        ("_handle_text", "_peer.close()"),
        # The drop: the peer is already gone, so the failures are only recorded.
        ("_process", None),
    ],
)
def test_every_session_ending_path_ends_the_session(func: str, before: str | None) -> None:
    """Every session-ending path calls ``_end_session`` in its own body, first."""
    body = _func_body(BRIDGE_GD.read_text(), func)
    end = _first_index(body, "_end_session(")
    assert end >= 0, f"{func} never calls _end_session"
    if before is not None:
        later = _first_index(body, before)
        assert later >= 0, f"{func} no longer has {before!r}"
        assert end < later, f"{func} must call _end_session before {before!r}"
