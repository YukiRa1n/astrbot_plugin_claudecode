"""Marketplace Manager - Manages Claude plugin marketplace in global or isolated env."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime, timezone

from ...utils import resolve_command
from ..config.path_resolver import PathResolver

logger = logging.getLogger("astrbot")


def _subprocess_kwargs() -> dict:
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


class MarketplaceManager:
    """Manages Claude plugin marketplace & skill installation."""

    OFFICIAL_MARKETPLACE = "anthropics/claude-plugins-official"
    MARKETPLACE_HTTPS_URL = "https://github.com/anthropics/claude-plugins-official.git"

    def __init__(
        self,
        path_resolver: PathResolver | None = None,
        env_provider: Callable[[], dict[str, str]] | None = None,
    ):
        self._path_resolver = path_resolver or PathResolver()
        self._env_provider = env_provider
        self._marketplace_ready = False

    @staticmethod
    def _claude_cmd() -> str:
        return resolve_command("claude")

    def _build_env(self) -> dict[str, str]:
        env = os.environ.copy()
        if self._env_provider:
            env.update(self._env_provider())
        return env

    async def has_marketplace(self) -> bool:
        """Check whether the official marketplace is configured in active config dir."""
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                self._claude_cmd(),
                "plugin",
                "marketplace",
                "list",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=self._build_env(),
                **_subprocess_kwargs(),
            )
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=15)
            output = stdout.decode("utf-8", errors="ignore")
            return "claude-plugins-official" in output
        except asyncio.TimeoutError:
            if proc is not None:
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass
            logger.warning("[MarketplaceManager] Marketplace check timeout")
            return False
        except Exception as exc:
            logger.warning(f"[MarketplaceManager] Failed to check marketplace: {exc}")
            return False

    async def add_marketplace(self) -> tuple[bool, str]:
        """Add official marketplace via ``claude plugin marketplace add`` or git fallback."""
        logger.info("[MarketplaceManager] Adding official marketplace...")
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                self._claude_cmd(),
                "plugin",
                "marketplace",
                "add",
                self.OFFICIAL_MARKETPLACE,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=self._build_env(),
                **_subprocess_kwargs(),
            )
            await asyncio.wait_for(proc.communicate(), timeout=120)
            if proc.returncode == 0:
                return True, "Marketplace added via claude command"
        except asyncio.TimeoutError:
            if proc is not None:
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass
            logger.warning("[MarketplaceManager] Marketplace add timeout")
        except Exception as exc:
            logger.warning(f"[MarketplaceManager] Claude command failed: {exc}")

        return await self._manual_add_marketplace()

    async def _manual_add_marketplace(self) -> tuple[bool, str]:
        marketplaces_dir = self._path_resolver.marketplaces_dir
        target_dir = marketplaces_dir / "claude-plugins-official"
        config_file = self._path_resolver.known_marketplaces_file
        marketplaces_dir.mkdir(parents=True, exist_ok=True)

        if not target_dir.exists():
            proc = None
            try:
                proc = await asyncio.create_subprocess_exec(
                    "git",
                    "clone",
                    "--depth",
                    "1",
                    self.MARKETPLACE_HTTPS_URL,
                    str(target_dir),
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    **_subprocess_kwargs(),
                )
                await asyncio.wait_for(proc.communicate(), timeout=120)
                if proc.returncode != 0:
                    return False, "Git clone failed"
            except asyncio.TimeoutError:
                if proc is not None:
                    try:
                        proc.kill()
                        await proc.wait()
                    except Exception:
                        pass
                return False, "Git clone timed out"
            except Exception as exc:
                return False, f"Git clone error: {exc}"

        config = {
            "claude-plugins-official": {
                "source": {"source": "github", "repo": self.OFFICIAL_MARKETPLACE},
                "installLocation": str(target_dir),
                "lastUpdated": datetime.now(timezone.utc)
                .isoformat()
                .replace("+00:00", "Z"),
            }
        }
        config_file.parent.mkdir(parents=True, exist_ok=True)
        config_file.write_text(json.dumps(config, indent=2), encoding="utf-8")
        return True, "Marketplace added manually"

    async def update_marketplace(self) -> tuple[bool, str]:
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                self._claude_cmd(),
                "plugin",
                "marketplace",
                "update",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=self._build_env(),
                **_subprocess_kwargs(),
            )
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=60)
            if proc.returncode == 0:
                return True, "Marketplace updated"
            return False, stderr.decode("utf-8", errors="ignore")
        except asyncio.TimeoutError:
            if proc is not None:
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass
            logger.warning("[MarketplaceManager] Marketplace update timeout")
            return False, "Update timed out"
        except Exception as exc:
            logger.warning(f"[MarketplaceManager] Marketplace update failed: {exc}")
            return False, str(exc)

    async def ensure_marketplace(self) -> tuple[bool, str]:
        if self._marketplace_ready:
            return True, "Marketplace ready (cached)"

        if not await self.has_marketplace():
            added, msg = await self.add_marketplace()
            if not added:
                return False, f"Failed to add marketplace: {msg}"

        updated, msg = await self.update_marketplace()
        if updated:
            self._marketplace_ready = True
        return updated, msg

    async def install_skill(self, skill_name: str) -> tuple[bool, str]:
        skill_name = (skill_name or "").strip()
        if not skill_name or skill_name.startswith("-"):
            return False, f"Invalid skill name: {skill_name!r}"

        ready, msg = await self.ensure_marketplace()
        if not ready:
            return False, f"Marketplace not ready: {msg}"

        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                self._claude_cmd(),
                "plugin",
                "install",
                skill_name,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=self._build_env(),
                **_subprocess_kwargs(),
            )
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=60)
            if proc.returncode == 0:
                return True, f"Skill {skill_name} installed"
            return False, stderr.decode("utf-8", errors="ignore")
        except asyncio.TimeoutError:
            if proc is not None:
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass
            logger.warning(f"[MarketplaceManager] Skill install timeout: {skill_name}")
            return False, "Install timed out"
        except Exception as exc:
            logger.warning(f"[MarketplaceManager] Skill install failed: {exc}")
            return False, str(exc)


__all__ = ["MarketplaceManager"]
