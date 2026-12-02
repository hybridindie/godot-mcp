# The Linux runner pool

The `hybridindie-godot-mcp-linux` runner is an **ARC scale set defined in the
brix repo**:

- `apps/actions-runner-controller/scale-sets/godot-mcp-linux.yaml` (merged with
  `_common.yaml`; max 4 runners)
- `apps/actions-runner-controller/uv-cache.yaml` — the shared `ci-uv-cache` PVC

There is no godot-mcp-owned manifest for this pool. The earlier summerwind
`RunnerDeployment` and its private cache PVC were retired when the live pool
moved to ARC.

## Cache

The Linux pools share `ci-uv-cache` (NFS RWX), mounted at `/opt/uv-cache`. That
is the first path `.github/actions/setup-uv` probes, so `UV_CACHE_DIR` points
into it and `uv sync` does not re-download on every ephemeral runner.

The Godot pool keeps its own PVC: see `k8s-runner-godot.yml`.

## Image

`ghcr.io/hybridindie/godot-mcp-runner-linux:ubuntu-24.04` — the evergreen tag
`runner-image.yml` republishes on every build; the brix values pin the
currently deployed sha (today `18922a6`) so a node cannot reuse a cached older
image. Built FROM the upstream actions-runner image: ARC scale sets exec
`/home/runner/run.sh`, and the summerwind base only ships `/runner/run.sh` (its
pods exit immediately).
