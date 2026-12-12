"""Helpers for driving the Godot editor headlessly from integration tests.

The addon is GDScript that only runs inside Godot, so these tests shell out to
the Godot binary. They are gated with ``@pytest.mark.skipif`` on the binary being
absent — a genuine environmental precondition, the one conditional skip the
testing rules permit (CI has no editor; a dev machine with Godot 4.4+ does).
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import os
import re
import shutil
import socket
import subprocess
import time
import warnings
from collections.abc import Awaitable, Callable, Generator
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
GODOT_PROJECT = REPO_ROOT / "godot"

# The integration suite's own artifacts in the shared godot/ project (#931), in
# one place: a suite that writes a new scratch file or project setting names it
# here so a killed run's leftovers are healed. Enumerated from the suites'
# own cleanup (``rg -n "tmp_e2e|register_autoload|GODOT_PROJECT /" tests/integration``).
PROBE_AUTOLOAD = "GodotMcpProbe"

# How long a live-editor test waits for a tab switch / scene (re)load. Shared so
# the addon's activation chain and the suites' waits stay in step (#995).
ACTIVATION_TIMEOUT = 30.0

# ``project.godot`` entries a test writes: ``(section, key, value)``. ``None``
# matches any value; a string matches only that exact raw value, for a setting a
# developer may also own (their ``config/description`` stays).
TEST_OWNED_SETTINGS: tuple[tuple[str, str, str | None], ...] = (
    ("autoload", PROBE_AUTOLOAD, None),  # the runtime e2e suites
    ("autoload", "E2EAuto", None),  # test_resource_files_e2e
    ("input", "mcp_e2e_input_action", None),  # test_input_map_e2e
    ("godot_mcp_e2e", "custom_key", None),  # test_project_fs_e2e
    ("application", "config/description", '"e2e test description"'),  # test_project_fs_e2e
)

# Scratch paths (globs relative to godot/), each with a trailing ``*`` so the
# editor's ``.uid``/``.import`` sidecars go too. A directory match is emptied of
# untracked files and removed if that leaves it empty; tracked files always stay.
SCRATCH_GLOBS: tuple[str, ...] = (
    "tmp_e2e_*",  # most suites: .tscn/.gd/.tres/.gdshader/.png/.txt, tmp_e2e_sub/
    "tmp_rename_refusal_*",  # test_rename_refusal_e2e
    "tmp_inspection_norm_*",  # test_inspection_e2e
    "e2e_scratch*",  # test_mutation_e2e: e2e_scratch.tscn, e2e_scratch_dir/
    "e2e_obj_prop*",  # test_mutation_e2e
    "e2e_physics3d_scratch.tscn*",  # test_physics_e2e
    "e2e_project_tools.gd*",  # test_project_tools_e2e
    "session_a.tscn*",  # test_scene_session_e2e
    "session_b.tscn*",
    "__meta_roundtrip.tscn*",  # pre-rename leftovers (test_metadata_e2e)
    "__node_meta_roundtrip.tscn*",  # test_node_metadata_e2e
    ".mcp/validators/e2e_validator.gd*",  # test_validate_project_e2e
    "scenes/main.tscn/keep.gd*",  # test_project_scaffold_e2e's obstruction
)

# Common macOS install location; extend as needed for other platforms.
_MAC_APP = Path("/Applications/Godot.app/Contents/MacOS/Godot")


def find_godot() -> str | None:
    """Locate a Godot binary: ``$GODOT_BIN`` → ``PATH`` → known app bundle."""
    env_bin = os.environ.get("GODOT_BIN")
    if env_bin and Path(env_bin).is_file():
        return env_bin
    on_path = shutil.which("godot") or shutil.which("Godot")
    if on_path:
        return on_path
    if _MAC_APP.is_file():
        return str(_MAC_APP)
    return None


GODOT_BIN = find_godot()


@functools.lru_cache(maxsize=1)
def engine_version() -> tuple[int, int, int] | None:
    """The resolved engine's ``(major, minor, patch)``, or None when unavailable.

    Parses ``4.8.beta3.official.c51ff06e8`` / ``4.7.2-stable (official)``. Used
    only for genuine engine-precondition gates (e.g. scene metadata is 4.8+).
    """
    if GODOT_BIN is None:
        return None
    try:
        result = subprocess.run(
            [GODOT_BIN, "--version"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.match(r"^(\d+)\.(\d+)(?:\.(\d+))?", result.stdout.strip())
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3) or 0))


def engine_at_least(major: int, minor: int) -> bool:
    """Whether the resolved engine is >= ``major.minor`` (False when unknown)."""
    version = engine_version()
    return version is not None and version[:2] >= (major, minor)


def _has_display() -> bool:
    """Whether a display server is available for play sessions.

    macOS always has a display (CoreGraphics). Linux needs ``$DISPLAY`` set
    (a real X11/Wayland session or an xvfb wrapper). A headless CI container
    has neither, so play-session tests skip there — they're dev-machine tests
    that need a running game window, not something ``--headless`` can provide.
    """
    import sys

    if sys.platform == "darwin":
        return True
    return bool(os.environ.get("DISPLAY"))


# A pytest marker for tests that need a display (play sessions, runtime
# inspection, input simulation, profiling, input recording). Skip in headless
# CI; run on a dev machine with a real Godot editor and display.
needs_display = pytest.mark.skipif(
    not _has_display(),
    reason="Play-session test — needs a display server (run on a dev machine, not headless CI)",
)


# Engine-side watchdog: Godot quits after this many main-loop iterations no matter
# what, so an orphaned headless run (parent pytest killed mid-smoke, where the
# subprocess timeout can never fire) self-terminates instead of leaking. Far above
# any legit smoke's frame budget (the heaviest quits itself after ~3 frames), and an
# idle/errored loop burns through it near-instantly, so normal runs are unaffected.
QUIT_AFTER_FRAMES = 1800


def e2e_bridge_url() -> str:
    """A fresh loopback bridge URL on an ephemeral, currently-free port (issue #444).

    Each e2e session binds its listener and editor to its own port so a
    concurrent job's (or an orphaned) editor can never connect to the wrong
    test's listener. The port is grabbed via an ephemeral bind and closed again;
    the listener rebinds it moments later, so on loopback the race window is
    negligible.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    return f"ws://127.0.0.1:{port}"


def run_godot(args: list[str], timeout: int = 120) -> subprocess.CompletedProcess[str]:
    """Run the Godot binary against the addon project and capture output.

    ``args`` are appended after ``--headless --quit-after <n> --path <godot project>``.
    """
    assert GODOT_BIN is not None, "run_godot called without a Godot binary"
    cmd = [
        GODOT_BIN,
        "--headless",
        "--quit-after",
        str(QUIT_AFTER_FRAMES),
        "--path",
        str(GODOT_PROJECT),
        *args,
    ]
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


async def wait_until(
    predicate: Callable[[], Awaitable[bool] | bool],
    *,
    timeout: float,
    interval: float = 0.25,
    sleep: Callable[[float], Awaitable[None]] | None = None,
    clock: Callable[[], float] | None = None,
) -> bool:
    """Poll ``predicate`` until it's true or ``timeout`` seconds elapse (issue #626).

    Returns ``True`` the moment the predicate holds, ``False`` when the budget is
    exhausted — callers ``assert`` with their own diagnostic message. Budgeting in
    **wall-clock seconds**, not a fixed iteration count, is the point: a slow or
    contended editor gets the whole budget regardless of machine speed, which is
    what the ``for _ in range(N): … asyncio.sleep()`` loops raced on.

    ``sleep`` and ``clock`` are injectable so unit tests are deterministic (a fake
    sleep that advances a fake clock). ``predicate`` may be sync
    (``lambda: bridge.connected``) or async.
    """
    doze = sleep or asyncio.sleep
    now = clock or time.monotonic
    deadline = now() + timeout
    while True:
        result = predicate()
        if inspect.isawaitable(result):
            result = await result
        if result:
            return True
        if now() >= deadline:
            return False
        await doze(interval)


async def serve_and_await_editor(
    bridge: object,
    attempts: int = 5,
    delay: float = 0.5,
    sleep: Callable[[float], Awaitable[None]] | None = None,
) -> bool:
    """Inverted-bridge e2e setup (#276): start the server's listener, then wait for the
    Godot addon (the client) to connect out to it. The editor is launched separately by
    the caller; the addon reconnects with backoff, so launch order doesn't matter.
    Returns whether the editor connected within the budget.

    Contention-aware (#444): the whole serve/connect setup is retried across
    ``attempts`` rounds with exponential backoff between rounds (capped at
    ``8 * delay``), so a cold/contended editor boot — or a listener port a
    concurrent job still holds (bind conflict) — fails into a retry instead of
    failing the run. Each round polls for the addon for up to 24 ticks of
    ``delay``; a round that times out releases the listener before the next one
    so the port can't leak. ``sleep`` is injectable for deterministic tests; with
    it, poll ticks do not sleep (only the between-round backoff does).
    """
    doze = sleep or asyncio.sleep
    for attempt in range(attempts):
        try:
            await bridge.serve()  # type: ignore[attr-defined]
        except OSError:
            # Bind conflict: another listener still holds the port. Back off and
            # retry the whole setup rather than failing the run (#444).
            if attempt < attempts - 1:
                await doze(min(8 * delay, delay * 2**attempt))
            continue
        for _ in range(24):
            if bridge.connected:  # type: ignore[attr-defined]
                return True
            if sleep is None:
                await doze(delay)
        # The addon never connected on this round: release the listener before
        # retrying so the port can't leak across rounds (#276 review).
        await bridge.close()  # type: ignore[attr-defined]
        if attempt < attempts - 1:
            await doze(min(8 * delay, delay * 2**attempt))
    # Timed out: callers raise before their `finally: bridge.close()`, so release the
    # listener here or its port leaks and breaks the rest of the suite (#276 review).
    await bridge.close()  # type: ignore[attr-defined]
    return False


async def wait_for_active_scene(
    bridge: Any,
    scene_path: str = "",
    *,
    timeout: float = ACTIVATION_TIMEOUT,
    interval: float = 0.25,
) -> dict[str, Any]:
    """Poll until ``scene_path`` is the active scene (any open scene when empty).

    Returns the last ``cmd_get_active_scene`` result on success. On timeout the
    AssertionError carries the observed state and the open-tab list, so a flake is
    diagnosable from CI output instead of a bare "did not become active" (#811).

    The budget is deliberately generous: the editor's async filesystem scan can
    delay activation on a contended runner, and a slow pass is cheaper than a
    false failure.
    """
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while True:
        response = await bridge.send("cmd_get_active_scene")
        last = dict(response.result or {}) if response.ok else {"error": response.error}
        if last.get("is_open") and (not scene_path or last.get("path") == scene_path):
            return last
        if time.monotonic() >= deadline:
            break
        await asyncio.sleep(interval)

    opened: list[str] = []
    try:
        tabs = await bridge.send("cmd_list_open_scenes")
        opened = [str(entry.get("path")) for entry in (tabs.result or {}).get("scenes", [])]
    except Exception:  # diagnostics only — never mask the activation failure
        pass
    raise AssertionError(
        f"scene {scene_path or '<any>'} did not become active within {timeout:g}s; "
        f"active={last}; open={opened}"
    )


def stop_editor(proc: subprocess.Popen[bytes], *, timeout: float = 10.0) -> None:
    """Terminate an editor process and guarantee it is reaped (#712).

    ``terminate`` → ``wait`` → ``kill`` → ``wait`` again, so a process that has to
    be killed cannot linger — holding the shared ``godot/`` project — into the next
    test and breaking its editor's boot/connect.
    """
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=timeout)


