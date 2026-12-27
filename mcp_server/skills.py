"""MCP Skills extension (``io.modelcontextprotocol/skills``, issue #1006).

The server exposes the bundled ``skills/`` directories through the official MCP
Skills extension (SEP-2640):

- ``server/discover`` advertises ``extensions["io.modelcontextprotocol/skills"]``
  alongside ``resources``;
- ``skills/list`` and ``skills/get`` return skill metadata and complete file
  manifests (``sha256:`` digest + byte size per file);
- skill files are read on demand through the existing ``resources/read`` method
  at ``skill://<skill>/<path>`` URIs.

The copy-install path in ``skills/README.md`` remains the fallback for clients
that do not implement the extension.
"""

from __future__ import annotations

import hashlib
import mimetypes
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

import mcp_types
import yaml
from fastmcp import FastMCP
from fastmcp.resources import ResourceContent, ResourceResult
from fastmcp.server.extensions import MethodBinding, ServerExtension
from mcp.server.context import ServerRequestContext
from mcp.shared.exceptions import MCPError
from mcp_types import (
    INVALID_PARAMS,
    CacheableResult,
    PaginatedRequestParams,
    PaginatedResult,
    RequestParams,
    ResultType,
)
from mcp_types.version import MODERN_PROTOCOL_VERSIONS
from pydantic import AnyUrl, BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

SKILLS_EXTENSION_ID = "io.modelcontextprotocol/skills"
SKILL_URI_PREFIX = "skill://"
SKILL_RESOURCE_TEMPLATE = "skill://{skill}/{path*}"
SKILLS_TTL_MS = 300_000
SKILLS_CACHE_SCOPE: Literal["public", "private"] = "public"
SKILLS_PAGE_SIZE = 50
MAX_SKILL_FILES = 512
MAX_SKILL_BYTES = 16 * 1024 * 1024


class SkillCatalogError(ValueError):
    """A bundled skill directory is malformed or exceeds the extension limits."""


class _CamelModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class SkillManifestResource(_CamelModel):
    """One file entry in a skill's complete manifest."""

    uri: str
    digest: str
    size: int


class SkillEntry(_CamelModel):
    """A skill as returned by ``skills/list`` and ``skills/get``."""

    uri: str
    frontmatter: dict[str, Any]
    resources: list[SkillManifestResource]


class SkillsListParams(PaginatedRequestParams):
    """Params for ``skills/list`` (pagination cursor only, plus request meta)."""


class SkillsGetParams(RequestParams):
    """Params for ``skills/get``."""

    uri: str


class SkillsListResult(PaginatedResult, CacheableResult):
    """Result for ``skills/list``."""

    skills: list[SkillEntry]
    result_type: ResultType = "complete"


class SkillsGetResult(CacheableResult):
    """Result for ``skills/get``."""

    skill: SkillEntry
    result_type: ResultType = "complete"


@dataclass(frozen=True)
class SkillFile:
    """A skill file held in memory from the exact bytes served."""

    uri: str
    relative_path: str
    content: bytes
    digest: str
    size: int
    mime_type: str


@dataclass(frozen=True)
class Skill:
    """A discovered skill directory with its complete manifest."""

    name: str
    frontmatter: dict[str, Any]
    uri: str
    files: tuple[SkillFile, ...]


def default_skills_root() -> Path:
    """Locate the bundled skills in a source checkout or an installed wheel.

    The repo keeps ``skills/`` at the root (source of truth); the wheel build
    force-includes it as ``mcp_server/skill_data`` so a PyPI install serves the
    same files.
    """
    package_dir = Path(__file__).resolve().parent
    packaged = package_dir / "skill_data"
    if packaged.is_dir():
        return packaged
    repo_root = package_dir.parent / "skills"
    if repo_root.is_dir():
        return repo_root
    raise FileNotFoundError(
        f"Bundled skills directory not found (looked in {packaged} and {repo_root})"
    )


def _parse_frontmatter(text: str, skill_dir: Path) -> dict[str, Any]:
    """Parse and validate ``SKILL.md`` frontmatter, preserving every field."""
    if not text.startswith("---"):
        raise SkillCatalogError(f"{skill_dir.name}: SKILL.md has no YAML frontmatter")
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise SkillCatalogError(f"{skill_dir.name}: SKILL.md has no YAML frontmatter")
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end is None:
        raise SkillCatalogError(f"{skill_dir.name}: SKILL.md frontmatter is not closed")
    try:
        parsed = yaml.safe_load("\n".join(lines[1:end]))
    except yaml.YAMLError as exc:
        raise SkillCatalogError(
            f"{skill_dir.name}: SKILL.md frontmatter is invalid YAML: {exc}"
        ) from exc
    if not isinstance(parsed, dict):
        raise SkillCatalogError(f"{skill_dir.name}: SKILL.md frontmatter must be a mapping")
    name = parsed.get("name")
    description = parsed.get("description")
    if not isinstance(name, str) or not name.strip():
        raise SkillCatalogError(f"{skill_dir.name}: SKILL.md frontmatter needs a non-empty name")
    if not isinstance(description, str) or not description.strip():
        raise SkillCatalogError(f"{skill_dir.name}: SKILL.md frontmatter is missing description")
    if skill_dir.name != name:
        raise SkillCatalogError(
            f"{skill_dir.name}: frontmatter name {name!r} must match the directory name"
        )
    return parsed


