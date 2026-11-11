"""Headless sandbox infrastructure (OS-level + Claude Code native policies)."""

from .sandbox_manager import SandboxManager, SandboxMode, set_owner_only_permissions
from .windows_job import DEFAULT_ACTIVE_PROCESS_LIMIT, MAX_OUTPUT_BYTES, run_in_windows_job

__all__ = [
    "DEFAULT_ACTIVE_PROCESS_LIMIT",
    "MAX_OUTPUT_BYTES",
    "SandboxManager",
    "SandboxMode",
    "run_in_windows_job",
    "set_owner_only_permissions",
]