async def serve_and_launch_editor(
    bridge: object,
    launch: Callable[[], subprocess.Popen[bytes]],
    *,
    timeout: float = 60.0,
    poll: float = 0.5,
) -> subprocess.Popen[bytes]:
    """Bind the bridge listener, THEN launch the editor, THEN await the addon (#712).

    Ordering is the point. ``e2e_bridge_url()`` frees the ephemeral port as soon as
    it has chosen it; if the editor is launched first and the listener binds later,
    another process on a busy machine can take that port in the gap, ``serve()``
    then fails on a port it can never rebind, and the run reports "the addon never
    connected". Binding first claims the port before it can be stolen. Returns the
    editor process; the caller owns teardown via :func:`stop_editor`.
    """
    await bridge.serve()  # type: ignore[attr-defined]
    proc = launch()
    if not await wait_until(lambda: bridge.connected, timeout=timeout, interval=poll):  # type: ignore[attr-defined]
        stop_editor(proc)
        raise AssertionError("the addon never connected to the bridge")
    return proc


_SECTION = re.compile(r"^\[[^\]\"]+\]\s*$")
_KEY_LINE = re.compile(r"^[A-Za-z0-9_][^\s=\"]*=")


def _owned(section: str, line: str) -> bool:
    key, _, value = line.partition("=")
    return any(
        section == s and key.strip() == k and (v is None or value.strip() == v)
        for s, k, v in TEST_OWNED_SETTINGS
    )


