"""Pin documentation claims that are not covered by the registry count test.

The docs are part of the product surface. These guards catch the drift that a
human reader notices but the test suite otherwise misses: dead tutorial links,
the wrong CLI name, and branding that silently reverts to the repo slug.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from fastmcp import Client

from mcp_server import CONTRACT_VERSION, MIN_COMPATIBLE_CONTRACT, __version__
from mcp_server.server import create_server

REPO_ROOT = Path(__file__).resolve().parents[2]
SITE = REPO_ROOT / "docs" / "site"

# The latest published release. The docs state it in the README badge and the
# setup pages; ``__version__`` is the next version on main, so it is not the
# published release. Bump alongside a release.
STABLE_VERSION = "2026.12.28.1"


def _docs_sources() -> list[Path]:
    files = [
        REPO_ROOT / "README.md",
        REPO_ROOT / "AGENTS.md",
        REPO_ROOT / "CONTRIBUTING.md",
    ]
    for pattern in ("docs/**/*.md", "docs/site/**/*.mjs", "mcp_server/**/*.py"):
        files.extend(REPO_ROOT.glob(pattern))
    return [
        path
        for path in files
        if path.is_file()
        and "node_modules" not in path.parts
        and "dist" not in path.parts
        and path.name != "changelog.md"
    ]


def test_docs_do_not_link_the_missing_top_level_tutorial() -> None:
    """The walkthrough lives under ``docs/site/``; ``TUTORIAL.md`` 404s."""
    stale = [
        str(path.relative_to(REPO_ROOT))
        for path in _docs_sources()
        if "TUTORIAL.md" in path.read_text(encoding="utf-8")
    ]
    assert not stale, "docs point at the nonexistent TUTORIAL.md:\n" + "\n".join(stale)


def test_docs_use_the_published_cli_name() -> None:
    """The console script is ``godot-editor-mcp``; ``uv run godot-mcp`` fails."""
    stale = [
        str(path.relative_to(REPO_ROOT))
        for path in _docs_sources()
        if "uv run godot-mcp" in path.read_text(encoding="utf-8")
    ]
    assert not stale, "docs use the wrong CLI name:\n" + "\n".join(stale)


def test_product_name_is_godot_editor_mcp() -> None:
    """The human-facing product is **Godot Editor MCP**, not the repo slug."""
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert re.search(r"<h1[^>]*>Godot Editor MCP</h1>", readme)

    config = (SITE / ".vitepress" / "config.mts").read_text(encoding="utf-8")
    assert "title: 'Godot Editor MCP'" in config
    assert "siteTitle: 'Godot Editor MCP'" in config

    home = (SITE / "index.md").read_text(encoding="utf-8")
    assert "name: 'Godot Editor MCP'" in home

    llms_gen = (SITE / "llms-gen.mjs").read_text(encoding="utf-8")
    assert "const TITLE = 'Godot Editor MCP'" in llms_gen


def test_creator_and_developer_tracks_exist_and_are_linked() -> None:
    config = (SITE / ".vitepress" / "config.mts").read_text(encoding="utf-8")
    home = (SITE / "index.md").read_text(encoding="utf-8")

    for page in ("for-creators.md", "for-developers.md"):
        assert (SITE / page).is_file(), f"missing audience landing page: {page}"
        slug = page.removesuffix(".md")
        assert f"link: '/{slug}'" in config, f"{slug} is not in the sidebar/nav"
        assert f"./{slug}" in home, f"home page does not link to {slug}"


def test_no_stale_calver_typo_in_architecture_docs() -> None:
    architecture = (SITE / "architecture" / "index.md").read_text(encoding="utf-8")
    assert "Cadver" not in architecture


def test_prompt_and_resource_counts_match_the_registry() -> None:
    """The readable reference states the prompt/resource totals; pin them."""
    text = (SITE / "reference-prompts.md").read_text(encoding="utf-8")
    prompt_claim = re.search(r"## Workflow prompts \((\d+)\)", text)
    resource_claim = re.search(
        r"## Read-only resources \((\d+) resources \+ (\d+) templates?\)", text
    )
    assert prompt_claim and resource_claim, "reference-prompts.md totals not found"

    async def _counts() -> tuple[int, int, int]:
        async with Client(create_server()) as client:
            prompts = len(await client.list_prompts())
            resources = len(await client.list_resources())
            templates = len(await client.list_resource_templates())
            return prompts, resources, templates

    prompts, resources, templates = asyncio.run(_counts())
    assert int(prompt_claim.group(1)) == prompts
    assert int(resource_claim.group(1)) == resources
    assert int(resource_claim.group(2)) == templates


def test_examples_claim_matches_the_survivors_project() -> None:
    """``guides-examples.md`` states the GUT test/file totals of the example."""
    text = (SITE / "guides-examples.md").read_text(encoding="utf-8")
    claim = re.search(r"(\d+) GUT tests across (\d+) files", text)
    assert claim, "guides-examples.md GUT test claim not found"

    files = list((REPO_ROOT / "examples" / "survivors" / "tests").rglob("test_*.gd"))
    tests = sum(
        len(re.findall(r"^func test_", path.read_text(encoding="utf-8"), re.M)) for path in files
    )
    assert int(claim.group(1)) == tests
    assert int(claim.group(2)) == len(files)


def test_contract_page_is_linked_and_pins_the_live_values() -> None:
    """The dedicated contract page must exist, be discoverable, and not drift."""
    page = (SITE / "reference-contract.md").read_text(encoding="utf-8")
    assert f"contract_version = {CONTRACT_VERSION}" in page
    assert f"min_compatible_contract = {MIN_COMPATIBLE_CONTRACT}" in page

    for source, needle in {
        "reference.md": "reference-contract.md",
        "concepts.md": "reference-contract.md",
        "for-developers.md": "reference-contract.md",
        "reference-consumers.md": "reference-contract.md",
        ".vitepress/config.mts": "/reference-contract",
        "llms-gen.mjs": "reference-contract.md",
    }.items():
        text = (SITE / source).read_text(encoding="utf-8")
        assert needle in text, f"{source} does not link the contract page"

    for heading in (
        "What the contract covers",
        "What the contract does not cover",
        "Why it has its own version",
        "How negotiation works",
        "What bumps the contract",
    ):
        assert heading in page, f"contract page is missing: {heading}"


def test_client_docs_use_the_opencode_v2_config_shape() -> None:
    """OpenCode V2 nests MCP servers under ``mcp.servers``; V1 placed them
    directly under ``mcp``. The client docs and README must not regress."""
    stale = []
    for path in (REPO_ROOT / "README.md", *SITE.rglob("*.md")):
        if "node_modules" in path.parts or "dist" in path.parts:
            continue
        if path.name == "changelog.md":
            continue
        text = path.read_text(encoding="utf-8")
        if re.search(r'"mcp"\s*:\s*\{\s*"(?!servers")', text):
            stale.append(str(path.relative_to(REPO_ROOT)))
    assert not stale, "client docs show the deprecated OpenCode V1 mcp shape:\n" + "\n".join(stale)
    for path in (
        REPO_ROOT / "README.md",
        SITE / "getting-started-clients.md",
        SITE / "guides-walkthrough.md",
    ):
        assert '"servers"' in path.read_text(encoding="utf-8"), (
            f"{path.relative_to(REPO_ROOT)} is missing the OpenCode V2 mcp.servers shape"
        )


def test_canonical_contract_wording_is_not_reversed() -> None:
    """Below the floor means the client is too old, not too new."""
    contracts = (REPO_ROOT / "docs" / "tool-contracts.md").read_text(encoding="utf-8")
    assert "Below the floor, the client is too **old**" in contracts
    assert "Below the floor, the client is too new" not in contracts


def test_agents_names_the_pinned_fastmcp_version() -> None:
    """AGENTS.md states the FastMCP release; keep it locked to pyproject.toml."""
    pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    pin = re.search(r'"fastmcp\[tasks\]==(\d+\.\d+\.\d+)"', pyproject)
    assert pin, "fastmcp[tasks] pin not found in pyproject.toml"

    agents = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
    # Full three-part versions only: "FastMCP 4.0's ToolTransform" is a
    # different, historical reference.
    claims = set(re.findall(r"FastMCP (\d+\.\d+\.\d+)", agents))
    assert claims == {pin.group(1)}, (
        f"AGENTS.md names FastMCP {', '.join(sorted(claims)) or '(none)'} "
        f"but pyproject.toml pins {pin.group(1)}"
    )


def test_version_and_release_claims_match_the_release() -> None:
    """The published release is stated in several places; pin every one of them.

    The docs are built from ``main`` (the development line), so ``__version__``
    is the next version, not the published release. The published release is a
    constant here because the suite runs offline. The beta/prerelease channel is
    retired, so the current-state pages must not advertise a prerelease install.
    """
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert f"badge/version-{STABLE_VERSION}-brightgreen.svg" in readme, (
        f"README version badge must name {STABLE_VERSION}"
    )
    assert f"releases/tag/{STABLE_VERSION}" in readme, (
        f"README version badge must link the {STABLE_VERSION} tag"
    )
    if __version__ != STABLE_VERSION:
        assert f"badge/version-{__version__}-" not in readme, (
            f"README must not advertise the next version {__version__} as a released channel"
        )
    assert "--pre" not in readme, "README must not advertise the retired beta channel"
    assert "beta line" not in readme, "README must not describe main as a beta line"

    install = (SITE / "getting-started-install.md").read_text(encoding="utf-8")
    assert f"(`{STABLE_VERSION}`" in install, (
        f"getting-started-install.md must name the current release {STABLE_VERSION}"
    )
    assert "--pre" not in install, "install page must not advertise the retired beta channel"

    version_page = (SITE / "which-version.md").read_text(encoding="utf-8")
    assert f"`{STABLE_VERSION}`" in version_page
    assert "--pre" not in version_page, "which-version.md must not advertise --pre"
    assert f"releases/download/{__version__}/godot_mcp_addon.zip" not in version_page, (
        "which-version.md must not pin a prerelease addon download"
    )
    assert "beta line" not in version_page, "which-version.md must not describe main as beta"
    assert "retired" in version_page, "which-version.md should say the beta channel is retired"


def test_llms_index_mirrors_the_nav_groups() -> None:
    """``llms.txt`` sections must list the same pages, in the same order, as the
    nav/sidebar groups they mirror. ``loadBody`` silently drops a missing source,
    so a page added to nav but not here would vanish from the agent index.
    """
    config = (SITE / ".vitepress" / "config.mts").read_text(encoding="utf-8")
    llms = (SITE / "llms-gen.mjs").read_text(encoding="utf-8")

    def to_source(link: str) -> str:
        # The sidebar links the architecture directory; llms.txt lists its index.
        return "architecture/index.md" if link == "/architecture/" else link.strip("/") + ".md"

    def nav_links(const: str) -> list[str]:
        block = re.search(rf"const {const} = \[(.*?)\n\]", config, re.S)
        assert block, f"{const} array not found in config.mts"
        return [to_source(link) for link in re.findall(r"link: '([^']+)'", block.group(1))]

    def sidebar_links(group: str) -> list[str]:
        block = re.search(rf"text: '{re.escape(group)}',\n\s*items: \[(.*?)\n\s*\]", config, re.S)
        assert block, f"{group!r} sidebar group not found in config.mts"
        return [to_source(link) for link in re.findall(r"link: '([^']+)'", block.group(1))]

    def section_sources(name: str) -> list[str]:
        block = re.search(rf"name: '{re.escape(name)}',\s*sources: \[(.*?)\]", llms, re.S)
        assert block, f"{name!r} section not found in llms-gen.mjs"
        return re.findall(r"'([^']+\.md)'", block.group(1))

    assert section_sources("Start here") == nav_links("startHereItems")
    assert section_sources("Set up") == nav_links("setUpItems")
    assert section_sources("Reference") == sidebar_links("Reference")
    assert section_sources("Under the hood") == sidebar_links("Under the hood")


def test_reference_index_state_counts_match_the_registry() -> None:
    """reference.md states the prompt and skill totals; pin them to the live set."""
    text = (SITE / "reference.md").read_text(encoding="utf-8")
    prompt_claim = re.search(r"the (\d+) workflow prompts", text)
    skill_claim = re.search(r"the (\d+) installable AI skills", text)
    assert prompt_claim, "reference.md prompt count not found"
    assert skill_claim, "reference.md skill count not found"

    async def _prompts() -> int:
        async with Client(create_server()) as client:
            return len(await client.list_prompts())

    skills = [
        path
        for path in (REPO_ROOT / "skills").iterdir()
        if path.is_dir() and (path / "SKILL.md").is_file()
    ]
    assert int(prompt_claim.group(1)) == asyncio.run(_prompts())
    assert int(skill_claim.group(1)) == len(skills)
