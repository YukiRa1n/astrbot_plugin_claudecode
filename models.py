"""Claude Code Plugin - Core Domain & Configuration Types."""

from dataclasses import dataclass, field
from enum import Enum
from typing import Generic, TypeVar, Union

T = TypeVar("T")
E = TypeVar("E")

DEFAULT_ALLOWED_TOOLS: tuple[str, ...] = (
    "Bash",
    "Read",
    "Write",
    "Edit",
    "Glob",
    "Grep",
    "WebFetch",
)
DEFAULT_TIMEOUT_SECONDS: int = 180
DEFAULT_MAX_TURNS: int = 15


@dataclass(frozen=True)
class Ok(Generic[T]):
    """Successful Result wrapper."""

    value: T

    def is_ok(self) -> bool:
        return True

    def is_err(self) -> bool:
        return False

    def unwrap(self) -> T:
        return self.value

    def unwrap_or(self, default: T) -> T:
        return self.value


@dataclass(frozen=True)
class Err(Generic[E]):
    """Failed Result wrapper."""

    error: E

    def is_ok(self) -> bool:
        return False

    def is_err(self) -> bool:
        return True

    def unwrap(self) -> None:
        raise ValueError(f"Called unwrap on Err: {self.error}")

    def unwrap_or(self, default: T) -> T:
        return default

    def unwrap_err(self) -> E:
        return self.error


Result = Union[Ok[T], Err[E]]
DomainResult = Result


def ok(value: T) -> Ok[T]:
    return Ok(value)


def err(error: E) -> Err[E]:
    return Err(error)


class ErrorCode(str, Enum):
    """Structured error codes for programmatic handling."""

    TIMEOUT = "TIMEOUT"
    CANCELLED = "CANCELLED"
    PARSE_ERROR = "PARSE_ERROR"
    CLI_ERROR = "CLI_ERROR"
    NOT_INSTALLED = "NOT_INSTALLED"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    SANDBOX_UNAVAILABLE = "SANDBOX_UNAVAILABLE"
    INVALID_CONFIG = "INVALID_CONFIG"
    IO_ERROR = "IO_ERROR"
    UNKNOWN = "UNKNOWN"


class DomainError(Exception):
    """Base class for domain errors."""

    def __init__(self, message: str, code: "ErrorCode" = None):
        super().__init__(message)
        self.code = code if code is not None else ErrorCode.UNKNOWN
        self.message = message


@dataclass
class ValidationError:
    """Configuration validation error."""

    field: str
    message: str

    def __str__(self) -> str:
        return f"[{self.field}] {self.message}"


@dataclass
class ExecutionError:
    """Structured execution error."""

    code: ErrorCode
    message: str
    details: dict = field(default_factory=dict)

    def __str__(self) -> str:
        return f"[{self.code.value}] {self.message}"


@dataclass
class IOError:
    """File I/O operation error."""

    path: str
    operation: str
    reason: str

    def __str__(self) -> str:
        return f"[{self.operation}] {self.path}: {self.reason}"


@dataclass
class ExecutionResult:
    """Successful execution result."""

    output: str
    cost_usd: float = 0.0
    session_id: str = ""
    duration_ms: float = 0.0
    metadata: dict = field(default_factory=dict)


@dataclass
class ClaudeConfig:
    """Claude Code runtime & sandbox configuration."""

    auth_token: str | None = None
    api_key: str | None = None
    api_base_url: str | None = None
    model: str | None = None
    allowed_tools: list[str] | None = None
    disallowed_tools: list[str] | None = None
    permission_mode: str | None = None
    sandbox_mode: str = "auto"
    add_dirs: list[str] | None = None
    max_turns: int | None = None
    timeout_seconds: int | None = None


__all__ = [
    "ClaudeConfig",
    "DEFAULT_ALLOWED_TOOLS",
    "DEFAULT_MAX_TURNS",
    "DEFAULT_TIMEOUT_SECONDS",
    "DomainError",
    "DomainResult",
    "Err",
    "ErrorCode",
    "ExecutionError",
    "ExecutionResult",
    "IOError",
    "Ok",
    "Result",
    "ValidationError",
    "err",
    "ok",
]
