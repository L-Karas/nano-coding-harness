# 配置

## 模型注册表

`core/client/models.json` 内置 provider 清单（Deepseek、Qwen、Kimi、Z.AI），
每个模型声明 `vision` / `thinking` / `thinking_level_map`（档位 → `reasoning_effort`），
`thinking_level_map` 中值为 `false` 表示该模型不支持此档位（此时不发送 `reasoning_effort`）。

- `/provider`：填/删 API Key。同一个列表分两组：`Model Providers`（写入 `.nano-harness/.auth.json`）
  与 `Web Search Providers`（写入 `.nano-harness/.web_search_auth.json`），见下节
- `/model`：从已配置 provider 的模型列表中切换当前会话的模型（只改内存 client，不落盘；默认值需到 `/settings` 修改）
- `/effort`：切换思考档位（`minimal` / `low` / `medium` / `high` / `max`）
- `/login`（别名 `/logout`）：注册 / 注销自定义提供方与模型（写入 `.nano-harness/.custom_providers.json` /
  `.nano-harness/.custom_models.json`）

所有 LLM 调用的模型来源仍是同一份注册表（`core/client/models.json` + `.custom_models.json`）。
主 agent 与手动压缩使用共享单例 `core.client.shared_model_client()`；子代理默认使用
`shared_sub_model_client()`，也可由 `spawn_subagent.model_choice` 按单次选择取 client
（按 `(provider, model, thinking_level)` 缓存，见
[ADR-0016](adr/0016-subagent-model-choice.md)）。

## Web search 提供方

`core/search_providers/`（`storage.py` 落盘 + `registry.py` 清单 / 优先级 / 状态）单独管理
web search 与网页提取用的 API key，与模型 provider 的 `core/client/` 互不依赖、各写各的文件。

- `/provider` 的 `Web Search Providers` 组列出 `Firecrawl` / `Tavily` / `Exa` / `Brave Search`
  （`Brave Search` 已列入清单但尚未实现，配了 key 也不参与搜索；`ddgs` 免 key，始终兜底，不列出）。
  名称与模型 provider 同格式（首字母大写、无下划线），UI 直接显示该名，也是凭证文件里的键。
- key 只来自 `.nano-harness/.web_search_auth.json`（**不读**环境变量）；调用顺序固定为
  Firecrawl → Tavily → Exa → ddgs，未配置 key 或本次会话已自动禁用的提供方直接跳过。
- 行状态三态：`[○ unconfigured]` 未配置；`[● configured]` 已配置可用；
  `[● configured · auto-disabled]` 已配置但本次会话里搜索 / 提取遇到 401/403 等鉴权失败被自动禁用。
  自动禁用只在内存（不落盘，重启复位），重新填 key 即恢复可用。

## 运行模式

