"""Unit: operator approval modes (ADR 0002, #976).

The mode is configuration and reporting in this issue; the call-policy stage
honours it in #977. These tests pin the parse/validate surface, the derived
reporting booleans and the startup precedence (CLI > env > default).
"""

from __future__ import annotations

import pytest

from mcp_server.approval_mode import (
    ApprovalMode,
    ApprovalPolicy,
    is_loosening,
    parse_approval_mode,
)
from mcp_server.config import APPROVAL_MODE_ENV, ServerConfig
from mcp_server.main import _approval_mode_flag, apply_approval_mode, log_startup

_APPROVAL_ENV_VARS = (
    APPROVAL_MODE_ENV,
    "GODOT_MCP_APPROVAL_REQUIRE",
    "GODOT_MCP_APPROVAL_WEBHOOK",
    "GODOT_MCP_CONSENT_SECRET",
)


def _clear_approval_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _APPROVAL_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


# --- parsing ---------------------------------------------------------------


@pytest.mark.parametrize("raw", ["ask", "default", "auto", "yolo"])
def test_parse_accepts_every_mode(raw: str) -> None:
    assert parse_approval_mode(raw) is ApprovalMode(raw)


def test_parse_normalizes_case_and_whitespace() -> None:
    assert parse_approval_mode("  YOLO ") is ApprovalMode.YOLO


def test_parse_names_the_valid_values_on_an_unknown_mode() -> None:
    with pytest.raises(ValueError, match="ask, default, auto, yolo"):
        parse_approval_mode("bypass")


def test_mode_order_and_loosening() -> None:
    order = [ApprovalMode.ASK, ApprovalMode.DEFAULT, ApprovalMode.AUTO, ApprovalMode.YOLO]
    for current_index, current in enumerate(order):
        for requested_index, requested in enumerate(order):
            assert is_loosening(current, requested) is (requested_index > current_index)


# --- the derived policy ----------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "webhook", "secret", "require", "expected"),
    [
        # (asks_mutating, asks_destructive, requires_token, confirm_required)
        ("default", False, False, False, (False, False, False, True)),
        ("default", True, False, False, (True, True, True, False)),
        ("default", False, True, False, (False, False, True, False)),
        ("default", False, False, True, (True, True, False, False)),
        ("ask", False, False, False, (True, True, False, False)),
        ("ask", False, True, False, (True, True, True, False)),
        ("auto", False, False, False, (False, True, False, False)),
        ("auto", True, False, False, (False, True, True, False)),
        ("auto", False, True, False, (False, True, True, False)),
        ("yolo", True, True, False, (False, False, False, False)),
    ],
)
def test_policy_derives_the_reported_booleans(
    mode: str,
    webhook: bool,
    secret: bool,
    require: bool,
    expected: tuple[bool, bool, bool, bool],
) -> None:
    config = ServerConfig(
        approval_mode=ApprovalMode(mode),
        approval_webhook="http://hook" if webhook else None,
        consent_secret="s" if secret else None,
        approval_require=require,
    )
    policy = ApprovalPolicy.from_config(config)
    assert (
        policy.asks_mutating,
        policy.asks_destructive,
        policy.requires_token,
        policy.confirm_required,
    ) == expected


@pytest.mark.parametrize(
    ("mode", "mutating", "destructive", "runtime_write"),
    [
        ("ask", True, True, True),
        ("default", False, False, False),
        ("auto", False, True, True),
        ("yolo", False, False, False),
    ],
)
def test_asks_follows_the_class_threshold(
    mode: str, mutating: bool, destructive: bool, runtime_write: bool
) -> None:
    policy = ApprovalPolicy(mode=ApprovalMode(mode))
    assert policy.asks("read_only", None) is False
    assert policy.asks("mutating", None) is mutating
    assert policy.asks("destructive", None) is destructive
    assert policy.asks("runtime", {"writes_disk": "true"}) is runtime_write
    # A runtime tool that neither writes nor executes is not approval-gated.
    assert policy.asks("runtime", None) is False


def test_default_asks_all_gated_classes_when_a_backend_is_configured() -> None:
    policy = ApprovalPolicy(mode=ApprovalMode.DEFAULT, webhook=True)
    assert policy.asks("mutating", None) is True
    assert policy.asks("destructive", None) is True


def test_only_yolo_auto_approves() -> None:
    yolo = ApprovalPolicy(mode=ApprovalMode.YOLO)
    assert yolo.auto_approves("destructive", None) is True
    assert yolo.auto_approves("runtime", {"executes_code": "true"}) is True
    assert yolo.auto_approves("read_only", None) is False
    assert ApprovalPolicy(mode=ApprovalMode.AUTO).auto_approves("destructive", None) is False


