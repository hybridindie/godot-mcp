"""Pin the shipped skills' factual claims to the live server (#914).

The skills tell agents which error codes exist, what a gated tool returns, which
Godot versions CI validates and how the workflow prompts are named. Each claim
here is checked against the code or a live in-process call, so drift fails the
suite instead of misleading an agent.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastmcp import Client

from mcp_server.bridge import Bridge
from mcp_server.config import ServerConfig
from mcp_server.models.envelope import ErrorCode
from mcp_server.server import create_server
from tests.fakes import FakeAddonConnection, connector_for, make_addon_responder

SKILLS_DIR = Path(__file__).resolve().parents[2] / "skills"
SKILL_FILES = sorted(SKILLS_DIR.rglob("*.md"))
GETTING_STARTED = SKILLS_DIR / "godot-getting-started" / "SKILL.md"
PLAYTEST = SKILLS_DIR / "godot-playtest-and-debug" / "SKILL.md"

# A backticked all-caps token shaped like an error code.
_CODE_TOKEN = re.compile(r"`([A-Z][A-Z_]{3,})`")
# Code-shaped constants that are not error codes: environment variables and
# Godot engine enums. Listed explicitly (not by prefix) so a fabricated
# GODOT_MCP_* name still fails the ErrorCode pin.
_EXEMPT_TOKENS = {
    "GODOT_MCP_APPROVAL_REQUIRE",
    "GODOT_MCP_APPROVAL_WEBHOOK",
    "GODOT_MCP_CHECK_UPDATES",
    "GODOT_MCP_CONSENT_SECRET",
    "GODOT_MCP_DEFAULT_TOOLSETS",
    "GODOT_MCP_GODOT_BIN",
    "GODOT_MCP_PROJECT_DIR",
    "PROCESS_MODE_ALWAYS",
    "PROCESS_MODE_INHERIT",
}


@pytest.fixture(autouse=True)
def _pinned_default_surface(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the default surface: GODOT_MCP_DEFAULT_TOOLSETS from the developer's
    shell (e.g. ``all``) is read at import time and would pre-enable scene_edit,
    making the gated call pass the gate for a reason unrelated to the claim."""
    monkeypatch.setattr("mcp_server.toolsets.DEFAULT_ENABLED", frozenset({"inspection"}))


def _skill_id(path: Path) -> str:
    return str(path.relative_to(SKILLS_DIR))


def _error_code_tokens(text: str) -> set[str]:
    return {token for token in _CODE_TOKEN.findall(text) if token not in _EXEMPT_TOKENS}


def test_skill_files_found() -> None:
    assert GETTING_STARTED in SKILL_FILES
    assert PLAYTEST in SKILL_FILES


@pytest.mark.parametrize("path", SKILL_FILES, ids=_skill_id)
def test_named_error_codes_exist(path: Path) -> None:
    known = {code.value for code in ErrorCode}
    unknown = _error_code_tokens(path.read_text(encoding="utf-8")) - known
    assert not unknown, f"{_skill_id(path)} names error codes not in ErrorCode: {unknown}"


def test_getting_started_describes_gated_tool_recovery() -> None:
    text = GETTING_STARTED.read_text(encoding="utf-8")
    assert "unknown tool" not in text, "a gated tool returns PRECONDITION_FAILED, not unknown tool"
    assert "next_call" in text
    assert '`required: "toolset"`' in text


def test_skills_index_stops_teaching_unknown_tool_recovery() -> None:
    text = (SKILLS_DIR / "README.md").read_text(encoding="utf-8")
    assert "`unknown tool`" not in text, (
        "a gated tool returns PRECONDITION_FAILED + next_call, not unknown tool"
    )


# -- Approval, readiness and gate order (Epic #889, story #917) --------------

APPROVALS = SKILLS_DIR / "godot-getting-started" / "references" / "approvals-and-readiness.md"


def test_approval_guidance_matches_the_middleware_ttl() -> None:
    from mcp_server.approval_middleware import _DEFAULT_TTL_SECONDS

    text = APPROVALS.read_text(encoding="utf-8")
    ttl = f"{int(_DEFAULT_TTL_SECONDS)}s"
    assert re.search(rf"(?<!\d){ttl}(?!\d)", text), (
        f"the skill must state the code's approval TTL ({ttl})"
    )
    assert "bound to" in text, "an approval is bound to the exact call"
    assert "single-use" in text, "an approval can be used once"
    assert "APPROVAL_DENIED" in text, "a stale or replayed approval is APPROVAL_DENIED"


