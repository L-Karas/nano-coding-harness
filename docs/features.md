# 扩展能力（MCP / Skills / Extensions / Memory / Cron）

## MCP 接入

编辑 `.nano-harness/.mcp/.mcp.json`：

```json
{
  "mcpServers": {
    "weather": { "command": "uv", "args": ["run", "stdio_server.py"] },
    "fetch": { "type": "streamable_http", "url": "https://example.com/mcp" },
    "bing": { "type": "sse", "url": "https://example.com/sse" }
  }
}
```

支持 stdio / sse / streamable_http；配置变化在下次获取时自动重建连接。
每个 server 可加 `"enabled": false` 表示禁用（缺省即启用）；禁用项启动时不建连、不贡献工具，
但在 `/mcp` 窗口保留条目，按 `Ctrl+E` 可运行时重新启用并后台重连。Insert 改连接参数不会
改变启用状态，Delete 才会彻底删除配置。失败或禁用的 server 按 Enter 只提示，不打开工具列表。
所有 MCP 会话归属独立后台事件循环，工具调用经 `run_coroutine_threadsafe` 调度回去执行（可被 Esc 取消）。
启动时入口（`core.cli.main()` → `start_agent_runtime()`）预热连接；若建连未完成，本次回合回退为纯内置工具池，
且每个 30s 窗口最多阻塞等待 5s，不会每轮都被拖住。

## Skills

技能从三处扫描，同名靠后来源覆盖靠前：global `~/.agents/skills/`、user `.nano-harness/skills/`、project `<cwd>/.agents/skills/`（优先级 project > user > global）。每处一个 `<name>/SKILL.md`，YAML frontmatter 提供 `name` / `description`：

```markdown
---
name: my-skill
description: 一句话说明这个技能做什么
---
技能正文；`load_skill` 把它与 `SKILL.md` 路径一起包进 `<skill>` 标签返回给模型。
```

扫描在启动阶段（`core/bootstrap.py` 的 `bootstrap()`）执行一次，技能摘要进入系统提示词的 Available skills 段。
`/skills` 弹窗中 Enter/点击直接把技能作为一轮对话发出；Tab 把 `[Invoke skill '<name>']` 填入输入栏
并聚焦，用户可继续写补充消息后一起发送。方括号只包住调用本身，其后内容即补充信息；
技能调用视为用户消息，可作为会话标题并参与 `/fork`。
`Ctrl+E` 切换选中技能的启用状态，落盘到 `.nano-harness/.skills.json`（`{"disabled": [name, ...]}`）：
禁用项从系统提示词表移除、`load_skill` 返回不可用，窗口中显示为米黄 `○`（同 `/extensions` 的禁用项），可再次切换恢复。
扫描时会剔除已不存在的禁用名；状态文件缺失按全员启用处理，损坏时 fail-open（全员启用）并在
`/skills` 顶部显示一条只读故障行。

## Extensions

外部扩展放在 `.nano-harness/extensions/<name>/`，由 `extension.json` + `__init__.py` 组成。所有清单合法的
扩展在启动时统一 import 并执行 `register(api)`；`enabled: true` 才让 hook 参与派发，禁用只抑制派发，
不阻止扩展代码执行（扩展必须是可信代码）。`/extensions` 窗口用 `Ctrl+E` 改写该扩展的 `enabled`
并即时切换派发开关，不需要重启；禁用行仍展示已注册的 hooks。修改扩展代码或自定义配置、新增扩展目录
仍需重启。完整事件与配方见 [`extensions.md`](extensions.md)。

## Memory

长期记忆是 `.nano-harness/.memory/` 下的 JSON 文件，由四个 main-only 工具维护：

| 工具 | 作用 |
| --- | --- |
| `save_memory(title, content, mem_type, scope="local")` | 新建记忆；空串、标题 > 100 字符、正文 > 2000 字符、或标题（空白折叠、忽略大小写）/ 正文（去首尾空白）与既有记忆相同 → 工具错误（提示改用 `update_memory`） |
| `update_memory(id, title?, content?, mem_type?)` | 按 id 修改给定字段（未给的保持原值，`scope` 不可改），刷新 `updated_at` |
| `delete_memory(id)` | 按 id 删除记忆（local / global 两处同名文件一并删除） |
| `load_memory(id)` | 读取单条记忆的完整正文（系统提示词中的记忆表只含截断预览） |

`scope` 决定存储目录、不写进文件：`local`（默认，仅当前工作目录）写入
`.nano-harness/.memory/<格式化工作目录>/memory-<id>.json`，`global`（跨工作目录共享）写入
`.nano-harness/.memory/global-memories/memory-<id>.json`；工作目录名与会话目录同一规则。
每条记忆落盘 `id / title / content / mem_type / created_at / updated_at`（旧文件缺时间戳时按空串读取），
写盘经同目录临时文件 + `os.replace` 原子替换。

每轮构建系统提示词时注入 Memories 表（列：`ID | Memory title | Memory content | Memory type | Scope | Updated`）。
行序为 global 在前、同作用域内按 id 排序（顺序稳定，利于提示词前缀缓存）；正文只注入前
`MEMORY_TABLE_PREVIEW_CHARS = 200` 个原文字符（超长截断并以 `…` 收尾，转义 `<br>` 后略长），
Memories 段自带一行说明「行尾 `…` 为截断预览，完整正文用 `load_memory` 按 id 读取」。
子代理的工作目录与主代理 `WORKDIR` 相同时与主代理注入同一张表（global + local），工作目录不同时只注入
global 记忆——local 记忆目录始终按主 `WORKDIR` 派生（ADR-0015），别的目录的子代理用不上。
`load_memory` / `update_memory` / `delete_memory` 的 `id` 只接受字母、数字、下划线、连字符
（`_MEMORY_ID_RE`），含路径分隔符等字符的 id 直接返回工具错误，防止相对路径逃出记忆目录。
`load_memories()` 以两个记忆目录的文件签名
（作用域 + 文件名 + mtime + 大小）判断缓存是否有效，签名未变时不重读 JSON；`MemoryManager` 的全部
读写都在一把可重入锁内（`save_memory` 声明 `parallel_safe=True`，共享缓存必须同步）。工具描述要求模型
只沉淀跨会话稳定的事实（用户偏好、纠正、项目约定、外部资料），不保存任务进度、工作日志、未提交改动
说明、commit / code-review 记录等可从仓库或会话历史恢复的内容，并写明正文首句直接写结论（记忆表只展示前
200 字）。详见 [ADR-0019](adr/0019-memory-lifecycle.md)。

## Cron 调度

支持标准 5 段表达式：`*`、`*/N`、`a,b`、`a-b`，日期与星期同时限定时按 OR 语义匹配。
调度线程每秒匹配一次，命中的任务进入队列并记忆「分钟级」触发标记避免重复触发。
`durable=true` 的任务写入 `.nano-harness/.scheduled_tasks.json` 并在进程启动时加载。
`auto_loop` 后台线程取出队列任务后，在 `AGENT_LOCK` 内直接跑一整轮 agent 回合。