def _file_mime_type(path: Path) -> str:
    if path.suffix.lower() in {".md", ".markdown"}:
        return "text/markdown"
    return mimetypes.guess_type(path.name)[0] or "application/octet-stream"


def _skill_uri(name: str, relative_path: str) -> str:
    """Build the canonical (percent-encoded) ``skill://`` URI for a file."""
    return f"{SKILL_URI_PREFIX}{quote(name, safe='-._~')}/{quote(relative_path, safe='/-._~')}"


def _discover_skills(root: Path) -> tuple[Skill, ...]:
    if not root.is_dir():
        raise SkillCatalogError(f"Skills directory does not exist: {root}")
    skills: list[Skill] = []
    for skill_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        skill_md = skill_dir / "SKILL.md"
        if not skill_md.is_file():
            continue
        frontmatter = _parse_frontmatter(skill_md.read_text(encoding="utf-8"), skill_dir)
        name = str(frontmatter["name"])
        paths = sorted(
            (p for p in skill_dir.rglob("*") if p.is_file()),
            key=lambda p: p.relative_to(skill_dir).as_posix(),
        )
        if len(paths) > MAX_SKILL_FILES:
            raise SkillCatalogError(
                f"{name}: skill has {len(paths)} files, exceeding the {MAX_SKILL_FILES}-file limit"
            )
        files: list[SkillFile] = []
        total_size = 0
        for path in paths:
            rel = path.relative_to(skill_dir).as_posix()
            data = path.read_bytes()
            total_size += len(data)
            if total_size > MAX_SKILL_BYTES:
                raise SkillCatalogError(f"{name}: skill exceeds the {MAX_SKILL_BYTES}-byte limit")
            mime_type = _file_mime_type(path)
            if mime_type.startswith("text/") or mime_type.endswith("json"):
                try:
                    data.decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise SkillCatalogError(
                        f"{name}: {rel} is declared {mime_type} but is not valid UTF-8"
                    ) from exc
            files.append(
                SkillFile(
                    uri=_skill_uri(name, rel),
                    relative_path=rel,
                    content=data,
                    digest=f"sha256:{hashlib.sha256(data).hexdigest()}",
                    size=len(data),
                    mime_type=mime_type,
                )
            )
        skill_uri = next(f.uri for f in files if f.relative_path == "SKILL.md")
        skills.append(Skill(name=name, frontmatter=frontmatter, uri=skill_uri, files=tuple(files)))
    return tuple(skills)


class SkillCatalog:
    """Immutable catalog of the bundled skills, loaded from ``root`` at startup."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = root if root is not None else default_skills_root()
        self._skills = _discover_skills(self.root)
        self._skills_by_uri = {skill.uri: skill for skill in self._skills}
        if len(self._skills_by_uri) != len(self._skills):
            raise SkillCatalogError("Duplicate skill URIs discovered")
        self._files_by_uri = {file.uri: file for skill in self._skills for file in skill.files}
        if len(self._files_by_uri) != sum(len(skill.files) for skill in self._skills):
            raise SkillCatalogError("Duplicate skill file URIs discovered")

    @property
    def skills(self) -> tuple[Skill, ...]:
        return self._skills

    def get(self, uri: str) -> Skill | None:
        """Return the skill whose ``SKILL.md`` URI is ``uri``."""
        return self._skills_by_uri.get(uri)

    def read(self, uri: str) -> SkillFile | None:
        """Return the file entry for a ``skill://...`` URI, or ``None``."""
        return self._files_by_uri.get(uri)


def _skill_entry(skill: Skill) -> SkillEntry:
    return SkillEntry(
        uri=skill.uri,
        frontmatter=skill.frontmatter,
        resources=[
            SkillManifestResource(uri=f.uri, digest=f.digest, size=f.size) for f in skill.files
        ],
    )


