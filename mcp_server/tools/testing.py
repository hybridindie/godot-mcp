"""Testing / QA tools (issue #37).

Automated play-testing, built entirely on existing capabilities (no new addon commands):
assert live node state, run an input-scenario with assertions, fuzz with random input,
and diff screenshots. Gated `testing` toolset. Scenario/stress control the run
(`runtime`); assertions and screenshot diff are `read_only`.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError

from mcp_server.agent_errors import AgentToolError
from mcp_server.bridge import Bridge
from mcp_server.categories import TESTING_TAG
from mcp_server.config import ServerConfig
from mcp_server.constraints import DelayMs, StressIterations, TimeoutMs, TimeoutSeconds
from mcp_server.defaults import (
    DEFAULT_ASSERT_NODE_TIMEOUT_MS,
    DEFAULT_PROBE_POLL_INTERVAL_SECONDS,
    DEFAULT_STRESS_BUFFER_SECONDS,
    DEFAULT_STRESS_DELAY_MS,
    DEFAULT_STRESS_ITERATIONS,
    DEFAULT_STRESS_MAX_WAIT_SECONDS,
    DEFAULT_TEST_RUN_TIMEOUT_SECONDS,
    DEFAULT_TEST_SETTLE_MS,
    DEFAULT_TEST_SETUP_MS,
)
from mcp_server.gut_parse import parse_gut_results
from mcp_server.models.envelope import ErrorCode
from mcp_server.models.testing import (
    AssertionResult,
    RunTestsResult,
    ScenarioResult,
    ScreenshotDiffResult,
    StressTestResult,
)
from mcp_server.paths import ResPath, contained_project_path
from mcp_server.qa import ImageCompareError, compare_images, evaluate_assertion, random_input_events
from mcp_server.runtime import Runner, resolve_project_dir
from mcp_server.safety import (
    READ_ONLY,
    RUNTIME_EXECUTES_CODE,
    PreconditionError,
    enforce_preconditions,
    require_godot_binary,
)
from mcp_server.tools._progress import safe_info, safe_progress
from mcp_server.tools._route import poll_ready, route

TESTING = {TESTING_TAG}


async def _read_live_value(
    bridge: Bridge, node_path: str, prop: str, timeout_ms: int
) -> tuple[Any, str]:
    """One-shot read of a live property via the probe's dedicated read path (#571).

    Returns (value, error): error is set when the node/property was invalid or no
    value arrived in time. Deliberately NOT monitor_property(samples=1) — that
    silently replaced a running monitor capture with the one-shot's series.
    """
    result = await poll_ready(
        bridge,
        "cmd_read_property",
        {
            "node_path": node_path,
            "property": prop,
            # Stable per-invocation id so a reply is never confused with a prior
            # request's stale result (same pattern as find_ui_elements).
            "request_id": uuid.uuid4().hex,
        },
        timeout_ms,
    )
    if result.get("error"):
        return None, str(result["error"])
    if not result.get("ready"):
        return None, "no value captured (is the game still running?)"
    return result.get("value"), ""


async def _assert_one(bridge: Bridge, spec: dict[str, Any], timeout_ms: int) -> AssertionResult:
    node_path = str(spec.get("node_path", ""))
    prop = str(spec.get("property", ""))
    op = str(spec.get("op", "=="))
    expected = spec.get("expected")
    value, error = await _read_live_value(bridge, node_path, prop, timeout_ms)
    passed = False if error else evaluate_assertion(value, expected, op)
    return AssertionResult(
        node_path=node_path,
        property=prop,
        op=op,
        expected=expected,
        actual=value,
        passed=passed,
        error=error,
    )


async def _poll_load_state(bridge: Bridge, timeout_ms: int) -> dict[str, Any]:
    """Poll until the runtime probe connects, the game stops, or setup_ms expires.

    Returns ``{"connected", "playing", "stopped"}``. The probe connecting is the
    only confirmation of a loaded scene available through the editor API; a
    running game without the probe stays unconfirmed rather than being reported
    as loaded (#1061).
    """
    interval = DEFAULT_PROBE_POLL_INTERVAL_SECONDS
    deadline = asyncio.get_event_loop().time() + max(0, timeout_ms) / 1000
    while True:
        try:
            state = await route(bridge, "cmd_get_game_scene_tree", {})
        except AgentToolError as exc:
            if exc.required == "play_session":
                return {"connected": False, "playing": False, "stopped": True}
            raise
        if state.get("connected"):
            return {"connected": True, "playing": True, "stopped": False}
        playing = bool((await route(bridge, "cmd_is_playing", {})).get("playing"))
        if not playing:
            return {"connected": False, "playing": False, "stopped": True}
        remaining = deadline - asyncio.get_event_loop().time()
        if remaining <= 0:
            return {"connected": False, "playing": True, "stopped": False}
        await asyncio.sleep(min(interval, remaining))


def _require_test_folder(project_dir: str, test_dir: str, required: str) -> None:
    """Raise a structured ``RESOURCE_NOT_FOUND`` when the GUT folder is missing.

    ``required`` names the argument the caller actually used (``test_path`` vs
    ``test_dir``), so the recovery hint points at the right parameter (#798).
    """
    try:
        folder = contained_project_path(project_dir, test_dir)
    except ValueError as exc:
        raise PreconditionError(
            str(exc),
            required=required,
            error=ErrorCode.VALIDATION_ERROR,
        ) from None
    if not folder.is_dir():
        raise PreconditionError(
            f"No test folder at '{test_dir}'.",
            required=required,
            error=ErrorCode.RESOURCE_NOT_FOUND,
        )


def _resolve_test_target(
    project_dir: str, test_dir: str, test_file: str, test_path: str
) -> tuple[str, str]:
    """Resolve the GUT target as ``(test_dir, test_file)``, or raise a structured error.

    ``test_path`` is a ``res://`` file or folder and wins when set; combining it
    with an explicit ``test_dir``/``test_file`` is refused. The folder is checked
    exactly once — the duplicate check that used to run for ``test_path`` is gone
    (#798) — and every error names the argument the caller used.
    """
    if test_path:
        if test_file or test_dir != "res://test":
            raise PreconditionError(
                "Use test_path or test_dir/test_file, not both.",
                required="test_target",
                error=ErrorCode.VALIDATION_ERROR,
            )
        mode, target = ("file", test_path) if test_path.endswith(".gd") else ("dir", test_path)
        required = "test_path"
    elif test_file:
        mode, target, required = "file", test_file, "test_file"
    elif test_dir != "res://test":
        mode, target, required = "dir", test_dir, "test_dir"
    else:
        return test_dir, test_file

    if mode == "file":
        if not (target.startswith("res://") and target.endswith(".gd")):
            raise PreconditionError(f"{required} must be a res:// .gd path.", required=required)
        try:
            target_path = contained_project_path(project_dir, target)
        except ValueError as exc:
            raise PreconditionError(
                str(exc),
                required=required,
                error=ErrorCode.VALIDATION_ERROR,
            ) from None
        if not target_path.is_file():
            raise PreconditionError(
                f"No test file at '{target}'.",
                required=required,
                error=ErrorCode.RESOURCE_NOT_FOUND,
            )
        return test_dir, target

    _require_test_folder(project_dir, target, required)
    return target, ""


def _gut_present(project_dir: str) -> bool:
    """True when the project has GUT installed (its command-line runner exists)."""
    try:
        runner = contained_project_path(project_dir, "res://addons/gut/gut_cmdln.gd")
    except ValueError:
        return False
    return runner.is_file()


def register_testing(mcp: FastMCP, bridge: Bridge, config: ServerConfig, runner: Runner) -> None:
    """Register the testing / QA tools."""

    @mcp.tool(meta=RUNTIME_EXECUTES_CODE, tags=TESTING)
    @enforce_preconditions
    async def run_tests(
        test_dir: ResPath = "res://test",
        test_file: ResPath = "",
        test_path: ResPath = "",
        timeout_seconds: TimeoutSeconds = DEFAULT_TEST_RUN_TIMEOUT_SECONDS,
        *,
        ctx: Context,
    ) -> RunTestsResult:
        """Run the project's GDScript test suite (GUT) headlessly and return a
        structured result: ``passed``/``failed``/``total``, per-failure detail, and
        the raw summary. A neutral capability — it executes tests and reports; it
        does not decide a workflow. ``test_dir`` is the GUT test directory; set
        ``test_file`` (a ``res://*.gd`` path) to run exactly one test script. Or set
        ``test_path`` to a ``res://`` file or folder and let the tool pick the mode.

        Returns ``framework_absent=true`` (not an error) when GUT is not installed
        (no ``res://addons/gut/``), so the caller can fall back.

        WHEN TO USE: verify behavior against the project's existing tests.
        WHEN NOT TO USE: there is no test suite — write one first, or use
        run_and_capture / get_parse_errors for a smoke/parse check.
        """
        require_godot_binary(runner.binary)
        project_dir = await resolve_project_dir(bridge, config)
        test_dir, test_file = _resolve_test_target(project_dir, test_dir, test_file, test_path)
        if not _gut_present(project_dir):
            return RunTestsResult(ran=False, framework="gut", framework_absent=True)
        scope = test_file or test_dir
        await safe_info(ctx, f"Running GUT suite in {scope} (timeout {timeout_seconds:g}s)…")
        await safe_progress(ctx, 0, 1)
        output = await runner.run_tests(
            project_dir, test_dir, timeout=float(timeout_seconds), test_file=test_file
        )
        await safe_progress(ctx, 1, 1)
        if output.timed_out:
            await safe_info(ctx, "Test run timed out")
            return RunTestsResult(
                ran=True, framework="gut", timed_out=True, raw_summary=output.stdout.strip()[-2000:]
            )
        result = parse_gut_results(output.stdout)
        result.exit_code = output.exit_code
        await safe_info(ctx, f"Tests finished: {result.passed} passed, {result.failed} failed")
        return result

    @mcp.tool(meta=READ_ONLY, tags=TESTING)
    async def assert_node_state(
        node_path: str,
        property: str,
        expected: Any,
        op: str = "==",
        timeout_ms: TimeoutMs = DEFAULT_ASSERT_NODE_TIMEOUT_MS,
    ) -> AssertionResult:
        """Assert that a *running* game node's ``property`` satisfies ``op`` vs ``expected``
        (==, !=, <, <=, >, >=, contains, approx). Reads the live value via the runtime
        probe. Requires a play session + probe.
        """
        return await _assert_one(
            bridge,
            {"node_path": node_path, "property": property, "expected": expected, "op": op},
            timeout_ms,
        )

    @mcp.tool(meta=RUNTIME_EXECUTES_CODE, tags=TESTING)
    async def run_test_scenario(
        scene: ResPath = "",
        events: list[dict[str, Any]] | None = None,
        assertions: list[dict[str, Any]] | None = None,
        setup_ms: DelayMs = DEFAULT_TEST_SETUP_MS,
        settle_ms: DelayMs = DEFAULT_TEST_SETTLE_MS,
        stop_after: bool = True,
    ) -> ScenarioResult:
        """Run a play-test: play ``scene`` (or main), wait ``setup_ms``, play ``events``,
        wait ``settle_ms``, evaluate ``assertions``. ``played`` is True only when the probe
        confirms the scene loaded (``launched`` = process started; no probe ->
        ``load_state="unconfirmed"``, ``played=False``). Unloadable/missing/unset scenes
        error naming the scene.
        """
        play = await route(bridge, "cmd_play_scene", {"scene_path": scene})
        target = str(play.get("scene") or scene or "<main scene>")
        saved_scenes = [str(p) for p in (play.get("saved_scenes") or [])]
        saved_scenes_known = play.get("saved_scenes_known")
        unconfirmed_saved_scenes = [str(p) for p in (play.get("unconfirmed_saved_scenes") or [])]
        unsaved_scenes = [str(p) for p in (play.get("unsaved_scenes") or [])]
        play_hint = str(play.get("hint") or "")
        state = await _poll_load_state(bridge, setup_ms)
        if state["connected"]:
            if events:
                await route(bridge, "cmd_play_input_sequence", {"events": events, "delay_ms": 16})
            await asyncio.sleep(settle_ms / 1000)
            results = [await _assert_one(bridge, spec, 1500) for spec in (assertions or [])]
            if stop_after:
                await route(bridge, "cmd_stop_scene", {})
            return ScenarioResult(
                passed=all(r.passed for r in results),
                played=True,
                launched=True,
                scene_loaded=True,
                load_state="loaded",
                scene=target,
                connected=True,
                saved_scenes=saved_scenes,
                saved_scenes_known=saved_scenes_known,
                unconfirmed_saved_scenes=unconfirmed_saved_scenes,
                unsaved_scenes=unsaved_scenes,
                assertions=results,
                hint=play_hint,
            )
        if state["stopped"]:
            if stop_after:
                await route(bridge, "cmd_stop_scene", {})
            detail = f" {play_hint}" if play_hint else ""
            raise ToolError(
                f"Scene '{target}' failed to load: the game process stopped during the "
                f"{setup_ms}ms setup window before the runtime probe connected.{detail}"
            )
        if stop_after:
            await route(bridge, "cmd_stop_scene", {})
        unconfirmed_hint = (
            "Add the godot_mcp runtime probe autoload (mcp_runtime_probe.gd) to confirm "
            "scene loading, or increase setup_ms."
        )
        if play_hint:
            unconfirmed_hint = f"{unconfirmed_hint} {play_hint}"
        return ScenarioResult(
            passed=False,
            played=False,
            launched=True,
            scene_loaded=None,
            load_state="unconfirmed",
            scene=target,
            connected=False,
            saved_scenes=saved_scenes,
            saved_scenes_known=saved_scenes_known,
            unconfirmed_saved_scenes=unconfirmed_saved_scenes,
            unsaved_scenes=unsaved_scenes,
            error=(
                f"Scene '{target}' load could not be confirmed within {setup_ms}ms: the game "
                "launched but the runtime probe never connected."
            ),
            hint=unconfirmed_hint,
        )

    @mcp.tool(meta=RUNTIME_EXECUTES_CODE, tags=TESTING)
    async def run_stress_test(
        iterations: StressIterations = DEFAULT_STRESS_ITERATIONS,
        actions: list[str] | None = None,
        seed: int = 0,
        delay_ms: DelayMs = DEFAULT_STRESS_DELAY_MS,
    ) -> StressTestResult:
        """Fuzz the *running* game with ``iterations`` random input events drawn from
        ``actions`` (key names / input-map actions / "click"; a sensible default pool if
        omitted), ``seed`` for reproducibility. Reports whether the game survived (still
        playing afterward). Requires a play session + probe.
        """
        events = random_input_events(iterations, actions, seed)
        await route(bridge, "cmd_play_input_sequence", {"events": events, "delay_ms": delay_ms})
        # Give the sequence time to play out, then check the game is still alive.
        await asyncio.sleep(
            min(
                DEFAULT_STRESS_MAX_WAIT_SECONDS,
                iterations * delay_ms / 1000 + DEFAULT_STRESS_BUFFER_SECONDS,
            )
        )
        playing = bool((await route(bridge, "cmd_is_playing", {})).get("playing"))
        return StressTestResult(
            survived=playing, iterations=iterations, playing_after=playing, seed=seed
        )

    @mcp.tool(meta=READ_ONLY, tags=TESTING)
    async def compare_screenshots(
        image_a: str, image_b: str, tolerance: float = 0.0
    ) -> ScreenshotDiffResult:
        """Visually diff two base64 PNG screenshots (e.g. from ``capture_editor_screenshot``
        or saved baselines). ``tolerance`` (0..1) is the per-channel difference a pixel may
        have before it counts as different. Returns pixel/ratio diff metrics and ``match``.
        """
        try:
            return ScreenshotDiffResult(**compare_images(image_a, image_b, tolerance))
        except ImageCompareError as exc:
            raise ToolError(f"Could not compare images: {exc}") from exc
