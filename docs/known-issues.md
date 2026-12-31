# 已知问题

记录已发现但暂未处理的问题。问题解决后更新或移除对应条目，并同步相关文档 / ADR。

## 跨进程会话并发（未处理）

同一台机器上多个进程（同一工作目录的多个 TUI 实例、后台进程）共享同一批会话文件
（`.nano-harness/.session/<workdir>/`），当前不做任何跨进程协调：

- **同一会话被两个进程同时使用**：会话文件没有占用标识，两个进程都可以打开并写同一个
  `session-*.jsonl`。
  - 整文件重写（`save_request_context`、`update_messages`、`new_session` 的 fork 前缀）会把
    另一进程追加的消息行丢掉；
  - 一进程追加消息、另一进程整文件重写交错时同样可能丢行。
- **没有「正在使用中」标识**：`/sessions` 列表不显示会话是否正被其他进程使用。
- **删除不检查占用**：`delete_session` 直接删除会话文件，可能删掉另一进程正在使用的会话。

历史：曾实现过「会话占用锁」方案（sidecar 锁文件 `<会话文件>.lock` + OS 原生锁
`msvcrt.locking` / `fcntl.flock`，配合 `/sessions` 列表绿色 `● ` 前缀、占用时拒绝进入 / 删除并
notify「该会话正在被另一进程使用」），后按需求移除；需要重新处理时可参考 git 历史重新评估。

相关代码：`core/context/session/session.py`、`core/tui/screens/session.py`。

## 配置文件写前先读的并发窗口

配置类 JSON 状态文件（`.settings.json`、`.auth.json`、`.custom_providers.json`、
`.custom_models.json`、`.web_search_auth.json`、`.skills.json`、`.mcp/.mcp.json`、
`extensions/*/extension.json`、`.scheduled_tasks.json`）的写入走「读盘最新 → 只应用本次改动 →
原子写回」（`update_json`，见 [ADR-0021](adr/0021-cross-process-shared-state.md)）。读盘与
`os.replace` 之间有毫秒级窗口，两进程在同一瞬间写同一文件时可能丢一次写入（明确接受）。

## 写入失败只有日志

写入失败（磁盘满、权限不足、Windows 上目标文件被其他程序打开等）只记日志，不向 UI 提示。

## 其他

- agent 的 `write_file` / `edit_file` 可直接写入 `.permissions.json` 与 `extensions/`，不经过
  `update_json`（见 [permissions.md](permissions.md)「已知风险」）。
- 工作目录转义有损：`E:\a_b` 与 `E:\a/b` 落到同一会话目录（[ADR-0011](adr/0011-session-directory-per-workdir.md)）。
- 旧会话文件缺少首行 `session_meta` 记录时：标题为空、时间戳取默认值（旧索引迁移已一次性
  完成，代码不保留迁移逻辑）。
- `session_meta` 的 `timestamp` 只在整文件重写时写回；仅追加消息（`add_message`）时文件内的
  `timestamp` 不变（内存里的会话时间戳仍更新）。重启后 / 其他进程看到的列表时间戳是最近一次
  重写（`save_request_context`、`update_messages`、fork 新建等）时的时间。
