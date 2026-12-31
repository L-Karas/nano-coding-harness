[English](README.en.md) | 简体中文

# nano-harness

<p align="center">
  <img src="examples/TUI.png" alt="nano-harness 全屏 TUI 启动画面" width="880">
</p>

<p align="center">
  <sub>全屏 TUI：左侧卡片式会话流与状态行，右侧 Information 面板（Todos / Background Tasks / Subagents）</sub>
</p>

<p align="center">
  <img alt="Python 3.13+" src="https://img.shields.io/badge/Python-3.13%2B-3776AB?logo=python&logoColor=3776AB&labelColor=FFD43B">
  <img alt="Textual" src="https://img.shields.io/badge/TUI-Textual-5A5FD1">
  <img alt="Platform" src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-0078D4">
</p>

一个用 Python 3.13 + [Textual](https://textual.textualize.io/) 写的 coding agent harness：全屏 TUI 对话、
流式工具调用、分层上下文压缩、后台任务、cron 调度与子代理。

> 源码即文档：主体实现位于 `core/`，文档在 `docs/`，示例在 `examples/`，测试在 `tests/`。

## 目录

- [核心特性](#核心特性)
- [快速开始](#快速开始)
- [模型配置](#模型配置)
- [TUI 使用](#tui-使用)
- [配置目录](#配置目录)
- [权限策略](#权限策略)
- [扩展系统](#扩展系统)
- [项目结构](#项目结构)
- [文档索引](#文档索引)

## 核心特性

- **全屏 TUI**：卡片式聊天记录、流式思考/正文渲染、工具调用与结果（write / edit 的 diff 同卡展示），
  右栏展示 Todos、后台任务与子代理；
- **工具系统**：文件读写编辑（`read_file` 支持 png/jpg/jpeg/gif/webp 本地图片，单图 ≤ 5 MB，超限自动等比缩小并重编码，缩不下来时报错；
  以及图片 URL；图片经 user 消息注入视觉模型）、shell（慢命令自动转后台）、glob / grep、clarify、MCP 工具合并；
- **两层上下文压缩**：工具输出统一截断 + 历史摘要，压缩阈值随当前模型动态解析；
- **健壮性**：Esc 中断、按 provider 分类的错误退避重试、截断自动增加最大输出长度与续写恢复、会话逐条落盘；
- **子代理**：独立提示词与工具池，后台运行、最多 500 轮，只回传最终文本结论，右栏按 role 展示；
- **可扩展**：`.nano-harness/.permissions.json` 权限规则（allow / ask / deny）+
  `.nano-harness/extensions/` 外部扩展五个事件介入，详见 [`docs/extensions.md`](docs/extensions.md)。

## 快速开始

### 前置依赖

- **[uv](https://docs.astral.sh/uv/)**：唯一需要预装的运行依赖，未安装时按平台选一条命令执行：

**macOS / Linux**

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

**Windows（PowerShell 或 CMD 均可）**

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

> 在 PowerShell 中且执行策略允许运行脚本时，可简写为 `irm https://astral.sh/uv/install.ps1 | iex`。

安装脚本会写入用户 PATH（Windows 为 `%USERPROFILE%\.local\bin`，macOS / Linux 为 `~/.local/bin`）；
请**重开终端**后验证：

```bash
uv --version
```

若提示 `uv: command not found`：macOS / Linux 续跑 `source $HOME/.local/bin/env`，或手动把
`~/.local/bin` 加入 PATH；Windows 重新登录或重启终端使新 PATH 生效。

### 安装

```bash
# 1. 从 GitHub 拉取源码（需要 Git；没装 Git 就下载 ZIP 解压后跳过这步）
git clone https://github.com/L-Karas/nano-coding-harness.git
cd nano-coding-harness

# 2. 安装依赖（requires-python >= 3.13；同时把 nh 装进 .venv）
uv sync

# 3. 安装为全局命令（在仓库根执行）：nh / nano-harness 落到 uv 的 shim 目录，需在 PATH 中
# Windows 默认 %USERPROFILE%\.local\bin，macOS / Linux 默认 ~/.local/bin
uv tool install --editable .
```

仓库目录名是 `nano-coding-harness`，安装后的包名与命令是 `nano-harness` / `nh`；
editable 安装直接使用仓库代码，改源码即时生效。

### 运行

先选运行模式。模式只决定 `.nano-harness/`（配置、会话、技能、任务、日志、扩展）放在哪里，
不影响工作目录与工具沙箱：

- **`prod`（生产模式，日常使用）**：数据目录是用户主目录下的 `~/.nano-harness/`，多项目**共用**一份配置；
  项目目录保持干净，适合把 `nh` 当全局命令长期使用。
- **`dev`（开发模式，改代码 / 做实验）**：数据目录是**启动时终端所在目录**下的 `.nano-harness/`
  （即进程 cwd，不是仓库根目录；在仓库根启动才落在 `<仓库>/.nano-harness`）。配置随当前目录走、
  与其他目录互不干扰，适合在仓库内改源码或并行试验多套配置。

注意 `uv run` 不会切换目录：**先 `cd` 到仓库根再启动**，否则 dev 的 `.nano-harness/` 会落在你当时所在的子目录里。

```bash
nh                 # 任意目录启动：prod（~/.nano-harness）
nh -dev            # dev：用当前终端目录的 .nano-harness（等价于 uv run main.py）
nano-harness       # 长命令与 nh 完全等价

uv run main.py               # 仓库内开发：dev（.nano-harness 在仓库根，需先 cd 到仓库根）
uv run main.py --production  # prod：.nano-harness 在 home 目录（~/.nano-harness）
```

首次启动会按所选模式自动创建上述目录（见[配置目录](#配置目录)）。模型未配置时界面可正常打开，
先用 `/provider` 填 API Key，再 `/model` 选模型即可对话。

### 更新与卸载

```bash
# 1. 拉取最新代码（editable 安装，改源码即时生效，无需重装）
git pull

# 2. 仅当依赖或版本号有变动时重装
uv tool install --editable . --force

# 卸载全局命令
uv tool uninstall nano-harness

# 仓库内用 uv run 开发时，同步依赖
uv sync
```

### 自检

```bash
uv run pytest tests/                          # 单元测试
uv run python -m core.tui.ui_textual --smoke  # TUI 无头冒烟自检（渲染/流式/补全/弹窗/权限）
```

## 模型配置

内置 Deepseek、Qwen、Kimi、Z.AI 等 provider（`core/client/models.json`），也可注册自定义提供方；
模型的视觉 / 思考档位声明与注册表细节见 [`docs/configuration.md`](docs/configuration.md)。

| 指令 | 说明 |
| --- | --- |
| `/provider` | 填 / 删 API Key：模型 provider（写入 `.nano-harness/.auth.json`）与 web search provider（写入 `.nano-harness/.web_search_auth.json`，不读环境变量） |
| `/model` | 从已配置 provider 的模型列表中切换当前会话模型（只改内存 client，不落盘；默认模型在 `/settings` 修改） |
| `/effort` | 切换思考档位（`minimal` / `low` / `medium` / `high` / `max`） |
| `/login`（别名 `/logout`） | 注册 / 注销自定义提供方与模型 |

## TUI 使用

左右分栏：左侧会话（卡片式聊天记录 + 状态行 + 输入条 + 页脚），右侧 Information 面板
（Todos / 后台任务 / 子代理，默认折叠，有活动时自动展开，可点击折叠）。
布局与界面模块见 [`docs/tui.md`](docs/tui.md)。

### 快捷键

| 操作 | 说明 |
| --- | --- |
| `Enter` | 无候选时发送消息；有 `/` 指令候选时先补全再发送 |
| `Ctrl+J` | 输入换行（没有 `/` 或 `@` 候选时，`Tab` 不缩进，直接被吞掉） |
| `/` | 弹出指令候选，`Tab`/`Enter` 补全，`↑`/`↓` 选择 |
| `/skills` 窗口 `Enter` / 点击 | 直接调用选中技能 |
| `/skills` 窗口 `Tab` | 把选中技能的调用信息填入输入栏（不发送），可继续写补充消息后一起发送 |
| `/skills` 窗口 `Ctrl+E` | 启用/禁用选中技能；禁用后该技能从系统提示词移除、`load_skill` 也不再加载，此时 Enter / Tab / 点击只提示「已禁用」，再按一次 `Ctrl+E` 恢复 |
| `/mcp` 窗口 `Ctrl+E` | 启用/禁用选中 server；禁用会断开连接并移除工具，配置保留，再次切换重连 |
| `@` | 行首或空格后输入 `@` 弹出项目文件候选，`Enter` / `Tab` / 点击补进输入栏（不发送） |
| `Esc` | 收起候选；挂起询问时作答 / 取消（权限确认拒绝、Yes/No 确认选 No、clarify 取消）；否则中断当前回合；无回合时若有运行中的后台任务 / 子代理则先确认再取消 |
| `Ctrl+C` | 不退出（有选中文本时复制）；退出用 `/exit` 或 `Ctrl+Q` |
| `Ctrl+←` / `Ctrl+→` | 调宽信息栏（20%–40%）；折叠态 `Ctrl+←` 展开，`Ctrl+→` 收到底即折叠 |
| 鼠标 | 多数弹窗列表单击行 = `Enter` 执行（注销窗点击仅选中）；聊天卡片、信息栏分区 / 条目可点击；运行中的后台任务 / 子代理条目行尾 `■` = 指名停止（句柄跨回合有效，见 [ADR-0009](docs/adr/0009-background-cancel.md)）；`/settings` 点下拉选项即落盘、点输入框进入编辑态 |

`Ctrl+J` 在所有终端都能换行；`Shift+Enter` / `Ctrl+Enter` 只有终端支持 kitty 键盘协议时才生效；
不支持的终端会把这两个键当作 `Enter`，直接发送消息。

### 内置指令

| 指令 | 说明 |
| --- | --- |
| `/new` | 新会话 |
| `/sessions` | 会话选择 |
| `/compact` | 压缩当前上下文（可被 Esc 中断） |
| `/fork` | 列出当前会话的用户消息，选中后从该消息前分叉出新会话并重放历史，消息原文填回输入栏供修改 |
| `/export` | 把当前会话导出为自包含单文件 HTML（`.nano-harness/exports/session-export-<时间>-<会话短 id>.html`，离线可开）：含 System Prompt / 工具定义（取自会话内保存的请求上下文记录，无记录时按导出时状态重建并标注）、消息流、token 汇总、大纲 / 搜索 / 过滤；导出后 toast 显示导出文件路径 |
| `/skills` | 技能列表：Enter/点击把技能作为一轮对话发出；Tab 把调用信息填入输入栏；`Ctrl+E` 启用/禁用选中技能 |
| `/extensions` | 扩展列表（含未启用项与可选 `description`）；`[user]` / `[builtin]` 标注来源，禁用 / 加载失败项在来源前显示 `(disabled)` / `(error)`；`Ctrl+E` 启用/禁用 |
| `/mcp` | MCP server 名列表：Enter 查看该 server 的工具列表（失败/禁用项不可查看）；`Ctrl+E` 启用/禁用；`Insert` 弹出 JSON 配置窗、`Ctrl+S` 落盘；`Delete` 删除 server |
| `/provider` | 填 / 删模型与 web search 的 API Key |
| `/model` | 切换当前会话模型 |
| `/effort` | 切换思考档位 |
| `/settings` | 编辑 AgentConfig 运行参数 |
| `/login`（别名 `/logout`） | 注册 / 注销自定义提供方与模型 |
| `/exit`（别名 `/quit`） | 退出 |

## 配置目录

`.nano-harness/` 的位置由运行模式决定（`prod` → `~/.nano-harness`，`dev` → 启动时终端当前目录下的
`.nano-harness`，见[运行](#运行)）。两种模式目录名一致，整棵目录树一起搬；工作目录 / 工具沙箱始终是启动时的当前目录（cwd），
不随模式变化。首次启动由 `core.bootstrap.bootstrap()` 自动创建（配置、会话、技能、任务、日志等，
幂等且线程安全）。完整目录清单与模式规则见 [`docs/configuration.md`](docs/configuration.md)。

## 权限策略

工具调用先过内置权限门（`before_tool` 的 gate 阶段）：硬编码地板永远拒绝（`sudo` 等），
用户可在 `.nano-harness/.permissions.json` 写规则（terminal 命令正则与外部目录策略 / 文件工具
path 正则与越界策略）表达 allow / ask / deny；外部扩展也能用 `decide()` 投票。票由派发器逐票
裁决（`allow` 通过、`ask` 弹确认卡、`deny` 拒绝），扩展内部不做任何渲染。
判定顺序、规则格式与已知风险见 [`docs/permissions.md`](docs/permissions.md)。

## 扩展系统

外部扩展放在 `.nano-harness/extensions/<name>/`，不改 harness 源码即可在 LLM 调用前/后、工具调用前/后
介入主流程，或用 `tool_execute` 接管内置工具执行。加载规则、事件语义、实战配方与排错见
[`docs/extensions.md`](docs/extensions.md)。

## 项目结构

| 路径 | 职责 |
| --- | --- |
| `core/cli.py`、`main.py` | 命令行入口：`core/cli.py` 解析参数并启动 TUI；`main.py` 只把默认模式设为 dev 后转调它（`uv run main.py` 用） |
| `core/agent_loop.py`、`agent_step.py`、`turn_runtime.py` | Agent 主循环、单步执行（模型调用 + 工具派发）、回合线程契约 |
| `core/tui/` | Textual 界面：App 装配、卡片 / 流式渲染、指令与弹窗、右栏面板 |
| `core/tools/` | 工具基类、注册表与 `ToolPool`，内置 / 扩展工具与视觉处理 |
| `core/context/` | 会话消息、两层上下文压缩与长期记忆 |
| `core/client/` | Provider / 模型注册表与流式客户端 |
| `core/extension/` | 外部扩展系统（事件、阶段、决定票）与内置扩展（权限门） |
| `core/mcp/` | MCP server 连接与工具合并 |
| `core/background_task.py`、`sub_agent.py`、`cron_scheduler.py` | 后台任务、子代理、cron 调度 |
| `smoke/`、`tests/` | TUI 无头冒烟自检与单元测试 |
| `docs/`、`examples/` | 项目文档与示例（配置、扩展、s01–s18 教学脚本） |

完整模块地图与主循环细节见 [`docs/architecture.md`](docs/architecture.md)。

## 文档索引

| 文档 | 内容 |
| --- | --- |
| [`docs/architecture.md`](docs/architecture.md) | core/ 模块地图、Agent 主循环、两层上下文压缩、健壮性设计 |
| [`docs/tools.md`](docs/tools.md) | 工具系统与内置工具清单、后台任务 |
| [`docs/tui.md`](docs/tui.md) | TUI 布局与界面模块 |
| [`docs/configuration.md`](docs/configuration.md) | 模型注册表、`.nano-harness/` 目录、`/settings` 参数与压缩运行参数 |
| [`docs/context-compaction.md`](docs/context-compaction.md) | 两层上下文压缩：触发 / 保留预算、切分与摘要、模型切换行为 |
| [`docs/features.md`](docs/features.md) | MCP、Skills、Memory、Cron 调度 |
| [`docs/permissions.md`](docs/permissions.md) | 权限策略：三层判定、规则文件、扩展决定票与风险 |
| [`docs/teams.md`](docs/teams.md) | 子代理：独立提示词、工具池与轮次上限 |
| [`docs/extensions.md`](docs/extensions.md) | 外部扩展系统完整指南 |
| [`examples/`](examples/) | 界面截图 `TUI.png`、配置示例 `permission_config_example.json`、扩展示例（`extension_example`、`jev-for-web-search`、`jev-for-terminal`）与 `tutorials/` 下的 s01–s18 教学脚本（agent loop 演进示例；其中 s12 / s15–s18 的队友 / 任务板 / worktree 为独立原型，未进入 `core/`） |
