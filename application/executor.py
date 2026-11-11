"""Claude Code headless executor orchestrating SandboxManager + ProcessRunner."""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING

from ..infrastructure.process import CommandBuilder, OutputParser, ProcessRunner
from ..infrastructure.sandbox import SandboxManager
from ..models import (
    DEFAULT_TIMEOUT_SECONDS,
    ClaudeConfig,
    ErrorCode,
    ExecutionError,
    ExecutionResult,
    Result,
    err,
)

if TYPE_CHECKING:
    from ..claude_config import ClaudeConfigManager

logger = logging.getLogger("astrbot")


class ClaudeExecutor:
    """Executes headless ``claude -p`` tasks inside the configured sandbox."""

    def __init__(
        self,
        workspace: Path,
        config_manager: "ClaudeConfigManager | None" = None,
        sandbox_manager: SandboxManager | None = None,
        command_builder: CommandBuilder | None = None,
        process_runner: ProcessRunner | None = None,
        output_parser: OutputParser | None = None,
        max_concurrency: int = 2,
    ):
        self.workspace = workspace
        self.config_manager = config_manager
        self.workspace.mkdir(parents=True, exist_ok=True)

        data_dir = (
            config_manager.data_dir
            if config_manager and config_manager.data_dir is not None
            else workspace.parent
        )
        cfg = self.config
        self.sandbox_manager = sandbox_manager or SandboxManager(
            data_dir=data_dir,
            workspace=self.workspace,
            mode=cfg.sandbox_mode,
            add_dirs=cfg.add_dirs,
        )
        self._command_builder = command_builder or CommandBuilder()
        self._process_runner = process_runner or ProcessRunner()
        self._output_parser = output_parser or OutputParser()
        self._semaphore = asyncio.Semaphore(max(1, max_concurrency))
        self._execution_tasks: set[asyncio.Task] = set()
        self._closed = False

    @property
    def config(self) -> ClaudeConfig:
        if self.config_manager:
            return self.config_manager.config
        return ClaudeConfig()

    def _resolve_timeout(self, timeout: int | None) -> int:
        if timeout is not None:
            return timeout
        return self.config.timeout_seconds or DEFAULT_TIMEOUT_SECONDS

    async def initialize_sandbox(self) -> str:
        """Probe OS sandbox backend and write initial Claude sandbox settings."""
        backend = await self.sandbox_manager.probe()
        isolated_settings = (
            self.config_manager.isolated_settings_file if self.config_manager else None
        )
        self.sandbox_manager.write_claude_sandbox_settings(isolated_settings)
        return backend

    async def shutdown(self) -> None:
        """Close the executor and wait for running and queued tasks to stop."""
        self._closed = True
        pending = [
            task for task in self._execution_tasks if task is not asyncio.current_task()
        ]
        for task in pending:
            task.cancel()
        await self._process_runner.cancel_all()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    async def execute(self, task: str, timeout: int | None = None) -> dict:
        result = await self.execute_typed(task, timeout)
        if result.is_ok():
            exec_result = result.unwrap()
            return {
                "success": True,
                "output": exec_result.output,
                "cost_usd": exec_result.cost_usd,
                "session_id": exec_result.session_id,
            }
        error = result.unwrap_err()
        diag = error.details.get("stderr") or error.details.get("stdout", "")
        return {
            "success": False,
            "code": error.code.value,
            "error": error.message,
            "output": diag,
        }

    async def execute_typed(
        self,
        task: str,
        timeout: int | None = None,
    ) -> Result[ExecutionResult, ExecutionError]:
        if self._closed:
            return err(
                ExecutionError(
                    code=ErrorCode.CANCELLED, message="Executor is shut down"
                )
            )
        execution_task = asyncio.current_task()
        if execution_task is not None:
            self._execution_tasks.add(execution_task)
        try:
            task_preview = task[:50] + "..." if len(task) > 50 else task
            logger.info(f"[ClaudeExecutor] execute_typed task={task_preview}")
            start_time = time.time()
            resolved_timeout = self._resolve_timeout(timeout)

            strict_err = self.sandbox_manager.check_strict_requirements(
                self.config.allowed_tools
            )
            if strict_err:
                return err(
                    ExecutionError(
                        code=ErrorCode.SANDBOX_UNAVAILABLE,
                        message=strict_err,
                        details={"backend": self.sandbox_manager.backend},
                    )
                )

            isolated_settings = (
                self.config_manager.isolated_settings_file
                if self.config_manager
                else None
            )
            sandbox_settings_path = self.sandbox_manager.write_claude_sandbox_settings(
                isolated_settings
            )

            raw_cmd = self._command_builder.build(
                task=task,
                workspace=self.workspace,
                config=self.config,
                settings_file=sandbox_settings_path,
                pass_task_via_stdin=True,
            )
            active_cfg_dir = (
                self.config_manager.active_config_dir if self.config_manager else None
            )
            cmd_args = self.sandbox_manager.wrap_command(
                raw_cmd, claude_config_dir=active_cfg_dir
            )

            env = self.sandbox_manager.get_sandbox_env()
            is_isolated = False
            if self.config_manager:
                env.update(self.config_manager.get_execution_env())
                is_isolated = self.config_manager.is_isolated

            try:
                async with self._semaphore:
                    if self._closed:
                        return err(
                            ExecutionError(
                                code=ErrorCode.CANCELLED,
                                message="Executor is shut down",
                            )
                        )
                    stdout, stderr, returncode = await self._process_runner.run(
                        cmd_args=cmd_args,
                        cwd=self.workspace,
                        timeout=resolved_timeout,
                        env=env,
                        stdin_bytes=task.encode("utf-8"),
                        is_isolated=is_isolated,
                    )

                duration_ms = (time.time() - start_time) * 1000
                result = self._output_parser.parse(
                    stdout, stderr, duration_ms, returncode
                )
                logger.info(
                    f"[ClaudeExecutor] execute_typed completed success={result.is_ok()} duration_ms={duration_ms:.2f}"
                )
                return result

            except asyncio.TimeoutError:
                logger.warning(f"[ClaudeExecutor] TIMEOUT after {resolved_timeout}s")
                return err(
                    ExecutionError(
                        code=ErrorCode.TIMEOUT,
                        message=f"Task execution exceeded {resolved_timeout}s timeout",
                        details={
                            "task_preview": task_preview,
                            "timeout": resolved_timeout,
                        },
                    )
                )

            except asyncio.CancelledError:
                logger.warning(
                    "[ClaudeExecutor] Task cancelled; subprocess tree terminated"
                )
                raise

            except FileNotFoundError:
                logger.error("[ClaudeExecutor] Claude CLI binary not found")
                return err(
                    ExecutionError(
                        code=ErrorCode.NOT_INSTALLED,
                        message="Claude CLI is not installed or not in PATH",
                        details={"command": cmd_args[0]},
                    )
                )

            except Exception as exc:
                logger.error(f"[ClaudeExecutor] Unexpected error: {exc}")
                return err(
                    ExecutionError(
                        code=ErrorCode.UNKNOWN,
                        message=f"Unexpected error: {exc}",
                        details={
                            "exception_type": type(exc).__name__,
                            "exception": str(exc),
                        },
                    )
                )
        finally:
            if execution_task is not None:
                self._execution_tasks.discard(execution_task)


__all__ = ["ClaudeExecutor"]
