# 架构与主循环

## core/ 模块地图

| 路径 | 职责 |
| --- | --- |
| `main.py` | 仓库内入口薄壳：延迟导入 `core.cli` 并传 `default_mode="dev"` |
| `core/cli.py` | CLI 入口：解析 `-dev/-prod/--version` → `configure_mode()` → `start_agent_runtime()` 接真实 agent 回合，交给 Textual UI（ADR-0013） |
| `core/agent_loop.py` | Agent 主循环 `AgentRuntime`：外层骨架（cron / 后台注入、预算、会话落盘、长度恢复）、`/compact`；线程契约（loop / 锁 / 中断）委托 `TurnRunner` |
| `core/turn_runtime.py` | `TurnRunner`：私有事件循环 + 串行锁 + 当前回合的 ctx/task；`run_turn` / `run_compact` / `interrupt`（ADR-0007） |
| `core/agent_step.py` | Agent step：一次模型调用 + 工具派发（ADR-0003 / 0008），main / sub-agent 共享；差异经 `StepPolicy` / `StepRenderer` 显式化；`StepPolicy.record_request_context` 开启时模型调用前写请求上下文记录（ADR-0018） |
| `core/config.py` | `PATHS` 路径快照（按 mode 派生，字段原地切换，ADR-0014）与 `AgentConfig` 运行参数（`/settings` 编辑） |
| `core/bootstrap.py` | 启动初始化（composition root）：`.nano-harness` 目录树/文件、内置扩展、技能、模型注册表、cron 线程；`bootstrap()` 幂等且线程安全 |
| `core/interaction.py` | 域层 → UI 端口（permission / clarify + 渲染事件）：TUI 适配器导入时注册，headless 默认拒绝 / 取消 / no-op（ADR-0005） |
| `core/runtime_context.py` | `AgentRunContext`（取消事件 + 任务登记）与 `ToolContext`（取消信号 / 工作目录 / 发起者身份） |
| `core/shared/` | 跨模块（包）共用的基础模块：只放无业务归属、被多处复用的底层工具；领域类型与服务留在原包 |
| `core/shared/file_io.py` | 文件落盘：`atomic_write`（临时文件 → 保留权限 → fsync → `os.replace`，失败 / 中断清理临时文件）与换行风格工具（`normalize_newlines` / `match_eol`）；write / edit 共用 |
| `core/shared/diff.py` | write / edit 的 diff 预览：按 `WORKDIR` / `cwd` 解析路径并在执行前计算变化行（`DIFF_TOOLS` / `preview_write` / `preview_edit`）；agent_step 预览计算与 base_tools 路径解析共用 |
| `core/shared/logger.py` | 日志门面：`get_logger()` 按模块名返回 logger（跟随 `PATHS.LOG_DIR`）、`log_once()`、`preview()` |
| `core/shared/daily_log_handler.py` | 按天分目录的日志句柄 `DailyFileHandler`（写 `.nano-harness/log/<YYYY-MM-DD>/<module>.log`，跨天在 emit 时切目录，不做 rename）+ 旧日期目录清理（保留最近 10 天） |
| `core/runtime_state.py` | `RuntimeState` 单例：右栏 todos / 后台任务 / 子代理的运行状态，单锁 + 类型化快照（ADR-0004） |
| `core/context/prompt.py` + `core/template/` | agent 级提示词（`prompt_template.py`：系统 / 子代理 / 摘要）与消息级模板（`message_template.py`：注入消息包装、续跑/中断提示、工具错误前缀、工具结果落盘/截断包裹、后台通知包裹） |
| `core/client/registry.py` | 模型注册表：内置 / 自定义 provider 与模型的加载、凭证、持久化与可用模型清单 |
| `core/client/model_choice.py` | 子代理显式模型选择 `ModelChoice` 与注册表校验 |
| `core/client/model_client.py` | `ModelClient`、进程内共享 client 与显式模型 client 缓存；provider/模型/思考档位 |
| `core/context/session/session.py` | `SessionManager`：消息状态的唯一 owner；`Message` 货币、JSON 只在文件边界、只读 `current_session` + `reset()`（ADR-0006）；请求上下文记录（会话文件首行 `{"type": "request_context", ...}`：`RequestContext`，`save_request_context`，内容未变不重写，fork 不继承，ADR-0018） |
| `core/context/message.py` | `Message` 会话消息类型（`content` 可为 `str` 或 OpenAI content 数组）与 `to_llm_messages` 请求视图（`vision=False` 时整条图片消息替换为文本占位） |
| `core/context/request_context.py` | `RequestContext` 请求上下文记录类型（system prompt / 工具 schema / 模型与调用参数）与会话文件记录行的序列化 `to_record` / `from_record`（ADR-0018） |
| `core/export/` | 会话导出（`/export`）：`exporter.py` 数据组装 + 页面拼装（头部统计 / System Prompt / 工具定义 / 消息流 / 侧边栏大纲 / 搜索过滤，工具调用与结果合并成一张卡、diff 三色、长输出折叠、注入消息标记并折叠；System Prompt 与工具定义取自 `session.request_context`，无记录时重建并标注）、`markdown.py` 轻量 Markdown 渲染、`assets.py` 内联 CSS/JS、`writer.py` 导出文件命名与写盘（`.nano-harness/exports/`，ADR-0018） |
| `core/tools/` | 工具基类（schema 字段 + `run`/`arun`）、注册表与 `ToolPool`（`tool_pool.py`）；`base_tools/`（基础工具）、`extra_tools/`（扩展工具）、`web_search/`（含 `ToolResult` / `ToolContext`） |
| `core/tools/ripgrep.py` | rg 子进程封装：可用性探测、UTF-8 有损解码、取消清理；glob / grep 共用 |
| `core/tools/file_walk.py` | rg 语义的候选文件枚举（隐藏 / `.gitignore` / 符号链接）；glob / grep 共用 |
| `core/tools/vision.py` | 图片读取的视觉处理：MIME 判定、5 MB 上限与超限等比缩小、视觉能力门控与图片附件结果；read 工具与其他想随结果带回图片的工具共用 |
| `core/context/compact/context_compact.py` | 上下文预算管线（工具结果兜底截断 / 历史摘要）与 token 估算 |
| `core/context/tool_output.py` | 工具输出定型：超限截断 + 全文落盘；step 收尾段与预算管线共用（ADR-0017） |
| `core/context/truncate.py` | 工具输出截断（2000 行 / 50KB 双上限），read 工具与工具输出定型共用 |
| `core/background_task.py` | 慢工具转后台执行，结果回流注入 |
| `core/cron_scheduler.py` | 5 段式 cron 解析、队列、持久化 |
| `core/extension/` | 外部扩展系统（事件、阶段、决定票）与内置扩展（权限门、观察者） |
| `core/recovery/error_recovery.py` | 错误类型 → 处理方法分发表（可重试退避 / 终态上抛）、`with_retry_async` 重试循环、`RecoveryState` |
| `core/recovery/error_rules.py` + `error_rules.json` | 外部错误规则表：`provider -> {错误信息 pattern(正则) -> 错误类型}` 的加载、校验与匹配（取首个命中的规则）；配置错误仅记录日志 |
| `core/mcp/` | MCP Server 连接与工具合并（独立后台事件循环），按职责分文件：`config.py` 配置读写与三个写入口 / `transport.py` 配置 ⇄ SDK 传输参数与 stdio stderr 落盘 / `naming.py` `mcp__<server>__<tool>` 命名 / `result_mapping.py` content → `ToolResult` / `client_manager.py` 每 server 一个常驻 task 的连接管理与工具表 / `runtime.py` 常驻 loop 与单例 manager；配置里的 `enabled=false` 控制运行时启停 |
| `core/skill/skills.py` | 扫描 global（`~/.agents/skills`）/ user（`.nano-harness/skills`）/ project（`.agents/skills`）三来源的 `SKILL.md`，同名 project > user > global；`.nano-harness/.skills.json` 控制模型可见性 |
| `core/context/memory/memory.py` | 长期记忆的增删改查（`save_memory` / `update_memory` / `delete_memory` / `load_memory` 的实现，写入校验与时间戳、文件签名缓存、注入系统提示词，ADR-0019） |
| `core/sub_agent.py` | 子代理：独立提示词与工具池，最多 500 轮，只回传最终文本 |
| `core/tui/` | Textual 界面：App 装配、卡片/流式渲染、指令与弹窗、左栏分区与右栏面板（详见 [`tui.md`](tui.md)）；`commands.py` 的 `_dispatch_query` 分派 `/` 指令（含 `/export` → `core.export.export_session`） |
| `smoke/` | TUI 无头冒烟自检（`python -m core.tui.ui_textual --smoke`）与离线演示 agent；不随 `core/` 发布 |
| `docs/` | 项目文档（见 [README 文档索引](../README.md#文档索引)） |
| `examples/tutorials/` | s01–s18 教学脚本（agent loop 演进示例；其中 s12 / s15–s18 的队友 / 任务板 / worktree 为独立原型，未进入 `core/`） |
| `examples/` | 扩展示例（`extension_example`、`jev-for-web-search`、`jev-for-terminal`）与 `permission_config_example.json` |

## Agent 主循环

`AgentRuntime.run()` 每轮：

1. 取出 cron 队列并作为注入消息入会话，收集后台任务结果注入；
2. `prepare_messages()` 走上下文预算流水线（先截断工具结果，再按需摘要历史）；
3. 重建工具池（内置 + MCP），把预算后的 history 交给 `run_agent_step()`；
4. step 内部：构造请求视图（system + history 裁剪）→ 扩展 `before_llm` → 流式请求（重试 + 渲染思考/正文/usage）
   → 扩展 `after_llm` → 按 `parallel_safe` 声明分组派发工具（组内 `asyncio.gather` 并发，未声明工具作为屏障自成一组；
   每组：扩展 `before_tool`（参数改写 + 决定票）→ 内置权限门（gate）→ 慢工具转后台（命中时先预检工具名 / 参数，失败直接定型错误）→ 并发执行 → 扩展 `after_tool`（所有结局，含中断 / 拦截 / 预检失败 / 后台占位）→ 工具结果定型（超限截断 + 全文落盘，渲染与消息用同一份正文）→ 渲染结果（write / edit 的 diff 与结果同卡））；
   结果写回会话后进入下一轮。工具回报的图片由 step 汇总为一条 user 注入消息（路径列表 + `image_url` parts），
   位于所有 tool 消息之后；非视觉模型不附加图片。工具结局统一为 `ToolResult`（内容 +
   失败 / 取消标志），失败一律来自异常，字符串只在写消息 / 渲染的边界呈现；
5. 模型不再请求工具即结束回合。

`run_agent_step()`（`core/agent_step.py`）是 main 与子代理共用的唯一实现；子代理的外层循环
（轮次上限）只负责 append、调度与结束条件，差异（外部扩展是否参与、后台路由、diff 预览、
length 时延迟执行工具）经 `StepPolicy` 显式化（见 ADR-0003）。

健壮性设计：

- **中断**：`Esc → AgentRuntime.interrupt()` 同时置位 `AgentRunContext.cancelled` 并取消任务，
  取消统一收敛为 `AgentInterrupted`；并行组被取消时组内未收尾的调用补 `[User interrupted]` 占位
  （不随 `CancelledError` 丢弃整轮消息），保证消息历史合法。
- **串行**：`TurnRunner` 的锁保证用户回合、cron 自动回合、`/compact` 三者互斥；loop、锁与当前 ctx/task 都收在 `core/turn_runtime.py` 里。
- **截断恢复**：`finish_reason == "length"` 先把 `max_tokens` 升到 `escalated_max_tokens`
  重试一次，仍截断则追加续写提示（最多 `max_recovery_retries` 次）。
- **错误重试**：`core/recovery` 按 provider 把异常分类（限流 / 模型过载 / 上下文过长 / 不可恢复），
  限流类指数退避重试（初次调用后最多重试 `max_retries` 次，额度用尽后抛
  `RuntimeError`，`__cause__` 为最后一次原异常）；模型错误不写入会话历史，
  最终以错误卡渲染在 TUI 聊天板上（`interaction.render_error`）。
- **会话持久化**：每条消息即时落盘 `.nano-harness/.session/<格式化工作目录>/`（映射规则与已知限制见 [ADR-0011](adr/0011-session-directory-per-workdir.md)），工具结果携带的 diff 以 `payload` 保存在会话里，
  回放历史与 `/compact` 回写时都能还原。

## 上下文压缩（两层）

`prepare_messages()` 每轮按顺序执行，只有最后一层会调用模型：

1. `truncate_large_tool_outputs`：兜底旧会话 / 中途退出留下的未定型工具消息（正常路径已在
   step 收尾段定型，见 `core/context/tool_output.py`）。未定型消息统一按 read 的行数 / 字节上限
   （2000 行 / 50KB，`core/context/truncate.py`）截断。`read_file` 输出已在工具侧截断并自带
   offset 续读提示，不落盘也不二次截断；其余工具超限时全文落盘到
   `.nano-harness/.task_outputs/tool_results/`，正文替换为「截断内容 + `<saved-path>`」的
   `<persisted-output>` 包裹，提示中的 `offset=N` 与落盘全文行号对齐，可用
   `read_file <saved-path> offset=N` 续读，避免重新调用工具重新获取结果；
2. `compact_history`：估算 token > 有效压缩阈值时，按 user 消息切分轮次，从后往前保留
   ≤ `compact_reserve_tokens`（默认 50_000，封顶有效压缩阈值）的历史，其余交给模型总结成
   `<compacted_messages>` 摘要。有效阈值按当前模型窗口解析（规则见
   [`context-compaction.md`](context-compaction.md)）。手动 `/compact` 用 `auto_compact=False`
   跳过阈值判断，直接做全量摘要。

阈值来自 `AgentConfig`（默认值见 `core/config.py`），并在运行中按当前模型窗口解析，
切换模型（`/model`）后立即生效；具体规则见 [`context-compaction.md`](context-compaction.md)，
`compact_trigger_tokens` / `compact_reserve_tokens` / `summary_max_tokens` 等参数说明见
[`configuration.md`](configuration.md#上下文压缩参数)。

`/compact` 走 `AgentRuntime.run_compact()`：对整个会话做一次全量摘要后替换（中断则不落盘；
跳过阈值判断，未选择模型时不压缩，UI 提示 Nothing to compact）。

触发 / 预算解析、切分规则、落盘格式与模型切换行为等细节见
[`context-compaction.md`](context-compaction.md)。

## 错误分类与恢复（error_rules.json）

错误分类规则以数据形式描述，存放于 `core/recovery/error_rules.json`；错误类型的处理方式以代码描述，
位于 `core/recovery/error_recovery.py` 的 `_HANDLERS` 分发表。如需调整分类结果（例如某类错误码应
重试还是上抛），只需修改 JSON 文件，无需改动代码。

```json
{
    "Deepseek": {
        "(?<![0-9])(?:408|429)(?![0-9])": "RateLimit",
        "(?<![0-9])(?:500|503|504)(?![0-9])": "ModelOverload",
        "(?<![0-9])413(?![0-9])": "PromptTooLong",
        "(?<![0-9])(?:400|401|402|422)(?![0-9])": "UnRecoverable"
    }
}
```

格式与匹配规则：

- 顶层 key 为 provider 名称，须与 `core/client/models.json` 的 key **完全一致**（不做模式匹配，
  自定义 provider 不继承内置规则）。仅对实际存在的 provider 配置条目，不提供 `"*"` 之类的通用
  兜底项；
- value 为「pattern -> `ErrorType` 成员名」映射。pattern 为 Python 正则，对 `str(error)` 执行
  `re.search(..., re.IGNORECASE)`；**按文件顺序取首个命中的规则**（顺序即优先级）；
- 数字错误码模式应带数字边界断言（如 `(?<![0-9])(?:408|429)(?![0-9])`），避免在 request id 等长
  数字中被误命中；错误码、错误类型等标识串直接写标识名（如 `context_length_exceeded`）。需要表达
  「同时包含多个信号」时可用前瞻断言（如 `"(?=.*429)(?=.*bill)"`）；
- **排序约定**：可恢复类型（`RateLimit` / `ModelOverload`）在前，终态类型（`PromptTooLong` /
  `UnRecoverable`）在后——绝大多数错误属于可恢复类型，前置可减少匹配次数；限定 / 例外规则紧随其
  所属的通用规则之前（如 Qwen 的 `InternalError.Algo.InvalidParameter` 例外位于 `InternalError`
  之前）。错误信息同时命中多条规则时，可恢复信号优先，例外限定规则优先于其通用规则；
- 未命中任何 pattern、provider 无配置条目或规则表为空时，由代码返回 `UnRecoverable`（fail-safe，
  不会无限重试），因此默认类型无需写入文件；如需为某 provider 指定可恢复的默认类型，把
  `".*": "RateLimit"` 作为最后一条规则写入；
- 配置错误不抛出异常，加载时逐条记录 error 日志：类型名非法时该条按 `UnRecoverable` 处理（pattern
  仍然生效，不会落入后续规则）；pattern 不是合法正则时丢弃该条；provider 的值为非对象时
  该 provider 无可用规则；文件缺失、JSON 语法错误或顶层不是对象时使用空规则集；
- 规则表采用懒加载并在模块级缓存，由 `bootstrap()` 预热一次（`load_error_rules`）；测试可通过
  `reset_error_rules()` / `load_error_rules(path)` 切换规则文件。

`ErrorType` 与对应处理方法（`with_retry_async` 中依次执行 `get_error_type`、查 `_HANDLERS`、`await`）：

| `ErrorType` | 动作 |
| --- | --- |
| `RateLimit` / `ModelOverload` | 还有重试额度时 `await asyncio.sleep(retry_delay(attempt))` 后重试；额度用尽则抛 `RuntimeError`（`__cause__` 为最后一次原异常）（`ModelOverload` 的 fallback 模型能力未接入，暂与 `RateLimit` 相同） |
| `PromptTooLong` / `UnRecoverable` | 原样上抛 |

重试次数 `max_retries`（初次调用之外最多重试的次数，末次失败后不再睡眠）与退避基数
`base_retry_delay_ms` 来自 `AgentConfig`（见 [`configuration.md`](configuration.md)）。

## 已知边界

- 同一轮内的多个工具调用按 `BaseTool.parallel_safe` 声明（分组函数 `group_parallel_tool_calls`，经 `ToolPool.is_parallel_safe()` 查询）分组（ADR-0008）：组内 `asyncio.gather` 并发，写文件 / 终端等未声明工具作为屏障自成一组，组间串行；扩展钩子、权限确认与渲染仍在每组的准备 / 收尾段串行执行；
- 工具结果仅取文本内容；图片由 `read_file` 通过 `ToolResult.images` 带回，再由 step 汇总为 user 注入消息（见 `tools.md`）；
- 权限策略由内置权限扩展在 `before_tool` 的 gate 阶段表决（地板直接硬拦截 / 规则票 / 默认层票；规则文件 `.nano-harness/.permissions.json`），票的裁决与确认卡渲染统一在 `core/extension/dispatcher.py`；`examples/tutorials/s08_hook_system.py` 是独立教学示例，不被代码读取。
