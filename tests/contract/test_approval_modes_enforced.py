"""Contract: the operator approval modes change the real call path (ADR 0002, #977).

Drives the live server over the in-memory client with a fake addon, so the
elicitation round-trip, the addon commands actually sent, the receipts and the
audit log are all real.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastmcp import Client
from fastmcp.client.elicitation import ElicitResult

from mcp_server.approval_mode import ApprovalMode
from mcp_server.bridge import Bridge
from mcp_server.config import ServerConfig
from mcp_server.models.envelope import CommandEnvelope, ResponseEnvelope
from mcp_server.safety import ApprovalGate
from mcp_server.server import create_server
from tests.fakes import FakeAddonConnection, connector_for

pytestmark = pytest.mark.asyncio

_DELETE = "godot_scene_edit_delete_node"
_CREATE = "godot_scene_edit_create_node"


def _receipt() -> dict[str, Any]:
    return {"status": "updated", "changes": [], "truncated": False}


def _responder(command: CommandEnvelope) -> ResponseEnvelope | None:
    p = command.params
    match command.command:
        case "cmd_get_active_scene":
            return ResponseEnvelope.success(command.id, {"is_open": True, "path": "res://m.tscn"})
        case "cmd_node_exists":
            return ResponseEnvelope.success(command.id, {"exists": True})
        case "cmd_node_persistence":
            return ResponseEnvelope.success(
                command.id, {"node_path": p.get("node_path", ""), "persisted": True}
            )
        case "cmd_create_node":
            return ResponseEnvelope.success(
                command.id, {"node_path": f"{p['parent_path']}/{p['name']}", "created": True}
            )
        case "cmd_delete_node":
            return ResponseEnvelope.success(
                command.id,
                {"node_path": p["node_path"], "deleted": True, "receipt": _receipt()},
            )
        case "cmd_create_scene":
            return ResponseEnvelope.success(
                command.id,
                {
                    "scene_path": p["scene_path"],
                    "root_type": p["root_type"],
                    "created": True,
                    "receipt": _receipt(),
                },
            )
        case "cmd_run_commands":
            commands = p.get("commands", [])
            return ResponseEnvelope.success(
                command.id,
                {
                    "results": [
                        {"command": c.get("command", ""), "ok": True, "result": {}}
                        for c in commands
                    ],
                    "ok_all": True,
                    "count": len(commands),
                },
            )
    return ResponseEnvelope.failure(command.id, "VALIDATION_ERROR", "unexpected command")


def _build(
    config: ServerConfig, *, approval: ApprovalGate | None = None
) -> tuple[Any, FakeAddonConnection]:
    conn = FakeAddonConnection(responder=_responder)
    bridge = Bridge(config.bridge, connector=connector_for(conn))
    return create_server(config, bridge=bridge, approval=approval), conn


def _commands(conn: FakeAddonConnection) -> list[str]:
    return [CommandEnvelope.model_validate_json(s).command for s in conn.sent]


def _handler(asked: list[str] | None = None, *, approve: bool = True) -> Any:
    async def handler(message: str, response_type: Any, params: Any, ctx: Any) -> ElicitResult:
        if asked is not None:
            asked.append(message)
        return ElicitResult(action="accept", content=response_type(approve=approve))

    return handler


async def _enable(client: Client[Any], *toolsets: str) -> None:
    for toolset in toolsets:
        await client.call_tool("godot_enable_toolset", {"category": toolset})


async def test_ask_asks_for_mutating() -> None:
    server, conn = _build(ServerConfig(approval_mode=ApprovalMode.ASK))
    asked: list[str] = []
    async with Client(server, mode="auto", elicitation_handler=_handler(asked)) as client:
        await _enable(client, "scene_edit")
        result = await client.call_tool(
            _CREATE, {"parent_path": ".", "node_type": "Node2D", "node_name": "Player"}
        )
    assert asked and "mutating" in asked[0]
    assert result.structured_content["created"] is True
    assert "cmd_create_node" in _commands(conn)


async def test_auto_runs_mutating_without_asking() -> None:
    server, _ = _build(ServerConfig(approval_mode=ApprovalMode.AUTO))
    asked: list[str] = []
    async with Client(server, mode="auto", elicitation_handler=_handler(asked)) as client:
        await _enable(client, "scene_edit")
        result = await client.call_tool(
            _CREATE, {"parent_path": ".", "node_type": "Node2D", "node_name": "Player"}
        )
    assert asked == []
    assert result.structured_content["created"] is True


@pytest.mark.parametrize(
    ("command", "params", "toolset"),
    [
        ("cmd_evaluate_expression", {"expression": "1 + 1"}, "debugger"),
        ("cmd_play_scene", {"scene_path": "res://main.tscn"}, "runtime"),
    ],
)
async def test_auto_asks_for_runtime_executes_code_batch_entries(
    command: str, params: dict[str, Any], toolset: str
) -> None:
    server, conn = _build(ServerConfig(approval_mode=ApprovalMode.AUTO))
    asked: list[str] = []
    async with Client(server, mode="auto", elicitation_handler=_handler(asked)) as client:
        await _enable(client, "composite", toolset)
        result = await client.call_tool(
            "godot_composite_run_commands",
            {"commands": [{"command": command, "params": params}]},
        )
    assert asked and "runtime" in asked[0]
    assert result.structured_content["ok_all"] is True
    assert "cmd_run_commands" in _commands(conn)


async def test_auto_asks_for_destructive() -> None:
    server, conn = _build(ServerConfig(approval_mode=ApprovalMode.AUTO))
    asked: list[str] = []
    async with Client(server, mode="auto", elicitation_handler=_handler(asked)) as client:
        await _enable(client, "scene_edit")
        result = await client.call_tool(_DELETE, {"node_path": "Player"})
    assert asked and "destructive" in asked[0]
    assert result.structured_content["deleted"] is True
    assert "cmd_delete_node" in _commands(conn)


async def test_auto_asks_for_overwrite_capable_tool() -> None:
    server, conn = _build(ServerConfig(approval_mode=ApprovalMode.AUTO))
    asked: list[str] = []
    async with Client(server, mode="auto", elicitation_handler=_handler(asked)) as client:
        await _enable(client, "scene_edit")
        result = await client.call_tool(
            "godot_scene_edit_create_scene",
            {"root_type": "Node2D", "scene_path": "res://new.tscn"},
        )
    assert asked and "destructive" in asked[0]
    assert result.structured_content["created"] is True
    assert "cmd_create_scene" in _commands(conn)
    sent = CommandEnvelope.model_validate_json(conn.sent[-1])
    assert sent.params["confirm"] is True


async def test_auto_asks_for_overwrite_capable_batch_entry() -> None:
    server, conn = _build(ServerConfig(approval_mode=ApprovalMode.AUTO))
    asked: list[str] = []
    async with Client(server, mode="auto", elicitation_handler=_handler(asked)) as client:
        await _enable(client, "composite", "scene_edit")
        result = await client.call_tool(
            "godot_composite_run_commands",
            {
                "commands": [
                    {
                        "command": "cmd_create_scene",
                        "params": {"root_type": "Node2D", "scene_path": "res://new.tscn"},
                    }
                ]
            },
        )
    assert asked and "destructive" in asked[0]
    assert result.structured_content["ok_all"] is True
    sent = CommandEnvelope.model_validate_json(conn.sent[-1])
    assert sent.command == "cmd_run_commands"
    assert sent.params["commands"][0]["params"]["confirm"] is True


async def test_yolo_runs_destructive_and_stamps_the_receipt(
    caplog: pytest.LogCaptureFixture,
) -> None:
    server, conn = _build(ServerConfig(approval_mode=ApprovalMode.YOLO))
    with caplog.at_level("INFO", logger="mcp_server.call_policy"):
        async with Client(server) as client:
            await _enable(client, "scene_edit")
            result = await client.call_tool(_DELETE, {"node_path": "Player"})
    assert result.structured_content["deleted"] is True
    assert result.structured_content["receipt"]["auto_approved"] is True
    assert "cmd_delete_node" in _commands(conn)
    records = [
        r
        for r in caplog.records
        if r.message == "yolo auto-approved an approval-gated call"
        and r.__dict__.get("tool") == _DELETE
    ]
    assert len(records) == 1


async def test_yolo_batch_with_a_destructive_entry_needs_no_confirm() -> None:
    server, conn = _build(ServerConfig(approval_mode=ApprovalMode.YOLO))
    async with Client(server) as client:
        await _enable(client, "scene_edit", "composite")
        result = await client.call_tool(
            "godot_composite_run_commands",
            {"commands": [{"command": "cmd_delete_node", "params": {"node_path": "Player"}}]},
        )
    assert result.structured_content["ok_all"] is True
    assert result.structured_content["receipt"]["auto_approved"] is True
    assert "cmd_run_commands" in _commands(conn)


async def test_ask_with_a_consent_secret_asks_and_accepts_the_token_once() -> None:
    """A consent secret binds the args but is not a human; the guard asks, and
    the token survives the elicitation round to be spent once at invoke (#977)."""
    config = ServerConfig(approval_mode=ApprovalMode.ASK, consent_secret="test-secret")
    server, conn = _build(config)
    asked: list[str] = []
    async with Client(server, mode="auto", elicitation_handler=_handler(asked)) as client:
        await _enable(client, "scene_edit")
        described = await client.call_tool(
            "godot_describe_tool",
            {"tool": _DELETE, "args": {"node_path": "Player"}},
        )
        token = described.structured_content["token"]
        result = await client.call_tool(_DELETE, {"node_path": "Player", "consent": token})
        replay = await client.call_tool(
            _DELETE, {"node_path": "Player", "consent": token}, raise_on_error=False
        )
    assert asked and "destructive" in asked[0]
    assert result.structured_content["deleted"] is True
    assert replay.is_error
    assert replay.structured_content["error"] == "CONSENT_MISMATCH"
    assert _commands(conn).count("cmd_delete_node") == 1


async def test_default_does_not_let_a_secret_token_skip_the_guard() -> None:
    """#977 fixes the pre-mode shortcut: a self-minted secret token never
    bypasses an explicitly enabled guard, even under `default`."""
    gate = ApprovalGate(require_approval=True)
    config = ServerConfig(
        approval_mode=ApprovalMode.DEFAULT,
        consent_secret="test-secret",
        approval_require=True,
    )
    server, conn = _build(config, approval=gate)
    asked: list[str] = []
    async with Client(server, mode="auto", elicitation_handler=_handler(asked)) as client:
        await _enable(client, "scene_edit")
        described = await client.call_tool(
            "godot_describe_tool",
            {"tool": _DELETE, "args": {"node_path": "Player"}},
        )
        token = described.structured_content["token"]
        result = await client.call_tool(_DELETE, {"node_path": "Player", "consent": token})
    assert asked and "destructive" in asked[0]
    assert result.structured_content["deleted"] is True
    assert "cmd_delete_node" in _commands(conn)


async def test_falsey_string_dry_run_still_asks_in_ask_mode() -> None:
    server, conn = _build(ServerConfig(approval_mode=ApprovalMode.ASK))
    asked: list[str] = []
    async with Client(
        server, mode="auto", elicitation_handler=_handler(asked, approve=False)
    ) as client:
        await _enable(client, "scene_edit")
        result = await client.call_tool(
            _DELETE,
            {"node_path": "Player", "confirm": True, "dry_run": "0"},
            raise_on_error=False,
        )
    assert asked and "destructive" in asked[0]
    assert result.is_error
    assert "cmd_delete_node" not in _commands(conn)


async def test_destructive_run_commands_needs_consent_token() -> None:
    server, conn = _build(ServerConfig(consent_secret="test-secret"))
    async with Client(server, mode="legacy") as client:
        await _enable(client, "scene_edit", "composite")
        result = await client.call_tool(
            "godot_composite_run_commands",
            {
                "commands": [{"command": "cmd_delete_node", "params": {"node_path": "Player"}}],
                "confirm": True,
            },
            raise_on_error=False,
        )
    assert result.is_error
    assert result.structured_content["error"] == "CONSENT_MISMATCH"
    assert "cmd_run_commands" not in _commands(conn)


async def test_destructive_run_commands_describe_mints_a_token() -> None:
    server, conn = _build(ServerConfig(consent_secret="test-secret"))
    async with Client(server, mode="legacy") as client:
        await _enable(client, "scene_edit", "composite")
        args = {"commands": [{"command": "cmd_delete_node", "params": {"node_path": "Player"}}]}
        described = await client.call_tool(
            "godot_describe_tool",
            {"tool": "godot_composite_run_commands", "args": args},
        )
        payload = described.structured_content
        assert payload["consent_required"] is True
        token = payload["token"]
        assert token
        result = await client.call_tool("godot_composite_run_commands", {**args, "consent": token})
    assert result.structured_content["ok_all"] is True
    assert "cmd_run_commands" in _commands(conn)


async def test_auto_with_a_consent_secret_rejects_bare_confirm() -> None:
    config = ServerConfig(approval_mode=ApprovalMode.AUTO, consent_secret="test-secret")
    server, conn = _build(config)
    async with Client(server) as client:
        await _enable(client, "scene_edit")
        result = await client.call_tool(
            _DELETE, {"node_path": "Player", "confirm": True}, raise_on_error=False
        )
    assert result.is_error
    assert result.structured_content["error"] == "CONSENT_MISMATCH"
    assert "cmd_delete_node" not in _commands(conn)


async def test_yolo_still_refuses_a_disabled_toolset() -> None:
    server, conn = _build(ServerConfig(approval_mode=ApprovalMode.YOLO))
    async with Client(server) as client:
        result = await client.call_tool(
            _CREATE,
            {"parent_path": ".", "node_type": "Node2D", "node_name": "Player"},
            raise_on_error=False,
        )
    assert result.is_error
    assert result.structured_content["required"] == "toolset"
    assert "cmd_create_node" not in _commands(conn)


async def test_yolo_still_refuses_an_undeclared_argument() -> None:
    server, conn = _build(ServerConfig(approval_mode=ApprovalMode.YOLO))
    async with Client(server) as client:
        await _enable(client, "scene_edit")
        result = await client.call_tool(
            _CREATE,
            {
                "parent_path": ".",
                "node_type": "Node2D",
                "node_name": "Player",
                "nmae": "typo",
            },
            raise_on_error=False,
        )
    assert result.is_error
    assert result.structured_content["error"] == "UNDECLARED_PARAMETER"
    assert "cmd_create_node" not in _commands(conn)


async def test_unreachable_webhook_in_ask_denies_a_mutating_call() -> None:
    async def poster(url: str, request: Any, timeout: float) -> Any:
        raise TimeoutError("unreachable")

    gate = ApprovalGate(webhook_url="http://hook", poster=poster, fail_open=False)
    server, conn = _build(ServerConfig(approval_mode=ApprovalMode.ASK), approval=gate)
    async with Client(server, mode="auto", elicitation_handler=_handler()) as client:
        await _enable(client, "scene_edit")
        result = await client.call_tool(
            _CREATE,
            {"parent_path": ".", "node_type": "Node2D", "node_name": "Player"},
            raise_on_error=False,
        )
    assert result.is_error
    assert result.structured_content["error"] == "APPROVAL_DENIED"
    assert "cmd_create_node" not in _commands(conn)


async def test_unreachable_webhook_blocks_the_token_mint_in_auto() -> None:
    async def poster(url: str, request: Any, timeout: float) -> Any:
        raise TimeoutError("unreachable")

    gate = ApprovalGate(webhook_url="http://hook", poster=poster, fail_open=False)
    server, conn = _build(ServerConfig(approval_mode=ApprovalMode.AUTO), approval=gate)
    async with Client(server, mode="auto", elicitation_handler=_handler()) as client:
        await _enable(client, "scene_edit")
        described = await client.call_tool(
            "godot_describe_tool",
            {"tool": _DELETE, "args": {"node_path": "Player"}},
            raise_on_error=False,
        )
    assert described.is_error
    assert described.structured_content["error"] == "APPROVAL_DENIED"
    assert "cmd_delete_node" not in _commands(conn)


async def test_dry_run_never_asks_or_logs(caplog: pytest.LogCaptureFixture) -> None:
    server, conn = _build(ServerConfig(approval_mode=ApprovalMode.ASK))
    asked: list[str] = []
    async with Client(server, mode="auto", elicitation_handler=_handler(asked)) as client:
        await _enable(client, "scene_edit")
        asked.clear()
        await client.call_tool(_DELETE, {"node_path": "Player", "dry_run": True})
    assert asked == []
    assert "cmd_delete_node" not in _commands(conn)

    yolo_server, _ = _build(ServerConfig(approval_mode=ApprovalMode.YOLO))
    with caplog.at_level("INFO", logger="mcp_server.call_policy"):
        async with Client(yolo_server) as client:
            await _enable(client, "scene_edit")
            await client.call_tool(_DELETE, {"node_path": "Player", "dry_run": True})
    assert not [
        r
        for r in caplog.records
        if r.message == "yolo auto-approved an approval-gated call"
        and r.__dict__.get("tool") == _DELETE
    ]
