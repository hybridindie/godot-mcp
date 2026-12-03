"""Server-global toolset state for the call-policy pipeline (issue #364).

Godot Editor MCP is a single-user, locally-run MCP server — one client per Godot
instance. Per-session isolation was dead code on the sessionless
``2026-07-28`` protocol real clients use (a fresh ``session_id`` per call), and
``Middleware.on_initialize`` violated ``.claude/rules/async-patterns.md``.

The enabled set is a single server-global set: ``enable_toolset`` /
``disable_toolset`` mutate it directly, and every client sees the same surface.
The default surface (core + inspection) is enforced from the first call with
no server-initiated hook.

This module owns only the state and the listing filter. The call gate is a
stage in :mod:`mcp_server.call_policy` (ADR 0001), so the called tool is
resolved once instead of once per gate.
"""

from __future__ import annotations

from typing import Any

from fastmcp.server.middleware import Middleware, MiddlewareContext

from mcp_server.categories import CORE_TAG


class ToolsetMiddleware(Middleware):
    """Server-global toolset state: filter ``on_list_tools`` and answer
    :meth:`is_visible` for the call-policy stage.

    The set starts at the default (core + inspection). ``enable_toolset`` /
    ``disable_toolset`` mutate it via :meth:`enabled` / :meth:`set_enabled`.
    All clients — sessionless or legacy — share the same set; there is no
    per-session isolation, by design (single-user local server, issue #364).
    """

    def __init__(
        self,
        default_enabled: frozenset[str] | None = None,
    ) -> None:
        if default_enabled is None:
            from mcp_server.toolsets import DEFAULT_ENABLED

            default_enabled = DEFAULT_ENABLED
        self._enabled: set[str] = {CORE_TAG} | set(default_enabled)

    def enabled(self) -> set[str]:
        """Return a copy of the server-global enabled toolset set."""
        return set(self._enabled)

    def set_enabled(self, enabled: set[str]) -> None:
        """Replace the server-global enabled set (preserves ``core``)."""
        self._enabled = {CORE_TAG} | set(enabled)

    def is_visible(self, tool: Any) -> bool:
        """Whether ``tool`` is visible under the current enabled set."""
        return _tag_visible(getattr(tool, "tags", set()) or set(), self._enabled)

    async def on_list_tools(self, context: MiddlewareContext, call_next: Any) -> Any:
        tools = await call_next(context)
        return [t for t in tools if self.is_visible(t)]


def _tag_visible(tags: set[str], enabled: set[str]) -> bool:
    """Whether a tool with ``tags`` is visible given the ``enabled`` set."""
    if CORE_TAG in tags:
        return True
    return bool(tags & enabled)
