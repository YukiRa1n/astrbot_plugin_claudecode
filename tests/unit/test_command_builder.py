"""Unit tests for hardened headless CommandBuilder."""

from pathlib import Path

from ...infrastructure.process.command_builder import CommandBuilder
from ...models import ClaudeConfig


class TestCommandBuilder:
    """Tests for CommandBuilder headless flags and path boundary rules."""

    def setup_method(self):
        self.builder = CommandBuilder()
        self.workspace = Path("/test/workspace")

    def test_default_omits_task_from_argv_for_stdin_transport(self):
        """默认通过 stdin 传递任务，命令行参数中不暴露 task 文本。"""
        config = ClaudeConfig(auth_token="test")
        task = "- 列表开头任务 & %SECRET%"
        cmd = self.builder.build(
            task=task,
            workspace=self.workspace,
            config=config,
        )

        assert cmd[0] == "claude"
        assert "-p" in cmd
        assert task not in cmd
        assert "--output-format" in cmd
        assert "json" in cmd
        assert "--no-session-persistence" in cmd
        assert "--permission-prompts" in cmd
        assert cmd[cmd.index("--permission-prompts") + 1] == "none"
        assert "--setting-sources" in cmd
        assert cmd[cmd.index("--setting-sources") + 1] == "user"
        assert "--strict-mcp-config" in cmd

    def test_argv_fallback_places_double_dash_strictly_at_end(self):
        """当显式关闭 stdin 传参时，['--', task] 必须位于所有选项之后，绝不能吞掉安全参数。"""
        config = ClaudeConfig(
            auth_token="test",
            allowed_tools=["Read", "Write"],
            max_turns=10,
            model="sonnet",
        )
        cmd = self.builder.build(
            task="- task starting with dash",
            workspace=self.workspace,
            config=config,
            pass_task_via_stdin=False,
        )

        assert cmd[-2:] == ["--", "- task starting with dash"]
        sep_idx = cmd.index("--")
        assert cmd.index("--allowedTools") < sep_idx
        assert cmd.index("--disallowedTools") < sep_idx
        assert cmd.index("--permission-mode") < sep_idx
        assert cmd.index("--max-turns") < sep_idx
        assert cmd.index("--model") < sep_idx

    def test_file_tools_use_cwd_glob_and_protect_control_files(self):
        """文件工具自动展开为 ./** 白名单，并显式封禁 .claude/.git/hooks/.mcp.json 读写。"""
        config = ClaudeConfig(
            auth_token="test",
            allowed_tools=["Bash", "Read", "Write", "Edit", "Glob", "Grep"],
        )
        cmd = self.builder.build("Test", self.workspace, config)

        tools_arg = cmd[cmd.index("--tools") + 1]
        assert tools_arg == "Bash,Read,Write,Edit,Glob,Grep"

        allowed = cmd[cmd.index("--allowedTools") + 1].split(",")
        assert "Bash" in allowed
        assert "Read(./**)" in allowed
        assert "Write(./**)" in allowed
        assert "Edit(./**)" in allowed
        assert "Glob(./**)" in allowed
        assert "Grep(./**)" in allowed
        assert "Read" not in allowed
        assert "Write" not in allowed

        # Single merged --disallowedTools flag
        assert cmd.count("--disallowedTools") == 1
        disallowed = cmd[cmd.index("--disallowedTools") + 1].split(",")
        assert "Write(./.claude/**)" in disallowed
        assert "Edit(./.claude/**)" in disallowed
        assert "Read(./.claude/**)" in disallowed
        assert "Write(./.git/hooks/**)" in disallowed
        assert "Write(./.mcp.json)" in disallowed
        # PowerShell was not in allowed_tools, so it must be disallowed
        assert "PowerShell" in disallowed
        assert "Bash" not in disallowed

    def test_empty_allowed_tools_fails_closed(self):
        """显式清空 allowed_tools=[] 时必须传 --tools '' 禁用全部内置工具，禁止全开。"""
        config = ClaudeConfig(auth_token="test", allowed_tools=[])
        cmd = self.builder.build("Test", self.workspace, config)

        idx = cmd.index("--tools")
        assert cmd[idx + 1] == ""
        assert "--allowedTools" not in cmd

    def test_omitted_shell_tools_are_blocked(self):
        """未包含 Bash 时自动加入 --disallowedTools。"""
        config = ClaudeConfig(auth_token="test", allowed_tools=["Read", "Write"])
        cmd = self.builder.build("Test", self.workspace, config)

        disallowed = cmd[cmd.index("--disallowedTools") + 1].split(",")
        assert "Bash" in disallowed
        assert "PowerShell" in disallowed

    def test_add_dirs_use_double_slash_claude_rule_syntax(self):
        """add_dirs 使用 Claude Code 规范的 //abs/path/** 语法并同步保护其控制文件。"""
        config = ClaudeConfig(
            auth_token="test",
            allowed_tools=["Read", "Write"],
            add_dirs=["C:\\Users\\me\\extra", "/data/shared"],
        )
        cmd = self.builder.build("Test", self.workspace, config)

        assert cmd.count("--add-dir") == 2
        allowed = cmd[cmd.index("--allowedTools") + 1].split(",")
        assert "Read(//C:/Users/me/extra/**)" in allowed
        assert "Write(//C:/Users/me/extra/**)" in allowed
        assert "Read(//data/shared/**)" in allowed

        disallowed = cmd[cmd.index("--disallowedTools") + 1].split(",")
        assert "Write(//C:/Users/me/extra/.claude/**)" in disallowed
        assert "Write(//data/shared/.git/hooks/**)" in disallowed

    def test_user_disallowed_tools_merged_single_flag(self):
        """用户配置的 disallowed_tools 与内置安全黑名单合并为单个参数，避免互相覆盖。"""
        config = ClaudeConfig(
            auth_token="test",
            allowed_tools=["Read", "WebFetch"],
            disallowed_tools=["WebFetch(domain:evil.example)"],
        )
        cmd = self.builder.build("Test", self.workspace, config)

        assert cmd.count("--disallowedTools") == 1
        disallowed = cmd[cmd.index("--disallowedTools") + 1].split(",")
        assert "WebFetch(domain:evil.example)" in disallowed
        assert "Write(./.claude/**)" in disallowed

    def test_default_permission_mode_maps_to_dont_ask(self):
        """无头默认与 'default' 映射为 dontAsk（配合白名单放行工作区操作、拒绝越界）。"""
        for raw in (None, "", "default", "dontAsk"):
            config = ClaudeConfig(auth_token="test", permission_mode=raw)
            cmd = self.builder.build("Test", self.workspace, config)
            assert cmd[cmd.index("--permission-mode") + 1] == "dontAsk"

    def test_explicit_permission_mode_respected(self):
        for mode in ("acceptEdits", "plan", "bypassPermissions"):
            config = ClaudeConfig(auth_token="test", permission_mode=mode)
            cmd = self.builder.build("Test", self.workspace, config)
            assert cmd[cmd.index("--permission-mode") + 1] == mode

    def test_settings_file_and_model_and_max_turns(self):
        settings_path = Path("/data/.sandbox/sandbox_settings.json")
        config = ClaudeConfig(
            auth_token="test",
            model="claude-sonnet-4-5",
            max_turns=12,
        )
        cmd = self.builder.build(
            "Test", self.workspace, config, settings_file=settings_path
        )
        assert cmd[cmd.index("--settings") + 1] == str(settings_path)
        assert cmd[cmd.index("--model") + 1] == "claude-sonnet-4-5"
        assert cmd[cmd.index("--max-turns") + 1] == "12"