def test_the_mode_is_session_state_not_persisted() -> None:
    """#978: a restart rebuilds the policy from env/CLI, never the dock's change."""
    config = ServerConfig()
    policy = ApprovalPolicy.from_config(config)
    policy.mode = ApprovalMode.YOLO
    assert config.approval_mode is ApprovalMode.DEFAULT
    assert ApprovalPolicy.from_config(config).mode is ApprovalMode.DEFAULT

    applied = apply_approval_mode(config, "yolo")
    assert config.approval_mode is ApprovalMode.DEFAULT
    assert applied.approval_mode is ApprovalMode.YOLO


# --- environment and precedence -------------------------------------------


def test_from_env_defaults_to_default(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_approval_env(monkeypatch)
    config = ServerConfig.from_env()
    assert config.approval_mode is ApprovalMode.DEFAULT
    assert config.approval_mode_source == "default"


def test_from_env_reads_the_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_approval_env(monkeypatch)
    monkeypatch.setenv(APPROVAL_MODE_ENV, "AUTO")
    config = ServerConfig.from_env()
    assert config.approval_mode is ApprovalMode.AUTO
    assert config.approval_mode_source == "env"


def test_from_env_rejects_an_unknown_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_approval_env(monkeypatch)
    monkeypatch.setenv(APPROVAL_MODE_ENV, "bypass")
    with pytest.raises(ValueError, match="ask, default, auto, yolo"):
        ServerConfig.from_env()


def test_from_env_maps_the_legacy_require_flag_to_ask(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_approval_env(monkeypatch)
    monkeypatch.setenv("GODOT_MCP_APPROVAL_REQUIRE", "true")
    config = ServerConfig.from_env()
    assert config.approval_mode is ApprovalMode.ASK
    assert config.approval_mode_source == "legacy_require"
    assert config.approval_require is True


def test_an_explicit_mode_wins_over_the_legacy_require_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_approval_env(monkeypatch)
    monkeypatch.setenv("GODOT_MCP_APPROVAL_REQUIRE", "true")
    monkeypatch.setenv(APPROVAL_MODE_ENV, "yolo")
    config = ServerConfig.from_env()
    assert config.approval_mode is ApprovalMode.YOLO
    assert config.approval_mode_source == "env"


def test_cli_flag_forms() -> None:
    assert _approval_mode_flag(["--approval-mode", "yolo"]) == "yolo"
    assert _approval_mode_flag(["--approval-mode=ask"]) == "ask"
    assert _approval_mode_flag([]) is None
    assert _approval_mode_flag(["config", "--client", "cursor"]) is None


def test_cli_flag_without_a_value_is_an_error() -> None:
    with pytest.raises(ValueError, match="needs a value"):
        _approval_mode_flag(["--approval-mode"])
    with pytest.raises(ValueError, match="needs a value"):
        _approval_mode_flag(["--approval-mode="])


def test_cli_mode_overrides_the_env_mode() -> None:
    config = ServerConfig(approval_mode=ApprovalMode.AUTO, approval_mode_source="env")
    applied = apply_approval_mode(config, "yolo")
    assert applied.approval_mode is ApprovalMode.YOLO
    assert applied.approval_mode_source == "cli"


def test_no_cli_mode_keeps_the_configured_mode() -> None:
    config = ServerConfig(approval_mode=ApprovalMode.AUTO, approval_mode_source="env")
    applied = apply_approval_mode(config, None)
    assert applied is config


# --- startup reporting ------------------------------------------------------


def test_startup_log_names_the_mode_and_source(caplog: pytest.LogCaptureFixture) -> None:
    config = ServerConfig(approval_mode=ApprovalMode.YOLO, approval_mode_source="cli")
    with caplog.at_level("INFO", logger="mcp_server.main"):
        log_startup(config)

    record = next(r for r in caplog.records if r.message == "starting godot-mcp")
    assert record.__dict__["approval_mode"] == "yolo"
    assert record.__dict__["approval_mode_source"] == "cli"


def test_startup_warns_when_the_legacy_require_flag_is_set(
    caplog: pytest.LogCaptureFixture,
) -> None:
    config = ServerConfig(approval_require=True, approval_mode=ApprovalMode.ASK)
    with caplog.at_level("WARNING", logger="mcp_server.main"):
        log_startup(config)

    assert any("deprecated" in record.message for record in caplog.records)
