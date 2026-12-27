"""Unit tests for the Skills extension catalog (issue #1006)."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from mcp_server.skills import SkillCatalog, SkillCatalogError


def _write_skill(root: Path, name: str, *, body: str = "# Skill\n", extra: str = "") -> Path:
    skill_dir = root / name
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        f'---\nname: {name}\ndescription: "{name} test skill"\n{extra}---\n\n{body}',
        encoding="utf-8",
    )
    return skill_dir


def test_catalog_discovers_skill_dirs_and_skips_non_skills(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    alpha = _write_skill(root, "alpha", extra="metadata:\n  owner: team\n", body="# Alpha\n")
    (alpha / "references").mkdir()
    (alpha / "references" / "guide.md").write_text("guide\n", encoding="utf-8")
    (root / "README.md").write_text("not a skill\n", encoding="utf-8")
    (root / "godot-rules.md").write_text("always-on rules\n", encoding="utf-8")
    (root / "empty-dir").mkdir()

    catalog = SkillCatalog(root)

    assert [skill.name for skill in catalog.skills] == ["alpha"]
    skill = catalog.skills[0]
    assert skill.uri == "skill://alpha/SKILL.md"
    assert skill.frontmatter == {
        "name": "alpha",
        "description": "alpha test skill",
        "metadata": {"owner": "team"},
    }
    assert [f.relative_path for f in skill.files] == ["SKILL.md", "references/guide.md"]
    for file in skill.files:
        data = (alpha / file.relative_path).read_bytes()
        assert file.size == len(data)
        assert file.digest == f"sha256:{hashlib.sha256(data).hexdigest()}"
        assert file.content == data

    assert catalog.get("skill://alpha/SKILL.md") is skill
    assert catalog.get("skill://alpha/references/guide.md") is None
    assert catalog.read("skill://alpha/references/guide.md") is skill.files[1]
    assert catalog.read("skill://alpha/missing.md") is None
    assert catalog.read("skill://other/SKILL.md") is None


@pytest.mark.parametrize(
    ("frontmatter", "message"),
    [
        ("name: beta", "missing description"),
        ('name: beta\ndescription: "ok"', "directory name"),
    ],
)
def test_catalog_rejects_bad_frontmatter(tmp_path: Path, frontmatter: str, message: str) -> None:
    root = tmp_path / "skills"
    skill_dir = root / "alpha"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(f"---\n{frontmatter}\n---\n\nbody\n", encoding="utf-8")

    with pytest.raises(SkillCatalogError, match=message):
        SkillCatalog(root)


def test_catalog_rejects_missing_frontmatter(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    skill_dir = root / "alpha"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("# No frontmatter\n", encoding="utf-8")

    with pytest.raises(SkillCatalogError, match="frontmatter"):
        SkillCatalog(root)


def test_catalog_enforces_file_count_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import mcp_server.skills as skills_mod

    monkeypatch.setattr(skills_mod, "MAX_SKILL_FILES", 2)
    root = tmp_path / "skills"
    skill_dir = _write_skill(root, "alpha")
    (skill_dir / "one.md").write_text("one", encoding="utf-8")
    (skill_dir / "two.md").write_text("two", encoding="utf-8")

    with pytest.raises(SkillCatalogError, match="2-file limit"):
        SkillCatalog(root)


def test_catalog_enforces_size_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import mcp_server.skills as skills_mod

    monkeypatch.setattr(skills_mod, "MAX_SKILL_BYTES", 10)
    root = tmp_path / "skills"
    _write_skill(root, "alpha", body="X" * 100)

    with pytest.raises(SkillCatalogError, match="10-byte limit"):
        SkillCatalog(root)


async def test_encoded_uris_round_trip_through_resource_template(tmp_path: Path) -> None:
    from fastmcp import Client, FastMCP

    from mcp_server.skills import register_skill_resources

    root = tmp_path / "skills"
    skill_dir = _write_skill(root, "my skill", body="# Hi\n")
    (skill_dir / "data.json").write_text('{"ok": true}\n', encoding="utf-8")
    catalog = SkillCatalog(root)
    data_uri = catalog.skills[0].files[1].uri
    assert data_uri == "skill://my%20skill/data.json"

    server = FastMCP("skills-test")
    register_skill_resources(server, catalog)
    async with Client(server) as client:
        contents = await client.read_resource(data_uri)
    assert len(contents) == 1
    assert contents[0].mime_type == "application/json"
    assert contents[0].text == '{"ok": true}\n'


def test_default_skills_root_prefers_packaged_skill_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import mcp_server.skills as skills_mod

    fake_pkg = tmp_path / "mcp_server"
    packaged = fake_pkg / "skill_data"
    packaged.mkdir(parents=True)
    # Materialize the competing repo-root fallback so a wrong priority order
    # returns it and fails the assertion.
    (tmp_path / "skills").mkdir()
    fake_module = fake_pkg / "skills.py"
    fake_module.write_text("", encoding="utf-8")
    monkeypatch.setattr(skills_mod, "__file__", str(fake_module))
    assert skills_mod.default_skills_root() == packaged


def test_skills_list_pagination_cursor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from mcp.shared.exceptions import MCPError
    from mcp_types import INVALID_PARAMS

    import mcp_server.skills as skills_mod

    monkeypatch.setattr(skills_mod, "SKILLS_PAGE_SIZE", 1)
    root = tmp_path / "skills"
    _write_skill(root, "alpha")
    _write_skill(root, "beta")
    catalog = SkillCatalog(root)

    page, next_cursor = skills_mod._paginate_skills(catalog.skills, None)
    assert [skill.name for skill in page] == ["alpha"]
    assert next_cursor == "1"
    page2, next_cursor2 = skills_mod._paginate_skills(catalog.skills, next_cursor)
    assert [skill.name for skill in page2] == ["beta"]
    assert next_cursor2 is None
    with pytest.raises(MCPError) as exc:
        skills_mod._paginate_skills(catalog.skills, "not-a-cursor")
    assert exc.value.code == INVALID_PARAMS
