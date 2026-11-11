"""CLI Installer - Discovers and installs Claude Code CLI (native build preferred)."""

import asyncio
import logging
import os
import shutil
import subprocess
import sys

from ...utils import resolve_command

logger = logging.getLogger("astrbot")


def _subprocess_kwargs() -> dict:
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


class CLIInstaller:
    """Checks and installs Claude Code CLI (native standalone binary or npm fallback)."""

    NPM_PACKAGE_NAME = "@anthropic-ai/claude-code"
    NATIVE_UNIX_INSTALL_URL = "https://claude.ai/install.sh"
    NATIVE_WIN_INSTALL_URL = "https://claude.ai/install.ps1"

    def __init__(self):
        self.claude_path: str | None = None

    def is_installed(self) -> bool:
        """Check whether ``claude`` exists in PATH or ``~/.local/bin``."""
        resolved = resolve_command("claude")
        if resolved != "claude" and os.path.isfile(resolved):
            self.claude_path = resolved
            return True
        found = shutil.which("claude")
        self.claude_path = found
        return found is not None

    async def get_version(self) -> str | None:
        """Return installed ``claude --version`` output with a strict 15s timeout."""
        if not self.is_installed() or not self.claude_path:
            return None

        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                self.claude_path,
                "--version",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                **_subprocess_kwargs(),
            )
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=15)
            return stdout.decode("utf-8", errors="ignore").strip() or None
        except asyncio.TimeoutError:
            if proc is not None:
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass
            logger.warning("[CLIInstaller] Version check timed out")
            return None
        except Exception as exc:
            logger.warning(f"[CLIInstaller] Failed to get version: {exc}")
            return None

    async def install(self) -> tuple[bool, str]:
        """Install Claude Code via official native script first, then npm fallback."""
        logger.info("[CLIInstaller] Starting Claude Code installation...")

        ok_native, msg_native = await self._install_native()
        if ok_native:
            return True, msg_native
        logger.info(
            f"[CLIInstaller] Native installer did not succeed ({msg_native}); trying npm fallback"
        )
        return await self._install_via_npm(prior_error=msg_native)

    async def _install_native(self) -> tuple[bool, str]:
        proc = None
        try:
            if sys.platform == "win32":
                ps = shutil.which("pwsh") or shutil.which("powershell")
                if not ps:
                    return False, "PowerShell not available for native installer"
                cmd = [
                    ps,
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-Command",
                    f"irm {self.NATIVE_WIN_INSTALL_URL} | iex",
                ]
            else:
                curl = shutil.which("curl")
                bash = shutil.which("bash")
                if not curl or not bash:
                    return False, "curl/bash not available for native installer"
                cmd = [
                    bash,
                    "-c",
                    f"curl -fsSL {self.NATIVE_UNIX_INSTALL_URL} | bash",
                ]

            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                **_subprocess_kwargs(),
            )
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=300)
            if proc.returncode == 0 and self.is_installed():
                version = await self.get_version()
                return True, f"Installed native Claude Code: {version}"
            return (
                False,
                stderr.decode("utf-8", errors="ignore").strip()
                or f"native installer exited with {proc.returncode}",
            )
        except asyncio.TimeoutError:
            if proc is not None:
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass
            return False, "Native installation timed out"
        except Exception as exc:
            return False, f"Native install error: {exc}"

    async def _install_via_npm(self, prior_error: str = "") -> tuple[bool, str]:
        if not shutil.which("npm"):
            return (
                False,
                f"Native install failed ({prior_error}) and npm was not found.",
            )

        npm_cmd = resolve_command("npm")
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                npm_cmd,
                "install",
                "-g",
                self.NPM_PACKAGE_NAME,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                **_subprocess_kwargs(),
            )
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=300)
            if proc.returncode == 0 and self.is_installed():
                version = await self.get_version()
                return True, f"Installed via npm: {version}"
            err_msg = stderr.decode("utf-8", errors="ignore").strip()
            return False, f"Install failed: {err_msg}"
        except asyncio.TimeoutError:
            if proc is not None:
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass
            return False, "Installation timed out"
        except Exception as exc:
            return False, f"Install error: {exc}"

    async def ensure_installed(self, auto_install: bool = False) -> tuple[bool, str]:
        """Ensure Claude Code CLI is available."""
        if self.is_installed():
            version = await self.get_version()
            return True, f"Already installed: {version}"
        if not auto_install:
            return False, "Claude Code not installed (auto_install_claude disabled)"
        return await self.install()


__all__ = ["CLIInstaller"]
