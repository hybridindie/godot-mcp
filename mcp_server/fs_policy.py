"""Project filesystem containment policy (issues #1054, #1055, #1058, #1059).

The strict, fail-closed policy for server-side project filesystem access:

- **Links are never followed.** A link is a POSIX symbolic link or a Windows
  junction / reparse-point symlink. VCS snapshot and restore reject *every* link
  in the project tree — external, internal, broken or cyclic — with a
  path-specific error before any Git staging or working-tree write. The static
  analysis scan does not follow links either: it skips them (external, internal,
  broken and cyclic alike) and indexes each regular file once under its real
  ``res://`` path.
- **Hardlinked regular files are rejected** (``st_nlink > 1``). A hardlink can
  alias an inode whose content is reachable outside the project even though its
  path canonicalizes inside; path containment alone cannot detect it. VCS
  snapshot/restore refuse hardlinked files, the Python containment helper
  (:func:`mcp_server.paths.contained_project_path`) refuses them for both reads
  and writes, and the analysis scan skips them without reading their content.
  Limitation: Godot's ``FileAccess`` API cannot expose ``st_nlink``, so addon-side
  reads/writes carry the same residual limitation; every Python path that touches
  the project filesystem applies this policy.

Windows junction detection uses ``Path.is_junction()`` on Python 3.12+ and a
``lstat`` reparse-point / ``st_reparse_tag`` fallback on 3.11. Existing valid
single-link regular files and directories keep working unchanged.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path, PurePosixPath
from typing import Any

# Windows constants (kept local so POSIX imports don't depend on stat having them).
_FILE_ATTRIBUTE_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
_IO_REPARSE_TAG_MOUNT_POINT = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)


class FsPolicyError(ValueError):
    """A filesystem entry violates the project containment policy."""


def is_junction_stat(st: Any) -> bool:
    """True when an ``lstat`` result describes a Windows directory junction.

    Works on Python 3.11 (no ``Path.is_junction``): a junction is a reparse
    point tagged ``IO_REPARSE_TAG_MOUNT_POINT``. On non-Windows stat results the
    attributes are absent and this returns False.
    """
    attrs = getattr(st, "st_file_attributes", 0)
    if not (attrs & _FILE_ATTRIBUTE_REPARSE_POINT):
        return False
    tag = getattr(st, "st_reparse_tag", 0)
    return bool(tag == _IO_REPARSE_TAG_MOUNT_POINT)


def is_junction(path: Path | str) -> bool:
    """True when ``path`` is a Windows junction (False on POSIX).

    Uses ``Path.is_junction()`` when available (Python 3.12+) and falls back to
    an ``lstat`` reparse-point check on 3.11.
    """
    target = Path(path)
    checker = getattr(target, "is_junction", None)
    if callable(checker):
        try:
            return bool(checker())
        except OSError as exc:
            raise FsPolicyError(f"Refusing '{path}': cannot inspect for junction ({exc}).") from exc
    if os.name != "nt":
        return False
    try:
        return is_junction_stat(os.lstat(target))
    except OSError as exc:
        raise FsPolicyError(f"Refusing '{path}': cannot inspect for junction ({exc}).") from exc


def is_link(path: Path | str) -> bool:
    """True when ``path`` itself is a symlink or a Windows junction (no follow)."""
    target = Path(path)
    try:
        if target.is_symlink():
            return True
    except OSError as exc:
        raise FsPolicyError(f"Refusing '{path}': cannot inspect for symlink ({exc}).") from exc
    return is_junction(target)


def link_kind(path: Path | str) -> str:
    """Human-readable link kind, or an empty string when ``path`` is not a link."""
    target = Path(path)
    try:
        if target.is_symlink():
            return "symbolic link"
    except OSError as exc:
        raise FsPolicyError(f"Refusing '{path}': cannot inspect for link kind ({exc}).") from exc
    if is_junction(target):
        return "junction"
    return ""


def link_error(display: str, kind: str) -> FsPolicyError:
    """Path-specific error for a disallowed link (internal, external, broken or cyclic)."""
    return FsPolicyError(
        f"Refusing '{display}': it is a {kind} (symlink/junction); the project link "
        "policy rejects all symlinks and junctions in the project tree (internal, "
        "external, broken and cyclic links are refused)."
    )


def hardlink_error(display: str, nlink: int) -> FsPolicyError:
    """Path-specific error for a hardlinked regular file (st_nlink > 1)."""
    return FsPolicyError(
        f"Refusing '{display}': it is a hardlink (st_nlink={nlink} > 1); the project "
        "hardlink policy rejects files whose content may be shared with a location "
        "outside the project."
    )


def check_not_hardlinked(st: os.stat_result, display: str) -> None:
    """Raise :class:`FsPolicyError` when a regular file has ``st_nlink > 1``."""
    if stat.S_ISREG(st.st_mode) and st.st_nlink > 1:
        raise hardlink_error(display, st.st_nlink)


def is_hardlinked(st: os.stat_result) -> bool:
    """True for a regular file with more than one hardlink."""
    return stat.S_ISREG(st.st_mode) and st.st_nlink > 1


def validate_relative_target(rel_path: str) -> tuple[str, ...]:
    """Validate a repository-relative path and return its components.

    Rejects absolute paths, backslashes, NULs, ``.``/``..`` components, empty
    components and any path inside ``.git``.
    """
    if not rel_path or "\x00" in rel_path or "\\" in rel_path:
        raise FsPolicyError(f"Refusing unsafe target path '{rel_path}'.")
    pure = PurePosixPath(rel_path)
    if pure.is_absolute():
        raise FsPolicyError(f"Refusing absolute target path '{rel_path}'.")
    parts = pure.parts
    if not parts or any(part in {".", ".."} for part in parts) or ".git" in parts:
        raise FsPolicyError(f"Refusing unsafe target path '{rel_path}'.")
    if "/".join(parts) != rel_path:
        raise FsPolicyError(f"Refusing unnormalized target path '{rel_path}'.")
    return parts


def validate_existing_target(root: Path, rel_path: str, *, require_file: bool) -> None:
    """Validate every existing component of ``rel_path`` under ``root``.

    Refuses any link (symlink or junction) at any component, rejects a final
    component of the wrong type when ``require_file`` is set, and rejects
    hardlinked regular files. Missing trailing components are allowed (a new
    file/directory will be created). Raises :class:`FsPolicyError` with the
    offending path in the message.
    """
    parts = validate_relative_target(rel_path)
    current = root
    prefix: list[str] = []
    for index, part in enumerate(parts):
        current = current / part
        prefix.append(part)
        display = "/".join(prefix)
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            return
        except OSError as exc:
            raise FsPolicyError(f"Refusing '{display}': cannot inspect target ({exc}).") from None
        kind = link_kind(current)
        if kind:
            raise link_error(display, kind)
        if stat.S_ISLNK(st.st_mode):  # defensive: link_kind should have caught it
            raise link_error(display, "symbolic link")
        is_final = index == len(parts) - 1
        if not is_final:
            if not stat.S_ISDIR(st.st_mode):
                raise FsPolicyError(f"Refusing '{display}': parent component is not a directory.")
            continue
        if require_file:
            if stat.S_ISDIR(st.st_mode):
                raise FsPolicyError(
                    f"Refusing '{display}': target exists as a directory where a regular "
                    "file is expected."
                )
            if not stat.S_ISREG(st.st_mode):
                raise FsPolicyError(f"Refusing '{display}': target is not a regular file.")
        check_not_hardlinked(st, display)


def collect_project_files_strict(root: Path) -> set[str]:
    """Enumerate project files for VCS staging, rejecting disallowed entries.

    Walks the tree with ``os.scandir`` without following links. Any symlink or
    junction (file or directory, internal or external, broken or cyclic) and any
    hardlinked regular file aborts the walk with a path-specific
    :class:`FsPolicyError`. ``.git`` metadata is skipped. Returns repository-
    relative POSIX paths (``/`` separators) of validated regular files.
    """
    files: set[str] = set()
    visited_dirs: set[tuple[int, int]] = set()
    try:
        root_stat = os.stat(root)
    except OSError as exc:
        raise FsPolicyError(f"Refusing project root '{root}': cannot inspect ({exc}).") from None
    if root_stat.st_ino:
        visited_dirs.add((root_stat.st_dev, root_stat.st_ino))

    def _walk(directory: Path, prefix: str) -> None:
        try:
            with os.scandir(directory) as iterator:
                entries = list(iterator)
        except OSError as exc:
            display = prefix or "."
            raise FsPolicyError(
                f"Refusing '{display}': cannot enumerate directory ({exc})."
            ) from None
        for entry in sorted(entries, key=lambda e: e.name):
            if entry.name == ".git":
                continue
            display = f"{prefix}/{entry.name}" if prefix else entry.name
            kind = link_kind(entry.path)
            if kind:
                raise link_error(display, kind)
            try:
                # os.lstat, not DirEntry.stat(): on Windows DirEntry.stat sets
                # st_ino/st_dev/st_nlink to zero, hiding hardlinks (#1070).
                st = os.lstat(entry.path)
                if stat.S_ISDIR(st.st_mode):
                    if st.st_ino:
                        key = (st.st_dev, st.st_ino)
                        if key in visited_dirs:
                            raise FsPolicyError(f"Refusing '{display}': directory cycle detected.")
                        visited_dirs.add(key)
                    _walk(Path(entry.path), display)
                    continue
                if stat.S_ISREG(st.st_mode):
                    check_not_hardlinked(st, display)
                    files.add(display)
            except FsPolicyError:
                raise
            except OSError as exc:
                raise FsPolicyError(
                    f"Refusing '{display}': cannot inspect entry ({exc})."
                ) from None

    _walk(root, "")
    return files
