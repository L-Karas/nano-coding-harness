# 会话导出（/export）与请求上下文记录

## Status

accepted

`/export` 把当前会话导出为自包含单文件 HTML（`.nano-harness/exports/`，无外部资源、离线可开），
供用户可视化分析会话记录。导出页除了消息，还要展示「模型实际收到的 System Prompt 与工具定义」，
而这份内容在会话 jsonl 的普通消息里并不存在：系统提示由 `build_system_prompt("main", pool.schemas())`
在每次模型调用前即时构建，依赖当时的技能表（`/skills` 启用状态）、记忆表（`save_memory`）、工具表
（MCP 启停 / `enable_experimental_tools`）与平台指南——同一个会话内也会变化，且从不落盘。
导出时重建只能反映「导出这一刻」的状态，不等于该会话先前每一轮请求时模型收到的内容。

参考做法（pi 的会话文件）：pi 把系统提示作为一条 `role=system` 的消息条目连同 `sections` /
`toolsAdded` 直接保存在会话 jsonl 里，不为系统提示额外维护一份快照文件。本实现采用同类思路：
把最近一次模型请求的上下文作为**会话文件里的一条记录行**保存，不新增侧车文件。

请求上下文记录由 `run_agent_step` 内部完成（不经调用方传参，也不挂在渲染槽 `StepRenderer` 上）：
`StepPolicy.record_request_context` 为 True 时（主循环的 `MAIN_STEP_POLICY` 开启，子代理的 `StepPolicy`
保持默认关闭），在 `before_llm` 扩展之后、调用模型之前，把本次请求的 `system_prompt`
（`llm_ctx.messages[0]`，含扩展改写）、`tools`（`llm_ctx.tools`）、`max_tokens`（钳制后实际发送的值）
连同 `client` 的 provider / model / 思考档位组装为 `RequestContext`（`core/context/request_context.py`），
交给 `SessionManager.save_request_context()` 落盘；写入失败只记日志，不影响模型调用。子代理不落记录：
子代理与主代理共用 `SESSION_MANAGER`，写记录会覆盖主会话的 system prompt / 工具定义。

会话文件（`session-<ts>-<uuid>.jsonl`）的第一行在需要时可是一条记录：

```json
{"type": "request_context", "captured_at": "...", "system_prompt": "...", "tools": [...],
 "provider": "...", "model": "...", "thinking_level": "...", "max_tokens": 16000}
```

- **写入**：内容（除 `captured_at` 外）未变化时不重写文件；变化时重写会话文件（记录行 + 全部消息行），
  并把 `captured_at` 置为该次请求的本地时间。只留最新一份，不记录每次变更历史。
- **记录类型**：`core/context/request_context.py` 的 `RequestContext`（system prompt / 工具 schema /
  provider / model / 思考档位 / max_tokens / captured_at）是记录形状的唯一来源；`to_record()` /
  `from_record()` 负责会话文件记录行的序列化与还原（`from_record` 对缺字段取默认值，字段无法解析时
  按空值处理，避免单条坏记录使整份会话加载失败）。
- **读取**：`load_session()` 按行解析——有 `role` 键的行是 `Message`；`type=request_context` 的行解析
  为 `RequestContext` 存入 `Session.request_context`（无记录时为 `None`）；其他无 `role` 的行告警跳过。
  记录行不进 `messages`（LLM 历史、token 估算、TUI 回放都不受影响）。
- **全量重写**：`update_messages` / `/compact` 走 `_update_session_messages(append=False)`，重写时先写
  记录行再写消息行；`add_message` 的追加写只追加消息行，记录留在首行。
- **元数据边界**：会话索引只留元数据，`_update_session_index()` 不写 `request_context` 字段（加载时
  按默认 `None` 补齐），避免索引膨胀（103 个会话的索引 16.6 KB → 带上下文会到约 1.1 MB）。（注：
  会话索引已由 [ADR-0021](0021-cross-process-shared-state.md) 下线，元数据改为会话文件首行的
  `session_meta` 记录；`request_context` 记录仍位于它之后、消息之前。）
- **生命周期**：删除会话即随文件消失；fork 只带消息前缀，新会话 `request_context` 为 `None`（下一次
  请求再写）；旧会话没有记录行 → 导出回退重建。