def _strip_owned_settings(text: str) -> tuple[str, list[str]]:
    """``text`` without :data:`TEST_OWNED_SETTINGS` entries; also what went.

    Line-based on purpose: only the owned entries go (a multi-line value such as
    an input action's ``{...}`` goes with its key), and a section they leave
    empty goes with them, so every other byte of a developer's
    ``project.godot`` (comments, ordering, line endings) survives.
    """
    chunks: list[tuple[str, list[str]]] = [("", [])]  # (header line, body lines)
    for line in text.splitlines(keepends=True):
        if _SECTION.match(line):
            chunks.append((line, []))
        else:
            chunks[-1][1].append(line)

    removed: list[str] = []
    kept: list[tuple[str, list[str]]] = []
    for header, body in chunks:
        section = header.strip()[1:-1]
        out: list[str] = []
        dropping = False
        for line in body:
            if _KEY_LINE.match(line):
                dropping = bool(section) and _owned(section, line)
                if dropping:
                    removed.append(f"project.godot [{section}] {line.partition('=')[0].strip()}")
            elif not line.strip():
                dropping = False
            if not dropping:
                out.append(line)
        if header and len(out) != len(body) and not any(line.strip() for line in out):
            continue  # the tests' entries were all it held: the section goes too
        kept.append((header, out))
    if not removed:
        return text, []
    if kept[-1][0] != chunks[-1][0]:
        last = kept[-1][1]  # the last section went: drop the blank line that led into it
        if last and not last[-1].strip():
            last.pop()
    return "".join(header + "".join(body) for header, body in kept), removed


