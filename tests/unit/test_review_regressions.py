"""Regression coverage for shell isolation, path rules, and executor shutdown."""

import asyncio
import json
import sys
from unittest.mock import AsyncMock

import pytest

from ...application.executor import ClaudeExecutor
from ...claude_config import ClaudeConfigManager
from ...infrastructure.process.command_builder import CommandBuilder
from ...infrastructure.process.process_runner import ProcessRunner
from ...infrastructure.sandbox import SandboxManager
from ...main import _resolve_safe_workspace
from ...models import ClaudeConfig, ErrorCode


@pytest.mark.parametrize("mode", ["auto", "strict"])
@pytest.mark.parametrize(
    "tools",
    [None, ["Bash"], ["Bash(*)"], ["Bash(python *)"], ["PowerShell(Get-Content *)"]],
)
async def test_shell_requires_filesystem_sandbox(tmp_path, mode, tools):
    cfg = ClaudeConfig(sandbox_mode=mode, allowed_tools=tools)
    mgr = ClaudeConfigManager(cfg, workspace=tmp_path / "workspace", data_dir=tmp_path)
    sb = SandboxManager(tmp_path, tmp_path / "workspace", mode=mode)
    sb._backend = "windows-job"
    runner = AsyncMock()
    executor = ClaudeExecutor(tmp_path / "workspace", mgr, sb, process_runner=runner)

    result = await executor.execute_typed("Must not start an unisolated shell")

    assert result.unwrap_err().code == ErrorCode.SANDBOX_UNAVAILABLE
    runner.run.assert_not_awaited()


@pytest.mark.parametrize("backend", ["bwrap", "seatbelt"])
def test_filesystem_backends_allow_scoped_shell_rules(tmp_path, backend):
    sb = SandboxManager(tmp_path, tmp_path / "workspace", mode="strict")
    sb._backend = backend
    assert sb.check_strict_requirements(["Bash(python *)"]) is None


@pytest.mark.parametrize("mode", ["auto", "strict", "off"])
def test_file_only_and_explicit_off_modes(tmp_path, mode):
    sb = SandboxManager(tmp_path, tmp_path / "workspace", mode=mode)
    assert sb.check_strict_requirements(["Read", "Write"]) is None
    assert sb.check_strict_requirements([]) is None
    settings = json.loads(sb.write_claude_sandbox_settings().read_text())
    assert settings["sandbox"]["allowUnsandboxedCommands"] is (mode == "off")
    if mode == "off":
        assert sb.check_strict_requirements(["Bash(*)"]) is None


@pytest.mark.parametrize(
    "name",
    [
        ".",
        "./",
        ".claude_isolated",
        ".claude_isolated/nested",
        ".sandbox",
        ".sandbox/tmp",
    ],
)
def test_workspace_cannot_overlap_plugin_internal_data(tmp_path, name):
    resolved = _resolve_safe_workspace(tmp_path, name)
    assert resolved == (tmp_path / "workspace").resolve()
    assert resolved != tmp_path.resolve()


def test_workspace_aliases_cannot_expose_protected_data(tmp_path):
    protected = tmp_path / ".claude_isolated"
    protected.mkdir()
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(protected, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Directory symlinks unavailable: {exc}")
    assert (
        _resolve_safe_workspace(tmp_path, "alias") == (tmp_path / "workspace").resolve()
    )
    (tmp_path / "workspace").rmdir()
    (tmp_path / "workspace").symlink_to(protected, target_is_directory=True)
    with pytest.raises(RuntimeError, match="protected plugin data"):
        _resolve_safe_workspace(tmp_path, "alias")


def test_tool_exposure_and_file_permission_rules_use_separate_names(tmp_path):
    cfg = ClaudeConfig(
        allowed_tools=["Write(./src/**)", "Glob(./docs/**)", "Grep"],
        disallowed_tools=["Write(./src/secret.txt)", "Grep(./private/**)", "Write"],
    )
    cmd = CommandBuilder().build("Review", tmp_path, cfg)
    assert cmd[cmd.index("--tools") + 1] == "Write,Glob,Grep"
    allowed = cmd[cmd.index("--allowedTools") + 1].split(",")
    assert allowed == ["Edit(./src/**)", "Read(./docs/**)", "Read(./**)"]
    denied = cmd[cmd.index("--disallowedTools") + 1].split(",")
    assert "Edit(./src/secret.txt)" in denied
    assert "Read(./private/**)" in denied
    assert "Write" in denied


async def test_shutdown_cancels_running_and_queued_calls(tmp_path):
    started = asyncio.Event()
    cleaned_up = asyncio.Event()

    async def run(**_kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            cleaned_up.set()

    runner = AsyncMock()
    runner.run.side_effect = run
    cfg = ClaudeConfig(allowed_tools=[])
    mgr = ClaudeConfigManager(cfg, workspace=tmp_path / "workspace", data_dir=tmp_path)
    executor = ClaudeExecutor(
        tmp_path / "workspace", mgr, process_runner=runner, max_concurrency=1
    )
    first = asyncio.create_task(executor.execute("running"))
    await started.wait()
    queued = asyncio.create_task(executor.execute("queued"))
    await asyncio.sleep(0)

    await executor.shutdown()

    assert cleaned_up.is_set()
    assert first.cancelled() and queued.cancelled()
    assert runner.run.await_count == 1
    assert not executor._execution_tasks
    after = await executor.execute_typed("after shutdown")
    assert after.unwrap_err().code == ErrorCode.CANCELLED
    await executor.shutdown()
    assert runner.run.await_count == 1


async def test_shutdown_waits_for_real_process_cleanup(tmp_path):
    cfg = ClaudeConfig(allowed_tools=[], sandbox_mode="off")
    mgr = ClaudeConfigManager(cfg, workspace=tmp_path / "workspace", data_dir=tmp_path)
    runner = ProcessRunner()
    started_file = tmp_path / "started.txt"
    queued_file = tmp_path / "queued.txt"
    builder = AsyncMock()
    builder.build = lambda **kwargs: [
        sys.executable,
        "-c",
        (
            f"from pathlib import Path; Path({str(started_file)!r}).write_text('started'); "
            "import time; time.sleep(30)"
            if kwargs["task"] == "running"
            else f"from pathlib import Path; Path({str(queued_file)!r}).write_text('queued')"
        ),
    ]
    executor = ClaudeExecutor(
        tmp_path / "workspace",
        mgr,
        command_builder=builder,
        process_runner=runner,
        max_concurrency=1,
    )
    first = asyncio.create_task(executor.execute("running"))
    queued = None
    try:
        for _ in range(500):
            if started_file.exists():
                break
            if first.done():
                pytest.fail(f"Child failed before startup: {first.result()}")
            await asyncio.sleep(0.02)
        else:
            pytest.fail("Child did not start within 10 seconds")
        queued = asyncio.create_task(executor.execute("queued"))
        await asyncio.sleep(0)
        await executor.shutdown()
        assert first.cancelled() and queued.cancelled()
        assert not queued_file.exists()
        assert not runner._active_job_cancels
        assert not runner._active_procs
    finally:
        await executor.shutdown()
        await asyncio.gather(
            first, *([queued] if queued else []), return_exceptions=True
        )
