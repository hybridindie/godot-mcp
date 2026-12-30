"""Res:// path containment types for tool inputs (issue #637).

``res://`` paths reach Godot's ``ResourceSaver``/file APIs, and the addon's own
check is only ``begins_with("res://")`` — which accepts ``res://../x.gd`` and
``res:///etc/x``. These annotated types move the containment rule to the server
(schema level), so every file-path parameter rejects an escape or an absolute
filesystem path *before* the bridge round-trip.

Node paths (``Player/Gun``) are **not** ``res://`` paths and must not use these
types — they are exempt in the enumerating contract test.
"""

from __future__ import annotations

import os
import posixpath
from pathlib import Path
from typing import Annotated

from pydantic import AfterValidator

from mcp_server.fs_policy import FsPolicyError, check_not_hardlinked

RES_SCHEME = "res://"
_WINDOWS_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def is_windows_reserved_part(part: str) -> bool:
    """True for a Windows reserved device name (`CON`, `NUL`, `COM1.txt`, ...)."""
    if not part or part in {".", ".."}:
        return False
    return part.rstrip(" ").split(".", 1)[0].upper() in _WINDOWS_RESERVED


def escapes_res_root(path: str) -> bool:
    """True when a ``res://`` path escapes the project root (path traversal).

    Strips the scheme and normalizes: a result that climbs above root (``..``) or
    is absolute (``res:///etc/...``) escapes. A backslash separator (``\\``), a
    NUL byte, any colon component (Windows drive/ADS), a component ending in a
    dot or space (Win32 strips them, so ``.. `` aliases ``..``), and a Windows
    reserved device name (``CON``, ``NUL``, ``COM1.txt``, ...) are rejected —
    ``posixpath`` treats none of them as an escape, but Windows can. The exact
    ``.`` and ``..`` components stay allowed when the root walk stays contained.
    This is the single containment predicate shared by the annotated types and
    the ``_route`` preflight validators (#205, #217, #637, #1012).
    """
    if "\\" in path or "\x00" in path:
        return True
    rest = path[len(RES_SCHEME) :]
    if ":" in rest:
        return True
    for part in rest.split("/"):
        if part in {"", ".", ".."}:
            continue
        if part.endswith((".", " ")) or is_windows_reserved_part(part):
            return True
    norm = posixpath.normpath(rest)
    return norm == ".." or norm.startswith("../") or posixpath.isabs(norm)


def ensure_res_path(value: str) -> str:
    """Validate a file path is a contained ``res://`` path; return it unchanged.

    Raises ``ValueError`` (surfaced by Pydantic as a param-validation error) when
    the value lacks the ``res://`` scheme or escapes the project root. An empty
    string is allowed — several tools use ``""`` to mean "not specified" (e.g.
    ``add_audio_player`` with no stream, ``create_theme`` without saving) — and
    carries no traversal risk. The path is returned verbatim (a harmless
    ``a/../b`` is not collapsed).
    """
    if value == "":
        return value
    if not value.startswith(RES_SCHEME):
        raise ValueError(
            f"must be a 'res://' path (e.g. 'res://scenes/main.tscn'); "
            f"absolute filesystem paths are not allowed (got '{value}')"
        )
    if escapes_res_root(value):
        raise ValueError(
            f"must stay inside the project ('res://'); '{value}' escapes the project root"
        )
    return value


def contained_project_path(project_dir: str, value: str) -> Path:
    """Resolve a ``res://`` path and refuse escapes or hardlinked files.

    The lexical :func:`ensure_res_path` cannot see filesystem symlinks; callers
    that read/write the project directly use this with the known project root.
    A symlink escape outside the project is refused, and an existing regular
    file with ``st_nlink > 1`` (hardlink) is refused under the project hardlink
    policy (issue #1058) so reads/writes cannot alias external content.
    """
    root = Path(project_dir).expanduser().resolve(strict=False)
    if value == "":
        return root
    ensure_res_path(value)
    candidate = (root / value[len(RES_SCHEME) :]).resolve(strict=False)
    if not candidate.is_relative_to(root):
        raise ValueError(f"'{value}' escapes the project root (res://) through a symlink")
    try:
        st = os.lstat(candidate)
    except FileNotFoundError:
        return candidate
    except OSError as exc:
        raise FsPolicyError(
            f"Cannot verify project path '{value}' against the hardlink policy: {exc}"
        ) from None
    check_not_hardlinked(st, value)
    return candidate


def ensure_export_path(value: str) -> str:
    """Validate an export output path; return it unchanged.

    Exports legitimately target absolute/relative filesystem paths (often outside
    the project), so this only rejects an empty value or a NUL byte. Containment
    against the project dir (with an explicit ``confirm`` escape hatch) is
    enforced at run time in ``export_project``, where the project dir is known.
    """
    if not value or not value.strip():
        raise ValueError("output_path must not be empty")
    if "\x00" in value:
        raise ValueError("output_path must not contain a NUL byte")
    return value


# A contained ``res://`` file/directory path (see ensure_res_path).
ResPath = Annotated[str, AfterValidator(ensure_res_path)]
# An export output path (see ensure_export_path).
ExportPath = Annotated[str, AfterValidator(ensure_export_path)]

__all__ = [
    "ExportPath",
    "ResPath",
    "contained_project_path",
    "ensure_export_path",
    "ensure_res_path",
    "escapes_res_root",
    "is_windows_reserved_part",
]
