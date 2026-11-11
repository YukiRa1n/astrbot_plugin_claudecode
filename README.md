# AstrBot Plugin: Claude Code

将 Claude Code CLI 作为受多层沙箱保护的无头（Headless）LLM 编程工具接入 AstrBot，支持在聊天中自动完成代码编写、调试重构、运行测试与技术分析。

[![License](https://img.shields.io/badge/license-AGPL--3.0-blue.svg)](LICENSE)
[![AstrBot](https://img.shields.io/badge/AstrBot-Plugin-orange.svg)](https://github.com/AstrBotDevs/AstrBot)
[![Version](https://img.shields.io/badge/version-3.0.0-green.svg)](metadata.yaml)

[核心特性](#核心特性) · [无头沙箱机制](#无头沙箱机制) · [安装](#安装) · [配置](#配置)

## 核心特性

- **无头执行**：针对 `claude -p` 无人工审批场景适配，自动放行配置允许的文件读写搜索与网页检索（`WebFetch`）。`auto` / `strict` 模式下，启用壳工具的任务必须具备内核级文件系统沙箱，否则在启动 CLI 前拒绝执行。
- **多层纵深沙箱**：结合 OS 级隔离（Linux `bubblewrap`、macOS Seatbelt、Windows Job Object）与 Claude Code 原生路径权限引擎，严格限制越界访问与控制文件篡改。
- **双模式纯净凭据**：支持直接复用本机 `claude` 登录态（全局模式），或在填写 `auth_token` / `api_key` 时通过独立外部 `CLAUDE_CONFIG_DIR` 纯净隔离，绝不污染宿主机 `~/.claude` 或将密钥暴露在工作区内。
- **标准输入安全传参**：任务内容全程通过 `stdin` 管道流式传入，彻底规避命令行选项吞参、Windows `.cmd` 批处理解析风险、参数长度上限及宿主进程列表泄密。
- **全生命周期管控**：内置并发信号量与跨平台进程树回收，在 AstrBot 工具超时取消或插件卸载时原子终止全部派生子进程，防止孤儿进程持续消耗额度。

## 无头沙箱机制

插件在放开工作区内日常开发权限的同时，通过四层边界保护宿主机与 AstrBot 核心配置：

1. **外层系统沙箱（`sandbox_mode`）**：
   - **Linux（`bwrap`）**：只读挂载根文件系统，用临时文件系统遮蔽 AstrBot 主配置目录（`cmd_config.json`）与 `~/.ssh`、`~/.aws`、`~/.gnupg` 等凭据路径，仅将 `workspace`、沙箱专属临时目录与显式 `add_dirs` 设为可写。
   - **macOS（`sandbox-exec`）**：动态生成 Seatbelt 策略，默认禁止工作区外一切文件写入，并拦截宿主敏感密钥与 AstrBot 配置文件读取。
   - **Windows（Job Object）**：在挂起态将 `claude` 绑定至带 `KILL_ON_JOB_CLOSE` 与活动进程数上限（防进程炸弹）的内核作业对象，统一设置 `TMP`/`TEMP` 目录与清洗环境变量。Job Object 负责进程回收，不提供文件系统隔离；原生 Windows 上的 `auto` / `strict` 会拒绝启用了 `Bash` / `PowerShell` 的任务。
2. **Claude 原生沙箱与配置锁定**：每次调用自动注入工作区外的受控 `--settings` 沙箱策略，并强制开启 `--setting-sources user` 与 `--strict-mcp-config`，忽略工作区内任何不可信的 `.claude/settings.json` 或 `.mcp.json`。
3. **路径白名单与控制文件封禁**：默认采用 `dontAsk`，为文件工具生成工作区与 `add_dirs` 的 `Read` / `Edit` 权限规则，并保护 `.claude/**`、`.git/hooks/**`、`.git/config`、`.mcp.json`。壳命令的文件操作由操作系统沙箱约束，文件工具白名单不能替代这层隔离。工作区必须是插件数据目录的严格子目录，不能使用 `.`、`.claude_isolated`、`.sandbox` 或其别名。
4. **环境清洗与非交互保护**：自动剥离第三方云厂商、数据库与聊天平台令牌，并注入 `GIT_TERMINAL_PROMPT=0`、`PIP_NO_INPUT=1` 等非交互变量防止子命令挂起。

## 安装

1. **安装 Claude Code CLI**（推荐官方独立原生二进制，无需 Node.js）：
   - **Linux / macOS**：
     ```bash
     curl -fsSL https://claude.ai/install.sh | bash
     ```
   - **Windows PowerShell**：
     ```powershell
     irm https://claude.ai/install.ps1 | iex
     ```
   > 也可在插件配置中开启 `auto_install_claude` 由插件在启动时自动安装。Linux 生产环境建议同时安装 `bubblewrap`（如 `apt install bubblewrap`）以启用内核命名空间沙箱。

2. **安装本插件**：在 AstrBot WebUI 插件市场或通过仓库地址 `https://github.com/YukiRa1n/astrbot_plugin_claudecode` 安装。

## 配置

### 凭据与运行模式

- **全局模式（默认）**：`auth_token` 与 `api_key` 均留空时，直接沿用服务器本机已登录的 `claude` 凭据或宿主 `ANTHROPIC_*` 环境变量。
- **隔离模式（自动开启）**：填写 `auth_token` 或 `api_key` 后，插件会在数据目录外独立创建 `.claude_isolated` 并通过 `CLAUDE_CONFIG_DIR` 加载，不读取也不修改系统全局 `~/.claude`（仅填 `api_base_url` 但未填密钥会被校验拦截）。

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `workspace_name` | `workspace` | 插件数据目录下的工作区子目录名 |
| `claude_md` | 空 | 写入 `<workspace>/CLAUDE.md` 的项目级提示指令 |
| `auth_token` | 空 | Anthropic Auth Token（优先于 `api_key`） |
| `api_key` | 空 | Anthropic API Key |
| `api_base_url` | 空 | 自定义 API 端点（需同时配置 `auth_token` 或 `api_key`） |
| `model` | 空 | 模型别名（如 `sonnet`、`opus`）或完整模型 ID |

### 沙箱、权限与运行限制

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `sandbox_mode` | `auto` | `auto` / `strict` 探测内核沙箱；没有文件系统沙箱时，启用了壳工具的任务会被拒绝；`off` 显式允许无沙箱执行，只适用于已由外部隔离的可信容器或虚拟机 |
| `permission_mode` | `dontAsk` | `dontAsk` 工作区白名单自动放行、越界拒绝；`acceptEdits` 允许跨目录只读；`plan` 只读规划；`bypassPermissions` 仅限强隔离容器使用 |
| `allowed_tools` | `Bash,Read,Write,Edit,Glob,Grep,WebFetch` | 允许暴露并自动放行的内置工具列表（清空则禁用全部工具） |
| `disallowed_tools` | 空 | 额外追加的禁用工具或路径规则（与内置控制文件黑名单合并） |
| `add_dirs` | 空 | 额外允许读写访问的绝对路径（逗号分隔） |
| `skills_to_install` | 空 | 启动时从官方市场自动安装的 Skills（逗号分隔） |
| `auto_install_claude` | `false` | 未检测到 `claude` 时是否在启动阶段自动安装 |
| `max_turns` | `15` | 单次任务最大轮数（`1–200`） |
| `timeout_seconds` | `180` | 单次任务超时秒数（`10–600`） |
| `http_server_port` | `0` | 本地预览端口（仅绑定 `127.0.0.1` 服务 `workspace/dist`，`0` 为禁用） |
| `restrict_to_admin` | `true` | 仅允许 AstrBot 管理员触发 `claude_code` 工具 |

原生 Windows 用户可将 `allowed_tools` 设为 `Read,Write,Edit,Glob,Grep,WebFetch`，继续使用文件与网页工具。需要壳命令时，请将 AstrBot 和 Claude Code 一同运行在可用的 WSL2/Linux 容器沙箱中；仅安装 WSL2 而继续运行 Windows 版 AstrBot 不会启用该隔离。`sandbox_mode=off` 会让命令以 AstrBot 运行账户的权限访问宿主文件，路径白名单不能防止这类越界。

带路径的工具规则会按 CLI 实际权限名称规范化：`Write(path)` / `NotebookEdit(path)` 使用 `Edit(path)`，`Glob(path)` / `Grep(path)` 使用 `Read(path)`。配置中的工具暴露列表仍保留原始工具名称。插件卸载时会取消并等待运行和排队任务，关闭后的新请求直接返回取消结果。

<details>
<summary>开发与测试</summary>

```bash
pytest -q
```

当本机已安装 `claude` CLI 时，测试套件会自动运行基于本地 Mock 服务的无头沙箱端到端拦截测试。

</details>

## 许可证

本项目基于 [GNU AGPL-3.0](LICENSE) 许可证开源。
