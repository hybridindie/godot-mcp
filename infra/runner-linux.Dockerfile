# syntax=docker/dockerfile:1
#
# Generic Linux CI runner image for the `[self-hosted, linux, hybridindie]`
# pool (the ci workflow's lint/types/tests/floor jobs): the upstream ARC
# actions-runner image plus the pinned uv binary baked in. The Python toolchain
# and the project dependencies stay in the NFS cache mount
# (/runner/_work/_cache), so they download once, not on every ephemeral run.
#
# It MUST be the upstream ghcr.io/actions/actions-runner image: the live pool is
# an ARC scale set, which execs /home/runner/run.sh. The summerwind base only
# ships /runner/run.sh and its pods exit immediately (found while rolling the
# cluster).
#
# Keep UV_VERSION in lockstep with .github/actions/setup-uv (pinned action
# default); tests/contract/test_runner_image.py enforces it.
#
# Build via .github/workflows/runner-image.yml (matrix), or locally:
#   docker build -f infra/runner-linux.Dockerfile -t ghcr.io/hybridindie/godot-mcp-runner-linux:ubuntu-24.04 .
FROM ghcr.io/actions/actions-runner:2.338.2

USER root
ENV DEBIAN_FRONTEND=noninteractive

ARG UV_VERSION=0.11.29
ARG UV_TARGET=x86_64-unknown-linux-gnu

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && rm -rf /var/lib/apt/lists/* \
    && curl -fsSL -o "/tmp/uv-${UV_TARGET}.tar.gz" \
        "https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/uv-${UV_TARGET}.tar.gz" \
    && curl -fsSL -o "/tmp/uv-${UV_TARGET}.tar.gz.sha256" \
        "https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/uv-${UV_TARGET}.tar.gz.sha256" \
    && (cd /tmp && sha256sum -c "uv-${UV_TARGET}.tar.gz.sha256") \
    && tar -xzf "/tmp/uv-${UV_TARGET}.tar.gz" -C /tmp \
    && install -m 0755 "/tmp/uv-${UV_TARGET}/uv" /usr/local/bin/uv \
    && rm -rf "/tmp/uv-${UV_TARGET}.tar.gz" "/tmp/uv-${UV_TARGET}.tar.gz.sha256" "/tmp/uv-${UV_TARGET}" \
    && uv --version | grep -q " ${UV_VERSION}"

USER runner
