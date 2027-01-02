"""Typed results for testing / QA tools (issue #37)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


class AssertionResult(BaseModel):
    node_path: str
    property: str
    op: str
    expected: Any = None
    actual: Any = None
    passed: bool = False
    error: str = ""


class ScenarioResult(BaseModel):
    """Outcome of ``run_test_scenario`` (#1061).

    ``played`` is True only when the scene load was confirmed (the runtime probe
    connected). ``launched`` means the game process started; ``scene_loaded`` is
    True (confirmed) or None (unconfirmed), and ``load_state`` is ``loaded`` or
    ``unconfirmed``. Missing/corrupt/unloadable scenes fail earlier as structured
    tool errors naming the scene, so no result object is produced for them.
    """

    passed: bool = False
    played: bool = False
    launched: bool = False
    scene_loaded: bool | None = None
    load_state: Literal["loaded", "unconfirmed"] = "unconfirmed"
    scene: str = ""
    connected: bool = False
    saved_scenes: list[str] = Field(default_factory=list)
    saved_scenes_known: bool | None = None
    unconfirmed_saved_scenes: list[str] = Field(default_factory=list)
    unsaved_scenes: list[str] = Field(default_factory=list)
    assertions: list[AssertionResult] = Field(default_factory=list)
    error: str = ""
    hint: str = ""

    @model_validator(mode="after")
    def _consistent_load_state(self) -> ScenarioResult:
        if self.load_state == "loaded":
            if not self.played or not self.launched or self.scene_loaded is not True:
                raise ValueError("load_state='loaded' requires played/launched/scene_loaded=true")
        elif self.played or self.scene_loaded is not None:
            raise ValueError("unconfirmed runs must have played=false and scene_loaded=null")
        return self


class ScreenshotDiffResult(BaseModel):
    same_size: bool
    width: int = 0
    height: int = 0
    diff_pixels: int = 0
    total_pixels: int = 0
    diff_ratio: float = 0.0
    mean_abs_diff: float = 0.0
    match: bool = False


class StressTestResult(BaseModel):
    survived: bool
    iterations: int
    playing_after: bool
    seed: int
    error: str = ""


class TestFailure(BaseModel):
    """One failing test, as scraped from the runner's output (best-effort detail)."""

    test: str = ""
    file: str | None = None
    line: int | None = None
    message: str = ""


class RunTestsResult(BaseModel):
    """Structured result of a headless test-suite run (issue #206).

    A neutral capability — execute the project's test suite and report results.
    It encodes no TDD workflow; the agent composes it. ``framework_absent`` is a
    normal (non-error) outcome so the caller can fall back gracefully.
    """

    ran: bool
    framework: str | None = None
    framework_absent: bool = False
    passed: int = 0
    failed: int = 0
    total: int = 0
    failures: list[TestFailure] = Field(default_factory=list)
    timed_out: bool = False
    exit_code: int | None = None
    raw_summary: str = ""
