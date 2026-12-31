# 会话切换的运行状态归属与清场

## Status

accepted

Todos、后台任务与子代理存于进程级 `RuntimeState`（ADR-0004 / ADR-0009），与当前会话无绑定：
`/new` 只 `reset()` 会话指针并清板，`/sessions` 切换与 `/fork` 只换当前会话。结果是切换会话后
旧 Todo 仍留在右栏，旧会话发起、跨回合仍存活的后台任务 / 子代理在完成后会经 `auto_loop`
把结果注入新会话（`SESSION_MANAGER.add_message` 在当前会话为空时还会自动新建会话）。本次统一
会话切换路径的运行时状态归属：

- **统一入口**：`/new`、`/sessions` 选中另一会话、`/sessions` 删除当前会话、`/fork` 选完消息后
  都经 `_request_session_switch`：`RuntimeSnapshot.running_work_count()`（运行中的后台任务数 +
  子代理数，子代理的 bg 记录不重复计数，已完成项与 Todos 不算）大于 0 时先弹 Yes/No 确认，否则
  直接清场并切换；选中当前会话不算切换（无动作）。删除当前会话同样先清场再删除（旧会话存档
  随即被删除）。
- **Yes/No 确认**：`AskKind.CONFIRM` 与权限确认共用 `AskState` 的「至多一个挂起请求」槽位与
  停靠区 `#perm-list`（`✓ Yes` / `✗ No` 两行，默认高亮 No，↑/↓ 或点击切换，Enter 确认高亮项，
  Esc 等价于 No）；确认挂起期间输入栏禁用、焦点在列表，状态行显示问句与操作提示
  （`{question}  ↑/↓ Yes/No · Enter confirm · Esc cancel`），不插聊天卡片。挂起确认时若有权限
  确认 / clarify 请求到来，先按 No 取消确认（丢弃 Yes 动作）再接受新请求。挂起确认的前提失效时
  同样按 No 自动收起并丢弃 Yes 动作：回合开始（含 auto_loop 自动回合），或全部后台工作已完成
  （会话切换 / 删除按 `has_running_background()` 为 False 判定，跨回合 Esc 按当前已无可取消
  条目判定）；确认问句不显示数量，统一用 all（`Cancel all running background task(s)?` 等），
  覆盖挂起期间后台任务数量的变化；由 `_progress_sync` 1s 轮询实时重算触发，收起时 toast 告知
  原因（`Confirmation dismissed — all background work has finished` /
  `Confirmation dismissed — a turn is now running`，title `ℹ️ Confirm`），避免被误认为界面异常。
- **清场**：确认（或无需确认）后 `RuntimeState.drain_work()` 在锁内取走运行中条目与已完成未消费
  的结果，清空 todos / background / background_results / subagents / cancels，锁外逐个投递取消
  （投递失败只记 warning）；`drain_notifications()` 把运行中的记为 `cancelled`
  （`[Background task cancelled]`）、已完成未消费的按真实状态格式化为
  `<background-task-notification>`，整批合成一条 `role: user` 的 `<injection_messages>` 注入
  消息追加到旧会话存档（前提：切换前的当前会话已有消息 / 已落盘，空会话跳过；不渲染通知卡片）。
  随后执行原切换动作。清场后迟到的完成回调由 `complete_background` 直接丢弃：不写结果、不记
  warning，避免再次被收集注入新会话。
- **Todo**：仅清 `RuntimeState` 内存列表，不写文件；所有会话切换路径一律清空。
- **删除当前会话**：`SessionPickerScreen` 的 `on_delete_current` 契约改为
  `(session_id) -> bool`；返回 False 表示宿主已清场清板、弹窗继续 `delete_session` 并刷新；
  返回 True 表示宿主接管——有运行中后台工作时弹窗 `dismiss` 回主屏弹确认，Yes 后清场、删除
  会话并清板。
- **跨回合 Esc**：无挂起询问且无回合（`turn.busy` 或 `_agent_running()`）时，若存在挂着取消句柄的
  运行中后台任务 / 子代理，按 Esc 弹同一 Yes/No 确认 `Cancel all running background task(s)?`；
  Yes 逐个 `cancel_work` 当前仍在运行的全部可取消条目（与右栏 ■ 同一通道）并 toast 告知实际
  取消数量。
  cancelled 结果沿既有
  通知通道注入当前会话并可自动开一轮（ADR-0009 不变）。有前台 / 自动回合或挂起询问时 Esc 保持
  原行为。
- **忙门禁**：`_dispatch_query` 的忙判断扩为 `turn.busy or _agent_running()`（含 `auto_loop` 的
  自动回合）；`/fork`、`/export`、`/skills` 选中后仍只检查 `turn.busy`，`/sessions` 不加忙检查。
- **输入栏**：回合运行中（前台或自动回合）不再禁用输入栏，占位 `Working… Esc to interrupt`；
  跨回合有后台工作运行中占位 `Background tasks running… Esc to cancel`；空闲为 `PLACEHOLDER`；
  挂起询问期间由 AskPanel 管理（不覆盖）。占位与启用态统一由 `_progress_sync` 派生（1s 轮询
  兜底），`Turn.start` 不再置 `prompt.disabled=True`，`Turn.finish` 不再直接写占位 / 禁用。
  状态行分两层：基础状态（回合 / 状态上下文写入）与挂起询问提示（AskPanel 的 overlay，只覆盖
  显示、不改基础状态）。状态上下文（Thinking… / Working…）退出时仅当基础状态仍是该上下文写入
  的文本才恢复进入前的状态；询问提示不进入上下文快照，收起后自动回到当前基础状态（自动回合
  的 Thinking… 不会被确认收起清掉），也不会把已收起的确认问句写回状态行。
  回合运行中按 Enter 提交普通消息、`/new`、`/compact` 被拒并弹 toast
  `Agent is still running — press Esc to interrupt, then send`（title `⏳ Busy`）；只有被消费的
  提交才清空输入栏，被拒时保留文本。

## Considered Options

- **有运行中后台工作时拒绝切换 vs 取消后切换 vs 放行**（采纳确认后取消并切换）：拒绝要求用户
  先手动清场；放行会让旧会话的后台结果污染新会话。确认后的取消是显式的破坏性动作，需要 Yes/No
  二次确认。
- **取消结果丢弃 vs 写入旧会话**（采纳写入旧会话）：切回旧会话时模型需要知道当时的后台任务
  已被取消 / 完成于何处；写入旧会话存档比丢弃更完整。
- **二次确认复用原地确认（`_InlineConfirm`）vs 停靠区 Yes/No 列表**（采纳停靠区列表）：
  与权限确认共享同一套 `AskState` / `#perm-list` / 键位（↑/↓、Enter、Esc），主屏无需新增确认
  状态机与专用按键拦截。
- **跨回合 Esc 取消结果不注入 vs 照旧注入**（采纳照旧注入，ADR-0009 不变）：取消是可辨认的
  结局，`<status>cancelled</status>` 通知沿原有通知通道回流，模型在下一轮可见。
- **回合运行中禁用输入栏 vs 不禁用但发送被拒**（采纳后者）：用户可以在回合运行中继续键入 /
  执行指令，发送时得到明确提示（先 Esc 中断），被拒的文本保留，不必重新输入。
- **Todo 与会话绑定（按会话保存 / 恢复）vs 切换即清空**（采纳切换即清空）：Todo 只存在于
  进程内 `RuntimeState`，不落盘；新会话 / 切换后的清单由模型重新写入。
