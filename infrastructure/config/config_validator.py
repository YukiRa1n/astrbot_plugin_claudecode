"""Config Validator - Pure validation logic for ClaudeConfig."""

import logging

from ...domain.errors import ValidationError
from ...models import ClaudeConfig, Result, err, ok

logger = logging.getLogger("astrbot")


class ConfigValidator:
    """Validates ClaudeConfig fields and cross-field constraints."""

    VALID_PERMISSION_MODES = (
        "dontAsk",
        "acceptEdits",
        "plan",
        "bypassPermissions",
        "default",
        "auto",
    )
    VALID_SANDBOX_MODES = ("auto", "strict", "off")
    MIN_TIMEOUT = 10
    MAX_TIMEOUT = 600
    MIN_TURNS = 1
    MAX_TURNS = 200

    def validate(self, config: ClaudeConfig) -> Result[ClaudeConfig, ValidationError]:
        auth_error = self._validate_auth(config)
        if auth_error:
            return err(auth_error)

        mode_error = self._validate_permission_mode(config)
        if mode_error:
            return err(mode_error)

        sandbox_error = self._validate_sandbox_mode(config)
        if sandbox_error:
            return err(sandbox_error)

        timeout_error = self._validate_timeout(config)
        if timeout_error:
            return err(timeout_error)

        turns_error = self._validate_max_turns(config)
        if turns_error:
            return err(turns_error)

        return ok(config)

    def _error(self, field: str, message: str) -> ValidationError:
        error = ValidationError(field, message)
        logger.warning(f"[ConfigValidator] {error}")
        return error

    def _validate_auth(self, config: ClaudeConfig) -> ValidationError | None:
        if config.auth_token or config.api_key:
            return None
        if config.api_base_url:
            return self._error(
                "auth", "配置了 api_base_url 但缺少 auth_token/api_key"
            )
        return None

    def _validate_permission_mode(
        self, config: ClaudeConfig
    ) -> ValidationError | None:
        if (
            config.permission_mode is not None
            and config.permission_mode not in self.VALID_PERMISSION_MODES
        ):
            return self._error(
                "permission_mode",
                f"无效的权限模式: {config.permission_mode}, 有效值: {list(self.VALID_PERMISSION_MODES)}",
            )
        return None

    def _validate_sandbox_mode(self, config: ClaudeConfig) -> ValidationError | None:
        if (
            config.sandbox_mode is not None
            and config.sandbox_mode not in self.VALID_SANDBOX_MODES
        ):
            return self._error(
                "sandbox_mode",
                f"无效的沙箱模式: {config.sandbox_mode}, 有效值: {list(self.VALID_SANDBOX_MODES)}",
            )
        return None

    def _validate_timeout(self, config: ClaudeConfig) -> ValidationError | None:
        val = config.timeout_seconds
        if val is None:
            return None
        if isinstance(val, bool) or not isinstance(val, int):
            return self._error("timeout_seconds", f"超时时间必须为整数, 当前值: {val!r}")
        if val < self.MIN_TIMEOUT or val > self.MAX_TIMEOUT:
            return self._error(
                "timeout_seconds",
                f"超时时间应在 {self.MIN_TIMEOUT}-{self.MAX_TIMEOUT} 秒之间, 当前值: {val}",
            )
        return None

    def _validate_max_turns(self, config: ClaudeConfig) -> ValidationError | None:
        val = config.max_turns
        if val is None:
            return None
        if isinstance(val, bool) or not isinstance(val, int):
            return self._error("max_turns", f"最大轮数必须为整数, 当前值: {val!r}")
        if val < self.MIN_TURNS or val > self.MAX_TURNS:
            return self._error(
                "max_turns",
                f"最大轮数应在 {self.MIN_TURNS}-{self.MAX_TURNS} 之间, 当前值: {val}",
            )
        return None


def validate_config(config: ClaudeConfig) -> Result[ClaudeConfig, ValidationError]:
    """Validate Claude configuration."""
    return ConfigValidator().validate(config)


__all__ = ["ConfigValidator", "validate_config"]
