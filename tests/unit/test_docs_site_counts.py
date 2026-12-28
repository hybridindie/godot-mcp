"""Pin the tool/category counts stated in the docs site to the live registry (#612).

The site states the surface size in many places: the tagline, the VitePress
config description and footer, the ``llms-gen.mjs`` summary, and several
concept/architecture pages ("195 tools", "29 categories", "the 195-tool
surface"). Those numbers drift silently on every tool addition — the skills
had the same problem and #611 fixed it there. This test pins them so a surface
change that leaves the prose stale fails the suite.

Scope: hand-written *current-state* prose under ``docs/site`` (plus the config
and generator) and the repo README. Excluded:

- ``changelog.md`` — historical entries legitimately name old counts (e.g.
  "was 192") and must not be rewritten.
- ``reference-toolsets.md`` — generated from the registry; its per-toolset
  "N tools." lines are counts of *one* category, not the total, and the
  generator owns them. (Its intro total line is still pinned here.)
- ``node_modules`` / ``dist`` — not source.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from mcp_server.server import create_server, register_tool_transform
from mcp_server.toolsets import TOOLSETS
from tests.helpers import list_all_tools

REPO_ROOT = Path(__file__).resolve().parents[2]
SITE = REPO_ROOT / "docs" / "site"

# The published surface (the latest release). This branch is the development
# line, so the live registry can be ahead of the release; the docs are allowed
# to state both. Update alongside a release.
STABLE_TOOLS = 208
# Categories the published release ships. Stated next to STABLE_TOOLS on the
# version page; the development line may add a toolset before the next release.
STABLE_TOOLSETS = 29

# Files whose counts are historical or generated, not current-state prose.
_EXCLUDE_FILES = {"changelog.md", "reference-toolsets.md"}

# (pattern, which live count(s) the number may equal). Two distinct surfaces are
# stated legitimately: the TOTAL surface (all tools / all categories) and the
# DEFAULT surface (core + inspection only). "N tools" must be one of those; a
# number that is neither is drift.
_PATTERNS: list[tuple[re.Pattern[str], tuple[str, ...]]] = [
    (re.compile(r"\b(\d+)\s+toolsets\b"), ("toolsets", "gated_toolsets")),
    (re.compile(r"\b(\d+)\s+categor(?:y|ies)\b"), ("toolsets", "stable_toolsets")),
    # "(**201** on stable)" and "28 toggleable / further toolsets": the
    # stable count and the gated subset are stated without the exact
    # "N tools" / "N toolsets" shape.
    (re.compile(r"\(\*\*(\d+)\*\* on stable\)"), ("stable_tools",)),
    (re.compile(r"\b(\d+)\s+toggleable\s+toolsets\b"), ("gated_toolsets",)),
    (re.compile(r"\b(\d+)\s+further\s+toolsets\b"), ("gated_off_toolsets",)),
    (re.compile(r"\b(\d+)-tool\b"), ("tools", "default_tools", "stable_tools")),
    (re.compile(r"\b(\d+)\s+tools\b"), ("tools", "default_tools", "stable_tools")),
]

# A generated per-section line, e.g. "9 tools." on its own line — a count of one
# category, not the total. Only appears in the generated page, but skip it
# anywhere so a future hand-written section can't trip the guard.
_SECTION_COUNT_LINE = re.compile(r"^\d+ tools\.$")


def _live_counts() -> dict[str, int]:
    server = create_server()
    asyncio.run(register_tool_transform(server))
    tools = asyncio.run(list_all_tools(server))
    default = sum(1 for t in tools if {"core", "inspection"} & set(t.tags or []))
    return {
        "tools": len(tools),
        "toolsets": len(TOOLSETS) + 1,  # +1: always-on core
        "default_tools": default,  # the core + inspection surface (24)
        "gated_toolsets": len(TOOLSETS),  # all but core (inspection is toggleable)
        "gated_off_toolsets": len(TOOLSETS) - 1,  # disabled by default (not inspection)
        # The published surface, stated in README + which-version.md. This
        # branch is the development line (``tools`` above); a release can ship
        # fewer tools. Bump this when a release changes the surface — the
        # release notes state the number.
        "stable_tools": STABLE_TOOLS,
        "stable_toolsets": STABLE_TOOLSETS,
    }


def _scanned_files() -> list[Path]:
    files: list[Path] = []
    for path in sorted(SITE.rglob("*")):
        if not path.is_file():
            continue
        if any(part in {"node_modules", "dist"} for part in path.parts):
            continue
        if path.name in _EXCLUDE_FILES:
            continue
        if path.suffix in {".md", ".mjs", ".mts", ".ts"}:
            files.append(path)
    # The GitHub front door states the same current-surface counts.
    files.append(REPO_ROOT / "README.md")
    return files


def test_docs_site_counts_match_the_live_registry() -> None:
    live = _live_counts()
    stale: list[str] = []
    for path in _scanned_files():
        text = path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), start=1):
            if _SECTION_COUNT_LINE.match(line.strip()):
                continue
            # Ignore historical parentheticals ("was 192") — a stated *old* count.
            if re.search(r"\bwas\s+\d+", line):
                continue
            for pattern, keys in _PATTERNS:
                for match in pattern.finditer(line):
                    stated = int(match.group(1))
                    allowed = {live[k] for k in keys}
                    if stated not in allowed:
                        rel = path.relative_to(REPO_ROOT)
                        stale.append(
                            f"{rel}:{lineno}: states {stated} "
                            f"(expected one of {sorted(allowed)}): {line.strip()[:120]}"
                        )
    assert not stale, "docs-site counts drifted from the registry:\n" + "\n".join(stale)


def test_reference_toolsets_frontmatter_total_matches_registry() -> None:
    """The generated page's frontmatter description is another stated total.
    It drifted to "193-tool surface" because the broad scan excludes this file.
    """
    live = _live_counts()
    text = (SITE / "reference-toolsets.md").read_text(encoding="utf-8")
    m = re.search(r'description: "Every tool in the (\d+)-tool surface', text)
    assert m, "reference-toolsets.md frontmatter description not found"
    assert int(m.group(1)) == live["tools"], (
        f"description says {m.group(1)} tools, registry has {live['tools']}"
    )


def test_reference_toolsets_intro_total_matches_registry() -> None:
    """The generated page's intro total is pinned even though the file is
    excluded from the broad scan (its per-section counts are a different thing).
    Catches a registry change that skipped `scripts/dev/gen_toolsets_doc.py`."""
    live = _live_counts()
    text = (SITE / "reference-toolsets.md").read_text(encoding="utf-8")
    m = re.search(r"^(\d+) tools across (\d+) categories\.", text, re.M)
    assert m, "reference-toolsets.md intro line not found"
    assert int(m.group(1)) == live["tools"], (
        f"reference-toolsets.md says {m.group(1)} tools, registry has {live['tools']} "
        "— re-run scripts/dev/gen_toolsets_doc.py"
    )
    assert int(m.group(2)) == live["toolsets"], (
        f"reference-toolsets.md says {m.group(2)} categories, registry has {live['toolsets']}"
    )
