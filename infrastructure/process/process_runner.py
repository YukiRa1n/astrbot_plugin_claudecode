"""Process Runner - Executes subprocesses with Job Object / process-group isolation."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import subprocess
import sys
import threading
from pathlib import Path

from ...utils import resolve_command, terminate_process
from ..sandbox.windows_job import MAX_OUTPUT_BYTES, run_in_windows_job

logger = logging.getLogger("astrbot")


def _resolve_cmd_args(cmd_args: list[str]) -> list[str]:
    if not cmd_args:
        return cmd_args
    resolved = resolve_command(cmd_args[0])
    if resolved == cmd_args[0]:
        return cmd_args
    return [resolved, *cmd_args[1:]]


# Third-party cloud, database, and chat-bot secret substrings stripped from child env.
_SENSITIVE_ENV_SUBSTRINGS = (
    "AWS_",
    "AZURE_",
    "GOOGLE_",
    "GCP_",
    "OPENAI_",
    "GEMINI_",
    "DEEPSEEK_",
    "DASHSCOPE_",
    "MOONSHOT_",
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "GITLAB_",
    "DISCORD_",
    "TELEGRAM_",
    "SLACK_",
    "FEISHU_",
    "LARK_",
    "ONEBOT_",
    "NAPCAT_",
    "DATABASE_",
    "DB_",
    "MYSQL_",
    "POSTGRES_",
    "REDIS_",
    "MONGO_",
    "SECRET",
    "PASSWORD",
    "PASSWD",
    "PRIVATE_KEY",
    "ACCESS_KEY",
    "API_KEY",
    "APIKEY",
    "AUTH_TOKEN",
    "BEARER",
)
_SENSITIVE_ENV_EXACT = frozenset({"MAIL", "SSH_AUTH_SOCK", "PGPASSWORD"})
# Allowed Claude/Anthropic runtime env keys in Global Mode
_GLOBAL_CLAUDE_ALLOWED_PREFIXES = ("ANTHROPIC_", "CLAUDE_")


def sanitize_env_for_subprocess(
    env: dict[str, str], *, is_isolated: bool = False
) -> dict[str, str]:
    """Strip host credentials while keeping toolchain & required auth vars intact.

    - In **Isolated Mode** (``is_isolated=True``): strips host ``ANTHROPIC_*`` so
      only ``CLAUDE_CONFIG_DIR/settings.json`` supplies credentials; preserves
      ``CLAUDE_CONFIG_DIR`` and ``CLAUDE_CODE_*`` flags.
    - In **Global Mode** (``is_isolated=False``): preserves ``ANTHROPIC_*`` and
      ``CLAUDE_*`` so env-configured server/container deployments authenticate.
    - Keeps ``USER`` / ``USERNAME`` / ``LOGNAME`` so OS credential helpers,
      ``git``, and ``whoami`` function normally.
    """
    cleaned: dict[str, str] = {}
    for key, value in env.items():
        upper = key.upper()
        if upper in _SENSITIVE_ENV_EXACT:
            continue

        if is_isolated:
            if upper == "CLAUDE_CONFIG_DIR" or upper.startswith("CLAUDE_CODE_"):
                cleaned[key] = value
                continue
            if upper.startswith("ANTHROPIC_"):
                continue
        else:
            if upper.startswith(_GLOBAL_CLAUDE_ALLOWED_PREFIXES):
                cleaned[key] = value
                continue

        if any(token in upper for token in _SENSITIVE_ENV_SUBSTRINGS):
            continue
        cleaned[key] = value

    # Ensure ~/.local/bin is in PATH so native claude binary & helpers resolve
    local_bin = str(Path.home() / ".local" / "bin")
    current_path = cleaned.get("PATH") or cleaned.get("Path") or ""
    path_key = "Path" if "Path" in cleaned and "PATH" not in cleaned else "PATH"
    path_parts = [p for p in current_path.split(os.pathsep) if p]
    if os.path.isdir(local_bin) and local_bin not in path_parts:
        cleaned[path_key] = os.pathsep.join([local_bin, *path_parts])

    return cleaned


def _subprocess_kwargs() -> dict:
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}


def _kill_process_tree(proc: asyncio.subprocess.Process) -> None:
    """Kill ``proc`` and its entire child process group/tree."""
    pid = getattr(proc, "pid", None)
    if pid:
        if sys.platform == "win32":
            terminate_process(pid)
        else:
            try:
                os.killpg(pid, signal.SIGKILL)
                return
            except Exception:
                pass
    try:
        proc.kill()
    except Exception:
        pass


class ProcessRunner:
    """Executes CLI commands with full cancellation & process-tree cleanup."""

    def __init__(self, *, use_windows_job: bool | None = None):
        self._use_windows_job = (
            sys.platform == "win32" if use_windows_job is None else use_windows_job
        )
        self._active_procs: set[asyncio.subprocess.Process] = set()
        self._active_job_cancels: set[threading.Event] = set()

    async def cancel_all(self) -> None:
        """Terminate all currently running subprocesses / Windows jobs (on unload)."""
        for ev in list(self._active_job_cancels):
            ev.set()
        for proc in list(self._active_procs):
            _kill_process_tree(proc)

    async def run(
        self,
        cmd_args: list[str],
        cwd: Path,
        timeout: int,
        env: dict[str, str] | None = None,
        *,
        stdin_bytes: bytes | None = None,
        is_isolated: bool = False,
    ) -> tuple[str, str, int]:
        """Execute ``cmd_args`` and return ``(stdout, stderr, returncode)``."""
        cmd_args = _resolve_cmd_args(cmd_args)
        logger.debug(f"[ProcessRunner] Executing: {cmd_args[0]} in {cwd}")

        full_env = os.environ.copy()
        if env:
            full_env.update(env)
        full_env = sanitize_env_for_subprocess(full_env, is_isolated=is_isolated)

        # Use Windows Job Object unless asyncio.create_subprocess_exec was patched in unit tests
        can_use_job = (
            self._use_windows_job
            and sys.platform == "win32"
            and getattr(asyncio.create_subprocess_exec, "__module__", "").startswith(
                "asyncio"
            )
        )
        if can_use_job:
            cancel_ev = threading.Event()
            self._active_job_cancels.add(cancel_ev)
            try:
                stdout_bytes, stderr_bytes, returncode = await run_in_windows_job(
                    command=cmd_args,
                    cwd=cwd,
                    env=full_env,
                    timeout=timeout,
                    stdin_bytes=stdin_bytes,
                    cancel_event=cancel_ev,
                )
            finally:
                self._active_job_cancels.discard(cancel_ev)
        else:
            stdout_bytes, stderr_bytes, returncode = await self._run_posix_or_fallback(
                cmd_args=cmd_args,
                cwd=cwd,
                env=full_env,
                timeout=timeout,
                stdin_bytes=stdin_bytes,
            )

        stdout = stdout_bytes[:MAX_OUTPUT_BYTES].decode("utf-8", errors="ignore")
        stderr = stderr_bytes[:MAX_OUTPUT_BYTES].decode("utf-8", errors="ignore")
        logger.debug(f"[ProcessRunner] Completed with returncode={returncode}")
        return stdout, stderr, returncode

    async def _run_posix_or_fallback(
        self,
        cmd_args: list[str],
        cwd: Path,
        env: dict[str, str],
        timeout: int,
        stdin_bytes: bytes | None,
    ) -> tuple[bytes, bytes, int]:
        stdin_mode = (
            asyncio.subprocess.PIPE
            if stdin_bytes is not None
            else asyncio.subprocess.DEVNULL
        )
        proc = await asyncio.create_subprocess_exec(
            *cmd_args,
            stdin=stdin_mode,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(cwd),
            env=env,
            **_subprocess_kwargs(),
        )
        self._active_procs.add(proc)
        try:
            comm = (
                proc.communicate(input=stdin_bytes)
                if stdin_bytes is not None
                else proc.communicate()
            )
            stdout_bytes, stderr_bytes = await asyncio.wait_for(comm, timeout=timeout)
            return stdout_bytes or b"", stderr_bytes or b"", proc.returncode or 0
        except BaseException:
            # Catch BOTH asyncio.TimeoutError AND asyncio.CancelledError (BaseException)
            _kill_process_tree(proc)
            try:
                await proc.wait()
            except Exception:
                pass
            raise
        finally:
            self._active_procs.discard(proc)


__all__ = ["ProcessRunner", "sanitize_env_for_subprocess"]
