"""The runner images, the uv pin and the workflows stay in lockstep (#750/#752).

`setup-uv` installs a pinned uv and points its cache at the runner's persistent
mount. The runner images bake that same version so CI jobs do not download it
on every ephemeral run, and `runner-image.yml` builds both images. A bump in one
place without the others reintroduces the stall this replaces.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
ACTION = REPO_ROOT / ".github" / "actions" / "setup-uv" / "action.yml"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "runner-image.yml"
DOCKERFILES = {
    "godot": REPO_ROOT / "infra" / "runner.Dockerfile",
    "linux": REPO_ROOT / "infra" / "runner-linux.Dockerfile",
}
LINUX_MANIFEST = REPO_ROOT / "infra" / "k8s-runner-linux.md"


def _pinned_uv() -> str:
    data = yaml.safe_load(ACTION.read_text(encoding="utf-8"))
    return str(data["inputs"]["version"]["default"])


def test_every_runner_image_bakes_the_pinned_uv() -> None:
    version = _pinned_uv()
    for path in DOCKERFILES.values():
        match = re.search(r"ARG UV_VERSION=([0-9.]+)", path.read_text(encoding="utf-8"))
        assert match, f"{path.name} must declare ARG UV_VERSION"
        assert match.group(1) == version, (
            f"{path.name} bakes uv {match.group(1)} but setup-uv pins {version}"
        )


def test_setup_uv_uses_a_persistent_cache_mount() -> None:
    text = ACTION.read_text(encoding="utf-8")
    assert "/opt/uv-cache" in text and "/runner/_work/_cache" in text
    assert "UV_CACHE_DIR=" in text and "GITHUB_ENV" in text, (
        "setup-uv must export UV_CACHE_DIR for subsequent steps"
    )


def test_runner_image_workflow_builds_both_images() -> None:
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    files = {str(item["file"]) for item in data["jobs"]["build"]["strategy"]["matrix"]["include"]}
    assert files == {f"infra/{path.name}" for path in DOCKERFILES.values()}


def test_linux_image_uses_the_arc_runner_base() -> None:
    """ARC scale sets exec /home/runner/run.sh; the summerwind base only ships
    /runner/run.sh, so a summerwind-based image exits immediately in the pool."""
    text = DOCKERFILES["linux"].read_text(encoding="utf-8")
    assert "FROM ghcr.io/actions/actions-runner:" in text
    assert "summerwind/actions-runner" not in text


def test_linux_manifest_documents_the_brix_scale_set_and_shared_cache() -> None:
    text = LINUX_MANIFEST.read_text(encoding="utf-8")
    # The evergreen tag is the durable contract: runner-image.yml republishes it
    # on every build. The deployed sha may change, so it stays prose-only.
    assert "ghcr.io/hybridindie/godot-mcp-runner-linux:ubuntu-24.04" in text
    assert "brix" in text, "the scale set itself lives in the brix repo"
    assert "ci-uv-cache" in text, "the shared uv cache is owned by brix"
