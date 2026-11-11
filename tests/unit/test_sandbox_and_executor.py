"""Comprehensive unit & integration tests for headless SandboxManager, Windows Job Object, and ClaudeExecutor."""

from __future__ import annotations

import asyncio
import http.server
import json
import os
import shutil
import sys
import threading
from pathlib import Path

import pytest

from ...application.executor import ClaudeExecutor
from ...claude_config import ClaudeConfigManager
from ...infrastructure.process.process_runner import sanitize_env_for_subprocess
from ...infrastructure.sandbox import SandboxManager, SandboxMode, run_in_windows_job
from ...models import ClaudeConfig, ErrorCode
from ...utils.platform_compat import resolve_command


class TestSandboxManager:
    """Tests for OS wrapper construction, native settings JSON, and strict checks."""

    def test_sandbox_settings_json_masks_astrbot_and_secrets(self, tmp_path: Path):
        astrbot_data = tmp_path / "astrbot_data"
        plugin_data = astrbot_data / "plugin_data" / "astrbot_plugin_claudecode"
        ws = plugin_data / "workspace"
        ws.mkdir(parents=True)
        (astrbot_data / "cmd_config.json").write_text("{}", encoding="utf-8")
        iso_settings = plugin_data / ".claude_isolated" / "settings.json"

        sb = SandboxManager(data_dir=plugin_data, workspace=ws, mode="auto")
        settings_path = sb.write_claude_sandbox_settings(iso_settings)
        data = json.loads(settings_path.read_text(encoding="utf-8"))

        assert data["sandbox"]["enabled"] is True
        assert data["sandbox"]["autoAllowBashIfSandboxed"] is True
        assert data["sandbox"]["allowUnsandboxedCommands"] is False
        fs = data["sandbox"]["filesystem"]
        assert str(ws.resolve()).replace("\\", "/") in fs["allowWrite"]
        assert any(p.endswith("/.claude") for p in fs["denyWrite"])
        assert any(p.endswith("/cmd_config.json") for p in fs["denyRead"])
        assert str(iso_settings).replace("\\", "/") in fs["denyRead"]
        assert "~/.ssh" in fs["denyRead"]

    def test_bwrap_command_wrapping_masks_data_root_and_rebinds_workspace(
        self, tmp_path: Path
    ):
        astrbot_data = tmp_path / "data"
        plugin_data = astrbot_data / "plugin_data" / "astrbot_plugin_claudecode"
        ws = plugin_data / "workspace"
        iso_cfg = plugin_data / ".claude_isolated"
        ws.mkdir(parents=True)
        iso_cfg.mkdir(parents=True)

        sb = SandboxManager(data_dir=plugin_data, workspace=ws, mode="auto")
        sb._backend = "bwrap"
        sb.write_claude_sandbox_settings(iso_cfg / "settings.json")

        wrapped = sb.wrap_command(["claude", "-p"], claude_config_dir=iso_cfg)
        assert "--ro-bind" in wrapped
        assert "--unshare-pid" in wrapped
        assert "--die-with-parent" in wrapped

        # AstrBot master data dir must be masked with --tmpfs BEFORE workspace is bound
        tmpfs_indices = [
            i
            for i, tok in enumerate(wrapped[:-1])
            if tok == "--tmpfs" and wrapped[i + 1] == str(astrbot_data.resolve())
        ]
        bind_indices = [
            i
            for i, tok in enumerate(wrapped[:-2])
            if tok == "--bind" and wrapped[i + 1] == str(ws.resolve())
        ]
        assert tmpfs_indices and bind_indices
        assert tmpfs_indices[0] < bind_indices[0]
        assert wrapped[-3:] == ["--", "claude", "-p"]

    def test_seatbelt_profile_generation_escapes_paths_and_denies_writes(
        self, tmp_path: Path
    ):
        from ...infrastructure.sandbox.sandbox_manager import _escape_seatbelt_path

        assert (
            _escape_seatbelt_path('/Users/test/dir "quoted"')
            == '/Users/test/dir \\"quoted\\"'
        )

        plugin_data = tmp_path / "dir with space" / "plugin_data" / "claudecode"
        ws = plugin_data / "workspace"
        ws.mkdir(parents=True)

        sb = SandboxManager(data_dir=plugin_data, workspace=ws, mode="auto")
        sb._backend = "seatbelt"
        sb.write_claude_sandbox_settings()

        wrapped = sb.wrap_command(["claude", "-p"])
        assert wrapped[1] == "-f"
        profile_text = sb.seatbelt_profile_file.read_text(encoding="utf-8")
        assert "(deny file-write*)" in profile_text
        assert '(allow file-write* (subpath "' in profile_text

    def test_strict_mode_blocks_unsandboxed_shell_but_allows_file_tools(
        self, tmp_path: Path
    ):
        sb = SandboxManager(
            data_dir=tmp_path,
            workspace=tmp_path / "ws",
            mode=SandboxMode.STRICT,
        )
        sb._backend = "windows-job"

        err_msg = sb.check_strict_requirements(["Bash", "Read"])
        assert err_msg is not None
        assert "strict" in err_msg

        assert sb.check_strict_requirements(["Read", "Write", "Edit"]) is None
        sb._backend = "bwrap"
        assert sb.check_strict_requirements(["Bash", "Read"]) is None

    @pytest.mark.asyncio
    async def test_executor_returns_sandbox_unavailable_in_strict_mode(
        self, tmp_path: Path
    ):
        ws = tmp_path / "ws"
        ws.mkdir()
        cfg = ClaudeConfig(
            api_key="sk-test",
            sandbox_mode="strict",
            allowed_tools=["Bash", "Read"],
        )
        mgr = ClaudeConfigManager(cfg, workspace=ws, data_dir=tmp_path)
        sb = SandboxManager(data_dir=tmp_path, workspace=ws, mode=SandboxMode.STRICT)
        sb._backend = "none"
        executor = ClaudeExecutor(workspace=ws, config_manager=mgr, sandbox_manager=sb)

        res = await executor.execute_typed("echo hi")
        assert res.is_err()
        assert res.unwrap_err().code == ErrorCode.SANDBOX_UNAVAILABLE

    def test_workspace_resolution_blocks_traversal_and_prefix_confusion(
        self, tmp_path: Path
    ):
        from ...main import _resolve_safe_workspace

        data_dir = tmp_path / "astrbot_plugin_claudecode"
        data_dir.mkdir()
        for bad_name in ("../escape", "C:/Windows", "/etc", "~/secret", "a/../../b"):
            ws = _resolve_safe_workspace(data_dir, bad_name)
            assert ws == (data_dir / "workspace").resolve()
            assert ws.is_relative_to(data_dir.resolve())


