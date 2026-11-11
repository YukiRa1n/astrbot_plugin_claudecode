"""Cross-platform utilities."""

from .platform_compat import (
    is_process_running,
    resolve_command,
    start_background_process,
    terminate_process,
)

__all__ = [
    "is_process_running",
    "resolve_command",
    "start_background_process",
    "terminate_process",
]
