"""One rule for writing scripts across the always-on rules and godot-expert (#915).

A direct file write triggers no editor rescan (filesystem auto-refresh is opt-in,
#561), so a new script or a changed ``class_name`` reads as "Could not find type"
and an open script tab goes stale. Every skill that tells an agent how to change a
script must give the same rule: ``godot_scripts_write`` / ``godot_scripts_patch``
for new scripts and ``class_name`` changes, and a direct edit only when followed by
``godot_scene_edit_rescan_filesystem`` and a parse check.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

SKILLS_DIR = Path(__file__).resolve().parents[2] / "skills"
RULES = SKILLS_DIR / "godot-rules.md"
EXPERT_FILES = [
    SKILLS_DIR / "godot-expert" / "SKILL.md",
    SKILLS_DIR / "godot-expert" / "references" / "scene-authoring.md",
    SKILLS_DIR / "godot-expert" / "references" / "common-bugs.md",
]

WRITE = "godot_scripts_write"
PATCH = "godot_scripts_patch"
RESCAN = "godot_scene_edit_rescan_filesystem"
PARSE = "godot_scripts_get_parse_errors"

# A block is one bullet, numbered step, table row or paragraph.
_BLOCK_START_RE = re.compile(r"^\s*(?:[-*] |\d+\. |\|)")
# ``\bscripts?\b`` skips tool names like ``attach_script`` (``_`` is a word char).
_SCRIPT_RE = re.compile(r"\.gd\b|\bscripts?\b|class_name", re.IGNORECASE)
_DIRECT_EDIT_RE = re.compile(
    r"\bdirectly\b"
    r"|\bdirect (?:file )?(?:edit|write)"
    r"|\bfile[- ]tool|\bhand[- ](?:edit|write)|\bby hand\b"
    r"|\bmanually\b",
    re.IGNORECASE,
)


def _blocks(text: str) -> list[str]:
    blocks: list[list[str]] = []
    current: list[str] = []
    for line in text.splitlines():
        if not line.strip() or _BLOCK_START_RE.match(line):
            if current:
                blocks.append(current)
            current = [line] if line.strip() else []
        else:
            current.append(line)
    if current:
        blocks.append(current)
    return [" ".join(b) for b in blocks]


def _direct_script_edit_blocks(text: str) -> list[str]:
    return [b for b in _blocks(text) if _SCRIPT_RE.search(b) and _DIRECT_EDIT_RE.search(b)]


def _scripts_bullet(text: str) -> str:
    bullets = [b for b in _blocks(text) if b.lstrip().startswith("- Scripts")]
    assert len(bullets) == 1, "godot-rules.md must have exactly one '- Scripts' bullet"
    return bullets[0]


def test_rules_scripts_bullet_names_the_script_tools() -> None:
    bullet = _scripts_bullet(RULES.read_text(encoding="utf-8"))
    for tool in (WRITE, PATCH, RESCAN, PARSE):
        assert tool in bullet, f"godot-rules.md scripts bullet must name {tool}"
    assert "class_name" in bullet, "the scripts bullet must cover class_name changes"


def test_rules_no_direct_edit_without_rescan() -> None:
    text = RULES.read_text(encoding="utf-8")
    for block in _direct_script_edit_blocks(text):
        assert RESCAN in block and PARSE in block, (
            f"godot-rules.md describes a direct script edit without {RESCAN} and a "
            f"parse check: {block.strip()!r}"
        )


def test_rules_stays_one_page() -> None:
    assert len(RULES.read_text(encoding="utf-8").splitlines()) <= 65


@pytest.mark.parametrize("path", EXPERT_FILES, ids=lambda p: p.name)
def test_expert_gives_the_same_rule(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    for tool in (WRITE, PATCH, RESCAN, PARSE):
        assert tool in text, f"{path.name} must name {tool}"


@pytest.mark.parametrize("path", EXPERT_FILES, ids=lambda p: p.name)
def test_expert_direct_edits_mention_rescan(path: Path) -> None:
    for block in _direct_script_edit_blocks(path.read_text(encoding="utf-8")):
        assert RESCAN in block and PARSE in block, (
            f"{path.name} describes a direct script edit without {RESCAN} and a "
            f"parse check: {block.strip()!r}"
        )


def test_direct_edit_detector_fires_on_known_bad_blocks() -> None:
    blocks = _direct_script_edit_blocks(
        "- Edit the `.gd` directly with your editor.\n- Hand-write the `.gd` and reload manually."
    )
    assert len(blocks) == 2, "known-bad direct-edit phrasings must reach the assertions"
