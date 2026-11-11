"""Unit tests for ConfigValidator."""

from ...infrastructure.config.config_validator import ConfigValidator
from ...models import ClaudeConfig


class TestConfigValidator:
    """Tests for ConfigValidator."""

    def setup_method(self):
        self.validator = ConfigValidator()

    def test_validate_valid_config_with_auth_token(self):
        config = ClaudeConfig(
            auth_token="test-token",
            permission_mode="dontAsk",
            timeout_seconds=120,
        )
        result = self.validator.validate(config)
        assert result.is_ok()

    def test_validate_missing_auth_global_mode_allowed(self):
        config = ClaudeConfig(auth_token="", api_key="", timeout_seconds=120)
        assert self.validator.validate(config).is_ok()

    def test_validate_base_url_without_credential_rejected(self):
        config = ClaudeConfig(
            auth_token="",
            api_key="",
            api_base_url="https://proxy.example.com",
        )
        result = self.validator.validate(config)
        assert result.is_err()
        assert result.unwrap_err().field == "auth"

    def test_validate_supported_permission_modes(self):
        for mode in (
            "dontAsk",
            "acceptEdits",
            "plan",
            "bypassPermissions",
            "default",
            "auto",
        ):
            cfg = ClaudeConfig(auth_token="tok", permission_mode=mode)
            assert self.validator.validate(cfg).is_ok(), f"{mode} should pass"

        bad = ClaudeConfig(auth_token="tok", permission_mode="invalid_mode")
        assert self.validator.validate(bad).is_err()
        assert self.validator.validate(bad).unwrap_err().field == "permission_mode"

    def test_validate_sandbox_modes(self):
        for sb_mode in ("auto", "strict", "off"):
            cfg = ClaudeConfig(auth_token="tok", sandbox_mode=sb_mode)
            assert self.validator.validate(cfg).is_ok()

        bad = ClaudeConfig(auth_token="tok", sandbox_mode="bogus")
        assert self.validator.validate(bad).is_err()
        assert self.validator.validate(bad).unwrap_err().field == "sandbox_mode"

    def test_validate_timeout_and_max_turns_bounds(self):
        assert self.validator.validate(
            ClaudeConfig(auth_token="tok", timeout_seconds=10, max_turns=1)
        ).is_ok()
        assert self.validator.validate(
            ClaudeConfig(auth_token="tok", timeout_seconds=600, max_turns=200)
        ).is_ok()
        assert self.validator.validate(
            ClaudeConfig(auth_token="tok", timeout_seconds=5)
        ).is_err()
        assert self.validator.validate(
            ClaudeConfig(auth_token="tok", timeout_seconds=1000)
        ).is_err()
        assert self.validator.validate(
            ClaudeConfig(auth_token="tok", max_turns=0)
        ).is_err()
        assert self.validator.validate(
            ClaudeConfig(auth_token="tok", max_turns=500)
        ).is_err()
        # Reject boolean disguised as int
        assert self.validator.validate(
            ClaudeConfig(auth_token="tok", timeout_seconds=True)  # type: ignore[arg-type]
        ).is_err()
