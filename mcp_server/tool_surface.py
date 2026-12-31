"""One transform for the derived tool surface (issue #879).

Three properties used to be patched in the server lifespan:
``annotations`` (from ``meta.safety_class``), the optional ``consent`` argument
on destructive tools, and the fallback ``receipt`` on mutating/destructive tools.

Lifespan patching only covered the tools present at startup. Project tools
registered at call time (#761) never advertised ``consent`` even though the
call-policy middleware accepts it, and code that lists tools without running the
lifespan saw a different surface from clients.

A server-level transform runs on every list/get, so a tool registered later gets
the same surface. ``create_server`` installs it once; the patches are idempotent.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from fastmcp.server.transforms import GetToolNext, Transform

from mcp_server.safety import annotations_for_safety_class

if TYPE_CHECKING:
    from fastmcp.tools.base import Tool
    from fastmcp.utilities.versions import VersionSpec

_CONSENT_SCHEMA = {
    "type": "string",
    "description": (
        "Consent token from godot_describe_tool for these exact args "
        "(required when approval is configured)."
    ),
}
_RECEIPT_SCHEMA = {"type": "object", "additionalProperties": True}


def apply_tool_surface(tool: Tool) -> Tool:
    """Patch one tool's declared surface in place; idempotent."""
    meta = getattr(tool, "meta", None) or {}
    safety_class = meta.get("safety_class")
    overwrite_capable = str(meta.get("overwrite_capable", "")).lower() == "true"
    # Overwrite-capable mutating tools are escalated to destructive in the call
    # policy, so their advertized surface must match (destructiveHint + consent).
    surface_class = "destructive" if overwrite_capable else safety_class
    if tool.annotations is None and surface_class:
        annotations = annotations_for_safety_class(surface_class)
        if annotations is not None:
            tool.annotations = annotations

    parameters = getattr(tool, "parameters", None)
    if surface_class == "destructive" and isinstance(parameters, dict):
        properties = parameters.setdefault("properties", {})
        properties.setdefault("consent", dict(_CONSENT_SCHEMA))

    if safety_class in ("mutating", "destructive"):
        output_schema = getattr(tool, "output_schema", None)
        if isinstance(output_schema, dict):
            properties = output_schema.setdefault("properties", {})
            properties.setdefault("receipt", dict(_RECEIPT_SCHEMA))
    return tool


class ToolSurfaceTransform(Transform):
    """Apply the derived surface to every listed/resolved tool (dynamic included)."""

    async def list_tools(self, tools: Sequence[Tool]) -> Sequence[Tool]:
        return [apply_tool_surface(tool) for tool in tools]

    async def get_tool(
        self, name: str, call_next: GetToolNext, *, version: VersionSpec | None = None
    ) -> Tool | None:
        tool = await call_next(name, version=version)
        return apply_tool_surface(tool) if tool is not None else None


__all__ = ["ToolSurfaceTransform", "apply_tool_surface"]
