"""Typed results for scene session tools (issue #79).

scene management: open, reload, save-all, list-open, select-nodes.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class OpenSceneResult(BaseModel):
    scene_path: str
    opened: bool
    already_open: bool = False
    dry_run: bool = False
    reversible_by: Literal["undo", "vcs", "none"] = "none"


class ReloadSceneResult(BaseModel):
    scene_path: str
    reloaded: bool
    dry_run: bool = False
    reversible_by: Literal["undo", "vcs", "none"] = "none"


class RescanFilesystemResult(BaseModel):
    scanned: bool
    # #486: the scan is asynchronous — true while EditorFileSystem is still
    # scanning (the #459/#453 read-side keys on the same state).
    scanning: bool = False


class SaveAllScenesResult(BaseModel):
    saved: bool
    # #1063: scenes actually saved and confirmed by this call (clean scenes
    # skipped by the editor are not counted).
    count: int = 0
    saved_scenes: list[str] = Field(default_factory=list)
    unsaved_scenes: list[str] = Field(default_factory=list)
    # #1062: remaining unsaved scripts/resources detected after the save.
    unsaved_scripts: list[str] = Field(default_factory=list)
    unsaved_resources: list[str] = Field(default_factory=list)
    hint: str = ""
    dry_run: bool = False
    reversible_by: Literal["undo", "vcs", "none"] = "none"


class OpenSceneInfo(BaseModel):
    path: str


class ListOpenScenesResult(BaseModel):
    scenes: list[OpenSceneInfo] = Field(default_factory=list)


class SelectNodesResult(BaseModel):
    scene_path: str
    selected: list[str] = Field(default_factory=list)
    count: int = 0
    dry_run: bool = False
    reversible_by: Literal["undo", "vcs", "none"] = "none"


class CloseSceneResult(BaseModel):
    scene_path: str
    closed: bool
    dry_run: bool = False
    reversible_by: Literal["undo", "vcs", "none"] = "none"
