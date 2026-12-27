# 记忆生命周期工具与注入预算

## Status

accepted

`save_memory` 原本是唯一的记忆工具：没有按 id 修改或删除的入口，系统提示词中的记忆表也没有 ID 列，
写入不做任何校验，注入不设上限。实际运行目录 `.nano-harness/.memory/` 因此积累出 30 条、约 5.9 万
字符的记忆全文（每轮模型调用的系统提示词都整表注入），其中大部分是一次性任务实施记录，同一主题
按「修订一次、新建一条」形成版本链（正文写着「以本条为准」「取代 memory-xxxx」，另有一条标题相同的
误存重复）。本次补齐记忆的生命周期与注入预算：

- **生命周期工具**：新增 `update_memory(id, title?, content?, mem_type?)`、`delete_memory(id)`、
  `load_memory(id)`，与 `save_memory` 同为 main-only。`scope` 不可改（变更作用域 = 删除后重建）。
  `MemoryManager.update_memory()` 保留原 `created_at`、刷新 `updated_at`。按 id 查 / 改 / 删的入口
  经 `_path_for_id` 校验 `id` 只含字母、数字、下划线、连字符（`_MEMORY_ID_RE`）——工具化后模型传
  `../../.skills` 这类相对路径会拼出记忆目录之外的文件名（可删掉 `.skills.json` 等），必须拒绝。
- **ID 可见**：记忆表增加 `ID` 与 `Updated` 两列，列序 `ID | Memory title | Memory content |
  Memory type | Scope | Updated`；`Updated` 缺时间戳的旧条目显示空串。
- **工具返回文本**：`save_memory` 的工具入口由返回 `(提示, id)` 元组改为返回提示字符串。元组经
  `ToolPool` 的 `str(content)` 后会变成 Python 元组字面量 `('[Memory created] id: …', 'memory-…')`，
  这是违反 `BaseTool.run() -> str` 约定的唯一工具。
- **写入校验**：标题与正文非空；标题 ≤ 100 字符、正文 ≤ 2000 字符（`MEMORY_TITLE_MAX_CHARS` /
  `MEMORY_CONTENT_MAX_CHARS`）；`mem_type` 必须是四类之一。标题（空白折叠为单空格、忽略大小写）或
  正文（去首尾空白）与既有记忆相同时拒绝创建，错误信息给出既有条目的 id 并提示改用 `update_memory`；
  `update_memory` 同样排除自身后做重复校验。校验失败抛 `ValueError`，由 `ToolPool` 转为工具错误。
- **注入预算**：记忆表正文只注入前 `MEMORY_TABLE_PREVIEW_CHARS = 200` 个原文字符（超长截断并以 `…`
  收尾；按转义前计，换行转 `<br>` 后单元格略长），完整正文经 `load_memory` 按 id 读取。两个系统提示
  模板的 Memories 段各加一行说明「行尾 `…` 为截断预览，完整正文用 `load_memory` 按 id 读取」。子代理的
  工作目录与主 `WORKDIR` 相同时与主代理注入同一张表（global + local），不同时只注入 `scope == "global"`
  的记忆——local 记忆目录始终按主 `WORKDIR` 派生（ADR-0015），别的目录的子代理用不上那些约定。按现有
  30 条数据，主代理记忆表由约 5.9 万字符降至约 8.6 千字符。
- **时间戳**：`Memory` 增加 `created_at` / `updated_at`（`%Y-%m-%d %H:%M:%S`，与消息 / 会话记录同一
  格式），写入时落盘；旧文件缺字段时按空串读取（dataclass 缺省值），不做迁移。
- **顺序与缓存**：`load_memories()` 返回顺序固定为 (global 在前, id 升序)，不依赖 dict 插入序或
  `glob` 的目录顺序，使每轮系统提示词前缀稳定（利于提示词前缀缓存）。`load_memories()` 以两个记忆
  目录的文件签名（作用域 + 文件名 + mtime + 大小）判断缓存有效性，签名未变时直接复用缓存，不再每轮
  重读全部 JSON；创建 / 更新 / 删除将签名置 None 以强制下次重扫。`load_memory(id)` 命中磁盘时回填
  缓存。
- **原子写入**：`_save_memory` 先写同目录 `<id>.json.tmp` 再 `replace` 目标文件，失败时删除临时文件
  并抛出异常；创建时不再先写缓存，写盘成功后才入缓存（避免写失败留下只在缓存里的孤儿条目）。
- **并发**：`MemoryManager` 以一把 `threading.RLock` 覆盖全部公开方法的内存缓存读写
  （`save_memory` 已声明 `parallel_safe=True`，共享可变状态须同步）。
- **工具描述指导**：`save_memory` 的类 docstring（即工具描述）写明只保存跨会话稳定的事实（用户偏好、
  纠正、项目约定、外部资料），不保存任务进度、工作日志、未提交改动说明、commit / code-review 记录等
  可从仓库或会话历史恢复的内容，并提示修订既有条目用 `update_memory`；`scope` 字段描述写明
  `user` / `feedback` 偏好通常放 `global`；`content` 字段要求首句写出结论（系统提示词只展示前 200 字）。

已有记忆不做自动清理：现存条目中的任务实施记录与版本链由人工用 `delete_memory` 或删除文件清理。

## Considered Options

- **整条覆盖式更新 vs 按字段更新**（采纳按字段更新）：可选字段省略即保持原值，模型不必复述未改内容；
  代价是 schema 出现 `anyOf: [type, null]`。
- **重复只校验正文 vs 标题也校验**（采纳都校验）：观测到的误用是同一标题反复新建，标题冲突也拒绝能
  直接拦住该模式；代价是不同内容的记忆不能共用同名标题。
- **注入总字符预算 vs 每条预览 + 按需读取**（采纳预览）：预览即给出定界（每行正文按原文字符计最多 200，
  转义后略长），完整正文经 `load_memory` 按需拉取；总预算需要处理截断与省略提示，复杂度更高。
- **子代理一律只注入 global vs 按工作目录判断**（采纳按工作目录）：子代理与主代理同目录时（缺省）需要
  local 里的项目约定（如日志约定），只有换了工作目录的子代理才与 local 记忆无关；代价是多一次路径比较。
- **变更作用域支持 vs 不可改**（采纳不可改）：作用域迁移要跨目录移动文件并处理重复 id，使用频率低，
  删除重建即可。
- **加载每轮重读磁盘 vs 文件签名缓存**（采纳签名缓存）：签名仍是每轮一次 `stat`，但避免解析 JSON；
  `glob` 顺序问题同时以固定排序解决。
