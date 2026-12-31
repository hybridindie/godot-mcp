"""External asset import tools (issue #108).

Generic drop-in for external files (local paths or HTTP URLs) and PBR material
assembly. This is the open-source foundation for external AI content pipelines
(e.g. Meshy, Tripo) without hard-coding provider-specific logic.

Gated ``asset_import`` toolset.
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
import tempfile
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urljoin, urlparse, urlunsplit

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from mcp_server.agent_errors import AgentToolError
from mcp_server.bridge import Bridge
from mcp_server.categories import ASSET_IMPORT_TAG
from mcp_server.constraints import TimeoutMs
from mcp_server.models.import_asset import (
    CreateMaterialResult,
    ImportAssetResult,
    ImportOptions,
    ImportStatusResult,
)
from mcp_server.paths import ResPath, ensure_res_path
from mcp_server.safety import MUTATING_OVERWRITE_CAPABLE, READ_ONLY
from mcp_server.tools._route import route

ASSET_IMPORT = {ASSET_IMPORT_TAG}

# Extension → Godot type mapping (auto-detect on import).
_EXT_TO_TYPE: dict[str, str] = {
    ".png": "Texture2D",
    ".jpg": "Texture2D",
    ".jpeg": "Texture2D",
    ".webp": "Texture2D",
    ".svg": "Texture2D",
    ".glb": "PackedScene",
    ".gltf": "PackedScene",
    ".obj": "Mesh",
    ".fbx": "PackedScene",
    ".wav": "AudioStreamWAV",
    ".ogg": "AudioStreamOggVorbis",
    ".mp3": "AudioStreamMP3",
    ".tres": "Resource",
    ".res": "Resource",
    ".tscn": "PackedScene",
    ".scn": "PackedScene",
    ".gd": "GDScript",
    ".cs": "CSharpScript",
    ".gdshader": "Shader",
}


def _detect_type(path: str) -> str | None:
    """Auto-detect Godot resource type from file extension."""
    ext = Path(path).suffix.lower()
    return _EXT_TO_TYPE.get(ext)


def _require_res_path(path: str, field: str = "target_path") -> None:
    if not path.startswith("res://"):
        raise ToolError(f"VALIDATION_ERROR: '{field}' must start with 'res://' (got '{path}').")


# #419: metallic/roughness/emission_enabled are scalars on StandardMaterial3D, not
# textures — a numeric string is a scalar value; anything else for these channels
# is still accepted as a texture path (texture-driven roughness is legitimate).
_SCALAR_CHANNELS = ("metallic", "roughness", "emission_enabled")


def _is_scalar(value: str) -> bool:
    try:
        float(value)
        return True
    except (TypeError, ValueError):
        return False


async def _validate_material_params(bridge: Bridge, params: dict[str, Any]) -> None:
    """Validate the material channels BEFORE the (dry-run or real) bridge call (#419).

    Every texture-typed channel that carries a res:// path is probed for existence via
    ``cmd_search_files`` (a read-only recursive search) so a missing texture fails
    the call — a dry-run gets the same validation as the real run instead of a
    success-flavored empty preview. The search globs the *basename* (the addon's glob
    matches file names, not relative paths — verified on Godot 4.7) and passes only
    when a match's path ends with the requested ``res://`` path, so a different file
    sharing the basename can't satisfy the probe.
    """
    for channel in ("albedo", "normal", "roughness", "metallic", "ao", "emission"):
        value = str(params.get(channel, ""))
        if not value or _is_scalar(value):
            continue  # empty or scalar — nothing filesystem-backed to validate
        try:
            ensure_res_path(value)
        except ValueError as exc:
            raise AgentToolError("VALIDATION_ERROR", f"'{channel}' {exc}") from None
        rel = value.removeprefix("res://")
        probe = await route(
            bridge,
            "cmd_search_files",
            {"directory": "res://", "name_glob": rel.rsplit("/", 1)[-1]},
        )
        matches = probe.get("matches") or []
        if not any(str(m).endswith(value) for m in matches):
            raise ToolError(f"RESOURCE_NOT_FOUND: Texture not found for '{channel}': '{value}'.")


def _is_url(source: str) -> bool:
    return source.startswith("http://") or source.startswith("https://")


_MAX_DOWNLOAD_BYTES = 100 * 1024 * 1024
_MAX_REDIRECTS = 5


async def _resolve_public_address(url: str) -> str:
    """Return a validated global IP for ``url``; refuse private/local hosts."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise AgentToolError("VALIDATION_ERROR", f"source URL must be http(s): '{url}'.")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        raise AgentToolError(
            "VALIDATION_ERROR", f"source URL has an invalid port: '{url}'."
        ) from None
    try:
        infos = await asyncio.to_thread(
            socket.getaddrinfo, parsed.hostname, port, type=socket.SOCK_STREAM
        )
    except OSError as exc:
        raise ToolError(f"DOWNLOAD_FAILED: cannot resolve '{parsed.hostname}': {exc}.") from None
    addresses: list[str] = []
    for info in infos:
        address = str(info[4][0]).split("%", 1)[0]
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            continue
        if not ip.is_global:
            raise AgentToolError(
                "VALIDATION_ERROR",
                f"refusing to download from a private/local address ({address}) for '{url}'.",
            )
        addresses.append(address)
    if not addresses:
        raise ToolError(f"DOWNLOAD_FAILED: no usable address for '{parsed.hostname}'.")
    return addresses[0]


