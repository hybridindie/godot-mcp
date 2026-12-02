"""Contract tests pinning the e2e contention fix (issue #444).

The e2e suites run on a single self-hosted runner whose jobs can overlap across
PRs (each PR gets its own ``concurrency`` group, but different PRs don't gate
each other). Three properties keep concurrent runs from interfering:

1. No e2e file hard-codes the bridge port — every listener/editor pair gets an
   ephemeral port from :func:`tests.integration._godot.e2e_bridge_url`, so a
   stale/orphaned editor from another job can never answer the wrong test.
2. The e2e workflow keeps at most one in-flight run per ref, and the
   self-hosted runner label is a max-1 scale set, so live-editor jobs queue one
   at a time across PRs instead of contending (issues #444, #899).
3. The bridge-connect wait retries the *whole* editor-boot path with bounded
   backoff instead of one fixed-deadline poll loop that a cold, contended
   editor can miss.
"""

from __future__ import annotations

import re
import socket
from pathlib import Path

import yaml

from tests.integration._godot import e2e_bridge_url, serve_and_await_editor

# The async tests in this module; pytest-asyncio's auto mode (pyproject) runs
# them without a global mark, so sync tests aren't mis-marked.

_REPO_ROOT = Path(__file__).resolve().parents[2]
_E2E_DIR = _REPO_ROOT / "tests" / "integration"

# The fixed test port the suites used before #444; hard-coding any port in an
# e2e file reintroduces cross-job contention (issue #444).
_LEGACY_PORT = re.compile(r"BRIDGE_URL\s*=\s*[\"']ws://127\.0\.0\.1:\d+[\"']")


def _e2e_files() -> list[Path]:
    return sorted(_E2E_DIR.glob("test_*_e2e.py"))


def test_no_e2e_file_hardcodes_a_bridge_port() -> None:
    offenders = [
        path.name for path in _e2e_files() if _LEGACY_PORT.search(path.read_text(encoding="utf-8"))
    ]
    assert offenders == [], (
        "e2e files must derive their bridge URL from tests.integration._godot."
        "e2e_bridge_url() (per-process ephemeral port, issue #444); "
        f"hard-coded: {offenders}"
    )


def test_e2e_workflow_serializes_live_editor_runs() -> None:
    workflow = yaml.safe_load(
        (_REPO_ROOT / ".github" / "workflows" / "e2e.yml").read_text(encoding="utf-8")
    )
    concurrency = workflow["concurrency"]
    # Per-ref (#899): a new push supersedes this PR's own older run, while the
    # max-1 self-hosted label queues live-editor jobs across PRs. A repo-wide
    # group here would cancel another PR's run, the #899 defect.
    assert "github.ref" in concurrency["group"], concurrency
    assert concurrency["cancel-in-progress"] is True


def test_editor_contract_list_has_one_source() -> None:
    """The editor-dependent contract list lives once in ``env.E2E_CONTRACTS`` and
    is expanded by both editor lanes — two hand-maintained copies are how the
    advisory 4.8 lane silently loses coverage (#938)."""
    workflow = yaml.safe_load(
        (_REPO_ROOT / ".github" / "workflows" / "e2e.yml").read_text(encoding="utf-8")
    )
    contracts = workflow["env"]["E2E_CONTRACTS"]
    assert "tests/contract/test_input_map_undo.py" in contracts
    runs = [
        str(step.get("run", ""))
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
    ]
    editor_runs = [run for run in runs if "uv run pytest -q -p no:cacheprovider" in run]
    assert len(editor_runs) == 2, "expected the two editor lanes"
    # A job-level `env:` shadows the workflow-level value, so either lane could
    # silently run a narrowed contract list while the top-level check stays green.
    for job in workflow["jobs"].values():
        assert "E2E_CONTRACTS" not in (job.get("env") or {}), (
            "E2E_CONTRACTS must stay workflow-level; a job-level override "
            "silently narrows the affected lane's contract coverage"
        )
    for run in editor_runs:
        assert "$E2E_CONTRACTS" in run
        assert "tests/contract/test_input_map_undo.py" not in run, (
            "the contract list must not be duplicated in the step"
        )


def test_e2e_bridge_url_is_loopback_ephemeral_and_free() -> None:
    # The OS may hand the same ephemeral port to two sequential probes (it reuses
    # the ephemeral range freely once closed), so *uniqueness across calls* is not
    # the contract — what matters: loopback form, never the legacy fixed ports the
    # suites shared before #444, and the port is free to bind right now.
    url = e2e_bridge_url()
    assert url.startswith("ws://127.0.0.1:")
    port = int(url.removeprefix("ws://127.0.0.1:"))
    assert 1 <= port <= 65535
    assert port not in (9097, 9098)  # the fixed ports behind the #444 collisions
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", port))  # free at allocation time: a listener can take it


def test_e2e_workflow_provides_a_display() -> None:
    """#672: the play-session e2e is gated on $DISPLAY and silently skips without
    one. The workflow must run the suites under a virtual display (xvfb) and fail
    loudly if the runner lacks it — never fall back to a silent skip."""
    workflow = yaml.safe_load(
        (_REPO_ROOT / ".github" / "workflows" / "e2e.yml").read_text(encoding="utf-8")
    )
    steps = [s for job in workflow["jobs"].values() for s in job.get("steps", [])]
    runs = "\n".join(str(s.get("run", "")) for s in steps)
    assert "xvfb-run" in runs, "play-session e2e must run under a virtual display (#672)"
    assert "command -v xvfb-run" in runs and "exit 1" in runs, (
        "the workflow must fail loudly when xvfb is missing, not skip silently"
    )


async def test_serve_and_await_editor_retries_serve_on_bind_conflict() -> None:
    # Another process holds the port (a concurrent job's listener): the wait must
    # retry the whole serve/connect path with backoff, not die on the first
    # bind conflict.
    class _FlakyBridge:
        def __init__(self) -> None:
            self.serve_calls = 0
            self.connected = False

        async def serve(self) -> None:
            self.serve_calls += 1
            if self.serve_calls == 1:
                raise OSError("address already in use")
            self.connected = True

        async def close(self) -> None:
            self.connected = False

    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    flaky = _FlakyBridge()
    connected = await serve_and_await_editor(
        flaky,
        attempts=5,
        delay=0.25,
        sleep=fake_sleep,
    )
    assert connected is True
    assert flaky.serve_calls == 2  # one conflict, then success
    # Backoff is bounded and grows from the base delay (no bare fixed waits).
    assert sleeps == [0.25]


async def test_serve_and_await_editor_gives_up_bounded_and_releases_listener() -> None:
    class _NeverBridge:
        def __init__(self) -> None:
            self.connected = False
            self.closed = False

        async def serve(self) -> None:
            return None

        async def close(self) -> None:
            self.closed = True

    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    never = _NeverBridge()
    connected = await serve_and_await_editor(
        never,
        attempts=4,
        delay=0.5,
        sleep=fake_sleep,
    )
    assert connected is False
    assert never.closed is True  # listener released so the port can't leak
    # Exponential backoff between rounds, capped by 8*delay: 0.5, 1.0, 2.0 —
    # the last round has no trailing sleep.
    assert sleeps == [0.5, 1.0, 2.0]
