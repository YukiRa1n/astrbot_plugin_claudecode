"""Multi-layered headless sandbox manager for Claude Code execution.

Layers:
1. Outer OS kernel isolation when available:
   - Linux: ``bubblewrap`` (``bwrap``) read-only rootfs, tmpfs masking of
     AstrBot ``data/`` and host credential directories, selective read-write
     binds for ``workspace``, ``sandbox_tmp``, ``claude_config_dir``, and ``add_dirs``.
   - macOS: ``sandbox-exec`` Seatbelt profile denying writes outside workspace
     and denying reads of AstrBot secrets & host SSH/cloud keys.
   - Windows: Job Object process-tree isolation (kill-on-close + active-process
     fork-bomb limit) enforced in ``ProcessRunner`` + isolated ``TMP``/``TEMP``.
2. Claude Code native ``sandbox`` settings file (``--settings``), enforcing
   Claude Code's built-in ``sandbox`` & ``filesystem`` rules across platforms.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import platform
import shutil
import subprocess
import sys
from enum import Enum
from pathlib import Path

from ...models import DEFAULT_ALLOWED_TOOLS

logger = logging.getLogger("astrbot")


class SandboxMode(str, Enum):
    """Sandbox enforcement policy."""

    AUTO = "auto"
    STRICT = "strict"
    OFF = "off"


# Relative home subpaths holding host credentials that agents must never read
_SENSITIVE_HOME_DIRS = (
    ".ssh",
    ".aws",
    ".gnupg",
    ".kube",
    ".docker",
    ".azure",
    ".config/gcloud",
    ".config/gh",
)
_SENSITIVE_HOME_FILES = (
    ".netrc",
    ".git-credentials",
    ".npmrc",
    ".pypirc",
)


def set_owner_only_permissions(file_path: Path) -> None:
    """Restrict ``file_path`` to current user read/write (0600 on POSIX, ACL on Windows)."""
    try:
        if platform.system() == "Windows":
            username = os.environ.get("USERNAME", "").strip()
            if not username:
                return
            # Pass unquoted ``<user>:(R,W)`` in argv list so list2cmdline does
            # not inject literal quotes (which cause icacls exit code 87).
            grantee = f"{username}:(R,W)"
            result = subprocess.run(
                [
                    "icacls",
                    str(file_path),
                    "/inheritance:r",
                    "/grant:r",
                    grantee,
                ],
                check=False,
                capture_output=True,
                timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if result.returncode != 0:
                logger.warning(
                    f"[Sandbox] icacls returned {result.returncode} on {file_path}"
                )
        else:
            os.chmod(file_path, 0o600)
    except Exception as exc:
        logger.warning(f"[Sandbox] Could not set permissions on {file_path}: {exc}")


def _escape_seatbelt_path(path: Path | str) -> str:
    """Escape path string for macOS Seatbelt S-expression literal."""
    raw = str(path)
    return raw.replace("\\", "\\\\").replace('"', '\\"')


class SandboxManager:
    """Builds OS-level and Claude-native sandbox policies for headless runs."""

    def __init__(
        self,
        data_dir: Path,
        workspace: Path,
        mode: str | SandboxMode = SandboxMode.AUTO,
        add_dirs: list[str] | None = None,
    ):
        self.data_dir = data_dir.resolve()
        self.workspace = workspace.resolve()
        if isinstance(mode, SandboxMode):
            self.mode = mode
        else:
            raw = str(mode or "auto").strip().lower()
            self.mode = (
                SandboxMode(raw)
                if raw in {m.value for m in SandboxMode}
                else SandboxMode.AUTO
            )
        self.add_dirs = [
            Path(d).expanduser().resolve()
            for d in (add_dirs or [])
            if d and str(d).strip()
        ]

        self.sandbox_root = self.data_dir / ".sandbox"
        self.sandbox_tmp = self.sandbox_root / "tmp"
        self.sandbox_settings_file = self.sandbox_root / "sandbox_settings.json"
        self.seatbelt_profile_file = self.sandbox_root / "seatbelt.sb"

        # Detect AstrBot master data directory (parent of plugin_data/)
        self.astrbot_data_root: Path | None = None
        if self.data_dir.parent.name == "plugin_data":
            self.astrbot_data_root = self.data_dir.parent.parent.resolve()

        self._backend: str = "none"
        self._probed: bool = False

    @property
    def backend(self) -> str:
        """Active outer OS backend: 'bwrap', 'seatbelt', 'windows-job', or 'none'."""
        return self._backend

    def prepare_directories(self) -> None:
        """Ensure sandbox runtime and ephemeral temp directories exist."""
        self.sandbox_root.mkdir(parents=True, exist_ok=True)
        self.sandbox_tmp.mkdir(parents=True, exist_ok=True)

    async def probe(self) -> str:
        """Probe available kernel sandbox backend once at startup."""
        self.prepare_directories()
        if self.mode == SandboxMode.OFF:
            self._backend = "windows-job" if sys.platform == "win32" else "none"
            self._probed = True
            return self._backend

        if sys.platform.startswith("linux"):
            if await self._probe_bwrap():
                self._backend = "bwrap"
            else:
                self._backend = "none"
        elif sys.platform == "darwin":
            if await self._probe_seatbelt():
                self._backend = "seatbelt"
            else:
                self._backend = "none"
        elif sys.platform == "win32":
            self._backend = "windows-job"
        else:
            self._backend = "none"

        self._probed = True
        logger.info(f"[Sandbox] Probed mode={self.mode.value} backend={self._backend}")
        return self._backend

    def check_strict_requirements(self, allowed_tools: list[str] | None) -> str | None:
        """Require filesystem isolation for shell tools in auto and strict modes.

        Args:
            allowed_tools: Tool names or scoped rules; None uses the defaults.

        Returns:
            A diagnostic when shell execution lacks a filesystem sandbox.
        """
        if self.mode == SandboxMode.OFF:
            return None
        rules = DEFAULT_ALLOWED_TOOLS if allowed_tools is None else allowed_tools
        tools = {rule.split("(", 1)[0].strip() for rule in rules}
        shell_tools = tools & {"Bash", "PowerShell"}
        if not shell_tools:
            return None
        if self._backend in {"bwrap", "seatbelt"}:
            return None
        return (
            f"sandbox_mode='{self.mode.value}' 要求壳工具具备内核级文件系统沙箱，"
            f"当前后端 {self._backend!r} 不满足要求，已拒绝执行 {sorted(shell_tools)}。"
            "Linux 请安装并允许 bubblewrap/bwrap，macOS 需支持 sandbox-exec；"
            "Windows 请使用 WSL2 或容器，或从 allowed_tools 移除 Bash/PowerShell。"
            "仅在可信隔离环境内显式设置 sandbox_mode='off' 才允许无沙箱执行。"
        )

    def write_claude_sandbox_settings(
        self, isolated_settings_file: Path | None = None
    ) -> Path:
        """Write Claude Code `--settings` JSON enforcing native sandbox & path rules."""
        self.prepare_directories()

        allow_write = [
            str(self.workspace).replace("\\", "/"),
            str(self.sandbox_tmp).replace("\\", "/"),
        ]
        for extra in self.add_dirs:
            allow_write.append(str(extra).replace("\\", "/"))

        ws_posix = str(self.workspace).replace("\\", "/")
        deny_write = [
            f"{ws_posix}/.claude",
            f"{ws_posix}/.git/hooks",
            f"{ws_posix}/.mcp.json",
        ]
        if self.astrbot_data_root is not None:
            # Block writes to AstrBot master config; allowWrite overrides workspace
            deny_write.append(
                str(self.astrbot_data_root / "cmd_config.json").replace("\\", "/")
            )

        deny_read = [f"~/{rel}" for rel in _SENSITIVE_HOME_DIRS]
        deny_read.extend(f"~/{rel}" for rel in _SENSITIVE_HOME_FILES)
        if self.astrbot_data_root is not None:
            deny_read.append(
                str(self.astrbot_data_root / "cmd_config.json").replace("\\", "/")
            )
        if isolated_settings_file is not None:
            deny_read.append(str(isolated_settings_file).replace("\\", "/"))

        payload = {
            "sandbox": {
                "enabled": self.mode != SandboxMode.OFF,
                "autoAllowBashIfSandboxed": True,
                "allowUnsandboxedCommands": self.mode == SandboxMode.OFF,
                "filesystem": {
                    "allowWrite": allow_write,
                    "denyWrite": deny_write,
                    "denyRead": deny_read,
                },
            }
        }
        self.sandbox_settings_file.write_text(
            json.dumps(payload, indent=2), encoding="utf-8"
        )
        set_owner_only_permissions(self.sandbox_settings_file)
        return self.sandbox_settings_file

    def get_sandbox_env(self) -> dict[str, str]:
        """Return isolated temp & non-interactive headless environment variables."""
        self.prepare_directories()
        tmp_str = str(self.sandbox_tmp)
        return {
            "TMP": tmp_str,
            "TEMP": tmp_str,
            "TMPDIR": tmp_str,
            # Prevent child git/npm/pip commands from hanging on interactive stdin
            "GIT_TERMINAL_PROMPT": "0",
            "GCM_INTERACTIVE": "never",
            "PIP_NO_INPUT": "1",
            "NPM_CONFIG_YES": "true",
            "CI": "1",
        }

    def wrap_command(
        self,
        cmd_args: list[str],
        claude_config_dir: Path | None = None,
    ) -> list[str]:
        """Wrap ``cmd_args`` in ``bwrap`` or ``sandbox-exec`` when active."""
        if self.mode == SandboxMode.OFF:
            return cmd_args
        if self._backend == "bwrap":
            return self._wrap_bwrap(cmd_args, claude_config_dir)
        if self._backend == "seatbelt":
            return self._wrap_seatbelt(cmd_args, claude_config_dir)
        return cmd_args

    def _wrap_bwrap(
        self,
        cmd_args: list[str],
        claude_config_dir: Path | None,
    ) -> list[str]:
        bwrap_bin = shutil.which("bwrap") or "bwrap"
        wrapped: list[str] = [
            bwrap_bin,
            "--unshare-pid",
            "--unshare-ipc",
            "--unshare-uts",
            "--die-with-parent",
            "--new-session",
            "--ro-bind",
            "/",
            "/",
            "--dev",
            "/dev",
            "--proc",
            "/proc",
            "--tmpfs",
            "/tmp",
        ]

        home = Path.home()
        # Mask AstrBot data root first (before selectively re-binding workspace)
        if self.astrbot_data_root and self.astrbot_data_root.exists():
            wrapped.extend(["--tmpfs", str(self.astrbot_data_root)])

        # Mask sensitive host credential directories and files
        for rel in _SENSITIVE_HOME_DIRS:
            target = home / rel
            if target.is_dir():
                wrapped.extend(["--tmpfs", str(target)])
        for rel in _SENSITIVE_HOME_FILES:
            target = home / rel
            if target.is_file():
                wrapped.extend(["--ro-bind", "/dev/null", str(target)])

        # Re-bind workspace, sandbox_tmp, and configured extra directories read-write
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.sandbox_tmp.mkdir(parents=True, exist_ok=True)
        wrapped.extend(["--bind", str(self.workspace), str(self.workspace)])
        wrapped.extend(["--bind", str(self.sandbox_tmp), str(self.sandbox_tmp)])

        # Bind Claude config directory (isolated or global ~/.claude) so auth & lockfiles work
        cfg_dir = claude_config_dir or (home / ".claude")
        if cfg_dir.exists():
            wrapped.extend(["--bind", str(cfg_dir), str(cfg_dir)])

        if self.sandbox_settings_file.exists():
            wrapped.extend(
                [
                    "--ro-bind",
                    str(self.sandbox_settings_file),
                    str(self.sandbox_settings_file),
                ]
            )

        for extra in self.add_dirs:
            if extra.exists():
                wrapped.extend(["--bind", str(extra), str(extra)])

        wrapped.extend(["--chdir", str(self.workspace), "--", *cmd_args])
        return wrapped

    def _wrap_seatbelt(
        self,
        cmd_args: list[str],
        claude_config_dir: Path | None,
    ) -> list[str]:
        sb_bin = shutil.which("sandbox-exec") or "/usr/bin/sandbox-exec"
        home = Path.home()
        cfg_dir = claude_config_dir or (home / ".claude")

        writable_subpaths = [
            Path("/dev"),
            Path("/private/tmp"),
            Path("/tmp"),
            self.workspace,
            self.sandbox_tmp,
            cfg_dir,
            *self.add_dirs,
        ]

        lines = [
            "(version 1)",
            "(allow default)",
            "(deny file-write*)",
        ]
        for path in writable_subpaths:
            lines.append(
                f'(allow file-write* (subpath "{_escape_seatbelt_path(path)}"))'
            )

        # Protect workspace control paths & managed sandbox settings from modification
        for protected in (
            self.workspace / ".claude",
            self.workspace / ".git" / "hooks",
        ):
            lines.append(
                f'(deny file-write* (subpath "{_escape_seatbelt_path(protected)}"))'
            )
        for protected_file in (
            self.workspace / ".mcp.json",
            self.sandbox_settings_file,
        ):
            lines.append(
                f'(deny file-write* (literal "{_escape_seatbelt_path(protected_file)}"))'
            )

        # Deny reading host credential directories & AstrBot master config
        for rel in _SENSITIVE_HOME_DIRS:
            lines.append(
                f'(deny file-read* (subpath "{_escape_seatbelt_path(home / rel)}"))'
            )
        for rel in _SENSITIVE_HOME_FILES:
            lines.append(
                f'(deny file-read* (literal "{_escape_seatbelt_path(home / rel)}"))'
            )
        if self.astrbot_data_root is not None:
            cmd_cfg = self.astrbot_data_root / "cmd_config.json"
            lines.append(
                f'(deny file-read* (literal "{_escape_seatbelt_path(cmd_cfg)}"))'
            )

        self.seatbelt_profile_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return [sb_bin, "-f", str(self.seatbelt_profile_file), *cmd_args]

    @staticmethod
    async def _probe_bwrap() -> bool:
        bwrap_bin = shutil.which("bwrap")
        true_bin = shutil.which("true") or "/bin/true"
        if not bwrap_bin or not os.path.exists(true_bin):
            return False
        try:
            proc = await asyncio.create_subprocess_exec(
                bwrap_bin,
                "--ro-bind",
                "/",
                "/",
                "--dev",
                "/dev",
                "--proc",
                "/proc",
                "--",
                true_bin,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=5)
            if proc.returncode == 0:
                return True
            logger.info(
                f"[Sandbox] bwrap unavailable in current container/kernel: "
                f"{stderr.decode('utf-8', errors='ignore').strip()}"
            )
            return False
        except Exception as exc:
            logger.info(f"[Sandbox] bwrap probe failed: {exc}")
            return False

    @staticmethod
    async def _probe_seatbelt() -> bool:
        sb_bin = shutil.which("sandbox-exec")
        if not sb_bin:
            return False
        try:
            proc = await asyncio.create_subprocess_exec(
                sb_bin,
                "-p",
                "(version 1)(allow default)",
                "/usr/bin/true",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await asyncio.wait_for(proc.communicate(), timeout=5)
            return proc.returncode == 0
        except Exception:
            return False


__all__ = ["SandboxManager", "SandboxMode", "set_owner_only_permissions"]
