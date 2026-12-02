"""Both scene-open entry points re-assert the tab switch (#958).

A scene written a moment earlier can open its tab after ``open_scene_from_path``
returns (the editor's filesystem scan is asynchronous), leaving the previous tab
active. The addon retries the switch through ``MCPHelpers.open_scene_activated``;
these pins keep the raw call from creeping back into an open path.
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
ADDON = REPO_ROOT / "godot" / "addons" / "godot_mcp"


def _read(rel: str) -> str:
    return (ADDON / rel).read_text(encoding="utf-8")


def test_open_handlers_use_the_reactivating_helper() -> None:
    for rel in ("handlers/scene_session.gd", "handlers/mutation.gd"):
        src = _read(rel)
        assert "open_scene_activated(" in src, f"{rel} must open scenes through the helper"
    helper = _read("mcp_helpers.gd")
    assert "func open_scene_activated(" in helper
    assert "_reassert_scene_active.call_deferred(" in helper, (
        "the helper must re-assert on the next idle, not only once"
    )