def _pinned_request(url: str, address: str) -> tuple[str, dict[str, str], dict[str, str]]:
    """Connect to ``address`` while preserving the URL host for Host/SNI."""
    parsed = urlparse(url)
    assert parsed.hostname is not None
    default_port = 443 if parsed.scheme == "https" else 80
    port = parsed.port or default_port
    host_literal = f"[{address}]" if ":" in address else address
    host_port = host_literal if port == default_port else f"{host_literal}:{port}"
    userinfo = ""
    host_header = parsed.netloc
    if "@" in parsed.netloc:
        userinfo_part, host_header = parsed.netloc.rsplit("@", 1)
        userinfo = userinfo_part + "@"
    pinned = urlunsplit((parsed.scheme, userinfo + host_port, parsed.path or "/", parsed.query, ""))
    headers = {"Host": host_header}
    extensions: dict[str, str] = {}
    if parsed.scheme == "https":
        extensions["sni_hostname"] = parsed.hostname
    return pinned, headers, extensions


def _download_suffix(url: str) -> str:
    suffix = Path(urlparse(url).path).suffix.lower()
    if suffix and len(suffix) <= 12 and suffix[1:].isalnum():
        return suffix
    return ".tmp"


async def _download_url(url: str) -> str:
    """Download ``url`` to a temporary file and return its absolute path.

    Streams the response to disk in 64 KiB chunks to avoid buffering the
    entire payload in memory. Refuses private/local hosts and redirects to them,
    caps the download size, and bounds redirects. Raises ``ToolError`` on
    network, HTTP, or validation failure.
    """
    try:
        import httpx2 as httpx
    except ImportError as exc:
        raise ToolError(
            "INTERNAL_ERROR: httpx2 is not installed. Install it to enable URL download support."
        ) from exc

    current = url
    try:
        async with httpx.AsyncClient(
            timeout=60.0, follow_redirects=False, trust_env=False
        ) as client:
            for redirects in range(_MAX_REDIRECTS + 1):
                address = await _resolve_public_address(current)
                target, headers, extensions = _pinned_request(current, address)
                async with client.stream(
                    "GET", target, headers=headers, extensions=extensions
                ) as response:
                    if response.status_code in (301, 302, 303, 307, 308):
                        location = response.headers.get("location")
                        if not location or redirects == _MAX_REDIRECTS:
                            raise ToolError(f"DOWNLOAD_FAILED: too many redirects for '{url}'.")
                        current = urljoin(current, location)
                        continue
                    response.raise_for_status()
                    fd, tmp_path = tempfile.mkstemp(suffix=_download_suffix(current))
                    try:
                        try:
                            tmp = os.fdopen(fd, "wb")
                        except Exception:
                            os.close(fd)
                            raise
                        with tmp:
                            total = 0
                            async for chunk in response.aiter_bytes(chunk_size=65536):
                                total += len(chunk)
                                if total > _MAX_DOWNLOAD_BYTES:
                                    raise AgentToolError(
                                        "VALIDATION_ERROR",
                                        f"source download exceeds {_MAX_DOWNLOAD_BYTES} bytes.",
                                    )
                                tmp.write(chunk)
                        return tmp_path
                    except BaseException:
                        try:
                            os.unlink(tmp_path)
                        except OSError:
                            pass
                        raise
            raise ToolError(f"DOWNLOAD_FAILED: too many redirects for '{url}'.")
    except httpx.HTTPStatusError as exc:
        raise ToolError(f"DOWNLOAD_FAILED: HTTP {exc.response.status_code} for '{url}'.") from exc
    except httpx.RequestError as exc:
        raise ToolError(f"DOWNLOAD_FAILED: Network error downloading '{url}': {exc}.") from exc


