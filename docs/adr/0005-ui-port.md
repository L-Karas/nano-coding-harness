# 域层零 TUI 依赖：交互与渲染统一走 UI port

## Status

accepted

`core/interaction.py` 是域层 → UI 的端口（叶子 module）：除现有的 `ask_permission` / `ask_clarify` 外，新增渲染事件 `stream_assistant_response` / `render_tool_call` / `render_tool_result`（可选 `diff` 参数：write / edit 的 diff 随结果同卡渲染）/ `render_background_notification`（仅后台任务结果）/ `notify`（其它提示统一走 toast）与状态槽 `render_thinking_status` / `render_working_status` / `render_scope`，默认全部 no-op。`notify` 的正文固定 `markup=False`（纯文本，避免方括号被解析），只有真正的失败分支用 `severity="error"`，其余保持默认 `information`。`core/tui/render.py` 导入时经 `register_render(...)` 注册实现；`StepRenderer` 仍由主循环从端口函数组装并注入 Agent step，step 不依赖端口。

## Considered Options

- **扩展既有端口**（采纳）：一个 module 承载交互与渲染，headless 默认值集中可见；域层不再 import `core.tui`。
- **新建独立渲染端口**（拒绝）：域层要依赖两个 port，注册点分裂。
- **step 直接调用端口全局函数**（拒绝）：丢失 per-step 的 `StepRenderer` 注入 seam；端口若提供 renderer 工厂又会与 agent_step / tools 成环。

## 更新（2026-11-14）

端口 Adapter 不再靠 import 副作用注册：`core.tui.render.attach(app)` 在注册实现的同时挂上
App 句柄，`run()`、`run_test` 与 smoke 共用这一个入口；`import core.tui.render` 不再注册。
展示值构造移到 `core.tui.blocks`（纯），询问状态机移到 `core.tui.ask`（纯）、部件层在
`core.tui.dock`。设计见 `docs/superpowers/specs/2026-11-14-tui-deepening-design.md`。

## 更新（2026-12-22）

新增渲染事件 `render_error`：Agent 级错误（模型调用失败、续写重试耗尽）在聊天板上渲染
`⚠️ Agent Error` 错误卡，仅界面展示、不写入会话历史（原先只有瞬时 toast，会话停留在最后一条
工具消息上，观感像回合静默停止）。未接入 UI 时同样 no-op。
