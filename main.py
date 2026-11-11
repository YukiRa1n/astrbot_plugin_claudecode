"""AstrBot Claude Code Plugin - Headless Sandboxed AI Coding Tool."""

import asyncio
import time
from pathlib import Path

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, StarTools

from .application import ClaudeExecutor
from .claude_config import ClaudeConfigManager, safe_bool, safe_int
from .infrastructure.config import validate_config
from .infrastructure.http import ServerManager
from .infrastructure.installer import CLIInstaller, MarketplaceManager
from .infrastructure.sandbox import SandboxManager

PLUGIN_DIR = Path(__file__).parent
VERSION = "3.0.0"
MAX_TASK_CHARS = 16000


def _resolve_safe_workspace(data_dir: Path, raw_name: str | None) -> Path:
    """Resolve a workspace without exposing plugin credentials or sandbox policy.

    Args:
        data_dir: Plugin data directory containing the workspace and internal state.
        raw_name: Relative workspace name; invalid names fall back to workspace.

    Returns:
        A strict subdirectory of data_dir outside protected internal directories.

    Raises:
        RuntimeError: The fallback workspace resolves to an unsafe location.
        OSError: The workspace cannot be created or resolved.
    """
    data_root = data_dir.resolve()
    data_root.mkdir(parents=True, exist_ok=True)
    protected_roots = tuple(
        (data_root / name).resolve() for name in (".claude_isolated", ".sandbox")
    )

    name = str(raw_name or "").strip().replace("\\", "/")
    if (
        not name
        or name.startswith("/")
        or name.startswith("~")
        or ":" in name
        or ".." in name.split("/")
    ):
        if name:
            logger.warning(
                f"[PROCESS] Invalid workspace_name {name!r}, falling back to 'workspace'"
            )
        name = "workspace"

    candidate = data_root / name
    try:
        resolved = candidate.resolve()
        if (
            resolved == data_root
            or not resolved.is_relative_to(data_root)
            or any(resolved.is_relative_to(root) for root in protected_roots)
        ):
            raise ValueError(
                "workspace overlaps protected plugin data or escapes data dir"
            )
    except (OSError, ValueError) as exc:
        logger.warning(
            f"[PROCESS] Workspace {candidate} rejected ({exc}), falling back to 'workspace'"
        )
        candidate = data_root / "workspace"

    candidate.mkdir(parents=True, exist_ok=True)
    final = candidate.resolve()
    if (
        final == data_root
        or not final.is_relative_to(data_root)
        or any(final.is_relative_to(root) for root in protected_roots)
    ):
        raise RuntimeError(
            f"Workspace {final} overlaps protected plugin data or escapes {data_root}"
        )
    return final