# ---------------------------------------------------------------------------
# Public tool registration
# ---------------------------------------------------------------------------

# ``cmd_import_asset`` only kicks EditorFileSystem.scan() (async) on the addon
# side; the .import sidecar lands a few frames later. Poll from the server —
# a busy-wait in the handler would block the very main thread the scan needs.
_SCAN_POLL_INTERVAL_S = 0.25
_SCAN_TIMEOUT_MS_DEFAULT = 5000


async def _poll_import_ready(
    bridge: Bridge, target_path: str, timeout_ms: int
) -> dict[str, Any] | None:
    """Poll ``cmd_get_import_status`` until the sidecar exists or time is up.

    Returns the ready status result, or ``None`` if the budget expired first.
    Transient command failures are treated as not-ready (retried until deadline).
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_ms / 1000.0
    while True:
        response = await bridge.send("cmd_get_import_status", {"target_path": target_path})
        if response.ok and (response.result or {}).get("imported"):
            return dict(response.result or {})
        if loop.time() >= deadline:
            return None
        await asyncio.sleep(_SCAN_POLL_INTERVAL_S)


def register_import_asset(mcp: FastMCP, bridge: Bridge) -> None:
    """Register the asset import tools."""

    @mcp.tool(meta=MUTATING_OVERWRITE_CAPABLE, tags=ASSET_IMPORT)
    async def import_asset(
        source: str,
        target_path: ResPath,
        options: ImportOptions | None = None,
        confirm: bool = False,
        dry_run: bool = False,
        wait_for_scan: bool = False,
        timeout_ms: TimeoutMs = _SCAN_TIMEOUT_MS_DEFAULT,
    ) -> ImportAssetResult:
        """Bring an external file into the Godot project.

        ``source`` is a local path or an HTTP(S) URL; the file is copied to
        ``target_path`` (``res://…``) and the editor rescans so Godot imports it.

        ``options`` (optional): ``overwrite`` (bool) and ``import_settings``
        (type-specific dict, e.g. ``{"type": "Texture2D", "compress": "lossy"}``;
        for ``.wav``: ``{"loop_mode": 1, "loop_begin": 0, "loop_end": N}``, with
        ``loop_applied`` reporting whether it landed).

        ``wait_for_scan`` polls until the ``.import`` sidecar exists (up to
        ``timeout_ms``); ``scan_complete`` reports whether it is ready.
        """
        _require_res_path(target_path)
        opts = options or ImportOptions()
        detected_type = _detect_type(target_path)

        preview = ImportAssetResult(
            imported=False,
            target_path=target_path,
            detected_type=detected_type,
            dry_run=True,
        )
        if dry_run:
            return preview

        if opts.overwrite and not confirm:
            raise AgentToolError(
                "PRECONDITION_FAILED",
                "overwrite=True replaces an existing project file and requires confirm=True.",
                required="confirm",
            )
        if source.startswith("res://"):
            try:
                ensure_res_path(source)
            except ValueError as exc:
                raise AgentToolError("VALIDATION_ERROR", f"'source' {exc}") from None
        elif not _is_url(source) and not confirm:
            raise AgentToolError(
                "PRECONDITION_FAILED",
                "importing a local filesystem source outside res:// requires confirm=True. "
                "Pass confirm=True to acknowledge the local file copy.",
                required="confirm",
            )

        local_source = source
        downloaded_tmp: str | None = None
        if _is_url(source):
            downloaded_tmp = await _download_url(source)
            local_source = downloaded_tmp

        params: dict[str, Any] = {
            "source": local_source,
            "target_path": target_path,
            "overwrite": opts.overwrite,
            "import_settings": opts.import_settings,
            "confirm": confirm,
        }
        try:
            result = await route(bridge, "cmd_import_asset", params)
        finally:
            if downloaded_tmp and os.path.exists(downloaded_tmp):
                os.unlink(downloaded_tmp)
        scan_complete = False
        if wait_for_scan and result.get("imported", True):
            scan_complete = await _poll_import_ready(bridge, target_path, timeout_ms) is not None
        return ImportAssetResult(
            imported=result.get("imported", True),
            target_path=result.get("target_path", target_path),
            detected_type=result.get("detected_type") or detected_type,
            dry_run=False,
            scan_complete=scan_complete,
            # #418: the .wav loop config landed in the .import sidecar + reimport.
            loop_applied=result.get("loop_applied", False),
            # #628: the addon deferred its scan (one was already in flight); the
            # plugin re-issues it, so the import still lands.
            scan_deferred=result.get("scan_deferred", False),
        )

    @mcp.tool(meta=MUTATING_OVERWRITE_CAPABLE, tags=ASSET_IMPORT)
    async def create_material_from_textures(
        albedo: str = "",
        normal: str = "",
        roughness: str = "",
        metallic: str = "",
        ao: str = "",
        emission: str = "",
        emission_enabled: str = "",
        path: ResPath = "",
        confirm: bool = False,
        dry_run: bool = False,
    ) -> CreateMaterialResult:
        """Assemble a PBR material from texture paths and save it as a ``.tres``.

        Creates a ``StandardMaterial3D`` and assigns whichever texture channels
        were provided.  ``path`` defaults to ``res://materials/generated_{rand}.tres``
        when omitted. ``metallic``/``roughness``/``emission_enabled`` accept either a
        texture path or a scalar string (e.g. ``"0.7"``); a scalar sets the float
        property directly, and an ``emission`` texture auto-enables emission
        (``emission_enabled=true``, white color) so the material actually glows.
        Validation (including texture existence) runs before the call, on both the
        dry-run and the real run.
        """
        params: dict[str, Any] = {
            "albedo": albedo,
            "normal": normal,
            "roughness": roughness,
            "metallic": metallic,
            "ao": ao,
            "emission": emission,
            "emission_enabled": emission_enabled,
            "path": path,
            "confirm": confirm,
        }
        # #419: validate BEFORE the bridge call in both modes — a dry-run must
        # fail on a missing texture exactly like the real run, not return a
        # success-flavored empty preview.
        await _validate_material_params(bridge, params)
        if dry_run:
            channels_preview = [
                c
                for c, v in (
                    ("albedo", albedo),
                    ("normal", normal),
                    ("roughness", roughness),
                    ("metallic", metallic),
                    ("ao", ao),
                    ("emission", emission),
                    ("emission_enabled", emission_enabled),
                )
                if v
            ]
            return CreateMaterialResult(
                material_path=path or "res://materials/generated_{rand}.tres",
                created=False,
                channels_set=channels_preview,
                dry_run=True,
            )
        return CreateMaterialResult(
            **await route(bridge, "cmd_create_material_from_textures", params)
        )

    @mcp.tool(meta=READ_ONLY, tags=ASSET_IMPORT)
    async def get_import_status(
        target_path: ResPath, wait_ms: Annotated[int, Field(ge=0, le=600_000)] = 0
    ) -> ImportStatusResult:
        """Check whether ``target_path`` has been imported by the Godot editor.

        Looks in ``.godot/imported/`` for the corresponding import file and
        returns the detected type and last-modified time.

        ``wait_ms`` (default 0): if not yet imported, keep polling for that
        many milliseconds first — useful right after ``import_asset``, whose
        editor-side scan is asynchronous.
        """
        _require_res_path(target_path)
        result = await route(bridge, "cmd_get_import_status", {"target_path": target_path})
        if not result.get("imported", False) and wait_ms > 0:
            polled = await _poll_import_ready(bridge, target_path, wait_ms)
            if polled is not None:
                result = polled
        return ImportStatusResult(
            imported=result.get("imported", False),
            last_modified=result.get("last_modified"),
            type=result.get("type"),
            # #459/#453: the scan-in-flight state rides the status read.
            scanning=result.get("scanning", False),
            reason=result.get("reason"),
        )
