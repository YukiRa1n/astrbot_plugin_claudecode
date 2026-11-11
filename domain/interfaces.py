"""Domain Interfaces - Core contracts for dependency inversion."""

from abc import abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from .errors import ValidationError

if TYPE_CHECKING:
    from ..models import (
        ClaudeConfig,
        ExecutionError,
        ExecutionResult,
        Result,
    )


@runtime_checkable
class ICommandBuilder(Protocol):
    """Builds CLI command arguments from task and config."""

    @abstractmethod
    def build(
        self,
        task: str,
        workspace: Path,
        config: "ClaudeConfig",
        *,
        settings_file: Path | None = None,
        pass_task_via_stdin: bool = True,
    ) -> list[str]: ...


@runtime_checkable
class IProcessRunner(Protocol):
    """Executes subprocess commands with bounded I/O and process-tree cleanup."""

    @abstractmethod
    async def run(
        self,
        cmd_args: list[str],
        cwd: Path,
        timeout: int,
        env: dict[str, str] | None = None,
        *,
        stdin_bytes: bytes | None = None,
        is_isolated: bool = False,
    ) -> tuple[str, str, int]: ...


@runtime_checkable
class IOutputParser(Protocol):
    """Parses CLI output into structured results."""

    @abstractmethod
    def parse(
        self,
        stdout: str,
        stderr: str,
        duration_ms: float,
        returncode: int | None = None,
    ) -> "Result[ExecutionResult, ExecutionError]": ...


@runtime_checkable
class IPathResolver(Protocol):
    """Resolves Claude configuration paths."""

    @property
    @abstractmethod
    def claude_dir(self) -> Path: ...

    @property
    @abstractmethod
    def settings_file(self) -> Path: ...

    @property
    @abstractmethod
    def claude_json(self) -> Path: ...


@runtime_checkable
class IConfigValidator(Protocol):
    """Validates configuration."""

    @abstractmethod
    def validate(
        self, config: "ClaudeConfig"
    ) -> "Result[ClaudeConfig, ValidationError]": ...


__all__ = [
    "ICommandBuilder",
    "IConfigValidator",
    "IOutputParser",
    "IPathResolver",
    "IProcessRunner",
]
