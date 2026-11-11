"""AstrBot Claude Code Plugin (Headless Sandboxed Architecture)."""

__version__ = "3.0.0"

from .application import ClaudeExecutor
from .infrastructure import (
    CLIInstaller,
    CommandBuilder,
    ConfigValidator,
    MarketplaceManager,
    OutputParser,
    PathResolver,
    ProcessRunner,
    SandboxManager,
    SandboxMode,
    ServerManager,
    set_owner_only_permissions,
    validate_config,
)

try:
    from .main import ClaudeCodePlugin
except ModuleNotFoundError as exc:
    if exc.name != "astrbot":
        raise
    ClaudeCodePlugin = None  # type: ignore[assignment]

from .models import (
    DEFAULT_ALLOWED_TOOLS,
    DEFAULT_MAX_TURNS,
    DEFAULT_TIMEOUT_SECONDS,
    ClaudeConfig,
    DomainError,
    Err,
    ErrorCode,
    ExecutionError,
    ExecutionResult,
    IOError,
    Ok,
    Result,
    ValidationError,
    err,
    ok,
)
from .utils import (
    is_process_running,
    resolve_command,
    start_background_process,
    terminate_process,
)

__all__ = [
    "__version__",
    "CLIInstaller",
    "ClaudeCodePlugin",
    "ClaudeConfig",
    "ClaudeExecutor",
    "CommandBuilder",
    "ConfigValidator",
    "DEFAULT_ALLOWED_TOOLS",
    "DEFAULT_MAX_TURNS",
    "DEFAULT_TIMEOUT_SECONDS",
    "DomainError",
    "Err",
    "ErrorCode",
    "ExecutionError",
    "ExecutionResult",
    "IOError",
    "MarketplaceManager",
    "Ok",
    "OutputParser",
    "PathResolver",
    "ProcessRunner",
    "Result",
    "SandboxManager",
    "SandboxMode",
    "ServerManager",
    "ValidationError",
    "err",
    "is_process_running",
    "ok",
    "resolve_command",
    "set_owner_only_permissions",
    "start_background_process",
    "terminate_process",
    "validate_config",
]