def test_approval_guidance_names_the_single_flow() -> None:
    text = APPROVALS.read_text(encoding="utf-8")
    flow = text.split("## The destructive flow", 1)[1].split("\n## ", 1)[0]
    assert "2. Call `godot_describe_tool(tool, args)`" in flow, (
        "the one flow starts at describe_tool"
    )
    assert "`consent_required`" in flow, "the hint decides token vs confirm"
    assert "`consent`" in flow, "token approval passes the token as consent"
    assert "`confirm`" in flow, "confirm is the no-approval fallback"
    assert "guard" in flow, "the guard backend is named"
    assert "CONSENT_MISMATCH" in text
    assert "before any approval" in text


def test_getting_started_teaches_the_mode_aware_approval_flow() -> None:
    text = GETTING_STARTED.read_text(encoding="utf-8")
    assert "the approval the session's mode requires" in text
    assert "`confirm_required`" in text
    assert "`token_required`" in text
    assert "`confirm=True`" in text, "confirm is the no-approval accident guard"


def test_editor_busy_guidance_names_a_mutation_in_flight() -> None:
    text = APPROVALS.read_text(encoding="utf-8")
    assert "EDITOR_BUSY" in text
    assert "running another **mutation**" in text, (
        "EDITOR_BUSY means a mutation is in flight (or the editor is importing/modal)"
    )
    assert "never blocks a mutation" in text, "a pending read does not block a mutation"


def test_gating_guidance_says_refused_before_approval() -> None:
    text = APPROVALS.read_text(encoding="utf-8")
    assert "before any approval" in text, (
        "disabled/undeclared calls are refused before any approval prompt"
    )


def test_getting_started_names_recovery_codes() -> None:
    codes = _error_code_tokens(GETTING_STARTED.read_text(encoding="utf-8"))
    for code in (
        "PRECONDITION_FAILED",
        "UNDECLARED_PARAMETER",
        "CONSENT_MISMATCH",
        "EDITOR_BUSY",
        "BRIDGE_DISCONNECTED",
    ):
        assert code in codes, f"getting-started does not name {code}"


async def test_gated_tool_call_returns_toolset_precondition() -> None:
    config = ServerConfig()
    responder = make_addon_responder(godot_version="4.7.2-stable")
    bridge = Bridge(config.bridge, connector=connector_for(FakeAddonConnection(responder)))
    async with Client(create_server(config, bridge=bridge), mode="legacy") as client:
        result = await client.call_tool(
            "godot_scene_edit_create_node",
            {"parent_path": ".", "node_type": "Node2D", "node_name": "X"},
            raise_on_error=False,
        )
    assert result.is_error
    payload = result.structured_content
    assert payload is not None
    assert payload["error"] == ErrorCode.PRECONDITION_FAILED
    assert payload["required"] == "toolset"
    assert payload["next_call"]["tool"] == "godot_enable_toolset"
    assert payload["next_call"]["args"] == {"category": "scene_edit"}


@pytest.mark.parametrize("path", SKILL_FILES, ids=_skill_id)
def test_no_stale_versions_or_prompt_prefix(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    stale = re.compile(r"4\.8[-.](?:beta|alpha|rc|dev)\d*", re.IGNORECASE)
    assert not stale.search(text), "the stable line validates 4.8"
    assert "/mcp__godot-mcp__" not in text, "the documented registration name is `godot`"


def test_getting_started_names_current_beta_and_prompt_prefix() -> None:
    text = GETTING_STARTED.read_text(encoding="utf-8")
    assert "validated on 4.8" in text
    assert "/mcp__godot__" in text
    assert "/mcp__<" in text, "say the prefix is the name the server was registered under"
    assert "Some toolsets require Godot 4.4+" not in text, "4.4 is the addon's floor"


def test_playtest_uses_registered_prompt_prefix() -> None:
    text = PLAYTEST.read_text(encoding="utf-8")
    assert "/mcp__godot__" in text
    assert "/mcp__<" in text, "say the prefix is the name the server was registered under"
