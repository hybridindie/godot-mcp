"""Consent-token schema surface (issue #759).

``describe_tool`` mints a token over the exact ``(tool, canonical args)``. The
schema helper advertises the optional ``consent`` argument on every destructive
tool so a client validating arguments against the input schema sees it. The
token is verified by the consent stage of the call-policy pipeline
(:mod:`mcp_server.call_policy`, ADR 0001).
"""

from __future__ import annotations

from typing import Any


async def apply_consent_schema(mcp: Any) -> None:
    """Advertise the optional ``consent`` argument on destructive tools."""
    for tool in await mcp.local_provider.list_tools():
        if (getattr(tool, "meta", None) or {}).get("safety_class") != "destructive":
            continue
        schema = getattr(tool, "parameters", None)
        if not isinstance(schema, dict):
            continue
        props = schema.setdefault("properties", {})
        props.setdefault(
            "consent",
            {
                "type": "string",
                "description": (
                    "Consent token from godot_describe_tool for these exact args "
                    "(required when approval is configured)."
                ),
            },
        )
