"""Contract test: the e2e concurrency group is per-ref (issue #899, story #936).

``e2e.yml`` used one repo-wide group (``e2e``) with ``cancel-in-progress: true``,
so each new PR's live-editor run cancelled every other PR's run. The ARC scale
set behind the self-hosted runner has max 1 runner, so GitHub already serializes
those jobs; the group only needs to supersede a PR's own older run.

A per-ref group makes that real. These assertions keep a later edit from
widening it again (which would cancel other PRs) or moving the jobs off the
max-1 label (which would let them contend, the #444 flake source).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
E2E = REPO_ROOT / ".github" / "workflows" / "e2e.yml"
RUNNER_INFRA = REPO_ROOT / "infra" / "k8s-runner-godot.yml"
LIVE_EDITOR_LABEL = "hybridindie-godot-mcp-godot"


def _workflow() -> dict[str, Any]:
    return cast("dict[str, Any]", yaml.safe_load(E2E.read_text(encoding="utf-8")))


def test_concurrency_group_is_per_ref() -> None:
    """A new PR's run must not cancel another PR's run (#899)."""
    concurrency = _workflow()["concurrency"]
    assert concurrency["group"] == "e2e-${{ github.ref }}", (
        "the e2e concurrency group must be per-ref, or one PR's run cancels another's"
    )
    assert concurrency["cancel-in-progress"] is True


def test_live_editor_jobs_stay_on_the_max_one_runner() -> None:
    """Per-ref groups are safe only while the scale set runs one job at a time."""
    jobs = _workflow()["jobs"]
    assert jobs, "e2e.yml defines no jobs"
    wrong = {
        name: job.get("runs-on")
        for name, job in jobs.items()
        if job.get("runs-on") != LIVE_EDITOR_LABEL
    }
    assert not wrong, f"live-editor jobs must run on {LIVE_EDITOR_LABEL}: {wrong}"
    infra = RUNNER_INFRA.read_text(encoding="utf-8")
    # "max 1" is a comment, not a field: the real maxRunners lives in the brix
    # repo (scale-sets/godot-mcp-godot.yaml), so this catches doc drift only — it
    # does not enforce the cap itself.
    assert "max 1" in infra and "scale-sets/godot-mcp-godot.yaml" in infra, (
        "infra/k8s-runner-godot.yml must keep documenting the max-1 brix scale set; "
        "raising it reintroduces #444's contention"
    )
