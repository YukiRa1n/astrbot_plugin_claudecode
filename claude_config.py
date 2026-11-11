"""Claude Code configuration & credential isolation manager."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from .infrastructure.config.path_resolver import PathResolver
from .infrastructure.sandbox.sandbox_manager import set_owner_only_permissions
from .models import (
    DEFAULT_ALLOWED_TOOLS,
    DEFAULT_MAX_TURNS,
    DEFAULT_TIMEOUT_SECONDS,
    ClaudeConfig,
    IOError,
    Result,
    err,
    ok,
)

logger = logging.getLogger("astrbot")

# Keep module-level alias for backward compatibility & unit tests
_set_owner_only_permissions = set_owner_only_permissions


def safe_int(value: Any, default: int | None) -> int | None:
    """Safely parse integer config values without crashing on strings/None/bool."""
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    raw = str(value).strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def safe_bool(value: Any, default: bool = False) -> bool:
    """Safely parse boolean config values (handles string 'false'/'0')."""
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off", ""}:
            return False
    return default


class ClaudeConfigManager:
    """Manages Claude Code credentials & isolated ``CLAUDE_CONFIG_DIR``.

    Security design:
    - Isolated credentials live in ``<data_dir>/.claude_isolated`` (OUTSIDE
      ``workspace``) and are injected via ``CLAUDE_CONFIG_DIR``, keeping
      ``HOME``/``USERPROFILE`` intact for toolchains while ensuring plaintext
      API keys never reside inside the agent's working directory.
    - Any legacy ``<workspace>/.claude/settings.json`` left behind by older
      plugin versions is scrubbed during ``apply_config()``.
    """

    def __init__(
        self,
        config: ClaudeConfig,
        workspace: Path | None = None,
        data_dir: Path | None = None,
    ):
        self.config = config
        self.workspace = workspace
        base_data_dir = data_dir or (workspace.parent if workspace else None)
        self.data_dir = base_data_dir

        self.global_resolver = PathResolver()
        if base_data_dir is not None:
            self.isolated_resolver = PathResolver.for_config_dir(
                base_data_dir / ".claude_isolated"
            )
        else:
            self.isolated_resolver = self.global_resolver

        self.is_isolated = bool(config.auth_token or config.api_key)

    @classmethod
    def from_plugin_config(
        cls,
        plugin_config: dict[str, Any],
        workspace: Path | None = None,
        data_dir: Path | None = None,
    ) -> "ClaudeConfigManager":
        """Build ``ClaudeConfigManager`` from raw AstrBot plugin configuration."""

        def get_str(key: str, default: str | None = None) -> str | None:
            val = plugin_config.get(key)
            if val is None:
                return default
            stripped = str(val).strip()
            return stripped if stripped else default

        def split_csv(key: str) -> list[str] | None:
            if key not in plugin_config or plugin_config.get(key) is None:
                return None
            raw = str(plugin_config.get(key) or "")
            return [v.strip() for v in raw.split(",") if v.strip()]

        # Distinguish omitted allowed_tools (use defaults) vs explicit "" (fail-closed [])
        allowed_tools = split_csv("allowed_tools")
        if allowed_tools is None:
            allowed_tools = list(DEFAULT_ALLOWED_TOOLS)

        disallowed_tools = split_csv("disallowed_tools") or None
        add_dirs = split_csv("add_dirs") or None

        config = ClaudeConfig(
            auth_token=get_str("auth_token"),
            api_key=get_str("api_key"),
            api_base_url=get_str("api_base_url"),
            model=get_str("model"),
            allowed_tools=allowed_tools,
            disallowed_tools=disallowed_tools,
            permission_mode=get_str("permission_mode", "dontAsk"),
            sandbox_mode=(get_str("sandbox_mode", "auto") or "auto").lower(),
            add_dirs=add_dirs,
            max_turns=safe_int(plugin_config.get("max_turns"), DEFAULT_MAX_TURNS),
            timeout_seconds=safe_int(
                plugin_config.get("timeout_seconds"), DEFAULT_TIMEOUT_SECONDS
            ),
        )
        return cls(config, workspace=workspace, data_dir=data_dir)

    @property
    def active_config_dir(self) -> Path:
        """Return the active Claude config directory (isolated or global)."""
        if self.is_isolated:
            return self.isolated_resolver.claude_dir
        return self.global_resolver.claude_dir

    @property
    def isolated_settings_file(self) -> Path | None:
        if self.is_isolated:
            return self.isolated_resolver.settings_file
        return None

    def get_execution_env(self) -> dict[str, str]:
        """Return credential-isolation environment variables for ``claude`` CLI."""
        if self.is_isolated and self.data_dir is not None:
            return {"CLAUDE_CONFIG_DIR": str(self.isolated_resolver.claude_dir)}
        return {}

    def _cleanup_legacy_workspace_secrets(self) -> None:
        """Remove legacy ``<workspace>/.claude/settings.json`` containing plaintext keys."""
        if not self.workspace:
            return
        for legacy_rel in (".claude/settings.json", ".claude.json"):
            legacy_file = self.workspace / legacy_rel
            if not legacy_file.is_file():
                continue
            try:
                legacy_file.unlink()
                logger.info(
                    f"[ClaudeConfig] Removed legacy workspace config file: {legacy_file}"
                )
            except OSError as exc:
                logger.warning(
                    f"[ClaudeConfig] Failed to remove legacy config {legacy_file}: {exc}"
                )

    def apply_config(self) -> Result[None, IOError]:
        """Materialize isolated config outside ``workspace`` and scrub legacy files."""
        self._cleanup_legacy_workspace_secrets()

        if not self.is_isolated:
            logger.info("[PROCESS] Mode: Global (Using host Claude login/env)")
            return ok(None)

        target_dir = self.isolated_resolver.claude_dir
        logger.info(f"[ENTRY] apply_config (Isolated CLAUDE_CONFIG_DIR={target_dir})")

        try:
            target_dir.mkdir(parents=True, exist_ok=True)

            env: dict[str, str] = {
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            }
            if self.config.timeout_seconds:
                env["API_TIMEOUT_MS"] = str(self.config.timeout_seconds * 1000)

            if self.config.auth_token:
                env["ANTHROPIC_AUTH_TOKEN"] = self.config.auth_token
            elif self.config.api_key:
                env["ANTHROPIC_API_KEY"] = self.config.api_key

            if self.config.api_base_url:
                env["ANTHROPIC_BASE_URL"] = self.config.api_base_url

            if self.config.model:
                env["ANTHROPIC_MODEL"] = self.config.model

            settings = {"env": env}
            self.isolated_resolver.settings_file.write_text(
                json.dumps(settings, indent=2), encoding="utf-8"
            )
            _set_owner_only_permissions(self.isolated_resolver.settings_file)

            claude_json = {"hasCompletedOnboarding": True}
            self.isolated_resolver.claude_json.write_text(
                json.dumps(claude_json, indent=2), encoding="utf-8"
            )
            _set_owner_only_permissions(self.isolated_resolver.claude_json)

            logger.info(
                f"[EXIT] apply_config success: {self.isolated_resolver.settings_file}"
            )
            return ok(None)

        except Exception as exc:
            error = IOError(str(target_dir), "write", str(exc))
            logger.error(f"[ERROR] apply_config: {error}")
            return err(error)

    def get_config_summary(self) -> str:
        mode = "隔离模式 (CLAUDE_CONFIG_DIR)" if self.is_isolated else "全局模式"
        return f"运行模式: {mode} | 沙箱策略: {self.config.sandbox_mode}"
