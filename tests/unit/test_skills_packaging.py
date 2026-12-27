"""Unit tests: bundled skills are packaged in the Python distribution (#1006)."""

from __future__ import annotations

import tarfile
import zipfile
from pathlib import Path

import pytest
from hatchling.build import build_sdist, build_wheel

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILLS_ROOT = REPO_ROOT / "skills"


def _skill_files() -> set[str]:
    return {p.relative_to(SKILLS_ROOT).as_posix() for p in SKILLS_ROOT.rglob("*") if p.is_file()}


def test_wheel_contains_every_bundled_skill_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(REPO_ROOT)
    wheel_name = build_wheel(str(tmp_path))
    with zipfile.ZipFile(tmp_path / wheel_name) as wheel:
        names = set(wheel.namelist())
    expected = {f"mcp_server/skill_data/{rel}" for rel in _skill_files()}
    assert expected <= names, f"wheel is missing skill files: {sorted(expected - names)}"


def test_sdist_contains_every_bundled_skill_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(REPO_ROOT)
    sdist_name = build_sdist(str(tmp_path))
    with tarfile.open(tmp_path / sdist_name) as archive:
        names = set(archive.getnames())
    top = next(iter(names)).split("/", 1)[0]
    expected = {f"{top}/skills/{rel}" for rel in _skill_files()}
    assert expected <= names, f"sdist is missing skill files: {sorted(expected - names)}"
