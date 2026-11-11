"""Cross-platform process and binary resolution utilities."""

import asyncio
import logging
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

logger = logging.getLogger("astrbot")


def _windows_no_window_kwargs() -> dict:
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


async def is_process_running(pattern: str) -> bool:
    """Check if a process matching ``pattern`` is running."""
    if sys.platform == "win32":
        return await _is_process_running_windows(pattern)
    return await _is_process_running_unix(pattern)


async def _is_process_running_windows(pattern: str) -> bool:
    pattern_lower = pattern.lower()
    try:
        proc = await asyncio.create_subprocess_exec(
            "powershell",
            "-NoProfile",
            "-Command",
            "Get-CimInstance Win32_Process -Filter \"Name='python.exe' or Name='pythonw.exe'\" | Select-Object -ExpandProperty CommandLine",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **_windows_no_window_kwargs(),
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=5)
        output = stdout.decode("utf-8", errors="ignore").lower()
        return pattern_lower in output
    except Exception as exc:
        logger.debug(f"[PlatformCompat] powershell check failed: {exc}")
        return False


async def _is_process_running_unix(pattern: str) -> bool:
    try:
        proc = await asyncio.create_subprocess_exec(
            "pgrep",
            "-f",
            pattern,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=5)
        if proc.returncode == 0 and stdout.strip():
            return True
    except FileNotFoundError:
        pass
    except Exception as exc:
        logger.debug(f"[PlatformCompat] pgrep failed: {exc}")

    try:
        proc = await asyncio.create_subprocess_exec(
            "ps",
            "aux",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=5)
        return pattern in stdout.decode("utf-8", errors="ignore")
    except Exception as exc:
        logger.debug(f"[PlatformCompat] ps failed: {exc}")
        return False


async def start_background_process(cmd: list[str], cwd: Path) -> int | None:
    """Start a detached background process without console window flashing."""
    try:
        if sys.platform == "win32":
            proc = subprocess.Popen(
                cmd,
                cwd=str(cwd),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=(
                    subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
                ),
            )
        else:
            proc = subprocess.Popen(
                cmd,
                cwd=str(cwd),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        logger.debug(f"[PlatformCompat] Started background process: pid={proc.pid}")
        return proc.pid
    except Exception as exc:
        logger.warning(f"[PlatformCompat] Failed to start background process: {exc}")
        return None


def terminate_process(pid: int) -> bool:
    """Terminate a process tree by PID."""
    try:
        if sys.platform == "win32":
            result = subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            return result.returncode == 0
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            os.kill(pid, signal.SIGTERM)
        return True
    except Exception as exc:
        logger.warning(f"[PlatformCompat] Failed to terminate pid={pid}: {exc}")
        return False


def _native_claude_candidates() -> list[Path]:
    """Standard installation locations for Anthropic's native ``claude`` binary."""
    home = Path.home()
    if sys.platform == "win32":
        candidates = [
            home / ".local" / "bin" / "claude.exe",
            home / "AppData" / "Local" / "Programs" / "claude" / "claude.exe",
        ]
    else:
        candidates = [
            home / ".local" / "bin" / "claude",
            Path("/usr/local/bin/claude"),
        ]
    return candidates


def resolve_command(command: str) -> str:
    """Resolve executable path across PATH and standard native install locations.

    For ``claude``, prefers the standalone native binary (``.exe`` on Windows or
    ``~/.local/bin/claude``) over legacy npm ``.cmd`` wrappers whenever present,
    avoiding ``cmd.exe`` batch parsing and working under stripped service PATHs.
    """
    base_name = Path(command).stem.lower()
    if base_name == "claude" and command in {"claude", "claude.exe"}:
        for candidate in _native_claude_candidates():
            if candidate.is_file():
                return str(candidate)

    resolved = shutil.which(command)
    if not resolved:
        return command

    if sys.platform != "win32":
        return resolved

    lower = resolved.lower()
    if lower.endswith((".cmd", ".bat")):
        exe_sibling = resolved[:-4] + ".exe"
        if os.path.isfile(exe_sibling):
            return exe_sibling
    return resolved


__all__ = [
    "is_process_running",
    "resolve_command",
    "start_background_process",
    "terminate_process",
]
