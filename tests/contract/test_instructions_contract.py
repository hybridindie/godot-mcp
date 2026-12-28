"""Contract test for the server-level MCP instructions.

The ``instructions`` string is returned in the MCP ``initialize`` handshake and
is the only guidance most clients surface to the model automatically (without a
user invoking a prompt). It must teach the must-know conventions so the model
behaves correctly with no human in the loop:

- toolset gating (enable a toolset before using its tools), and
- the safety convention (mutations accept ``dry_run``; destructive tools require
  ``confirm``).
"""

from __future__ import annotations

from typing import Any

import pytest

from mcp_server.server import create_server


@pytest.fixture
def instructions() -> str:
    """The server's top-level MCP instructions string."""
    server: Any = create_server()
    text: str = str(server.instructions)
    assert text, "server must set non-empty instructions"
    return text


def test_instructions_cover_toolset_gating(instructions: str) -> None:
    """The gating protocol is the first thing a model must know."""
    assert "enable_toolset" in instructions


def test_instructions_cover_safety_convention(instructions: str) -> None:
    """Mutations preview with dry_run; destructive ops require confirm."""
    assert "dry_run" in instructions
    assert "confirm" in instructions


def test_instructions_advertise_the_skills_and_extension(instructions: str) -> None:
    """Skills are served over MCP via the Skills extension (#1006) and remain
    copy-installable for clients without extension support (#707). The model must
    know they exist, how to load them, and not assume they are present."""
    assert "godot-getting-started" in instructions
    assert "godot-playtest-and-debug" in instructions
    assert "godot-expert" in instructions
    assert "io.modelcontextprotocol/skills" in instructions
    # The fallback instruction names the source and keeps the on-demand guides.
    assert "skills/" in instructions
    assert "godot-expert/references/" in instructions
    assert "Do not assume they are present" in instructions