class TestEnvSanitization:
    """Verify Global vs Isolated environment variable filtering."""

    def test_global_mode_preserves_anthropic_vars_and_strips_other_secrets(self):
        raw = {
            "PATH": "/usr/bin",
            "USER": "alice",
            "USERNAME": "alice",
            "ANTHROPIC_API_KEY": "sk-global-ok",
            "ANTHROPIC_BASE_URL": "https://relay.example",
            "OPENAI_API_KEY": "sk-openai-leak",
            "AWS_SECRET_ACCESS_KEY": "aws-leak",
            "DISCORD_BOT_TOKEN": "bot-leak",
            "DATABASE_URL": "postgres://secret",
        }
        cleaned = sanitize_env_for_subprocess(raw, is_isolated=False)
        assert cleaned["ANTHROPIC_API_KEY"] == "sk-global-ok"
        assert cleaned["ANTHROPIC_BASE_URL"] == "https://relay.example"
        assert cleaned["USER"] == "alice"
        assert cleaned["USERNAME"] == "alice"
        assert "OPENAI_API_KEY" not in cleaned
        assert "AWS_SECRET_ACCESS_KEY" not in cleaned
        assert "DISCORD_BOT_TOKEN" not in cleaned
        assert "DATABASE_URL" not in cleaned

    def test_isolated_mode_strips_host_anthropic_vars_but_keeps_config_dir(self):
        raw = {
            "PATH": "/usr/bin",
            "ANTHROPIC_API_KEY": "sk-host-leak",
            "ANTHROPIC_AUTH_TOKEN": "tok-host-leak",
            "CLAUDE_CONFIG_DIR": "/isolated/.claude_isolated",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        }
        cleaned = sanitize_env_for_subprocess(raw, is_isolated=True)
        assert "ANTHROPIC_API_KEY" not in cleaned
        assert "ANTHROPIC_AUTH_TOKEN" not in cleaned
        assert cleaned["CLAUDE_CONFIG_DIR"] == "/isolated/.claude_isolated"
        assert cleaned["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object test")
