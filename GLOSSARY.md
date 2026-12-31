# nano-harness

一个用 Python 写的 coding agent harness：全屏 TUI、流式工具调用、分层上下文压缩与子代理协作。本文档只记录领域词汇，不承载实现细节。

## Language

**ToolResult**:
一次工具调用的结局：交还给模型的内容，加上这次调用是否失败的结构标志。
_Avoid_: 工具输出字符串、错误前缀串、handler 返回值

**Tool**:
模型可调用的一项能力：它的参数（即 schema）与它的实现一起定义。
_Avoid_: handler、run_* 函数

**ToolPool**:
按 agent 类型（main / sub-agent）装配好的一组 Tool，是取 schema 与执行调用的唯一入口。
_Avoid_: tools/handlers 平行表、工具注册表

**ToolContext**:
一次工具执行的运行上下文：取消信号、工作目录、发起 agent 的身份与当前模型是否支持视觉，由调用方持有并传入。
_Avoid_: 全局变量、handler 包装

**Agent step**:
一次模型调用及其触发的工具派发；main / sub-agent 共用同一实现，差异经 StepPolicy 显式化。
_Avoid_: 回合（turn）、loop

**Runtime state**:
harness 运行期的展示状态：todo 列表、后台任务、子代理；由 RuntimeState 单例持有，经类型化快照读取。
_Avoid_: 全局变量、面板数据源

**Mode**:
进程级运行模式，决定 `.nano-harness/` 的根：`dev` 在项目目录、`prod` 在 home 目录；
全局命令 `nh` / `nano-harness` 缺省 `prod`，仓库入口 `main.py` 缺省 `dev`，`-dev` / `-prod` 覆盖，
选定后不再变化，工作目录（工具沙箱、会话键）不受影响。
_Avoid_: 环境变量、运行期切换、配置优先级

**Subagent role**:
子代理的展示角色标签（如 reviewer / researcher），在右栏 Subagents 条目中替代内部 id；仅影响展示，
不改变提示词、工具池或模型。
_Avoid_: roler、agent type

**Model choice**:
子代理单次 spawn 的显式模型配置：`provider:model` 与思考档位必须成对给出；缺省时使用
`.settings.json` 的 `default_sub_model` 与其档位。由主代理通过 `spawn_subagent.model_choice`
选择，`list_models` 提供可用清单。
_Avoid_: 动态模型、模型路由（后者指按难度自动选型，尚未实现）

**Turn runner**:
驱动一次 turn 的线程契约：私有事件循环、串行锁与当前回合的上下文 / 任务登记都在一个 implementation 内，调用方只提「跑回合 / 压缩 / 中断」。
_Avoid_: AGENT_LOCK、submit 阻塞、直接操作 loop

**UI port**:
域层访问 UI 的唯一入口：权限 / 澄清提问与渲染事件；TUI 适配器导入时注册实现，headless 走 no-op 默认值。
_Avoid_: 全局渲染函数、直接 import TUI

**Message**:
一条会话记录：角色、内容、推理、工具调用 / 结果与 diff payload；`content` 为 `str` 或 OpenAI content 数组（文本 + image_url），贯穿 SessionManager 的 interface，JSON 只在文件边界出现。
_Avoid_: 消息 dict、asdict 往返

**ImageAttachment**:
一次工具读取带回的图片：`source`（来源路径 / URL）、`mime` 与 `image_url`（data URL 或 http(s) URL，可直接放进请求）。
_Avoid_: 图片对象、base64 字符串

**Session**:
一串 Message 及其标题 / 时间戳；元数据保存在会话文件首行的 `session_meta` 记录（`title` / `timestamp`），
SessionManager 持有当前会话并负责 map / 指针 / 文件三者一致。
_Avoid_: 会话文件、session_map

**Request context**:
最近一次模型请求的上下文记录（`RequestContext`）：system prompt、工具 schema、provider / model /
思考档位 / max_tokens 与捕获时间；作为会话文件里的记录行保存（位于首行 `session_meta` 之后、
消息之前），供 `/export` 展示模型实际收到的内容，无记录时导出侧重建并标注。
_Avoid_: 请求快照、system prompt 副本、请求记录文件

**Compact trigger threshold**:
按当前模型上下文窗口解析出的压缩触发阈值；优先级与兜底规则见 `docs/context-compaction.md`。
_Avoid_: 固定压缩阈值、按 max_output 计算阈值

**Skill state**:
技能对模型的可见性开关，持久化在 `.nano-harness/.skills.json`（只记禁用名，缺省启用）；
关闭后从系统提示词移除，并让 `load_skill` 拒绝。
_Avoid_: 技能配置、enabled 列表

**Memory scope**:
长期记忆的存储作用域，与 `mem_type` 正交：`local` 只属于当前工作目录，存于
`.nano-harness/.memory/<格式化工作目录>/`；`global` 跨工作目录共享，存于
`.nano-harness/.memory/global-memories/`。作用域由存储目录决定，不写进记忆 JSON；
`save_memory` 缺省 `local`。
_Avoid_: 共享记忆、工作区记忆

**Server enabled state**:
MCP server 的用户开关，存在 `.mcp.json` 的 `enabled` 字段（缺省启用）；关闭 = 断开连接、
工具下架，但配置保留，可重新启用。
_Avoid_: disabled server、MCP 开关

**Extension enabled state**:
扩展的使用开关，存在扩展目录 `extension.json` 的 `enabled` 字段（严格 `true` 才派发）；
所有清单合法的扩展启动时都会 import + `register`，禁用只抑制 hook 派发，不阻止代码执行；
`/extensions` 的 `Ctrl+E` 原子写回该字段并即时切换派发开关，不新增独立状态文件。
_Avoid_: 扩展状态文件、disabled 列表
