"""Error-shaping helpers for the single call-policy pipeline (ADR 0001).

``AgentToolError`` (``mcp_server/agent_errors.py``) carries ``error``/``hint``/
``required``/``next_call``. The pipeline turns it into an ``is_error=True``
``ToolResult`` whose ``structuredContent`` holds those fields. The text content
is unchanged, so clients that raise on ``is_error`` (and tests that match the
message) still see the same ``ToolError`` text.

The helpers here also recover FastMCP's request-side "unexpected keyword
argument" validation failure as ``UNDECLARED_PARAMETER``: the accepted
parameter names are listed and, when the unknown name is a near-miss,
``next_call`` is the same tool with the argument renamed. Unknown arguments are
never silently dropped.

The pipeline's undeclared-argument stage makes the same refusal *before* the
gates that can ask a human (readiness, consent, approval), so a misspelled
argument is refused without an approval prompt for a call that could never run
(#877). These helpers are the fallback for the cases that stage cannot see
(e.g. a transformed tool masking the request-side error).
"""

from __future__ import annotations

import re
from typing import Any

from fastmcp.exceptions import ValidationError as FastMCPValidationError
from fastmcp.tools.base import ToolResult
from mcp.types import TextContent
from pydantic import ValidationError as PydanticValidationError

from mcp_server.agent_errors import AgentToolError
from mcp_server.models.envelope import ErrorCode, NextCall


def error_result(text: str, payload: dict[str, Any]) -> ToolResult:
    return ToolResult(
        content=[TextContent(type="text", text=text)],
        structured_content=payload,
        is_error=True,
    )


def undeclared_result(
    tool_name: str,
    undeclared: list[str],
    accepted: list[str],
    next_call: NextCall | None,
) -> ToolResult:
    names = ", ".join(f"'{name}'" for name in undeclared)
    hint = (
        f"Unknown parameter{'s' if len(undeclared) > 1 else ''} {names} for "
        f"'{tool_name}'. Accepted parameters: "
        f"{', '.join(accepted) if accepted else '(none)'}."
    )
    error = AgentToolError(
        ErrorCode.UNDECLARED_PARAMETER,
        hint,
        required=undeclared[0],
        next_call=next_call,
    )
    return error_result(str(error), error.structured_payload())


def undeclared_arguments(exc: FastMCPValidationError) -> list[str]:
    """Unknown argument names behind a request-side validation failure."""
    pydantic_exc = exc.__cause__
    if not isinstance(pydantic_exc, PydanticValidationError):
        return unknown_from_message(str(exc))
    names: list[str] = []
    for error in pydantic_exc.errors():
        if error.get("type") not in (
            "unexpected_keyword_argument",
            "extra_forbidden",
        ):
            continue
        loc = error.get("loc") or ()
        if loc:
            names.append(str(loc[0]))
    return names


def unknown_from_message(text: str) -> list[str]:
    match = re.search(r"unexpected keyword argument\(s\): (.+)", text)
    if not match:
        return []
    return [name.strip() for name in match.group(1).split(",") if name.strip()]
