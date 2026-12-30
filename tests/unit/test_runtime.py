"""Unit tests for the runtime loop parser and binary discovery (issue #13)."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from mcp_server.config import ServerConfig
from mcp_server.runtime import GodotRunner, RunOutput, find_godot_binary, summarize_run


def test_summarize_classifies_errors_warnings_output() -> None:
    stdout = "\n".join(
        [
            "Godot Engine v4.6.3.stable - https://godotengine.org",
            "RUNTIME_PROBE_OK",
            "SCRIPT ERROR: Invalid call. at: res://player.gd:42",
            "WARNING: deprecated thing used",
        ]
    )
    result = summarize_run(RunOutput(command=["godot"], stdout=stdout, exit_code=0))

    assert result.ran is True
    assert result.exit_code == 0
    assert len(result.errors) == 1
    assert result.errors[0].type == "error"
    assert result.errors[0].source == "res://player.gd"
    assert result.errors[0].line == 42
    assert len(result.warnings) == 1
    assert "RUNTIME_PROBE_OK" in result.output


def test_summarize_merges_stdout_and_stderr() -> None:
    out = RunOutput(command=["godot"], stdout="hello", stderr="ERROR: boom", exit_code=1)
    result = summarize_run(out)
    assert "hello" in result.output
    assert len(result.errors) == 1


def test_summarize_marks_timeout() -> None:
    out = RunOutput(command=["godot"], stdout="", timed_out=True, exit_code=None)
    result = summarize_run(out)
    assert result.timed_out is True
    assert result.exit_code is None


def test_find_godot_binary_uses_config() -> None:
    config = ServerConfig(godot_bin=sys.executable)  # any real file
    assert find_godot_binary(config) == sys.executable


def test_find_godot_binary_falls_back_to_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("mcp_server.runtime.shutil.which", lambda name: "/usr/bin/godot")
    monkeypatch.setattr("mcp_server.runtime._MAC_APP", Path("/does/not/exist"))
    assert find_godot_binary(ServerConfig()) == "/usr/bin/godot"


def test_find_godot_binary_none_when_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("mcp_server.runtime.shutil.which", lambda name: None)
    monkeypatch.setattr("mcp_server.runtime._MAC_APP", Path("/does/not/exist"))
    assert find_godot_binary(ServerConfig()) is None


def test_check_shader_passes_path_as_user_arg_not_source(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    runner = GodotRunner(ServerConfig(), binary="/bin/true")
    seen: dict[str, object] = {}

    async def fake_exec(
        command: list[str | None], timeout: float, cwd: str | None = None
    ) -> RunOutput:
        cmd = [c for c in command if c is not None]
        runner_name = cmd[cmd.index("--script") + 1]
        seen["command"] = cmd
        runner_path = project / runner_name
        seen["mode"] = runner_path.stat().st_mode & 0o777
        seen["source"] = runner_path.read_text(encoding="utf-8")
        return RunOutput(command=cmd)

    runner._exec = fake_exec  # type: ignore[method-assign]
    payload = 'res://x"); var marker := "PWNED"; #'
    asyncio.run(runner.check_shader(str(project), payload, 5.0))

    cmd = seen["command"]
    source = seen["source"]
    assert isinstance(cmd, list) and isinstance(source, str)
    assert payload not in source
    assert "OS.get_cmdline_user_args()" in source
    assert "--" in cmd
    assert cmd[cmd.index("--") + 1 :] == [payload]
    if sys.platform != "win32":
        assert seen["mode"] == 0o600
    assert not list(project.glob(".mcp_shader_check_*"))


def test_run_handles_unlaunchable_binary(tmp_path: Path) -> None:
    # A real-but-non-executable file: launching it raises OSError, which run()
    # must convert into a structured error (no exception escapes).
    fake = tmp_path / "not_godot"
    fake.write_text("not an executable")
    runner = GodotRunner(ServerConfig(godot_bin=str(fake)))
    output = asyncio.run(runner.run(str(tmp_path), None, timeout=5.0))
    assert "ERROR" in output.stderr
    assert summarize_run(output).errors  # structured, not an exception
