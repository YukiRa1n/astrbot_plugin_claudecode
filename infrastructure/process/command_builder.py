"""Command Builder - Pure transformation from task + config into headless CLI arguments."""

from pathlib import Path
from typing import TYPE_CHECKING

from ...models import DEFAULT_ALLOWED_TOOLS

if TYPE_CHECKING:
    from ...models import ClaudeConfig

_FILE_SCOPED_TOOLS = frozenset({"Read", "Write", "Edit", "Glob", "Grep"})

# Control files inside a working directory that could trigger code execution
# (hooks, apiKeyHelper, MCP servers, git hooks) or leak local config if read/written.
_PROTECTED_REL_RULES: tuple[tuple[str, str], ...] = (
    ("Read", ".claude/**"),
    ("Write", ".claude/**"),
    ("Edit", ".claude/**"),
    ("Glob", ".claude/**"),
    ("Grep", ".claude/**"),
    ("Write", ".git/hooks/**"),
    ("Edit", ".git/hooks/**"),
    ("Write", ".git/config"),
    ("Edit", ".git/config"),
    ("Write", ".mcp.json"),
    ("Edit", ".mcp.json"),
)


def _to_claude_abs_prefix(path_str: str) -> str:
    """Convert an absolute host path into Claude Code's ``//abs/path`` rule prefix."""
    normalized = str(path_str).strip().replace("\\", "/").rstrip("/")
    return f"//{normalized.lstrip('/')}"


class CommandBuilder:
    """Builds hardened headless ``claude -p`` command arguments."""

    def build(
        self,
        task: str,
        workspace: Path,
        config: "ClaudeConfig",
        *,
        settings_file: Path | None = None,
        pass_task_via_stdin: bool = True,
    ) -> list[str]:
        """Build command arguments for headless Claude CLI execution.

        By default ``pass_task_via_stdin=True`` omits ``task`` from ``argv`` so
        the caller streams ``task`` over ``stdin``—eliminating ``--`` option
        swallowing, Windows ``.cmd`` batch parsing issues, OS ``ARG_MAX`` limits,
        and host process-list exposure. When ``pass_task_via_stdin=False``,
        ``["--", task]`` is placed strictly at the end after all flags.
        """
        cmd_args: list[str] = [
            "claude",
            "-p",
            "--output-format",
            "json",
            "--no-session-persistence",
            "--permission-prompts",
            "none",
            "--setting-sources",
            "user",
            "--strict-mcp-config",
        ]

        if settings_file is not None:
            cmd_args.extend(["--settings", str(settings_file)])

        cmd_args.extend(self._build_tool_args(config, workspace))
        cmd_args.extend(self._build_permission_args(config))
        cmd_args.extend(self._build_dir_args(config))
        cmd_args.extend(self._build_model_args(config))

        if not pass_task_via_stdin and task:
            cmd_args.extend(["--", task])

        return cmd_args

    def _build_tool_args(self, config: "ClaudeConfig", workspace: Path) -> list[str]:
        raw_tools = (
            list(DEFAULT_ALLOWED_TOOLS)
            if config.allowed_tools is None
            else [t.strip() for t in config.allowed_tools if t and str(t).strip()]
        )

        # Explicit empty list -> fail-closed: disable all built-in tools
        if len(raw_tools) == 0:
            disallowed = list(config.disallowed_tools or [])
            args = ["--tools", ""]
            if disallowed:
                args.extend(
                    ["--disallowedTools", ",".join(dict.fromkeys(disallowed))]
                )
            return args

        base_tools: list[str] = []
        for item in raw_tools:
            base = item.split("(", 1)[0].strip()
            if base:
                base_tools.append(base)

        allowed_rules, mandatory_disallowed = self._expand_tool_rules(
            raw_tools, config.add_dirs or []
        )

        # Block shell tools unless explicitly included in allowed_tools
        base_set = set(base_tools)
        for shell_tool in ("Bash", "PowerShell"):
            if shell_tool not in base_set:
                mandatory_disallowed.append(shell_tool)

        if config.disallowed_tools:
            mandatory_disallowed.extend(
                t.strip() for t in config.disallowed_tools if t and str(t).strip()
            )

        args = [
            "--tools",
            ",".join(dict.fromkeys(base_tools)),
            "--allowedTools",
            ",".join(dict.fromkeys(allowed_rules)),
        ]
        if mandatory_disallowed:
            args.extend(
                ["--disallowedTools", ",".join(dict.fromkeys(mandatory_disallowed))]
            )
        return args

    def _build_permission_args(self, config: "ClaudeConfig") -> list[str]:
        mode = (config.permission_mode or "").strip()
        if not mode or mode == "default":
            mode = "dontAsk"
        return ["--permission-mode", mode]

    def _build_dir_args(self, config: "ClaudeConfig") -> list[str]:
        args: list[str] = []
        if config.add_dirs:
            for d in config.add_dirs:
                cleaned = str(d).strip()
                if cleaned:
                    args.extend(["--add-dir", cleaned])
        if config.max_turns:
            args.extend(["--max-turns", str(config.max_turns)])
        return args

    def _build_model_args(self, config: "ClaudeConfig") -> list[str]:
        if config.model:
            return ["--model", config.model]
        return []

    @staticmethod
    def _expand_tool_rules(
        tools: list[str], add_dirs: list[str]
    ) -> tuple[list[str], list[str]]:
        """Expand bare file tools to ``./**`` + ``add_dirs`` globs and build deny rules."""
        extra_prefixes = [
            _to_claude_abs_prefix(d) for d in add_dirs if d and str(d).strip()
        ]

        allowed_rules: list[str] = []
        for item in tools:
            # Keep pre-scoped rules like "Bash(git *)" verbatim
            if "(" in item:
                allowed_rules.append(item)
                continue
            if item in _FILE_SCOPED_TOOLS:
                allowed_rules.append(f"{item}(./**)")
                for prefix in extra_prefixes:
                    allowed_rules.append(f"{item}({prefix}/**)")
            else:
                allowed_rules.append(item)

        disallowed: list[str] = [
            f"{tool}(./{rel})" for tool, rel in _PROTECTED_REL_RULES
        ]
        for prefix in extra_prefixes:
            for tool, rel in _PROTECTED_REL_RULES:
                disallowed.append(f"{tool}({prefix}/{rel})")

        return allowed_rules, disallowed


__all__ = ["CommandBuilder"]
