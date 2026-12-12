"""Both scene-open entry points re-assert the tab switch (#958).

A scene written a moment earlier can open its tab after ``open_scene_from_path``
returns (the editor's filesystem scan is asynchronous), leaving the previous tab
active. The addon retries the switch through ``MCPHelpers.open_scene_activated``;
these pins keep the raw call from creeping back into an open path.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
ADDON = REPO_ROOT / "godot" / "addons" / "godot_mcp"


def _read(rel: str) -> str:
    return (ADDON / rel).read_text(encoding="utf-8")


def test_open_commands_use_the_helper_without_a_raw_open() -> None:
    """The open paths must call the helper and no raw open_scene_from_path.

    Scoped to the function bodies: `_cmd_close_scene` legitimately calls the raw
    API to re-activate a tab before closing it.
    """
    for rel, func_name in (
        ("handlers/scene_session.gd", "func _cmd_open_scene"),
        ("handlers/mutation.gd", "func _cmd_create_scene"),
    ):
        src = _read(rel)
        fn = src[src.index(func_name) :]
        fn = fn[: fn.index("\nfunc ", 1)]
        assert "open_scene_activated(" in fn, f"{rel}.{func_name} must use the helper"
        assert "open_scene_from_path" not in fn, f"{rel}.{func_name} must not open raw"
    helper = _read("mcp_helpers.gd")
    assert "func open_scene_activated(" in helper
    assert "_reassert_scene_active.call_deferred(" in helper, (
        "the helper must re-assert on the next idle, not only once"
    )
    assert "_reassert_token" in helper, "a newer open must supersede an older retry chain"


def test_reassert_budget_covers_the_live_editor_wait() -> None:
    """#995: the retry chain must outlast the e2e helper's activation budget.

    The chain used to give up after ~5 s; under load the editor took longer, so
    nothing re-opened the tab and the helper timed out with the scene merely open.
    The budget is read from the helper itself, so retuning one side cannot drift.
    """
    budget_src = (REPO_ROOT / "tests" / "integration" / "_godot.py").read_text(encoding="utf-8")
    waiter = budget_src[budget_src.index("def wait_for_active_scene") :]
    budget = re.search(r"^    timeout: float = ([\d.]+)", waiter, re.MULTILINE)
    assert budget, "the e2e activation budget must stay a parseable default"
    helper = _read("mcp_helpers.gd")
    interval = re.search(r"const REASSERT_INTERVAL := ([\d.]+)", helper)
    attempts = re.search(r"const REASSERT_MAX_ATTEMPTS := (\d+)", helper)
    assert interval and attempts, "the reassert cadence/budget must be named constants"
    assert float(interval.group(1)) * int(attempts.group(1)) >= float(budget.group(1))
    assert "attempt >= REASSERT_MAX_ATTEMPTS" in helper, "the cap must use the constant"
    assert "create_timer(REASSERT_INTERVAL" in helper, "the tick must use the constant"