- **导出读取**：`build_export(session)` 直接取 `session.request_context`；
  没有记录时调用 `build_system_prompt("main", assemble_tool_pool(...).schemas())` 重建，并在页面
  显式标注 `Rebuilt at export` 与 `it is not what the model actually received`。

导出页面由 Python 侧预渲染静态 DOM（打开即见内容、可用 pytest 断言 HTML 字符串），内联一小段 JS 只做
交互（折叠 / 搜索 / 过滤 / 大纲跳转 / 消息 id 复制 / 侧边栏拖拽调宽），不内嵌原始 JSON，也不在浏览器里
渲染消息。页面文案统一英文；消息列在剩余宽度内居中（`#content` 限宽 + `margin: 0 auto`）；侧边栏宽度
可拖拽（240–840 px，双击复位，宽度记忆写 localStorage，file:// 下不可用时静默忽略）。导出页只保留大纲
的**定位**功能（条目标识 `id` + 大纲 `href` 跳转 + `scroll-margin-top: 96px` 避开 sticky 工具栏），
不提供复制链接按钮（pi 的 copy-link 是给深链定位用的，本导出不需要）；大纲点击后在目标条目 / 工具卡上
播放 `jump-highlight` 高亮动画（1.6 秒，`animationend` 后清除类名）。每条消息条目头部与每张工具卡头部
右上角有 id 复制按钮（按钮面只显示 `ID`，不展示完整 id；点击复制消息 id，成功 / 失败在按钮上显示
`✓` / `✗` 约 1.2 秒；优先 Clipboard API，不可用时回退 `execCommand("copy")`；按钮文案不参与搜索匹配）。
大纲条目角色用完整标签：用户消息 `[user]`、没有工具调用的 assistant `[assistant]`（带工具调用的
assistant 由 `[tool]` 条目代表）、工具调用 `[tool]`、注入消息 `[injection]`（标签为橙色；合成消息不入
大纲）；工具失败（结果以 `TOOL_ERROR_PREFIX` 开头）的 `[tool]` 条目标签为红色（`error` 类）。大纲高亮
只切换 `active` 类，不自动滚动侧边栏（避免滚到底后被拉回顶端）。工具调用与结果按 `tool_call_id` 合并
成一张卡，diff 超过 20 行时与工具结果同规则折叠（前 10 行预览 + 全文；全文开关文案折叠态
`Show all N lines`、展开态 `Collapse`，`Expand Tools` / `Expand Thinking` / `Expand all` 全局按钮一并
展开）；System Prompt 卡片同样按 Markdown 渲染（预览与全文共用 `core/export/markdown.py`）。该渲染器只放行换行标签 `<br>`（记忆 /
工具表单元格把换行序列化成 `<br>`、竖线转义成 `\|`，见 `core.context.prompt._escape_table_cell`），
其余原始 HTML 一律按文本转义；表格拆行按未转义竖线切分并把 `\|` 还原为字面量竖线。消息部分以会话记录
为准（保留 usage / diff / 推理等分析元数据），不另渲染请求视图；页面信息区注明请求视图与记录之间的
差异（剥掉消息元数据、非视觉模型图片替换为占位文本、`before_llm` 改写不落盘）。

## Considered Options

- **会话文件首行记录行**（采纳）：与会话同生命周期（删除 / 备份 / 移动只有一个文件），参考 pi 把系统
  提示保存在会话记录内的做法；记录进 `Session.request_context`，消息历史零污染；内容未变不重写文件。
- **侧车文件 `<会话主名>.request.json`**（曾实现，后弃用）：需要在删除会话时连带清理、与会话文件两份
  同步；用户要求对齐 pi「随会话保存」的方案。
- **独立 `role=system` 消息行**（拒绝）：与 pi 形似，但会把 system 消息混进 `messages` 历史——
  `to_llm_messages`（会被当成第二条 system）、compact、token 估算、TUI 历史回放都要加特殊过滤。
- **会话索引的 `Session` 字段**（拒绝）：索引会被 `load_session_list()` 全量读取，带上下文后
  16.6 KB → 约 1.1 MB。
- **导出时即时重建**（拒绝为唯一来源）：零存储改动，但反映导出时的技能 / 记忆 / MCP 状态，无法满足
  「导出的 system prompt 是模型实际收到的内容」；保留为无记录时的回退并显式标注。
