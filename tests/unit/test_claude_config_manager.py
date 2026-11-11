"""Unit tests for ClaudeConfigManager external isolation & type safety."""

import json
from pathlib import Path

from ...claude_config import ClaudeConfigManager, safe_bool, safe_int
from ...models import DEFAULT_ALLOWED_TOOLS, ClaudeConfig


class TestClaudeConfigManager:
    """Tests for credential isolation outside workspace and safe parsing."""

    def test_not_isolated_when_no_credentials(self, tmp_path: Path):
        ws = tmp_path / "workspace"
        config = ClaudeConfig(auth_token="", api_key="")
        mgr = ClaudeConfigManager(config, workspace=ws, data_dir=tmp_path)
        assert mgr.is_isolated is False
        assert mgr.get_execution_env() == {}

    def test_isolated_uses_claude_config_dir_outside_workspace(self, tmp_path: Path):
        ws = tmp_path / "workspace"
        ws.mkdir()
        config = ClaudeConfig(
            auth_token="tok-123",
            api_base_url="https://api.example.com",
            model="sonnet",
            timeout_seconds=120,
        )
        mgr = ClaudeConfigManager(config, workspace=ws, data_dir=tmp_path)
        assert mgr.is_isolated is True

        env = mgr.get_execution_env()
        assert "USERPROFILE" not in env
        assert "HOME" not in env
        assert env == {"CLAUDE_CONFIG_DIR": str(tmp_path / ".claude_isolated")}

        res = mgr.apply_config()
        assert res.is_ok()

        # Secrets live outside workspace/
        assert not (ws / ".claude" / "settings.json").exists()
        settings_path = tmp_path / ".claude_isolated" / "settings.json"
        assert settings_path.is_file()
        data = json.loads(settings_path.read_text(encoding="utf-8"))
        assert data["env"]["ANTHROPIC_AUTH_TOKEN"] == "tok-123"
        assert data["env"]["ANTHROPIC_BASE_URL"] == "https://api.example.com"
        assert data["env"]["API_TIMEOUT_MS"] == "120000"

    def test_legacy_workspace_secrets_are_scrubbed_on_apply(self, tmp_path: Path):
        ws = tmp_path / "workspace"
        legacy_dir = ws / ".claude"
        legacy_dir.mkdir(parents=True)
        legacy_settings = legacy_dir / "settings.json"
        legacy_settings.write_text('{"env":{"ANTHROPIC_API_KEY":"leak"}}', encoding="utf-8")
        legacy_claude_json = ws / ".claude.json"
        legacy_claude_json.write_text("{}", encoding="utf-8")

        mgr = ClaudeConfigManager(ClaudeConfig(), workspace=ws, data_dir=tmp_path)
        assert mgr.apply_config().is_ok()
        assert not legacy_settings.exists()
        assert not legacy_claude_json.exists()

    def test_base_url_alone_does_not_isolate(self, tmp_path: Path):
        config = ClaudeConfig(api_base_url="https://proxy.example.com")
        mgr = ClaudeConfigManager(config, workspace=tmp_path / "ws", data_dir=tmp_path)
        assert mgr.is_isolated is False

    def test_from_plugin_config_type_coercion_and_fail_closed_tools(self, tmp_path: Path):
        mgr_default = ClaudeConfigManager.from_plugin_config(
            {"timeout_seconds": "240", "max_turns": "20"},
            workspace=tmp_path / "ws",
            data_dir=tmp_path,
        )
        assert mgr_default.config.timeout_seconds == 240
        assert mgr_default.config.max_turns == 20
        assert mgr_default.config.allowed_tools == list(DEFAULT_ALLOWED_TOOLS)

        mgr_empty_tools = ClaudeConfigManager.from_plugin_config(
            {"allowed_tools": "   "},
            workspace=tmp_path / "ws",
            data_dir=tmp_path,
        )
        assert mgr_empty_tools.config.allowed_tools == []

    def test_safe_bool_and_safe_int_helpers(self):
        assert safe_bool("false", True) is False
        assert safe_bool("0", True) is False
        assert safe_bool("true", False) is True
        assert safe_bool(False, True) is False
        assert safe_int("42", 10) == 42
        assert safe_int(True, 10) == 10
        assert safe_int("bad", 10) == 10