def _tracked(godot_dir: Path) -> set[Path]:
    """Files under ``godot_dir`` that git tracks (a local read, no network).

    Outside a git work tree nothing is tracked, so nothing can be lost to git.
    """
    try:
        result = subprocess.run(
            ["git", "-C", str(godot_dir), "ls-files", "-z"],
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return set()
    if result.returncode != 0:
        return set()
    names = result.stdout.decode("utf-8", "replace").split("\0")
    return {godot_dir / name for name in names if name}


def _remove_scratch(godot_dir: Path) -> list[str]:
    """Delete untracked :data:`SCRATCH_GLOBS` matches, tolerating concurrent removal."""
    tracked = _tracked(godot_dir)
    removed: list[str] = []
    dirs: set[Path] = set()
    for pattern in SCRATCH_GLOBS:
        for match in sorted(godot_dir.glob(pattern)):
            if match.is_dir():
                dirs.add(match)
                files = sorted(p for p in match.rglob("*") if not p.is_dir())
            else:
                files = [match]
            for path in files:
                if path in tracked:
                    continue
                # may vanish: an orphaned editor or a second session races this
                path.unlink(missing_ok=True)
                removed.append(path.relative_to(godot_dir).as_posix())
                dirs.update(p for p in path.parents if godot_dir in p.parents)
    for directory in sorted(dirs, key=lambda p: len(p.parts), reverse=True):
        try:
            directory.rmdir()  # only when empty: a developer's files keep it
        except OSError:
            pass
    return removed


def heal_project(godot_dir: Path) -> list[str]:
    """Remove the integration tests' leftovers from ``godot_dir``; return what went (#931).

    A live-editor test restores ``project.godot`` in ``finally``, which a killed run
    never reaches. This removes only the suites' own artifacts — the
    :data:`TEST_OWNED_SETTINGS` entries and untracked :data:`SCRATCH_GLOBS` files —
    never a developer's settings or files. Best-effort: a ``project.godot`` that is
    not valid UTF-8 (torn by a kill mid-save) is left alone with a warning.
    """
    removed: list[str] = []
    project = godot_dir / "project.godot"
    try:
        raw: bytes | None = project.read_bytes()
    except FileNotFoundError:
        raw = None
    if raw is not None:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            warnings.warn(
                f"{project.name} is not valid UTF-8 ({exc.reason} at byte {exc.start}); "
                "left untouched: restore it from git before opening the editor",
                UserWarning,
                stacklevel=2,
            )
        else:
            healed, stripped = _strip_owned_settings(text)
            if stripped:
                project.write_bytes(healed.encode("utf-8"))
                removed.extend(stripped)
    removed.extend(_remove_scratch(godot_dir))
    return removed


def _restore_project(project: Path, snapshot: bytes | None) -> None:
    if snapshot is None:
        project.unlink(missing_ok=True)  # created mid-session: not ours to keep
        return
    try:
        current: bytes | None = project.read_bytes()
    except FileNotFoundError:
        current = None
    if current != snapshot:
        project.write_bytes(snapshot)


def project_session(godot_dir: Path) -> Generator[list[str], None, None]:
    """Heal ``godot_dir`` at start, then restore ``project.godot`` at end (#931).

    The body of the integration suite's session fixture, kept here so its
    teardown is unit-testable. Yields what the start-of-session heal removed; the
    snapshot is taken after the heal, so it never holds a test's settings. At
    teardown, scratch removal and the byte-for-byte restore run independently,
    so one failing never skips the other. A teardown failure raises only when
    the session ended cleanly; otherwise it is a warning, so it never shadows
    the session's own error.
    """
    removed = heal_project(godot_dir)
    project = godot_dir / "project.godot"
    snapshot = project.read_bytes() if project.is_file() else None
    ended_cleanly = False
    try:
        yield removed
        ended_cleanly = True
    finally:
        errors: list[Exception] = []
        steps: tuple[Callable[[], object], ...] = (
            lambda: _remove_scratch(godot_dir),
            lambda: _restore_project(project, snapshot),
        )
        for step in steps:
            try:
                step()
            except Exception as exc:  # each step is independent of the other
                errors.append(exc)
        if errors and ended_cleanly:
            raise errors[0]
        for error in errors:
            warnings.warn(f"godot/ teardown failed: {error!r}", UserWarning, stacklevel=2)