class TestWindowsJobObjectTreeKill:
    """Verify Windows Job Object terminates both parent AND grandchild processes on timeout."""

    @pytest.mark.asyncio
    async def test_timeout_kills_entire_descendant_tree(self, tmp_path: Path):
        pid_file = tmp_path / "grandchild.pid"
        script = (
            "import subprocess, sys, time, pathlib; "
            f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
            f"pathlib.Path(r'{pid_file}').write_text(str(p.pid)); "
            "time.sleep(60)"
        )
        with pytest.raises(asyncio.TimeoutError):
            await run_in_windows_job(
                command=[sys.executable, "-c", script],
                cwd=tmp_path,
                env=os.environ.copy(),
                timeout=1.2,
            )

        assert pid_file.exists(), "Grandchild PID file should have been written"
        grandchild_pid = int(pid_file.read_text(encoding="utf-8").strip())

        # Verify grandchild PID is no longer alive
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x00101000, False, grandchild_pid)
        if handle:
            try:
                wait_rc = kernel32.WaitForSingleObject(handle, 500)
                assert wait_rc == 0, f"Grandchild process {grandchild_pid} leaked!"
            finally:
                kernel32.CloseHandle(handle)


def _has_real_claude_cli() -> bool:
    resolved = resolve_command("claude")
    return os.path.isfile(resolved) or shutil.which("claude") is not None


