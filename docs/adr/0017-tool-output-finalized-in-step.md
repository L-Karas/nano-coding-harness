# 工具输出在 step 收尾段定型（渲染即模型输入）

## Status

accepted

工具结果以前是「先原样渲染、下一轮 `prepare_messages` 才截断落盘」：屏幕上是原始全文，模型
下一轮只看到 `<persisted-output>` 包裹（截断预览 + 保存路径），两者从一开始就不是同一份文本；
会话文件在下一轮前也存着全文（中途退出就永久存着）。同时 TUI 的卡片折叠需要按宽度测量完整
正文，全文越大挂载 / 宽度变化越慢。

现在工具输出在 **step 收尾段定型**：`after_tool` 之后、渲染与写消息之前调用
`core.context.tool_output.bound_tool_output(tool_call_id, tool_name, content)`——超限（2000 行 /
50KB 双上限）时全文落盘并回填 `<persisted-output>` 包裹，未超限原样返回；这一份返回值同时交给
`renderer.on_tool_result` 与 `_tool_message`，所以屏幕、会话与模型输入是同一份正文（折叠只影响屏幕可见
行数），落盘文件当场存在，会话文件也立刻变小。main / sub-agent 共用同一 step，行为一致。

`prepare_messages` 的 `truncate_large_tool_outputs` 保留为兜底：只处理旧会话 / 中途退出留下的
未定型消息（工具名从 `assistant.tool_calls` 映射），已定型（`<persisted-output>`）与 `read_file`
输出（工具侧已截断、自带 `offset` 续读提示）原样跳过，重复执行幂等。落盘写在原路径
`.nano-harness/.task_outputs/tool_results/<tool_call_id>.text`，文件已存在时保持既有内容
（幂等重放），不改成覆盖写。

## Considered Options

- **step 收尾段定型**（采纳）：唯一同时看得到渲染槽与待写消息的位置；一致性收敛到一处实现，
  子代理自动受益。
- **保留「prepare_messages 截断 + 渲染侧算同一份预览」**（拒绝）：两个时机两套调用，容易漂移；
  渲染后到下一轮落盘之间进程退出会出现「屏上写了路径、文件不存在」；会话仍先存全文。
- **让模型拿到全文**（拒绝）：放弃上下文预算，长工具输出必然撑爆窗口。
- **工具内部落盘**（拒绝）：工具只负责产出内容（ADR-0001 / 0002），`after_tool` 扩展也要拿到
  完整文本；tool 层不承担上下文预算。
- **同时把折叠改为惰性测量**（暂缓）：定型后正文有界（≤2000 行 / 50KB），实测单卡挂载约 +60ms、
  宽度变化约 +10ms；若将来上调内联预算，再改成「量到折叠边界即停」。

## 影响与已知边界

- 大结果卡显示的就是模型输入的那份 `<persisted-output>` 包裹文本，不再是原始日志；折叠只影响
  屏幕可见行数，展开也只展开这份有界预览，全文按提示用 `read_file <saved-path> offset=N` 续读。
- 后台任务结果走另一条通道（`<background-task-notification>`）：`collect_background_results` 仍只
  截断不落盘，模型会永久丢掉尾部；同属「渲染与模型输入不一致」病灶，另行处理。
- 旧会话里已存的大消息在首次 `prepare_messages` 兜底前，回放仍按全文渲染一次。