def _paginate_skills(skills: Sequence[Skill], cursor: str | None) -> tuple[list[Skill], str | None]:
    start = 0
    if cursor is not None:
        try:
            start = int(cursor)
        except ValueError:
            raise MCPError(
                code=INVALID_PARAMS, message=f"Invalid skills cursor: {cursor!r}"
            ) from None
        if start < 0:
            raise MCPError(code=INVALID_PARAMS, message=f"Invalid skills cursor: {cursor!r}")
    page = list(skills[start : start + SKILLS_PAGE_SIZE])
    next_start = start + SKILLS_PAGE_SIZE
    next_cursor = str(next_start) if next_start < len(skills) else None
    return page, next_cursor


class SkillsExtension(ServerExtension):
    """FastMCP extension serving the bundled skills over MCP (SEP-2640)."""

    identifier = SKILLS_EXTENSION_ID

    def __init__(self, catalog: SkillCatalog | None = None) -> None:
        self.catalog = catalog if catalog is not None else SkillCatalog()

    def settings(self) -> dict[str, Any]:
        # Directory reads (resources/directory/read) are optional and not served.
        return {}

    def methods(self) -> Sequence[MethodBinding]:
        versions = frozenset(MODERN_PROTOCOL_VERSIONS)
        return (
            MethodBinding(
                "skills/list",
                SkillsListParams,
                self._skills_list,
                protocol_versions=versions,
            ),
            MethodBinding(
                "skills/get",
                SkillsGetParams,
                self._skills_get,
                protocol_versions=versions,
            ),
        )

    async def _skills_list(
        self, ctx: ServerRequestContext[Any, Any], params: SkillsListParams
    ) -> SkillsListResult:
        page, next_cursor = _paginate_skills(self.catalog.skills, params.cursor)
        return SkillsListResult(
            skills=[_skill_entry(skill) for skill in page],
            next_cursor=next_cursor,
            ttl_ms=SKILLS_TTL_MS,
            cache_scope=SKILLS_CACHE_SCOPE,
        )

    async def _skills_get(
        self, ctx: ServerRequestContext[Any, Any], params: SkillsGetParams
    ) -> SkillsGetResult:
        skill = self.catalog.get(params.uri)
        if skill is None:
            raise MCPError(
                code=INVALID_PARAMS,
                message=f"Unknown skill: {params.uri!r}",
                data={"uri": params.uri},
            )
        return SkillsGetResult(
            skill=_skill_entry(skill),
            ttl_ms=SKILLS_TTL_MS,
            cache_scope=SKILLS_CACHE_SCOPE,
        )


class _SkillResourceResult(ResourceResult):
    """ResourceResult carrying the extension's cache hints on the wire."""

    def to_mcp_result(self, uri: AnyUrl | str) -> mcp_types.ReadResourceResult:
        result = super().to_mcp_result(uri)
        return result.model_copy(
            update={"ttl_ms": SKILLS_TTL_MS, "cache_scope": SKILLS_CACHE_SCOPE}
        )


def register_skill_resources(mcp: FastMCP, catalog: SkillCatalog) -> str:
    """Register the ``skill://{skill}/{path*}`` resource template.

    Returns the template URI so the capability snapshot can advertise it.
    """

    @mcp.resource(
        SKILL_RESOURCE_TEMPLATE,
        name="skill_file",
        description="A file inside a bundled Godot Editor MCP skill (Skills extension).",
    )
    def skill_file(skill: str, path: str) -> ResourceResult:
        # FastMCP percent-decodes template params; re-encode with the same rule
        # the catalog used so advertised manifest URIs round-trip exactly.
        uri = _skill_uri(skill, path)
        entry = catalog.read(uri)
        if entry is None:
            raise MCPError(
                code=INVALID_PARAMS,
                message=f"Unknown skill resource: {uri!r}",
                data={"uri": uri},
            )
        if entry.mime_type.startswith("text/") or entry.mime_type.endswith("json"):
            content: str | bytes = entry.content.decode("utf-8")
        else:
            content = entry.content
        return _SkillResourceResult(contents=[ResourceContent(content, mime_type=entry.mime_type)])

    return SKILL_RESOURCE_TEMPLATE


def register_skills(mcp: FastMCP) -> str:
    """Register the Skills extension and resource template; return the template URI."""
    catalog = SkillCatalog()
    mcp.add_extension(SkillsExtension(catalog))
    return register_skill_resources(mcp, catalog)


__all__ = [
    "MAX_SKILL_BYTES",
    "MAX_SKILL_FILES",
    "SKILL_RESOURCE_TEMPLATE",
    "SKILLS_CACHE_SCOPE",
    "SKILLS_EXTENSION_ID",
    "SKILLS_TTL_MS",
    "Skill",
    "SkillCatalog",
    "SkillCatalogError",
    "SkillEntry",
    "SkillFile",
    "SkillManifestResource",
    "SkillsExtension",
    "SkillsGetParams",
    "SkillsGetResult",
    "SkillsListParams",
    "SkillsListResult",
    "default_skills_root",
    "register_skill_resources",
    "register_skills",
]
