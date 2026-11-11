"""Regression tests for plugin integrity, timeout/cancellation cleanup, and ACLs."""

import asyncio
import importlib.util
import logging
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

if "astrbot" not in sys.modules:
    astrbot_mod = types.ModuleType("astrbot")
    api_mod = types.ModuleType("astrbot.api")
    event_mod = types.ModuleType("astrbot.api.event")
    star_mod = types.ModuleType("astrbot.api.star")
    api_mod.logger = logging.getLogger("astrbot")

    class _AstrBotConfig(dict):
        pass

    api_mod.AstrBotConfig = _AstrBotConfig

    class _Star:
        def __init__(self, context=None):
            pass

    class _Context:
        pass

    class _StarTools:
        @staticmethod
        def get_data_dir(*_args, **_kwargs):
            import tempfile

            return Path(tempfile.gettempdir())

    class _filter:
        class llm_tool:
            def __init__(self, *args, **kwargs):
                pass

            def __call__(self, func):
                return func

    event_mod.filter = _filter
    event_mod.AstrMessageEvent = MagicMock
    star_mod.Star = _Star
    star_mod.Context = _Context
    star_mod.StarTools = _StarTools
    astrbot_mod.api = api_mod
    sys.modules["astrbot"] = astrbot_mod
    sys.modules["astrbot.api"] = api_mod
    sys.modules["astrbot.api.event"] = event_mod
    sys.modules["astrbot.api.star"] = star_mod


def _load_module_from_file(module_name: str, file_path: Path):
    spec = importlib.util.spec_from_file_location(module_name, file_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


_plugin_root = Path(__file__).resolve().parent.parent
models = _load_module_from_file("claudecode_models", _plugin_root / "models.py")


class TestPluginMetadataAndRegistration:
    """Verify plugin version consistency and absence of deprecated @register."""

    def test_version_matches_across_files(self):
        main_content = (_plugin_root / "main.py").read_text(encoding="utf-8")
        init_content = (_plugin_root / "__init__.py").read_text(encoding="utf-8")
        meta_content = (_plugin_root / "metadata.yaml").read_text(encoding="utf-8")
        assert 'VERSION = "3.0.0"' in main_content
        assert '__version__ = "3.0.0"' in init_content
        assert "version: 3.0.0" in meta_content

    def test_deprecated_register_decorator_removed(self):
        """@register without repo overwrites metadata.yaml repo with None; must not be used."""
        main_content = (_plugin_root / "main.py").read_text(encoding="utf-8")
        assert "@register(" not in main_content


class TestClaudeMdWriteProtection:
    """Verify CLAUDE.md is written strictly to workspace, never ~/.claude/."""

    def test_workspace_only_claude_md(self):
        content = (_plugin_root / "main.py").read_text(encoding="utf-8")
        assert 'Path.home() / ".claude"' not in content
        assert "~/.claude/CLAUDE.md" not in content
        assert 'self.workspace / "CLAUDE.md"' in content


class TestProcessRunnerLifecycleCleanup:
    """Verify ProcessRunner terminates subprocesses on BOTH TimeoutError and CancelledError."""

    @pytest.mark.asyncio
    async def test_kills_process_on_timeout(self):
        parent_dir = str(_plugin_root.parent)
        if parent_dir not in sys.path:
            sys.path.insert(0, parent_dir)

        mock_proc = MagicMock()
        mock_proc.pid = None
        mock_proc.communicate = AsyncMock(side_effect=asyncio.TimeoutError())
        mock_proc.kill = MagicMock()
        mock_proc.wait = AsyncMock()

        with patch(
            "asyncio.create_subprocess_exec", AsyncMock(return_value=mock_proc)
        ):
            from astrbot_plugin_claudecode.infrastructure.process.process_runner import (
                ProcessRunner,
            )

            runner = ProcessRunner(use_windows_job=False)
            with pytest.raises(asyncio.TimeoutError):
                await runner.run(
                    cmd_args=["claude", "-p"],
                    cwd=Path("."),
                    timeout=1,
                )

        mock_proc.kill.assert_called_once()
        mock_proc.wait.assert_called_once()

    @pytest.mark.asyncio
    async def test_kills_process_on_cancelled_error(self):
        """AstrBot tool_call_timeout cancels the coroutine via CancelledError (BaseException)."""
        parent_dir = str(_plugin_root.parent)
        if parent_dir not in sys.path:
            sys.path.insert(0, parent_dir)

        mock_proc = MagicMock()
        mock_proc.pid = None
        mock_proc.communicate = AsyncMock(side_effect=asyncio.CancelledError())
        mock_proc.kill = MagicMock()
        mock_proc.wait = AsyncMock()

        with patch(
            "asyncio.create_subprocess_exec", AsyncMock(return_value=mock_proc)
        ):
            from astrbot_plugin_claudecode.infrastructure.process.process_runner import (
                ProcessRunner,
            )

            runner = ProcessRunner(use_windows_job=False)
            with pytest.raises(asyncio.CancelledError):
                await runner.run(
                    cmd_args=["claude", "-p"],
                    cwd=Path("."),
                    timeout=30,
                )

        mock_proc.kill.assert_called_once()
        mock_proc.wait.assert_called_once()


class TestOwnerOnlyPermissions:
    """Verify owner-only permission helper works on both Windows and POSIX."""

    def test_windows_icacls_succeeds_without_quote_error(self, tmp_path: Path):
        from astrbot_plugin_claudecode.infrastructure.sandbox import (
            set_owner_only_permissions,
        )

        secret_file = tmp_path / "settings.json"
        secret_file.write_text('{"env":{}}', encoding="utf-8")
        set_owner_only_permissions(secret_file)
        # File must remain readable and writable by current user
        assert secret_file.read_text(encoding="utf-8") == '{"env":{}}'
        secret_file.write_text('{"env":{"ok":"1"}}', encoding="utf-8")


class TestDomainErrorsReExport:
    """Verify domain.errors re-exports identical symbols from models."""

    def test_reexported_names_are_identical(self):
        from astrbot_plugin_claudecode import models as pkg_models
        from astrbot_plugin_claudecode.domain import errors as domain_errors

        for name in (
            "DomainError",
            "ErrorCode",
            "ValidationError",
            "ExecutionError",
            "IOError",
            "DomainResult",
            "Result",
            "Ok",
            "Err",
            "ok",
            "err",
        ):
            assert getattr(domain_errors, name) is getattr(pkg_models, name)
