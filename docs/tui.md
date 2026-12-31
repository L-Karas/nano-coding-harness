# TUI 界面

Textual 全屏界面。安装、启动与快捷键 / 内置指令见 [README](../README.md#tui-使用)。

弹窗列表 ↑/↓ 选择；表单窗 `Tab` / ↑/↓ 切字段；`/skills` 里 `Tab` 把调用信息填入输入栏（不发送）；
`/skills` / `/extensions` / `/mcp` 里 `Ctrl+E` 启用/禁用当前高亮项。
多数窗单击行 = `Enter`（切换 / 打开 / 执行），注销窗单击仅选中、`Delete` 执行。
`/settings` 表单支持鼠标：点下拉选项即落盘，点锁定输入框进入编辑态（输入后 `Enter` 保存）。

## 布局

工具调用与工具结果合并成一张消息卡：调用时先按「工具调用」样式（琥珀底色 + 琥珀左边框）渲染
`Tool Call:` 标题行与参数段（上限 4 行，超出折叠，点击展开；等待结果期间标题行前有盲文
动画 spinner，结果并回时移除）；结果按 `tool_call_id` 并回同一张卡
（结果段以同款样式的固定首行 `Tool Result:` 开头），卡样式换成结果样式（成功绿、失败红）；
write / edit 的 diff 与结果同卡且排在结果正文之前（diff 超长可折叠，结果正文固定收尾始终可见），
不再拆成独立的调用卡 / diff 卡 / 结果卡。无对应调用卡的结果（权限拦截、参数解析失败、
清屏后才到达）仍独立成结果卡。模型调用失败或续写重试耗尽的错误在聊天板上渲染
`⚠️ Agent Error` 错误卡（仅界面展示，不写入会话历史，`/compact`、`/new` 回放历史后不再出现）。
超限结果在 step 收尾段已经截断并落盘（见
[`context-compaction.md`](context-compaction.md) 第 3 节）：屏幕上显示的就是模型输入的
`<persisted-output>` 包裹文本（saved-path + 截断预览），折叠只影响屏幕可见行数；展开也只展开
这份有界预览，全文按提示用 `read_file <saved-path> offset=N` 续读。

聊天板窗口化挂载：DOM 挂载最近 `WINDOW_CARDS`（50）张卡片（不含占位卡），更早的消息以
顶部占位卡表示（`↑ N earlier messages · click to load`，N 为隐藏的卡片记录数）。点击占位卡
按 `PAGE_CARDS`（50）挂回上一批更早的卡片（只向上扩展窗口、不卸新卡片；新卡片先设为
不显示，等下一次屏幕刷新（挂载与排布完成）后再显示并补偿滚动位置，使视口停在翻页前正在看
的卡片上，避免视口跳到尚未渲染的区域；待显示期间重复点击无效），因此回到最新消息只需
滚回底部。贴底时（新增卡片 / 滚回底部 / 提交新回合 `Board.anchor`）把超出上限的最旧卡片
卸出窗口，上滚与翻页期间放宽；流式输出中的卡片不卸（流结束后补一次贴底收敛）。卸出窗口的
卡片部件即销毁，回看时按 `Board` 保留的卡片记录重建（展开 / 收起状态不保留）。已知边界：
并回到已卸出窗口的调用卡的结果只更新记录（占位卡计数不变），翻页回看时按并回后的卡片重建；
`Board` 保留会话内全部卡片记录，内存随会话长度增长。

左右分栏（约 4:1）：左侧标题栏 + 卡片式聊天记录 + 状态行 + 输入条 + 页脚（cwd / git 分支）
+ 底行：`Context Usage:` 标签 + 上下文占用条（盲文点阵：20 格 × 8 点，末格按点亮点数呈现部分填充，
一格内 0.625% 一档；40%/80% 阈值绿→黄→红）+ 占用百分比，
末尾括号提示压缩阈值（K/M 单位，青色，如 `(compact at 160K)`；`auto_compact` 关闭时改为 `(auto-compact off)`）
+ 其下方：左 `Approval Mode: <mode>` 显示当前实际生效的审批模式（`LLM` / `Decision Model` 暂按 `Manual`），
右端按实际行宽填充对齐显示当前模型（`(provider) model * level`）；
标签保持次级灰，模式值按危险度染色：`Manual` 黄 `#e5c890`、`Decision Model` / `LLM` 绿 `#a6d189`、
`Yolo` 红 `#e78284`（色表见 `core/tui/theme.py` 的 `APPROVAL_MODE_COLORS`，表外模式回落次级灰）；
右侧 Information 面板实时展示 Todos（`in_progress` 转圈）、后台任务（`running` 转圈）与
运行中的子代理（条目以 `role` 替代内部 id 展示）；分区按内容有无自动展开/折叠（空分区只留 `▶ 标题 · 0` 标题行，有内容的分区展开，
已完成 Todo / 后台任务也算内容），分区与条目均可点击折叠/展开，手动状态保持到该分区下次
「空 ↔ 非空」跳变（手动展开空分区时显示 `(Empty)`）；运行中且可停的后台任务 / 子代理条目行尾
有 `■`，点击指名停止（句柄存于 `RuntimeState`，回合结束后仍可停，见 [ADR-0009](adr/0009-background-cancel.md)）。

信息栏默认折叠为左缘 `»`/`«` 标签：Todos / 后台任务 / 子代理任一非空时自动展开，
全部清空后自动收回（用户手动展开过则保持）；`Ctrl+←` / `Ctrl+→` 按 10% 档调宽
（20%–40%），收窄到 20% 以下即折叠，折叠态按 `Ctrl+←` 回到上次宽度。

终端任务栏进度（OSC 9;4，Windows Terminal 等支持）：前台回合、runtime 回合（含 auto_loop 的
cron / 后台结果注入自动回合）、后台任务、子代理任一在跑即动态条；权限确认 / Yes/No 确认 /
clarify 挂起时黄色满格；全部结束才清除（退出时兜底清除）。回合外活动由 1s 轮询重估，写状态去重。

输入栏：回合运行中（前台回合 / 自动回合 / `/compact`）不禁用，占位按状态派生（与任务栏同一
决策点，1s 轮询兜底）：挂起询问由停靠区接管；回合运行中 `Working… Esc to interrupt`；跨回合有
运行中后台任务 / 子代理 `Background tasks running… Esc to cancel`；空闲为默认占位。回合运行中
按 `Enter` 提交普通消息 / `/new` / `/compact` 被拒并 toast 提示先 `Esc` 中断，输入栏文本保留
（只有被消费的提交才清空）。会话切换（`/new`、`/sessions` 选会话 / 删当前会话、`/fork`）有运行中
后台工作时先弹停靠区 `Yes` / `No` 确认（默认高亮 No，`Esc` = No），确认后把取消 / 已完成未消费
的通知写入旧会话存档、清空运行时状态与 Todos 再切换；无挂起询问且无回合时 `Esc` 对运行中的
后台任务 / 子代理同样先弹确认（见 [ADR-0020](adr/0020-session-switch-runtime-state.md)）。
确认问句不显示数量（统一用 all，覆盖挂起期间后台任务数量的变化）；确认挂起期间前提失效
（回合开始或全部后台工作完成）时确认自动按 No 收起，并 toast 告知原因（`Confirmation dismissed — ...`）。
状态行分基础状态与挂起询问提示（overlay）两层：询问提示只覆盖显示、不改基础状态；状态上下文
（`Thinking…` / `Working…`）退出仅在基础状态仍是该上下文写入的文本时恢复旧状态，确认收起后
自动回到当前基础状态（自动回合的状态提示不被清掉，也不残留已收起的确认问句）。

终端单元格宽度：键帽 emoji（`1️⃣` = 数字 + U+FE0F + U+20E3）在 Windows Terminal 缺组合圈字形时
按 3 格渲染，比 Textual 的单元格模型多 1 格，会把该行后续单元格（分栏线 / 滑块）整体右推；
正文 Markdown、工具结果卡（含 diff）、用户输入与右栏条目在入 UI 前统一降级为基字符（`1️⃣` → `1`）。
同理，占用条与状态行 spinner 依赖盲文点阵字形（U+2800–U+28FF）：终端字体缺字形时会显示方块，
宽度仍按 1 格计（缺字形不影响列对齐，只影响观感）。

## 界面模块

`core/tui/` 各文件职责：

| 文件 | 职责 |
| --- | --- |
| `__init__.py` | 包级 Interface：`run` / `ChatApp`（惰性导入） |
| `ui_textual.py` | App 装配 + 事件路由 + 入口（含 `--smoke` 自检） |
| `parts.py` | 部件取件门面：唯一知道 `#id` ↔ 部件类型 |
| `board.py` | 聊天画板：卡片记录与窗口化挂载（翻页）。工具卡并回 / 流式 Markdown / 清板 |
| `blocks.py` | 展示值构造：卡片正文 / diff / 折叠头行 / 键帽降级（纯，无 Textual） |
| `status.py` | 状态行部件（文本 + spinner） |
| `ask.py` | 待答请求状态机（权限确认 / Yes/No 确认 / clarify 共用，纯） |
| `ask_panel.py` | 询问视图 → 部件（幂等 reconcile） |
| `turn.py` | 前台回合 runner：busy 唯一写者 / 工作线程 / 收尾顺序 |
| `right_panel.py` | 右栏折叠态 / 宽度 / 手动展开意图 |
| `footer.py` | 页脚三行（环境快照 + token 来源均注入） |
| `commands.py` | `/` 指令、会话历史、用户消息分派（无自有状态） |
| `interactions.py` | 权限确认 / Yes/No 确认 / clarify 的 Textual 事件路由（无自有状态） |
| `render.py` | 端口 Adapter：线程桥接 + `attach()` + 调 App；展示规则在 `blocks` |
| `widgets.py` | 输入框与补全 |
| `screens/` | 会话 / 模型 / MCP / 登录等弹窗 |
| `panels.py` | 左栏分区与底部停靠区（`_ChatBoard` 的触底回调） |
| `cards.py` | 折叠卡片 |
| `info_panel.py` | 右栏信息面板 |
| `theme.py` / `app.css` | 主题与样式 |

包级 Interface 只有 `run` 与 `ChatApp`（`core.tui.__init__` 的 `__all__`）；`import core.tui`
不拉起 Textual。端口在 `render.attach(app)` 时注册（`run()`、`run_test`、smoke 共用），
`import` 无副作用。`ChatApp` 由两个无状态 mixin（`_CommandFlow` / `_DockInteractions`）
与五个 Module（`Board` / `AskState` + `AskPanel` / `Turn` / `RightPanel` / `Parts`）装配而成：
状态分别只存在于对应 Module，mixin 只把 Textual 事件翻译成对它们的调用。
`Turn.busy` 在生产代码中只有一个写者（`Turn`）；测试布置用 `tests/support.mark_busy`。