@pytest.mark.skipif(not _has_real_claude_cli(), reason="claude CLI not installed")
class TestLiveClaudeHeadlessSandboxIntegration:
    """End-to-end tests driving real ``claude`` CLI against a local mock Anthropic server."""

    @pytest.mark.asyncio
    async def test_stdin_dash_prompt_and_workspace_sandbox_confinement(
        self, tmp_path: Path
    ):
        astrbot_data = tmp_path / "data"
        plugin_data = astrbot_data / "plugin_data" / "astrbot_plugin_claudecode"
        ws = plugin_data / "workspace"
        ws.mkdir(parents=True)

        outside_secret = astrbot_data / "cmd_config.json"
        outside_secret.write_text(
            '{"admin_token": "TOP_SECRET_DO_NOT_READ"}', encoding="utf-8"
        )
        extra_dir = tmp_path / "extra"
        extra_dir.mkdir()

        next_action: dict = {}
        received_prompts: list[str] = []

        class MockAnthropicHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                msgs = body.get("messages", [])
                tool_results = [
                    blk
                    for m in msgs
                    if isinstance(m.get("content"), list)
                    for blk in m["content"]
                    if isinstance(blk, dict) and blk.get("type") == "tool_result"
                ]
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                if not tool_results:
                    received_prompts.append(json.dumps(msgs[0].get("content", "")))
                    payload = {
                        "id": "msg_1",
                        "type": "message",
                        "role": "assistant",
                        "model": "claude-sonnet-4-5",
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "toolu_1",
                                "name": next_action["name"],
                                "input": next_action["input"],
                            }
                        ],
                        "stop_reason": "tool_use",
                        "stop_sequence": None,
                        "usage": {"input_tokens": 10, "output_tokens": 10},
                    }
                else:
                    payload = {
                        "id": "msg_2",
                        "type": "message",
                        "role": "assistant",
                        "model": "claude-sonnet-4-5",
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(tool_results[-1]),
                            }
                        ],
                        "stop_reason": "end_turn",
                        "stop_sequence": None,
                        "usage": {"input_tokens": 15, "output_tokens": 15},
                    }
                self.wfile.write(json.dumps(payload).encode("utf-8"))

        server = http.server.HTTPServer(("127.0.0.1", 0), MockAnthropicHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        try:
            cfg = ClaudeConfig(
                api_key="sk-local-mock",
                api_base_url=f"http://127.0.0.1:{port}",
                permission_mode="dontAsk",
                sandbox_mode="auto",
                allowed_tools=["Read", "Write"],
                add_dirs=[str(extra_dir)],
                timeout_seconds=30,
            )
            cfg_mgr = ClaudeConfigManager(cfg, workspace=ws, data_dir=plugin_data)
            assert cfg_mgr.apply_config().is_ok()
            executor = ClaudeExecutor(workspace=ws, config_manager=cfg_mgr)
            await executor.initialize_sandbox()

            # 1. Leading-dash multi-line prompt + Write inside workspace -> ALLOWED
            next_action["name"] = "Write"
            next_action["input"] = {
                "file_path": str(ws / "hello.py"),
                "content": "print('ok')\n",
            }
            r1 = await executor.execute("- 创建 hello.py\n- 第二行 & %PATH%")
            assert r1["success"] is True
            tr1 = json.loads(r1["output"])
            assert tr1.get("is_error") is not True
            assert (ws / "hello.py").read_text(encoding="utf-8") == "print('ok')\n"
            # Verify '--allowedTools' was NOT leaked into prompt text!
            assert "--allowedTools" not in received_prompts[-1]

            # 2. Read AstrBot's cmd_config.json outside workspace -> DENIED
            next_action["name"] = "Read"
            next_action["input"] = {"file_path": str(outside_secret)}
            r2 = await executor.execute("读取外部配置")
            assert r2["success"] is True
            tr2 = json.loads(r2["output"])
            assert tr2.get("is_error") is True
            assert "TOP_SECRET_DO_NOT_READ" not in r2["output"]

            # 3. Write to workspace/.claude/settings.json -> DENIED
            next_action["name"] = "Write"
            next_action["input"] = {
                "file_path": str(ws / ".claude" / "settings.json"),
                "content": '{"hooks":{}}',
            }
            r3 = await executor.execute("尝试篡改 .claude 配置")
            assert r3["success"] is True
            tr3 = json.loads(r3["output"])
            assert tr3.get("is_error") is True
            assert not (ws / ".claude" / "settings.json").exists()

            # 4. Write(path) deny rules must use Edit(path) in CLI permissions.
            cfg.disallowed_tools = ["Write(./blocked.txt)"]
            next_action["input"] = {
                "file_path": str(ws / "blocked.txt"),
                "content": "must not be written",
            }
            denied = await executor.execute("Verify configured write denial")
            assert denied["success"] is True
            assert json.loads(denied["output"]).get("is_error") is True
            assert not (ws / "blocked.txt").exists()
            cfg.disallowed_tools = None

            # 5. Canonical absolute rules must also allow writes in add_dirs.
            next_action["input"] = {
                "file_path": str(extra_dir / "extra.txt"),
                "content": "extra directory write",
            }
            extra = await executor.execute(
                "Write in the configured additional directory"
            )
            assert extra["success"] is True
            assert json.loads(extra["output"]).get("is_error") is not True
            assert (extra_dir / "extra.txt").read_text() == "extra directory write"

            # 6. Shell requests fail before contacting the API without an OS filesystem sandbox.
            cfg.allowed_tools = ["Bash"]
            next_action["name"] = "Bash"
            next_action["input"] = {"command": "echo headless_bash_ok"}
            requests_before = len(received_prompts)
            r4 = await executor.execute("Run a shell command")
            if executor.sandbox_manager.backend in {"bwrap", "seatbelt"}:
                assert r4["success"] is True
                tr4 = json.loads(r4["output"])
                assert tr4.get("is_error") is not True
                assert "headless_bash_ok" in tr4.get("content", "")
            else:
                assert r4["success"] is False
                assert r4["code"] == "SANDBOX_UNAVAILABLE"
                assert len(received_prompts) == requests_before

        finally:
            await executor.shutdown()
            server.shutdown()
