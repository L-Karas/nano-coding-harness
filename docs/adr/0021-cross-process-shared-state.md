# 跨进程共享状态：写前先读与会话文件自描述

## Status

accepted

同一台机器上可以同时运行多个进程（同一工作目录的多个 TUI 实例、后台进程），它们共享同一批
持久化文件：`prod` 模式下 `.nano-harness/` 根下的配置（`.settings.json`、`.auth.json`、
`.custom_*.json`、`.skills.json`、`.mcp/.mcp.json`、`.scheduled_tasks.json`、
`extensions/*/extension.json`）由所有项目、所有实例共享；会话文件与 `session_index.jsonl`
按工作目录分目录（ADR-0011），同一工作目录的多个实例共享同一目录。

此前的写路径都是「把进程启动时读入的内存快照整份写回」，从不重读磁盘：

- `session_index.jsonl` 在每次 `add_message` 时用内存 `session_map` 全量重写：后写者会让先写者
  的会话条目从索引中消失；索引被截断时 `load_session_list` 吞掉异常返回空列表。
- 配置文件（`.settings.json`、`.auth.json`、`.skills.json`、`.scheduled_tasks.json` 等）同样
  以内存快照整份覆盖。

## Decision

1. **配置类 JSON 状态文件不加锁，写前先读**：统一入口
   `core.shared.file_io.update_json(path, mutate, default=None)`——读盘最新 JSON、`mutate`
   只应用本次改动、`atomic_write_text` 原子写回。各写入口只描述本次改了多少：
   `save_config(changes=...)` 只写入相对原值发生变化的字段；provider / 模型增删、技能开关、
   cron 任务增删、MCP server 增删、扩展启停都只改单条目。读盘与 `os.replace` 之间仍有一个
   毫秒级窗口，不做互斥（明确接受）。`.scheduled_tasks.json` 的初始内容改为 `[]`
   （`bootstrap` 不再创建 0 字节占位文件；`update_json` 把空文件按缺失处理）。
2. **会话文件自描述，会话索引下线**：会话文件首行是
   `{"type": "session_meta", "title": ..., "timestamp": ...}`（`timestamp` 与旧索引的
   `timestamp` 同义，取 `_get_timestamp()`；每次 persist 更新会话时间戳，重写时写入 meta 记录，
   追加时只更新内存）；
   会话列表由扫描 `SESSION_DIR` 投影（`session-*.jsonl`），并移除磁盘上已不存在的会话；
   `session_index.jsonl` 与 `PATHS.SESSION_INDEX_FILE` 删除。旧会话文件与旧索引的迁移已
   一次性完成，代码中不保留迁移逻辑。
   全量重写（`save_request_context`、`update_messages`、fork 前缀）走 `atomic_write_text`；
   消息追加带 fsync。`request_context` 记录仍位于会话文件首行 `session_meta` 之后、消息之前。

## Considered Options

- **全量文件锁 + 读-改-写**（拒绝）：`session_index.jsonl` 是全量内存快照写，锁只能避免撕裂、
  不能避免丢失更新；且要为全部状态文件引入跨进程互斥与失败等待语义。
- **会话文件纯追加记录流**（拒绝）：把 `request_context` 也改为追加、读取取最后一条会让会话文件
  持续膨胀——该记录含 system prompt 与工具 schema，可达几十 KB。
- **会话占用锁**（曾实现，已按需求移除）：sidecar 锁文件 `<会话文件>.lock` + OS 原生锁、
  列表 `● ` 标记、占用时拒绝进入 / 删除。当前不作为决策保留，跨进程会话并发的未解决问题记录在
  [`docs/known-issues.md`](../known-issues.md)。

## Consequences

- 配置写入不需要跨进程锁；每次写入基于磁盘最新内容合并，不再覆盖其他进程的改动。两个进程
  同时写同一文件的极小窗口仍可能丢失一次写入，明确接受。
- 会话列表不再依赖共享索引文件：任一进程删除会话后，其他进程刷新列表即可看到。
- 会话文件不做跨进程协调，相关已知问题见 [`docs/known-issues.md`](../known-issues.md)。

相关：[ADR-0006](0006-session-owns-messages.md)、[ADR-0011](0011-session-directory-per-workdir.md)、
[ADR-0014](0014-paths-snapshot.md)、[ADR-0018](0018-request-context.md)。