class ClaudeCodePlugin(Star):
    """将 Claude Code CLI 作为受沙箱隔离的无头 LLM 编程工具接入 AstrBot。"""

    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        start_time = time.time()
        logger.info(f"[ENTRY] ClaudeCodePlugin.__init__ version={VERSION}")

        self.config = config
        self._restrict_to_admin = safe_bool(config.get("restrict_to_admin"), True)
        self._config_ready = False
        self._init_task: asyncio.Task | None = None
        self._validation_error = None

        try:
            self.data_dir = Path(StarTools.get_data_dir("astrbot_plugin_claudecode"))
        except TypeError:
            self.data_dir = Path(StarTools.get_data_dir())
        except Exception:
            self.data_dir = PLUGIN_DIR / "data"

        self.workspace = _resolve_safe_workspace(
            self.data_dir, config.get("workspace_name", "workspace")
        )
        logger.info(f"[PROCESS] Workspace initialized: {self.workspace}")

        self.config_manager = ClaudeConfigManager.from_plugin_config(
            config, workspace=self.workspace, data_dir=self.data_dir
        )
        self.sandbox_manager = SandboxManager(
            data_dir=self.data_dir,
            workspace=self.workspace,
            mode=self.config_manager.config.sandbox_mode,
            add_dirs=self.config_manager.config.add_dirs,
        )
        self.cli_installer = CLIInstaller()
        active_resolver = (
            self.config_manager.isolated_resolver
            if self.config_manager.is_isolated
            else self.config_manager.global_resolver
        )
        self.marketplace_manager = MarketplaceManager(
            path_resolver=active_resolver,
            env_provider=self.config_manager.get_execution_env,
        )
        self.claude_executor = ClaudeExecutor(
            workspace=self.workspace,
            config_manager=self.config_manager,
            sandbox_manager=self.sandbox_manager,
        )
        http_port = safe_int(config.get("http_server_port"), 0) or 0
        self.server_manager = ServerManager(
            workspace=self.workspace,
            port=max(0, http_port),
        )

        validation_result = validate_config(self.config_manager.config)
        if validation_result.is_err():
            self._validation_error = validation_result.unwrap_err()
            logger.warning(
                f"[PROCESS] Config validation failed: {self._validation_error}"
            )

        duration_ms = (time.time() - start_time) * 1000
        logger.info(f"[EXIT] ClaudeCodePlugin.__init__ duration_ms={duration_ms:.2f}")
        logger.info(f"[PROCESS] {self.config_manager.get_config_summary()}")

    async def initialize(self):
        """Async initialization called by AstrBot framework."""
        self._init_task = asyncio.create_task(self._async_init())
        self._init_task.add_done_callback(self._handle_init_done)

    async def terminate(self):
        """Terminate running Claude jobs and preview HTTP server on unload."""
        self._config_ready = False
        if self._init_task and not self._init_task.done():
            self._init_task.cancel()
            try:
                await self._init_task
            except asyncio.CancelledError:
                pass
        await self.claude_executor.shutdown()
        await self.server_manager.stop()
        logger.info("[EXIT] ClaudeCodePlugin terminated")

    def _handle_init_done(self, task: asyncio.Task):
        try:
            task.result()
        except asyncio.CancelledError:
            logger.warning("[PROCESS] Async init was cancelled")
        except Exception as exc:
            logger.error(f"[ERROR] Async init failed: {exc}")

    async def _async_init(self):
        start_time = time.time()
        logger.info("[ENTRY] _async_init")

        auto_install = safe_bool(self.config.get("auto_install_claude"), False)
        success, msg = await self.cli_installer.ensure_installed(auto_install)
        logger.info(f"[PROCESS] Install check: {msg}")
        if not success:
            logger.warning(f"[EXIT] _async_init: CLI not available: {msg}")
            return

        apply_result = self.config_manager.apply_config()
        if apply_result.is_err():
            error = apply_result.unwrap_err()
            logger.error(f"[ERROR] Failed to apply config: {error}")
            self._config_ready = False
            return

        backend = await self.claude_executor.initialize_sandbox()
        logger.info(f"[PROCESS] Sandbox initialized (backend={backend})")
        self._config_ready = True

        await self._write_claude_md()
        await self._install_skills()
        await self.server_manager.start()

        duration_ms = (time.time() - start_time) * 1000
        logger.info(f"[EXIT] _async_init duration_ms={duration_ms:.2f}")

    async def _write_claude_md(self):
        """Write CLAUDE.md project instructions strictly inside workspace."""
        claude_md = self.config.get("claude_md", "")
        if not claude_md:
            return
        try:
            workspace_claude_md = self.workspace / "CLAUDE.md"
            workspace_claude_md.write_text(str(claude_md), encoding="utf-8")
            logger.info("[PROCESS] CLAUDE.md updated in workspace/")
        except Exception as exc:
            logger.warning(f"[ERROR] Failed to write CLAUDE.md: {exc}")

    async def _install_skills(self):
        skills_str = str(self.config.get("skills_to_install") or "")
        if not skills_str.strip():
            return
        for skill in [s.strip() for s in skills_str.split(",") if s.strip()]:
            _, result = await self.marketplace_manager.install_skill(skill)
            logger.info(f"[PROCESS] Skill {skill}: {result}")

    def _check_config_ready(self) -> str | None:
        if self._validation_error:
            return f"Configuration error: {self._validation_error}"
        if not self._config_ready:
            return "Claude Code not ready, check plugin logs"
        return None

    @staticmethod
    def _truncate_task(task: str, max_len: int = 50) -> str:
        return task[:max_len] + "..." if len(task) > max_len else task

    @staticmethod
    async def _send_progress(event: AstrMessageEvent, message: str) -> None:
        try:
            from astrbot.api.event import MessageChain

            chain = MessageChain().message(message)
            await event.send(chain)
        except Exception:
            pass

    @staticmethod
    def _is_admin(event: AstrMessageEvent) -> bool:
        is_admin = getattr(event, "is_admin", None)
        try:
            return bool(is_admin()) if callable(is_admin) else False
        except Exception:
            return False

    @filter.llm_tool(name="claude_code")
    async def claude_code(self, event: AstrMessageEvent, task: str) -> str:
        """在受沙箱隔离的 Claude Code 无头工作区中执行编程、调试、测试与脚本任务。

        仅在任务需要读写工作区代码、运行脚本/测试或使用编程代理能力时调用；普通闲聊或纯知识问答请直接回复。

        能力与边界:
        - 可在工作区内自由读写编辑代码、搜索文件、运行测试与命令行工具（默认开启无头自动放行）
        - 文件与路径访问严格限制在工作区（及管理员显式配置的 add_dirs）内，越界读写自动拒绝
        - 同一工作区由各次调用共享，请在 task 中描述清楚目标文件、语言/框架与验收标准

        Args:
            task(string): Required. 完整的编程/分析任务描述（支持多行代码或日志）

        Returns:
            string: 执行结果文本（含生成文件路径与测试输出）或错误诊断信息
        """
        if self._restrict_to_admin and not self._is_admin(event):
            return "Claude Code 工具仅允许 AstrBot 管理员调用。"

        task = (task or "").strip()
        if not task:
            return "错误: task 参数不能为空。请传入要执行的任务描述。"
        if len(task) > MAX_TASK_CHARS:
            return (
                f"错误: task 过长（{len(task)} 字符），最大允许 {MAX_TASK_CHARS} 字符。"
                "请精简任务描述或将大文件写入工作区后重试。"
            )

        start_time = time.time()
        logger.info(f"[ENTRY] claude_code task={self._truncate_task(task)}")

        error = self._check_config_ready()
        if error:
            return error

        await self._send_progress(event, "🔧 正在执行 Claude Code 任务…")

        result = await self.claude_executor.execute(task)

        duration_ms = (time.time() - start_time) * 1000
        logger.info(
            f"[EXIT] claude_code success={result['success']} duration_ms={duration_ms:.2f}"
        )

        if result["success"]:
            if self.server_manager.port > 0:
                await self.server_manager.start()
            cost = result.get("cost_usd", 0)
            output = result["output"]
            return f"{output}\n\n[Cost: ${cost:.4f} | Time: {duration_ms / 1000:.1f}s]"

        err_msg = result.get("error", "unknown")
        err_code = result.get("code", "")
        stderr_tail = (result.get("output") or "")[-500:]
        context = f"\n[诊断输出尾部]\n{stderr_tail}" if stderr_tail else ""
        if err_code == "SANDBOX_UNAVAILABLE":
            return f"沙箱环境不满足要求: {err_msg}"
        if (
            err_code == "TIMEOUT"
            or "TIMEOUT" in str(err_msg)
            or "exceeded" in str(err_msg)
        ):
            return (
                f"任务执行超时: {err_msg}。提示: 请将任务拆分为更小的步骤，"
                f"或缩小扫描/构建范围后重试。{context}"
            )
        if err_code == "NOT_INSTALLED" or "not installed" in str(err_msg).lower():
            return (
                f"Claude Code CLI 不可用: {err_msg}。提示: 请告知管理员在服务器安装 "
                "Claude Code CLI 或开启 auto_install_claude。"
            )
        if "permission" in str(err_msg).lower() or "denied" in str(err_msg).lower():
            return (
                f"沙箱权限拦截: {err_msg}。提示: 任务涉及工作区外路径或受保护配置，"
                f"请将操作限定在工作区内。{context}"
            )
        return f"任务执行失败: {err_msg}。请根据诊断信息调整任务后重试。{context}"
