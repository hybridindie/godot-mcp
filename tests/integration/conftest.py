"""Session-wide self-heal for the shared ``godot/`` project (issue #931).

Live-editor tests register a ``GodotMcpProbe`` autoload and save
``tmp_e2e_*.tscn`` scenes, cleaning up in ``finally``. A killed run (the e2e
job's ``timeout --kill-after``, a double Ctrl-C) never reaches it, so the next
checkout starts dirty. Healing at session start and restoring ``project.godot``
at session end keeps the tree clean whichever way the previous run ended.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from tests.integration._godot import GODOT_PROJECT, project_session


@pytest.fixture(scope="session", autouse=True)
def _self_heal_godot_project() -> Iterator[list[str]]:
    yield from project_session(GODOT_PROJECT)
