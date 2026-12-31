"""VCS snapshot backstop (#760).

Git snapshots for changes outside the UndoRedo stack (file writes, settings,
over-threshold batches). Snapshots are commits on a private
``refs/godot-mcp/snapshots/*`` ref built through a temporary index, so the
user's HEAD, branch, index and working tree are untouched by *snapshotting*.
Restore overwrites the snapshot's files in the worktree (extra files created
afterwards are left in place and reported).

Both directions enforce the strict project filesystem policy
(:mod:`mcp_server.fs_policy`): symlinks and Windows junctions anywhere in the
project tree (internal, external, broken or cyclic) and hardlinked regular files
are rejected before staging or writing, and restore validates every snapshot
target and existing path component (including for ``dry_run``).
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import tempfile
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from fastmcp import FastMCP

from mcp_server.bridge import Bridge
from mcp_server.categories import CORE_TAG
from mcp_server.config import ServerConfig
from mcp_server.fs_policy import (
    FsPolicyError,
    collect_project_files_strict,
    validate_existing_target,
)
from mcp_server.models.envelope import ErrorCode
from mcp_server.models.vcs import VcsRestoreResult, VcsSnapshotResult
from mcp_server.runtime import resolve_project_dir
from mcp_server.safety import (
    DESTRUCTIVE,
    MUTATING,
    PreconditionError,
    enforce_preconditions,
    require_confirmation,
)

_MAX_SNAPSHOTS = 50
_GIT_TIMEOUT = 30.0
_GIT_MIN_VERSION = (2, 31)
_git_version_checked = False
_filter_overrides_cache: ContextVar[dict[Path, tuple[tuple[str, str], ...]] | None] = ContextVar(
    "godot_mcp_git_filter_overrides", default=None
)


@asynccontextmanager
async def _git_cache_scope() -> AsyncIterator[None]:
    """Cache the filter-driver config lookup for one VCS tool operation."""
    token = _filter_overrides_cache.set({})
    try:
        yield
    finally:
        _filter_overrides_cache.reset(token)


def _git_version_supported(version_output: str) -> bool:
    """True when `git --version` reports at least 2.31 (env-config floor)."""
    match = re.search(r"(\d+)\.(\d+)", version_output)
    if match is None:
        return False
    return (int(match.group(1)), int(match.group(2))) >= _GIT_MIN_VERSION


async def _ensure_git_version() -> None:
    """Fail loudly on git < 2.31, where GIT_CONFIG_COUNT overrides are ignored."""
    global _git_version_checked
    if _git_version_checked:
        return
    proc = await asyncio.create_subprocess_exec(
        "git", "--version", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=5.0)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise PreconditionError(
            "git --version timed out; git >= 2.31 is required for secure filter neutralization.",
            required="git",
        ) from None
    if proc.returncode != 0 or not _git_version_supported(out.decode(errors="replace")):
        raise PreconditionError(
            "git >= 2.31 is required for secure filter neutralization (VCS snapshots).",
            required="git",
        )
    _git_version_checked = True


class _GitError(PreconditionError):
    pass


async def _run_git(
    project: Path,
    args: tuple[str, ...],
    *,
    env: dict[str, str] | None = None,
    config: tuple[tuple[str, str], ...] = (),
) -> tuple[int, str, str]:
    if shutil.which("git") is None:
        raise PreconditionError(
            "git is not installed; the VCS backstop needs git on PATH.",
            required="git",
        )
    await _ensure_git_version()
    # Do not execute repository-controlled git hooks/fsmonitor/attributes, and
    # do not let inherited Git environment variables redirect the repository or
    # inject config.
    git_env = os.environ.copy() if env is None else dict(env)
    for key in (
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_COMMON_DIR",
        "GIT_CONFIG_SYSTEM",
        "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_COUNT",
    ):
        git_env.pop(key, None)
    for key in list(git_env):
        if key.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")):
            git_env.pop(key, None)
    git_env["GIT_CONFIG_NOSYSTEM"] = "1"
    git_env["GIT_CONFIG_GLOBAL"] = os.devnull
    git_env["GIT_TERMINAL_PROMPT"] = "0"
    git_env["GIT_ATTR_NOSYSTEM"] = "1"
    if config:
        git_env["GIT_CONFIG_COUNT"] = str(len(config))
        for index, (key, value) in enumerate(config):
            git_env[f"GIT_CONFIG_KEY_{index}"] = key
            git_env[f"GIT_CONFIG_VALUE_{index}"] = value
    proc = await asyncio.create_subprocess_exec(
        "git",
        "-C",
        str(project),
        "-c",
        "core.fsmonitor=false",
        "-c",
        f"core.hooksPath={os.devnull}",
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=git_env,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=_GIT_TIMEOUT)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise PreconditionError(
            f"git {' '.join(args[:2])} timed out after {_GIT_TIMEOUT:g}s.",
            required="git",
        ) from None
    code = proc.returncode if proc.returncode is not None else 1
    return code, out.decode(errors="replace"), err.decode(errors="replace")


async def _filter_overrides(
    project: Path, env: dict[str, str] | None = None
) -> tuple[tuple[str, str], ...]:
    """Neutralise every repository-configured filter driver (clean/smudge/process).

    ``git add``, ``write-tree``, and ``git checkout-index`` execute ``filter.*``
    commands named by the project's ``.gitattributes``. Reading the config is
    side-effect free; overrides are passed through Git's env-config protocol so
    filter subsection names containing ``=`` cannot split the ``-c`` key.
    """
    code, out, _ = await _run_git(
        project,
        ("config", "--includes", "--name-only", "--get-regexp", r"^filter\."),
        env=env,
    )
    if code != 0:
        return ()
    names: set[str] = set()
    for line in out.splitlines():
        key = line.strip()
        if not key.startswith("filter."):
            continue
        name, sep, variable = key[len("filter.") :].rpartition(".")
        if sep and name and variable in {"clean", "smudge", "process", "required"}:
            names.add(name)
    overrides: list[tuple[str, str]] = []
    for name in sorted(names):
        for variable in ("clean", "smudge", "process"):
            overrides.append((f"filter.{name}.{variable}", ""))
        overrides.append((f"filter.{name}.required", "false"))
    return tuple(overrides)


async def _git(
    project: Path, *args: str, env: dict[str, str] | None = None
) -> tuple[int, str, str]:
    # Neutralise filters on every command: git can invoke them on add,
    # write-tree, and checkout-index alike. The config lookup is cached for the
    # duration of one tool operation (so each command still gets the overrides,
    # without spawning `git config` per command).
    cache = _filter_overrides_cache.get()
    if cache is None:
        overrides = await _filter_overrides(project, env)
    else:
        key = project.resolve()
        if key not in cache:
            cache[key] = await _filter_overrides(project, env)
        overrides = cache[key]
    return await _run_git(project, args, env=env, config=overrides)


async def _repo_root(project: str) -> Path:
    root = Path(project).expanduser().resolve()
    if not root.is_dir():
        raise PreconditionError(
            f"Project directory '{project}' does not exist.", required="project_dir"
        )
    git_marker = root / ".git"
    try:
        marker_is_link = git_marker.is_symlink() or (
            hasattr(git_marker, "is_junction") and git_marker.is_junction()
        )
    except OSError as exc:
        raise PreconditionError(
            f"Cannot inspect '{git_marker}': {exc}", required="git_repo"
        ) from None
    if git_marker.exists() or git_marker.is_symlink():
        if marker_is_link or not git_marker.is_dir():
            raise PreconditionError(
                "The project's .git entry must be a real directory inside the project "
                "(symlinked .git and gitdir pointer files are not allowed).",
                required="git_repo",
            )
        try:
            for child in git_marker.iterdir():
                if child.is_symlink() or (hasattr(child, "is_junction") and child.is_junction()):
                    raise PreconditionError(
                        f"Refusing git metadata link '{child.name}' in .git.",
                        required="git_repo",
                    )
        except OSError as exc:
            raise PreconditionError(
                f"Cannot inspect git metadata: {exc}", required="git_repo"
            ) from None
    rc, out, err = await _git(root, "rev-parse", "--show-toplevel")
    if rc != 0:
        raise PreconditionError(
            f"'{root}' is not a git repository; run git init first.",
            required="git_repo",
        )
    top = Path(out.strip()).resolve()
    if top != root:
        raise PreconditionError(
            f"The git repository root is '{top}', not the project root '{root}'. "
            "Snapshots require the project to be the repository root.",
            required="git_repo_root",
        )
    return root


async def _current_files(root: Path) -> set[str]:
    rc, out, err = await _git(root, "ls-files", "-z", "-co", "--exclude-standard")
    if rc != 0:
        raise _GitError(f"git ls-files failed: {err.strip()}", required="git")
    return {p for p in out.split("\0") if p}


async def _tree_files(root: Path, commit: str) -> set[str]:
    rc, out, err = await _git(root, "ls-tree", "-r", "-z", commit)
    if rc != 0:
        raise _GitError(f"git ls-tree failed: {err.strip()}", required="git")
    files: set[str] = set()
    for record in out.split("\0"):
        if not record:
            continue
        meta, sep, path = record.partition("\t")
        if not sep:
            raise _GitError("git ls-tree returned an unexpected record.", required="git")
        mode = meta.split(" ", 1)[0]
        if mode == "120000":
            raise PreconditionError(
                f"Refusing snapshot tree entry '{path}': symbolic links are not allowed.",
                required="fs_policy",
            )
        if mode == "160000":
            raise PreconditionError(
                f"Refusing snapshot tree entry '{path}': submodules are not allowed.",
                required="fs_policy",
            )
        files.add(path)
    return files


def _policy_error(exc: FsPolicyError) -> PreconditionError:
    return PreconditionError(str(exc), required="fs_policy")


async def _validate_project_tree(root: Path) -> set[str]:
    """Validate every project entry before Git staging (issues #1054/#1055/#1058)."""
    try:
        return await asyncio.to_thread(collect_project_files_strict, root)
    except FsPolicyError as exc:
        raise _policy_error(exc) from None


async def _validate_restore_targets(root: Path, files: set[str]) -> None:
    """Validate every snapshot target and existing component before any write."""

    def _check() -> None:
        for rel_path in sorted(files):
            validate_existing_target(root, rel_path, require_file=True)

    try:
        await asyncio.to_thread(_check)
    except FsPolicyError as exc:
        raise _policy_error(exc) from None


async def _make_snapshot(root: Path, label: str, validated: set[str]) -> tuple[str, set[str]]:
    fd, index_path = tempfile.mkstemp(prefix="godot-mcp-index-")
    os.close(fd)
    os.unlink(index_path)
    env = os.environ.copy()
    env["GIT_INDEX_FILE"] = index_path
    try:
        # With an empty temporary index, this is Git's exact view of the files it
        # would stage (tracked+untracked minus ignored) without writing anything.
        rc, out, err = await _git(root, "ls-files", "-z", "-o", "--exclude-standard", env=env)
        if rc != 0:
            raise _GitError(f"git ls-files failed: {err.strip()}", required="git")
        expected = {p for p in out.split("\0") if p}
        unexpected = expected - validated
        if unexpected:
            raise PreconditionError(
                "Refusing snapshot: Git candidate tree does not match the validated "
                f"project files ({len(unexpected)} unexpected path(s)): "
                f"{', '.join(sorted(unexpected)[:5])}.",
                required="fs_policy",
            )
        rc, _, err = await _git(root, "add", "-A", "--", ".", env=env)
        if rc != 0:
            raise _GitError(f"git add failed: {err.strip()}", required="git")
        rc, staged_out, err = await _git(root, "ls-files", "-z", "--cached", env=env)
        if rc != 0:
            raise _GitError(f"git ls-files failed: {err.strip()}", required="git")
        staged = {p for p in staged_out.split("\0") if p}
        if staged != expected:
            extra_all = sorted(staged - expected)
            missing_all = sorted(expected - staged)
            raise PreconditionError(
                "Refusing snapshot: staged tree does not match the validated project "
                f"files (extra={len(extra_all)}: {', '.join(extra_all[:5])}; "
                f"missing={len(missing_all)}: {', '.join(missing_all[:5])}).",
                required="fs_policy",
            )
        rc, mode_out, err = await _git(root, "ls-files", "-s", "-z", env=env)
        if rc != 0:
            raise _GitError(f"git ls-files failed: {err.strip()}", required="git")
        for record in mode_out.split("\0"):
            if record.startswith("120000 "):
                path = record.split("\t", 1)[-1]
                raise PreconditionError(
                    f"Refusing snapshot: staged entry '{path}' is a symbolic link.",
                    required="fs_policy",
                )
        rc, tree, err = await _git(root, "write-tree", env=env)
        if rc != 0:
            raise _GitError(f"git write-tree failed: {err.strip()}", required="git")
        message = f"godot-mcp snapshot {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}"
        if label:
            message += f": {label}"
        rc, commit, err = await _git(
            root,
            "-c",
            "user.name=godot-mcp",
            "-c",
            "user.email=godot-mcp@localhost",
            "commit-tree",
            tree.strip(),
            "-m",
            message,
            env=env,
        )
        if rc != 0:
            raise _GitError(f"git commit-tree failed: {err.strip()}", required="git")
        tree_files = await _tree_files(root, commit.strip())
        if tree_files != staged:
            raise PreconditionError(
                "Refusing snapshot: committed tree does not match the validated "
                f"candidate set (tree has {len(tree_files)}, staged {len(staged)}).",
                required="fs_policy",
            )
        return commit.strip(), tree_files
    finally:
        try:
            os.unlink(index_path)
        except FileNotFoundError:
            pass


def _snapshot_error(snapshot_id: str) -> PreconditionError:
    return PreconditionError(
        f"No snapshot '{snapshot_id}'. Create one with godot_vcs_snapshot.",
        required="snapshot_id",
        error=ErrorCode.RESOURCE_NOT_FOUND,
    )


def register_vcs(mcp: FastMCP, bridge: Bridge, config: ServerConfig) -> None:
    """Register vcs_snapshot / vcs_restore (core)."""
    store: dict[str, dict[str, Any]] = {}
    counter = 0

    async def _project() -> Path:
        return await _repo_root(await resolve_project_dir(bridge, config))

    @mcp.tool(meta={**MUTATING, "executes_code": "true"}, tags={CORE_TAG})
    @enforce_preconditions
    async def vcs_snapshot(label: str = "", dry_run: bool = False) -> VcsSnapshotResult:
        """Snapshot the project's tracked and untracked files on a private git ref.

        The backstop for changes outside the UndoRedo stack (file writes, settings,
        over-threshold batches). Does not touch HEAD, the branch, the index or the
        working tree. Returns an id for godot_vcs_restore. The project must be the
        root of a git repository. ``dry_run`` reports the file count without
        creating a ref.
        """
        async with _git_cache_scope():
            nonlocal counter
            root = await _project()
            if not counter:
                rc, out, _ = await _git(
                    root, "for-each-ref", "--format=%(refname)", "refs/godot-mcp/snapshots"
                )
                if rc == 0:
                    ids = [
                        int(r.rsplit("/v", 1)[-1])
                        for r in out.splitlines()
                        if r.rsplit("/v", 1)[-1].isdigit()
                    ]
                    counter = max(ids, default=0)
            validated = await _validate_project_tree(root)
            if dry_run:
                files = await _current_files(root)
                return VcsSnapshotResult(
                    label=label or None,
                    files_snapshotted=len(files),
                    dry_run=True,
                )
            commit, files = await _make_snapshot(root, label, validated)
            counter += 1
            snapshot_id = f"v{counter}"
            ref = f"refs/godot-mcp/snapshots/{snapshot_id}"
            rc, _, err = await _git(root, "update-ref", ref, commit)
            if rc != 0:
                raise _GitError(f"git update-ref failed: {err.strip()}", required="git")
            store[snapshot_id] = {
                "label": label or None,
                "ref": ref,
                "commit": commit,
                "files": files,
                "created_at": time.time(),
            }
            while len(store) > _MAX_SNAPSHOTS:
                old_id = next(iter(store))
                old = store.pop(old_id)
                await _git(root, "update-ref", "-d", str(old["ref"]))
            return VcsSnapshotResult(
                snapshot_id=snapshot_id,
                label=label or None,
                ref=ref,
                commit=commit,
                files_snapshotted=len(files),
            )

    @mcp.tool(meta={**DESTRUCTIVE, "executes_code": "true"}, tags={CORE_TAG})
    @enforce_preconditions
    async def vcs_restore(
        snapshot_id: str, confirm: bool = False, dry_run: bool = False
    ) -> VcsRestoreResult:
        """Restore a VCS snapshot's files into the project (destructive).

        Overwrites the snapshot's files in the working tree via a temporary index;
        HEAD, the branch and the real index are untouched. Files created after the
        snapshot are left in place and counted in ``extra_files``. Requires
        ``confirm=True``. ``dry_run`` previews the file counts.
        """
        async with _git_cache_scope():
            root = await _project()
            entry = store.get(snapshot_id)
            if entry is None:
                if not re.fullmatch(r"v[0-9]+", snapshot_id):
                    raise _snapshot_error(snapshot_id)
                ref = f"refs/godot-mcp/snapshots/{snapshot_id}"
                rc, out, _ = await _git(root, "rev-parse", "--verify", ref)
                if rc != 0:
                    raise _snapshot_error(snapshot_id)
                commit = out.strip()
                entry = {
                    "label": None,
                    "ref": ref,
                    "commit": commit,
                    "files": await _tree_files(root, commit),
                    "created_at": None,
                }
            await _validate_restore_targets(root, set(entry["files"]))
            current = await _current_files(root)
            # Re-validate after the listing step: another process can swap a
            # directory to a junction in the validation window (#1071).
            await _validate_restore_targets(root, set(entry["files"]))
            extra = current - set(entry["files"])
            if dry_run:
                return VcsRestoreResult(
                    snapshot_id=snapshot_id,
                    label=entry["label"],
                    files_restored=len(entry["files"]),
                    extra_files=len(extra),
                    dry_run=True,
                )
            require_confirmation(confirm, "vcs_restore")
            fd, index_path = tempfile.mkstemp(prefix="godot-mcp-restore-")
            os.close(fd)
            os.unlink(index_path)
            env = os.environ.copy()
            env["GIT_INDEX_FILE"] = index_path
            try:
                rc, _, err = await _git(root, "read-tree", str(entry["commit"]), env=env)
                if rc != 0:
                    raise _GitError(f"git read-tree failed: {err.strip()}", required="git")
                await _validate_restore_targets(root, set(entry["files"]))
                try:
                    rc, _, err = await _git(root, "checkout-index", "-a", "-f", env=env)
                except PreconditionError as exc:
                    raise PreconditionError(
                        "git checkout-index failed after writing began; the working tree may "
                        f"be partially modified: {exc}",
                        required="git",
                    ) from None
                if rc != 0:
                    raise _GitError(
                        "git checkout-index failed after writing began; the working tree may "
                        f"be partially modified: {err.strip()}",
                        required="git",
                    )
            finally:
                try:
                    os.unlink(index_path)
                except FileNotFoundError:
                    pass
            return VcsRestoreResult(
                snapshot_id=snapshot_id,
                label=entry["label"],
                restored=True,
                files_restored=len(entry["files"]),
                extra_files=len(extra),
                hint=(
                    f"{len(extra)} file(s) created after the snapshot were left in place."
                    if extra
                    else None
                ),
            )