两个入口共用 `core/cli.py`：全局命令 `nh` / `nano-harness` 缺省 `prod`，仓库根 `main.py`
缺省 `dev`；`-dev/--dev` 与 `-prod/--production` 可在任一入口覆盖（互斥，同时给会报错）。
安装与启动步骤见 [README 快速开始](../README.md#快速开始)。

| 模式 | `.nano-harness/` 位置 | 说明 |
| --- | --- | --- |
| `dev`（`main.py` 默认） | `<工作目录>/.nano-harness` | 配置随项目走，适合开发与调试 |
| `prod`（`nh` 默认） | `~/.nano-harness` | 配置集中到 home，项目目录保持干净 |

规则：

- 两种模式目录名一致；没有旧目录兼容逻辑，也没有模式持久化文件，每次启动按入口默认值或
  显式开关重新决定（`nh -dev` 是“这次用项目目录配置”，不是持久设置）。
- `WORKDIR` 恒为启动时的工作目录：工具沙箱、系统提示词、`@` 文件补全与 `.session/<workdir>/`
  的键都不随模式变化；受影响的只有 `.nano-harness/` 根及其派生路径。
- prod 下 `.settings.json`、`.permissions.json`、`extensions/`、`.mcp.json` 等对所有项目**全局共享**；
  会话仍按工作目录分子目录，不会串会话。
- 模式是进程级决策：`core/cli.py` 解析参数后立即 `core.config.configure_mode()`，它只改写
  `core.config.PATHS`（`Paths` 单例）的字段，对象身份不变。消费方统一 `from core.config import
  PATHS` 后读 `PATHS.SESSION_DIR` 等字段，导入顺序不影响路径读取；但**随 mode 派生的路径不要
  按名导入**（导入期会快照成当时模式的值），`WORKDIR` 等与 mode 无关的常量不受此限。日志句柄
  在首次 `get_logger()` 时绑定当时的 `LOG_DIR`（ADR-0014）。
  裸导入 `core.config`（测试、脚本）一律按 `dev`；`--smoke` 始终是 dev + smoke。

## `.nano-harness/` 配置与数据目录

启动时由 `core.bootstrap.bootstrap()` 在 `.nano-harness/` 根下自动创建
（根的位置由运行模式决定，见上节；入口 `core.cli.main()` 经 `start_agent_runtime()` / TUI `run()` 调用；
单独 import `core.*` 不再产生文件副作用）：

| 路径 | 内容 |
| --- | --- |
| `.nano-harness/.settings.json` | `AgentConfig` 参数（默认模型与思考档位、压缩与运行参数）：由 `/settings` 写入；`/model` / `/effort` 只切换当前会话的内存 client，不写盘；注销 provider / model 会清空指向它的默认模型引用 |
| `.nano-harness/.auth.json` | 各模型 provider 的 `api_key` |
| `.nano-harness/.web_search_auth.json` | web search 提供方的 `api_key`（结构同上：`{provider: {"api_key": ...}}`）；只由 `/provider` 写入，不读环境变量 |
| `.nano-harness/.mcp/.mcp.json` | MCP Server 配置（`mcpServers`）；每个 server 可选 `"enabled": false` 表示禁用（缺省启用） |
| `.nano-harness/extensions/<name>/extension.json` | 扩展清单：`enabled` 是使用开关（严格 `true` 才派发；`false` / 缺失仍会 import + `register`，只是不派发），`/extensions` 的 `Ctrl+E` 原子写回并即时切换；`description` 仅展示，其余字段由扩展自读 |
| `.nano-harness/.skills.json` | 技能启用状态（`{"disabled": [name, ...]}`，缺省全员启用；启动时读取，`/skills` 的 `Ctrl+E` 写入并即时生效） |
| `.nano-harness/.permissions.json` | 权限规则（terminal 命令正则与外部目录策略 / 文件工具 path 正则与越界策略，见 [`permissions.md`](permissions.md)）：启动时读取，修改后需重启；本期不设写保护 |
| `~/.agents/skills/<name>/SKILL.md` / `.nano-harness/skills/<name>/SKILL.md` / `.agents/skills/<name>/SKILL.md` | 技能清单三来源（global / user / project，同名 project > user > global；YAML frontmatter + 正文） |
| `.nano-harness/.memory/<workdir>/*.json` | 当前工作目录的长期记忆（`scope=local`，默认）：`id / title / content / mem_type / created_at / updated_at`（scope 由目录决定，不落盘）；`<workdir>` 命名规则同会话目录，生命周期与注入预算见 [ADR-0019](adr/0019-memory-lifecycle.md)，作用域见 [ADR-0015](adr/0015-memory-scope-per-workdir.md) |
| `.nano-harness/.memory/global-memories/*.json` | 跨工作目录共享的长期记忆（`scope=global`），文件格式同上 |
| `.nano-harness/.session/<workdir>/` | 按工作目录分目录的会话目录：`session-<ts>.jsonl` 会话文件（每行一条记录：首行是 `{"type": "session_meta", "title": ..., "timestamp": ...}` 元数据记录（`timestamp` 为会话时间戳，重写时更新）；其后可有一条 `{"type": "request_context", ...}` 记录，保存最近一次模型请求的 system prompt、工具 schema、provider / model / 思考档位 / max_tokens，内容未变不重写，`/export` 读取，fork 不继承，见 [ADR-0018](adr/0018-request-context.md)；其余每行一条消息，带 `role`）。会话列表由扫描本目录投影得出（元数据取会话文件首行 `session_meta` 记录；不再有 `session_index.jsonl` 索引，见 [ADR-0021](adr/0021-cross-process-shared-state.md)）。`<workdir>` 由工作目录绝对路径格式化而来：路径分隔符与盘符冒号转 `_`、空格转 `-`（如 `E:\AI-Programs\nano-harness` → `E__AI-Programs_nano-harness`）；转义有损（可能碰撞），超长路径受文件名长度限制，详见 [ADR-0011](adr/0011-session-directory-per-workdir.md) |
| `.nano-harness/exports/` | `/export` 的导出产物：`session-export-<YYYY-MM-DD_HH-MM-SS>-<会话短 id>.html`（同名追加 `-2` / `-3` …，不覆盖既有文件）；自包含单文件 HTML，无外部资源 |
| `.nano-harness/.scheduled_tasks.json` | 持久化 cron 任务 |
| `.nano-harness/.task_outputs/tool_results/` | 超长工具输出落盘文件 |
| `.nano-harness/log/<YYYY-MM-DD>/<module>.log` | 各模块日志，按天分目录（跨天自动切到新目录，只保留最近 10 天的日期目录） |

## 跨进程共享（同机多实例）

同一台机器上的多个进程（同一工作目录的多个 TUI 实例、后台进程）共享同一批持久化文件：
`prod` 模式下根目录下的配置文件由所有项目、所有实例共享；会话目录按工作目录隔离，但同一
工作目录的多个实例共享同一目录。约定见 [ADR-0021](adr/0021-cross-process-shared-state.md)：

- **配置类 JSON 状态文件：写前先读，不加锁**。所有写入经 `update_json`：读盘最新内容 →
  只应用本次改动（单条目增删，或 `/settings` 中相对原值发生变化的字段）→ 原子写回；
  其他进程的改动保持原样。读盘与 `os.replace` 之间的毫秒级窗口不做互斥（明确接受）。
- **会话文件不做跨进程协调**：同一会话被多个进程同时使用、占用标识与删除保护等问题记录在
  [`known-issues.md`](known-issues.md)。
- 写入失败（磁盘满、权限不足等）只记日志，不向 UI 提示。

## `/settings` 参数一览

`/settings` 弹窗编辑 `.nano-harness/.settings.json` 的 `AgentConfig` 参数。交互：↑/↓ 或 Tab 切字段，
Enter 进入编辑态、再次 Enter 校验全部字段并落盘；下拉在浮层里确认选项的 Enter 即第二次 Enter
（布尔参数同为下拉，选项 On / Off）；Esc 关窗（未保存的改动丢弃）。
数字字段留空 = 回退 `AgentConfig` 默认值（没有“未设置”语义）；
未在表单中的字段（`max_retries`、`max_recovery_retries`、`base_retry_delay_ms`）
保存时原样保留。下表「窗口显示名」是窗口左侧的短语，「字段」是落盘键名。

### 模型与思考

| 窗口显示名 | 字段 | 默认 | 说明 |
| --- | --- | --- | --- |
| Default model | `default_model` | 空 | 主 client 的默认模型（`provider:model`）；空 = 未选择。`/model` 只切换当前会话的内存 client，默认值在此窗口修改才会落盘 |
| Default sub model | `default_sub_model` | 空 | 子代理（sub-agent）默认模型；空则回退 `default_model`；支持跨 provider |
| Default fallback model | `default_fallback_model` | 空 | 预留字段：模型不可用时自动切换的能力尚未接入；目前只在注销 provider / model 时被清空（见 `core/recovery/error_recovery.py` 备注） |
| Default thinking level | `default_thinking_level` | `max` | 主模型默认思考档位（minimal / low / medium / high / max），按模型 `thinking_level_map` 映射为 `reasoning_effort`；该档位不被模型支持时不发送 |
| Sub model thinking level | `default_sub_model_thinking_level` | `max` | 子模型思考档位；未设置 `default_sub_model` 时回退 `default_thinking_level` |

### 子代理动态模型

`spawn_subagent` 支持可选的 `model_choice` 对象：
`{model: "provider:model", thinking_level: "minimal|low|medium|high|max"}`。两者必须同时给出；
省略整个对象时沿用 `default_sub_model` / `default_sub_model_thinking_level`。主代理可用
`list_models` 查看已配置 provider 的模型能力与档位。显式模型在工具构造期校验（未知模型 /
未配置 API key 直接成为同步工具错误），上下文压缩与摘要使用该子代理自己的 client。

### 审批模式

| 窗口显示名 | 字段 | 默认 | 说明 |
| --- | --- | --- | --- |
| Approval mode | `approval_mode` | `Manual` | 默认层对危险命令 / 越界路径的处置：`Manual` 逐个询问；`Yolo` 只执行地板校验，规则 / 扩展表态与默认层均跳过（即完全相信 LLM 的输出结果）。`LLM` / `Decision Model` 尚未实现，暂按 `Manual` 处理。每次裁决实时读取，设置窗落盘后即生效 |

### 输出 token

| 窗口显示名 | 字段 | 默认 | 说明 |
| --- | --- | --- | --- |
| Default max tokens | `default_max_tokens` | `16000` | 主 / 子代理每次模型调用的默认 `max_tokens`；经当前模型 `max_output` 钳制 |
| Escalated max tokens | `escalated_max_tokens` | `32000` | `finish_reason == "length"` 后升级重试一次用的上限；压缩阈值中仅当 `compact_trigger_tokens` 超过 80% 兜底时，才用 `context − escalated_max_tokens` 作为候选余量 |
| Summary max tokens | `summary_max_tokens` | `20000` | 生成摘要时的最大 token 生成数；经当前模型 `max_output` 钳制 |

### 上下文压缩

| 窗口显示名 | 字段 | 默认 | 说明 |
| --- | --- | --- | --- |
| Auto compact context | `auto_compact` | On | 每回合 `prepare_messages` 是否做摘要压缩；关闭时只截断超长工具输出，超长历史可能由 API 报 context 超限；页脚占用条提示同步改为 `(auto-compact off)` |
| Compact trigger tokens | `compact_trigger_tokens` | `500000` | 历史估算 token 超过它触发压缩；有效阈值按当前模型窗口动态解析（规则见 [`context-compaction.md`](context-compaction.md)），无可用窗口时为 0（不压缩） |
| Compact reserve tokens | `compact_reserve_tokens` | `50000` | 自动压缩后保留的最近消息 token 预算；封顶有效触发阈值 |

触发判断、切分规则与手动 `/compact` 的细节见 [`context-compaction.md`](context-compaction.md)。

### 功能开关

| 窗口显示名 | 字段 | 默认 | 说明 |
| --- | --- | --- | --- |
| Experimental tools | `enable_experimental_tools` | Off | 放开标注 `experimental` 的工具，预留给后续实验性工具：主 / 子代理装配把它传入 `assemble_tool_pool(enable_experimental=…)`，按 `BaseTool.experimental` 过滤；当前内置工具均未标注，On / Off 结果相同 |
| Deferred tool loading | `enable_defer_tools` | Off | 预留开关：按需（延迟）加载工具 schema；当前无实现，暂不生效 |
| Deferred skill loading | `enable_defer_skills` | Off | 预留开关：按需（延迟）加载技能清单；当前无实现，暂不生效 |

## 上下文压缩参数

`compact_trigger_tokens` / `compact_reserve_tokens` / `summary_max_tokens` 等来自 `AgentConfig`
（默认值见 `core/config.py`），均为绝对 token 数，可在 `/settings` 中调整；上下文长度与最大输出
直接取自当前模型的注册表配置（`core/client/models.json` / `.nano-harness/.custom_models.json`）。
压缩阈值按当前模型窗口动态解析，切换模型（`/model`）后立即生效；完整优先级与退化处理见
[`context-compaction.md`](context-compaction.md#22-按当前模型解析coreclientmodel_clientpy)。
`max_output` 只用于调用时的输出钳制，不参与阈值计算。

两层管线、切分规则与手动 `/compact` 等细节见 [`context-compaction.md`](context-compaction.md)。
