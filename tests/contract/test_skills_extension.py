"""Contract tests: MCP Skills extension (issue #1006).

The server serves the bundled skills/ directories through the official MCP
Skills extension (``io.modelcontextprotocol/skills``): ``skills/list`` and
``skills/get`` are additive request methods, skill files are read through
``resources/read`` at ``skill://<skill>/<path>`` URIs, and ``server/discover``
advertises the extension alongside ``resources``.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import mcp_types
import pytest
import yaml
from fastmcp import Client, FastMCP
from mcp.shared.exceptions import MCPError
from pydantic import BaseModel, ConfigDict

from mcp_server.bridge import Bridge
from mcp_server.config import ServerConfig
from mcp_server.server import create_server
from tests.fakes import FakeAddonConnection, connector_for

pytestmark = pytest.mark.asyncio

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILLS_ROOT = REPO_ROOT / "skills"
EXPECTED_SKILLS = {
    "godot-expert",
    "godot-getting-started",
    "godot-playtest-and-debug",
}
# Pin the exact bundled files so contract tests catch stray working-tree files
# being exposed in the public skill manifest.
EXPECTED_SKILL_FILES = {
    "godot-expert": {
        "SKILL.md",
        "references/autoload-architecture.md",
        "references/common-bugs.md",
        "references/particles-animation.md",
        "references/physics-collision.md",
        "references/scene-authoring.md",
        "references/scene-templates.md",
        "references/shader-authoring.md",
        "references/testing-gut.md",
        "references/theme-styling.md",
        "references/tileset-gridmap.md",
        "references/ui-hud.md",
        "references/visual-shader.md",
    },
    "godot-getting-started": {
        "SKILL.md",
        "references/approvals-and-readiness.md",
        "references/result-fields.md",
        "references/toolsets.md",
    },
    "godot-playtest-and-debug": {"SKILL.md"},
}
SKILLS_EXTENSION = "io.modelcontextprotocol/skills"


def _build() -> FastMCP:
    conn = FakeAddonConnection()
    bridge = Bridge(ServerConfig().bridge, connector=connector_for(conn))
    return create_server(ServerConfig(), bridge=bridge)


def _frontmatter(text: str) -> dict[str, Any]:
    assert text.startswith("---")
    end = text.find("\n---", 3)
    assert end != -1
    parsed = yaml.safe_load(text[3:end])
    assert isinstance(parsed, dict)
    return parsed


class _RawResult(BaseModel):
    model_config = ConfigDict(extra="allow")


async def _call_extension(
    client: Client[Any], method: str, params: dict[str, Any] | None = None
) -> dict[str, Any]:
    request = mcp_types.Request[dict[str, Any], str](
        method=method,
        params=params or {},
    )
    raw = await client.session.send_request(request, _RawResult)
    return raw.model_dump(mode="json", by_alias=True)


def _expected_manifest(skill: str) -> list[dict[str, Any]]:
    skill_dir = SKILLS_ROOT / skill
    manifest: list[dict[str, Any]] = []
    for rel in sorted(EXPECTED_SKILL_FILES[skill]):
        data = (skill_dir / rel).read_bytes()
        manifest.append(
            {
                "uri": f"skill://{skill}/{rel}",
                "digest": f"sha256:{hashlib.sha256(data).hexdigest()}",
                "size": len(data),
            }
        )
    return manifest


async def test_modern_discover_advertises_skills_extension() -> None:
    server = _build()
    async with Client(server, mode="2026-07-28") as client:
        raw = await client.session.send_discover("2026-07-28")
        capabilities = mcp_types.ServerCapabilities.model_validate(raw["capabilities"])
    assert capabilities.resources is not None
    assert capabilities.extensions is not None
    assert SKILLS_EXTENSION in capabilities.extensions
    # Directory reads are optional; this implementation does not advertise them.
    assert capabilities.extensions[SKILLS_EXTENSION].get("directoryRead", False) is False


async def test_skills_list_returns_complete_manifests() -> None:
    server = _build()
    async with Client(server, mode="2026-07-28") as client:
        raw = await _call_extension(client, "skills/list")

    assert raw["resultType"] == "complete"
    assert raw["ttlMs"] == 300_000
    assert raw["cacheScope"] == "public"
    assert "nextCursor" not in raw

    entries = raw["skills"]
    assert [entry["frontmatter"]["name"] for entry in entries] == sorted(EXPECTED_SKILLS)
    for entry in entries:
        name = entry["frontmatter"]["name"]
        skill_dir = SKILLS_ROOT / name
        assert entry["uri"] == f"skill://{name}/SKILL.md"
        assert entry["frontmatter"] == _frontmatter(
            (skill_dir / "SKILL.md").read_text(encoding="utf-8")
        )
        assert entry["resources"] == _expected_manifest(name)


async def test_skills_get_resolves_by_uri_and_rejects_unknown() -> None:
    server = _build()
    async with Client(server, mode="2026-07-28") as client:
        listed = await _call_extension(client, "skills/list")
        entry = listed["skills"][0]
        fetched = await _call_extension(client, "skills/get", {"uri": entry["uri"]})

        assert fetched["resultType"] == "complete"
        assert fetched["ttlMs"] == 300_000
        assert fetched["cacheScope"] == "public"
        assert fetched["skill"] == entry

        with pytest.raises(MCPError) as exc:
            await _call_extension(client, "skills/get", {"uri": "skill://nope/SKILL.md"})
    assert exc.value.code == mcp_types.INVALID_PARAMS


async def test_skill_files_are_served_through_resources_read() -> None:
    server = _build()
    async with Client(server, mode="2026-07-28") as client:
        templates = {t.uri_template for t in await client.list_resource_templates()}
        assert "skill://{skill}/{path*}" in templates

        for skill in sorted(EXPECTED_SKILLS):
            skill_dir = SKILLS_ROOT / skill
            for rel in sorted(EXPECTED_SKILL_FILES[skill]):
                path = skill_dir / rel
                uri = f"skill://{skill}/{rel}"
                contents = await client.read_resource(uri)
                assert len(contents) == 1
                assert contents[0].text == path.read_text(encoding="utf-8")
                assert contents[0].mime_type == "text/markdown"


async def test_skill_resource_reads_carry_extension_cache_fields() -> None:
    server = _build()
    async with Client(server, mode="2026-07-28") as client:
        request = mcp_types.ReadResourceRequest(
            params=mcp_types.ReadResourceRequestParams(uri="skill://godot-expert/SKILL.md")
        )
        raw = await client.session.send_request(request, _RawResult)
    payload = raw.model_dump(mode="json", by_alias=True)
    assert payload["resultType"] == "complete"
    assert payload["ttlMs"] == 300_000
    assert payload["cacheScope"] == "public"


async def test_unknown_skill_resource_is_invalid_params() -> None:
    server = _build()
    async with Client(server, mode="2026-07-28") as client:
        with pytest.raises(MCPError) as exc:
            await client.read_resource("skill://godot-expert/references/nope.md")
    assert exc.value.code == mcp_types.INVALID_PARAMS


async def test_skills_extension_methods_are_not_on_legacy_sessions() -> None:
    server = _build()
    async with Client(server, mode="legacy") as client:
        with pytest.raises(MCPError) as exc:
            await _call_extension(client, "skills/list")
    assert exc.value.code == mcp_types.METHOD_NOT_FOUND
