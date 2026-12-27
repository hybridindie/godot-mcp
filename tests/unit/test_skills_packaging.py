"""Unit tests: bundled skills are packaged in the Python distribution (#1006)."""

from __future__ import annotations

import tarfile
import zipfile
from pathlib import Path

from hatchling.build import build_sdist, build_wheel

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILLS_ROOT = REPO_ROOT / "skills"


def _skill_files() -> set[str]:
    return {p.relative_to(SKILLS_ROOT).as_posix() for p in SKILLS_ROOT.rglob("*") if p.is_file()}


def test_wheel_contains_every_bundled_skill_file(tmp_path: Path) -> None:
    wheel_name = build_wheel(str(tmp_path))
    with zipfile.ZipFile(tmp_path / wheel_name) as wheel:
        names = set(wheel.namelist())
    expected = {f"mcp_server/skill_data/{rel}" for rel in _skill_files()}
    assert expected <= names, f"wheel is missing skill files: {sorted(expected - names)}"


def test_sdist_contains_every_bundled_skill_file(tmp_path: Path) -> None:
    sdist_name = build_sdist(str(tmp_path))
    with tarfile.open(tmp_path / sdist_name) as archive:
        names = set(archive.getnames())
    expected = {f"skills/{rel}" for rel in _skill_files()}
    missing = [rel for rel in expected if not any(name.endswith(f"/{rel}") for name in names)]
    assert not missing, f"sdist is missing skill files: {missing}"