- **每次请求都刷新 `captured_at`**（拒绝）：每次模型调用都要重写整份会话文件；改为内容变化才重写，
  `captured_at` 即上下文变更时刻。
- **保留每次变更历史 / 请求序号**（拒绝）：文件按「system prompt 11 KB × 变更次数」线性增长；
  只留最新一份。
- **捕获点放在 `agent_loop` 调 `build_system_prompt()` 处**（拒绝）：不覆盖外部扩展在 `before_llm`
  对 `llm_ctx.messages` 的改写，且拿不到钳制后的 max_tokens。
- **`run_agent_step(..., on_request=回调)` 参数 / `StepRenderer.on_request` 字段**（曾实现，后弃用）：
  记录逻辑留在 `agent_loop`，调用方把回调传进 step；用户要求记录由 step 自己完成、不经传参，
  `agent_loop` 不再持有捕获函数。
- **按 `tctx.agent_name` 身份判定是否记录**（曾实现，后弃用）：`agent_name` 本义是发起者身份，兼任
  落盘开关后接口看不出这条约束（`ToolContext` 默认身份即主代理）；改为
  `StepPolicy.record_request_context` 显式声明，主循环 `MAIN_STEP_POLICY` 开启。
- **记录形状写在 dict / 关键字参数 / 导出侧 dataclass 三处**（曾实现，后弃用）：生产者造 dict、存储方
  逐键接收（`**` 解包，键名错只在运行时报错）、导出方再拆一次；改为统一的 `RequestContext` 类型。
- **仿参考实现内嵌 base64 JSON + 浏览器 JS 渲染**（拒绝）：需内联 Markdown / 语法高亮库（约 170 KB），
  渲染逻辑全在 JS 里难以测试；改为 Python 预渲染 + 轻量自写 Markdown（无语法高亮）。
- **导出页内嵌原始会话 JSON / 下载 JSONL**（拒绝）：HTML 已含全部原文，原始 `.jsonl` 本就留在
  `.nano-harness/.session/`。

## 影响与已知边界

- 新增 `PATHS.EXPORT_DIR`（`.nano-harness/exports/`，`bootstrap` 创建；被 `.gitignore` 的 `.*` 覆盖）；
  导出文件名 `session-export-<YYYY-MM-DD_HH-MM-SS>-<会话 uuid 前 8 位>.html`，同秒冲突追加 `-2` / `-3` …，
  原子写（`core/shared/file_io.atomic_write_text`）。
- `/export` 在 `core/tui/commands.py` 的 `_OPENERS` 中接线（`/` 指令只能空闲时输入，方法内仍按 busy
  门禁拒绝，与 `/fork` 一致）；成功 toast 显示导出文件绝对路径，失败为 error 级 toast；无当前会话 /
  空会话只提示；不自动打开浏览器。
- 会话 jsonl 不再保证「每行都是 Message」：按行消费会话文件的外部脚本需跳过没有 `role` 键的记录行；
  本仓库的 `load_session` / 测试已按此解析。
- 记录只覆盖主代理的请求；子代理不落记录（`StepPolicy.record_request_context` 默认关闭，子代理的
  `StepPolicy` 不开启）。记录写在 `core/agent_step.py` 内部，不经 `StepRenderer`（渲染槽只放渲染回调），
  也不经调用方传参。
- 记录是「最近一次请求」：同一会话中途切换模型 / 思考档位后，页面上展示的是最后一次请求的参数；
  历史请求的差异不保留；无请求序号字段。
- 会话按秒级时间戳落盘、token 无费用字段：导出页只展示时间戳与 token 汇总，不展示「耗时」与费用。
- 导出页的搜索 / 过滤 / 折叠是纯前端交互；类型过滤按钮（Assistant / Tool / User，可多选）各自切换
  `body.hide-assistant` / `body.hide-tool` / `body.hide-user` 类，只隐藏对应元素：隐藏 Assistant 时
  带工具卡的助手条目（`entry assistant has-tools`）保留工具卡、只隐藏自身文本部分，工具卡由 Tool 过滤
  控制；System Prompt 卡片与 Tool definitions 卡片不受类型过滤影响（原 User only 的隐藏行为不再提供）。
  状态栏按 `article.entry` 可见数统计（高度为 0 的空壳条目不计入）。侧边栏宽度记忆依赖 localStorage，
  file:// 下被禁用时每次打开回到默认 300 px。
