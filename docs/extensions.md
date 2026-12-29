# 自定义 Extension 指南

外部 extension 让你**不修改 harness 源码**，就能在五个关键节点介入 agent 执行：

- LLM 调用前（`before_llm`）/ 后（`after_llm`）
- 工具调用前（`before_tool`）/ 后（`after_tool`）
- 工具执行接管（`tool_execute`）

扩展是运行在 agent 进程内的普通 Python 包，启动时从当前模式的 `.nano-harness/extensions/` 加载（`dev` 在工作目录下、`prod` 在 `~/.nano-harness`）。**所有清单合法（且不以 `_` 开头）的扩展都会尝试 import 并执行 `register(api)`**；成功注册后，`extension.json` 的 `enabled` 只控制 hook 是否参与派发，因此可以在 `/extensions` 窗口即时启用/停用，不需要重新注册。它可以观察数据、原地修改数据，也可以中止 LLM 调用（`abort`）、以决定票参与工具权限裁决、接管工具执行与注入额外消息。

扩展所需的自定义配置可以直接写在扩展目录的 `extension.json` 中；加载器解析 `enabled`（使用开关）与可选的 `description`（后者仅用于 `/extensions` 展示），其余字段由扩展在 `register(api)` 里自行读取（见 5.8）。

> 源码：`core/extension/`（`api.py` / `context.py` / `events.py` / `dispatcher.py` / `host.py` / `loader.py` / `protocol.py` / `registry.py`，内置扩展在 `builtin/`）
> 完整设计契约：[`superpowers/specs/2026-10-08-extension-hooks-design.md`](superpowers/specs/2026-10-08-extension-hooks-design.md)（`after_tool` 覆盖范围已由本文件 §3.3 / §8 取代；
> `description` 字段见本文件 §1.4 / §2 / §5.8）

- [1. 快速开始](#1-快速开始)
- [2. 加载规则](#2-加载规则)
- [3. API 参考](#3-api-参考)
- [4. 执行语义](#4-执行语义)
- [5. 实战配方](#5-实战配方)
- [6. 排错](#6-排错)
- [7. 测试扩展](#7-测试扩展)
- [8. 安全与边界](#8-安全与边界)

## 1. 快速开始

### 1.1 目录结构

每个扩展是一个包含 `extension.json` 与 `__init__.py` 的文件夹，放在 `.nano-harness/extensions/` 下：

```
.nano-harness/extensions/
  my_ext/
    extension.json     # 启用开关 + 可选展示描述 + 扩展自定义配置（见 5.8）
    __init__.py        # 入口：必须定义 register(api)
    helpers.py         # 可选：同包模块，包内导入必须用相对导入
  disabled_ext/
    extension.json     # {"enabled": false} → 仍加载注册，但不派发
    __init__.py
```

### 1.2 最小示例

`extension.json`：

```json
{
    "enabled": true,
    "description": "在 before_llm 与 after_tool 处追加标记。"
}
```

`enabled` 是扩展的使用开关：`true` 时 hook 参与派发；`false`、缺失、`"true"`、`1`、`null` 时扩展仍会 import 并执行 `register(api)`，但 hook 不参与派发。`/extensions` 的 `Ctrl+E` 会直接改写这个字段并即时切换派发，不需要重启。`description` 是可选的展示描述，仅用于 `/extensions` 窗口（空串 / 纯空白 / 非字符串视为无描述，不影响加载）。需要给扩展传配置时，直接在同一文件里追加自定义字段（如 `"tag": "[my_ext]"`）。加载器不会解析或校验这些自定义字段，由扩展自行读取（见 5.8）。

> **禁用不等于不执行代码**：`enabled: false` 只抑制 hook 派发，扩展的模块级代码与 `register(api)` 仍在启动时执行。扩展目录必须是可信代码；要彻底不执行，请移走或删除扩展目录。

`__init__.py`：

```python
"""最小扩展：注册一个同步回调与一个异步回调。"""


def register(api):
    api.on("before_llm", on_before_llm)
    api.on("after_tool", on_after_tool)


def on_before_llm(ctx):
    # 给本轮模型调用追加一条提醒；只影响本次调用，不写回会话历史。
    ctx.messages.append({"role": "user", "content": "[Reminder] 回答前先确认文件是否存在。"})


async def on_after_tool(ctx):
    # 在工具结果末尾追加标记。
    ctx.result = f"{ctx.result}\n[my_ext] 已处理"
```

### 1.3 冒烟验证

仓库自带可直接复制的最小示例：

```bash
mkdir -p .nano-harness/extensions
cp -r examples/extension_example .nano-harness/extensions/extension_example
```

**重启进程**后（扩展在启动时加载并注册一次），正常发起一轮对话，即可在模型输入或工具结果中看到示例扩展追加的标记。之后可在 `/extensions` 中用 `Ctrl+E` 即时启用/停用；修改扩展代码或自定义配置仍需重启。也可以直接观察日志：

```bash
tail -f .nano-harness/log/$(date +%F)/loader.log       # 加载 / 注册 / 启停相关日志
tail -f .nano-harness/log/$(date +%F)/dispatcher.log   # hook 运行异常日志
```

### 1.4 TUI 查看与启停扩展

TUI 里输入 `/extensions` 打开扩展列表弹窗（列表样式同 `/skills`）：

- 已启用与未启用的扩展都会列出；状态标签在来源 tag 前：已启用项为绿色 `●` 且不显示
  标签；用户禁用项为米黄 `○` 并显示 `(disabled)`；加载 / 注册失败项为红色 `○` 并显示
  `(error)`，例如 `name (disabled) [user]`。`[user]` = `.nano-harness/extensions/` 下的外部
  扩展，`[builtin]` = 内置观察者 / 权限门。
- 清单含非空 `description` 时，描述显示在名称下方（第二行）；hook 行顺延到下一行（hook
  文本使用青蓝色，与描述区分），无描述时 hook / `no hooks` 占第二行。
- 已启用与禁用但加载成功的项都显示注册的 hook 事件（`hooks: before_tool`），无回调显示
  `no hooks`。
- 加载 / 注册失败项只显示 `(error)` 状态，第二行仍只展示描述与 hook，不展示
  `missing extension.json` / `load failed` 等失败原因。
- `Ctrl+E` 切换选中 user 扩展的 `extension.json.enabled` 并即时生效：已注册模块直接
  切换派发开关，不重新 import / register。写回保留其他字段与键顺序，原子替换并规范化为
  `indent=4`；启停状态只存在该扩展的 `extension.json`，不新增独立状态文件。写盘失败时
  不改变运行态。builtin、清单缺失 / 非法项不可切换，只 toast 原因。
- `Enter` / 单击无动作；搜索栏按名称过滤，`Esc` 关闭。
- 窗口里的扫描结果来自启动时；`Ctrl+E` 会同时更新配置与当前运行态。手改 `enabled` /
  `description`、修改扩展代码或新增扩展目录仍需重启后才能反映。

## 2. 加载规则

启动流程为 `bootstrap()` → `load_extensions()`，加载器逐个扫描扩展目录：

| 规则 | 行为 |
| --- | --- |
| 扫描范围 | `.nano-harness/extensions/` 的**直接子文件夹**（不递归）；文件与非文件夹忽略 |
| 跳过前缀 | 名称以 `_` 开头的文件夹跳过（如 `_draft/`） |
| 清单门槛 | `extension.json` 缺失、JSON 非法或不是对象 → 不加载、不注册 |
| 使用开关 | `enabled` **严格为布尔 `true`**（Python 的 `is True`）时 hook 参与派发；`false`、缺失、`"true"`、`1`、`null` → 仍 import + `register(api)`，但不派发 |
| 禁用语义 | 禁用只抑制派发，**不阻止 import / 模块级代码 / `register(api)`**；扩展目录必须是可信代码 |
| 展示描述 | 可选 `description` 字符串；`/extensions` 中显示在名称下方。连续空白折叠为单空格；缺失、空串、纯空白、非字符串视为无描述，不影响加载或派发 |
| 自定义配置 | `enabled` / `description` 以外的字段由扩展自行读取（`Path(__file__).parent / "extension.json"`）；加载器不解析、不校验、不注入 |
| 入口 | 固定为 `__init__.py`，以包方式加载（模块名 `nano_extension_<文件夹名>`）；扩展目录不在 `sys.path` 上，包内多文件**必须用相对导入**（`from .helpers import x`） |
| 注册入口 | 必须定义可调用的 `register(api)`；缺失或不认识 `api.on` 的非法参数 → 该扩展整体作废 |
| 原子性 | `api.on()` 只缓冲注册；`register(api)` **正常返回后**才一次性提交全部注册。中途抛错 → 该扩展零注册 |
| 失败隔离 | 单个扩展导入失败 / 注册失败只影响自己并记日志，不阻断启动，也不影响其它扩展 |
| 注册顺序 | 所有清单合法扩展按文件夹名字典序注册；同一扩展内按 `api.on()` 调用顺序。启用/停用只过滤派发，不改变注册顺序 |
| 幂等 | 进程内 `load_extensions()` 成功后只生效一次；目录级异常可重试，已处理过的目录会跳过 |
| 生效时机 | 启动时加载并注册一次；`/extensions` 的 `Ctrl+E` 改写 `enabled` 并即时切换派发。修改 `description`、自定义配置、扩展代码或新增扩展目录后**必须重启进程** |

`.nano-harness/extensions/` 位于当前模式的配置根：`dev` 在启动进程时的工作目录（`WORKDIR`）下，`prod` 在 `~/.nano-harness`。扩展目录已被 `.gitignore` 忽略，扩展代码不进版本控制。

> **包内导入规则**：扩展目录**不在 `sys.path` 上**（加载器刻意如此，避免与标准库/项目包重名），因此扩展包内部的多文件组织**必须使用相对导入**（如 `from .helpers import x`、`from .subpkg import y`）；裸绝对导入（`import helpers`）不会命中扩展目录，会导致 `ModuleNotFoundError` 或误命中同名模块。harness 内部模块（`core.*` / `logger`）与第三方包不受此限制，照常绝对导入。

## 3. API 参考

### 3.1 `register(api)` 与 `api.on()`

```python
def register(api):
    api.on(event, callback)   # event ∈ EVENTS，callback 为同步或异步可调用对象
```

- `event` 取值：`before_llm` / `after_llm` / `before_tool` / `tool_execute` / `after_tool`；未知事件名在提交注册时抛 `ValueError`。
- `callback` 非 callable 在提交注册时抛 `TypeError`。
- `api.on()` 只做缓冲；loader 在 `register` 返回后立即提交注册并校验。`register` 或提交时抛出的任何异常都会让**整个扩展作废**，因此建议只做注册、把逻辑放在独立函数里。`register(api)` 必须是**同步函数**；`async def register` 会被当作加载失败。
- 回调签名固定为一个上下文对象：`def hook(ctx)` 或 `async def hook(ctx)`；返回值会被忽略，只通过修改 `ctx` 生效。
- `api` 没有配置读取接口；扩展所需配置直接写在同一个 `extension.json` 中，由扩展自行读取（见 5.8）。

### 3.2 上下文对象

五个事件各对应一个普通 dataclass。**加粗字段可写**，其余只读：

| 事件 | 上下文对象（构造参数） | 可写字段 | 控制方法 |
| --- | --- | --- | --- |
| `before_llm` | `BeforeLLMContext(messages, tools, max_tokens)` | **`messages`**（统一为即将发出的完整请求视图：`[system] + to_llm_messages(history, vision=client.supports_vision())`）、**`tools`**、**`max_tokens`** | `ctx.abort(reason)` |
| `after_llm` | `AfterLLMContext(content, tool_calls, finish_reason="", usage=None)` | **`content`**、**`tool_calls`**、**`inject_messages`** | 无 |
| `before_tool` | `BeforeToolContext(tool_name, args, cwd=None)` | **`args`** | `ctx.decide(action, reason, details)` / `ctx.deny(reason, details)`（`ctx.block` 为旧别名） |
| `tool_execute` | `ToolExecuteContext(tool_name, args, tctx=None)` | **`result`**、**`is_error`** | `ctx.handle(result, is_error=False)` |
| `after_tool` | `AfterToolContext(tool_name, args, result, is_error=False)` | **`result`**、**`inject_messages`** | 无 |

补充说明：

- `messages` / `tool_calls` / `inject_messages` 中的消息是普通 dict（`{"role": ..., "content": ...}`）；`before_llm` 里的消息就是即将发出的请求消息（已裁剪），追加的消息需是 API 可接受的普通 dict，不会再被二次裁剪。
- `tool_calls` 在无工具调用时为空列表（不会为 `None`）。
- `abort()` / `decide()` / `deny()` / `block()` 的原因参数会做 `str()` 归一；`abort_reason` 可读，`blocked` / `block_reason` 由派发器在裁决后（或内置权限门的地板命中时）写入（扩展直接赋值会抛 `AttributeError`，见 4.4）。
- 扩展只做三件事：改数据、投票、记录。**扩展内部不得调用任何 UI / 渲染接口**（确认卡、提示、渲染端口都不属于扩展接口），需要用户确认时投 `ask` 票，由派发器统一渲染（见 4.4）。
- `tool_execute` **只有调用 `ctx.handle(result, is_error=False)` 才算接管**（`handled` 置真）；只写 `ctx.result` 不算接管，内置执行照常发生。`handled` 只读，直接赋值 / 删除会抛 `AttributeError`。`tctx` 是只读运行上下文（取消信号 / cwd / agent 身份）。
- `tool_execute` 的 `args` / `tctx` 与执行层共享引用：按只读契约使用，原地修改不属于支持接口。需要改写参数请在 `before_tool` 做；`tool_execute` 只通过 `handle()` 接管结果。
- `before_tool` 的 `cwd` 只读，是本次调用的工作目录：权限门按它判定路径越界；子代理的 `working_directory` 由此生效（见 [`permissions.md`](permissions.md)）。
- `finish_reason`、`usage`、`tool_name`、`is_error` 等调用方事实为只读：尝试赋值 / 删除会抛 `AttributeError`；上下文使用 `slots`，也不能动态添加字段（例如用 `ctx.aborted` 跳过 `before_tool` 的权限门）；所有字段（含可写字段）均不可删除。`aborted` / `handled` 同样只能通过 `abort()` / `handle()` 修改。

### 3.3 事件触发时机

| 事件 | 触发时机（`core/agent_step.py`，main / sub-agent 相同） |
| --- | --- |
| `before_llm` | 请求视图（system + history 裁剪）构造后、发出前 |
| `after_llm` | 流式响应解析后、工具执行前；`finish_reason == "length"` 也会触发，扩窗 / 续写恢复由外层决定 |
| `before_tool` | 工具参数 JSON 解析后、权限门裁决前；回调可改写参数并投决定票（票在本人回调结束后立刻裁决） |
| `tool_execute` | 权限门（内置权限扩展的 gate 阶段）通过后、后台路由与内置执行之前；有人 `handle()` 接管则跳过内置执行 |
| `after_tool` | 工具调用定型后、结果写入消息前（内置执行、扩展接管与各类占位结果共用；`is_error` 标记拦截 / 解析失败） |

**并发组中的事件顺序**：同一轮里连续出现的多个 `parallel_safe` 工具（`read_file` / `grep` 等）构成一个并发组：
先按调用顺序逐个工具触发 `before_tool` 与 `tool_execute`（同一调用内仍先 `before_tool` 后 `tool_execute`），
随后整组并发执行；`after_tool` 等整组执行完毕后，再按调用顺序逐个触发。事件回调本身始终串行执行，
不会被并发调用。整组被 Esc 取消时，组内未收尾的调用按中断占位收尾（`after_tool` 与结果渲染照常；内部结果标记为取消：`ToolResult.is_cancelled=True`、`is_error=False`）。

## 4. 执行语义

### 4.1 顺序与链式修改

多个回调先按内部阶段排序（`user` → `observer` → `gate`，见 4.4），同一阶段内按「文件夹字典序 → 注册顺序」串行执行，共享同一个上下文对象：

```
扩展 A 的 hook1 → 扩展 A 的 hook2 → 扩展 B 的 hook1 …
```

后一个回调能看到前一个对 `ctx` 的修改（例如 A 改了 `ctx.args`，B 读到的是改后的值）。

### 4.2 短路控制

- `ctx.block(reason)`（`before_tool`）：`ctx.deny(reason)` 的旧别名，等价于 `ctx.decide("deny", reason)`，登记一票拒绝（**不短路、不直接拦截**）；票由派发器在该回调执行完后立刻裁决，被拒时跳过工具执行，工具结果写为 `Permission denied: <reason>`。
- `ctx.abort(reason)`（`before_llm`）：跳过该事件剩余回调，不再调用 LLM。
  - 主循环：写入一条 `[Extension aborted] <reason>` 的 assistant 消息并结束本回合；
  - 子代理：返回文本 `(subagent aborted by extension: <reason>)`。
- `ctx.handle(result, is_error=False)`（`tool_execute`）：跳过**该事件剩余回调**、跳过后台路由 / diff 预览 / 内置执行，接管结果作为本次工具结果；`after_tool` 照常触发。

被权限门拒绝的工具调用同样触发 `after_tool`（`is_error=True`，结果是拒绝文案），下一轮模型会看到该文案（见 [`permissions.md`](permissions.md)）。

`tool_execute` 回调异常按 fail-open 处理：记 `dispatcher.log` 后视为**未接管**，继续后续回调；最终无人接管则回退内置执行（接管崩溃不代表内置不执行，扩展需自行 `try/except` 后 `handle(..., is_error=True)` 实现失败闭合）。

### 4.3 失败语义与中断

- 每个回调独立 `try/except Exception`：外部回调抛异常只记日志（`dispatcher.log`）并视为弃权，后续回调与主流程继续（fail-open）。
- 内置权限门例外：`gate` 阶段的权限门声明 `fail_closed=True`，自身异常 → 拒绝，工具结果写为 `Permission check failed: <ExceptionName>` 并记 ERROR，避免策略代码崩溃导致放行。
- `asyncio.CancelledError` 不会被捕获：用户中断（Esc）能正常取消正在执行的异步回调。
- **没有超时机制**：同步回调卡住会卡住整个 agent，异步回调里的阻塞 IO 也会阻塞事件循环。见 [8. 安全与边界](#8-安全与边界)。

### 4.4 权限门与决定票

`before_tool` 上的决定语义与内置权限门（完整规则、文案与已知风险见 [`permissions.md`](permissions.md)）：

- **扩展只投票，不渲染**：`ctx.decide(action, reason="", details=())` 登记一票，`action ∈ {allow, ask, deny}`，`details` 是该票的触发数据段落（一行一条）。非法 `action` 抛 `ValueError`、`details` 传字符串抛 `TypeError`，该回调按失败处理、票丢弃。确认卡由派发器经 `core.interaction.ask_permission` 渲染，扩展内部不得调用任何 UI 接口。
- 票由派发器裁决：**每个回调执行完立刻处理它投出的票**（`allow` 直接通过、`ask` 弹确认卡、`deny` 直接拒绝），票按登记顺序依次处理，不做跨扩展的静默合并（冲突不弹冲突卡，只在派发末尾记一条 WARNING）。
- 一个回调在一次事件里**至多一票**：同一回调多次 `decide`（不合格扩展）按 deny > ask > allow 收敛为最严一票并记 WARNING；票来源由派发器自动标注（外部扩展 `nano_extension_<名字>`，内置 `builtin:permission`）。
- 票在投出的一刻对当时参数生效：后续回调改写 `ctx.args` 不会撤回已作出的裁决（没有参数快照与旧票作废）。
- 被拒（deny 票或用户对确认卡答 no）后 `ctx.blocked` 锁定第一次的原因，**后续回调照常执行**、票照常登记，但不再弹确认卡，后面的 `allow` 不翻案。确认卡被拒时拦截文案为 `Permission denied by user`。
- 确认卡内容：问题为票的 `reason`（空则 `Decision from <来源>`），触发数据段落第一行固定为 `source: <票来源>`，其后是该票的 `details` 与派发器生成的调用摘要（`terminal` → `command: ...`，文件工具 → `path: ...`，其它 → `<工具名>: <参数>`）。
- 回调按 `user → observer → gate` 三个阶段排序，同阶段内保持注册顺序：外部扩展只能注册 `user` 阶段；内置观察者在 `observer`；内置权限门固定在 `gate` 最后执行，看到所有参数改写。
- 内置权限门的表态（受 `approval_mode` 影响）：地板（硬编码，直接写 `blocked` 的硬拦截，**不是票**，`Yolo` 下也生效）；规则命中 → 规则票（规则层内部按 deny > ask > allow 收敛为至多一票）；无规则命中时默认层：`Manual`（含未实现的 `LLM` / `Decision Model`）对破坏性命令与越界路径投 `ask` 票；`Yolo` 只执行地板，规则票 / 扩展票 / 默认层票整体不裁决（派发器记一条 INFO 日志跳过）。
- 扩展票与内置默认层票各自独立：扩展投 `allow` 不会抑制默认层的 `ask` 票，两张票依次处理。
- `StepPolicy.use_extensions=False` 只跳过外部回调（所有事件一律跳过）；内置观察者与权限门照常，地板与规则仍然生效。
- `api.on()` 不向外部扩展暴露阶段与 `fail_closed`；内置注册使用内置入口私有 API，正常扩展缝无法排到权限门之后。扩展仍是进程内可信代码，Python 不阻止显式 import 内部模块，但这属于越界而非公开接口。失败语义见 4.3。

### 4.5 字段归一与注入消息

事件派发结束后、写回主流程之前，派发器会做最小防御性归一：

| 字段 | 规则 |
| --- | --- |
| `result` | 一律 `str()` 后写回 |
| `content` | 非 `None` 时 `str()`（`None` 表示无文本的 tool-call 响应，保留） |
| `tool_calls` / `inject_messages` | 必须是 `list`；不是则置空并记 ERROR |
| `decisions` | `Ballot`，只接受合法 `Decision`；通过 `ctx.decide()` 登记，派发器负责收敛 / 裁决 |

其余字段的类型契约由扩展自行保证，写坏类型可能在主循环抛出（属于扩展 bug）。

`inject_messages` 的插入位置：

- `after_llm`：在 assistant 消息之后插入。**tool-calling 轮次中它会落在 assistant `tool_calls` 与 tool 结果之间**，部分对消息邻接性校验严格的 provider 可能返回 400；这类轮次建议改用 `after_tool` 注入。
- `after_tool`：在该批全部工具结果写回之后追加，位置安全。

```python
def on_after_tool(ctx):
    if ctx.tool_name == "read_file" and not ctx.is_error:
        ctx.inject_messages.append(
            {"role": "user", "content": f"[审计] 已读取 {ctx.args.get('path')}"}
        )
```

### 4.6 会话与生命周期

- **主循环**：`before_llm` 对 `messages` 的修改只用于本次模型调用。会话早在派发前已回写，回调中的增删不会持久化，下一回合会重新从会话加载。
- **子代理**：`before_llm` 的修改以及 `after_llm` / `after_tool` 注入的消息会保留在该子代理的本地消息列表中，参与其后续轮次；但子代理全程不进主会话历史（只回传最终文本结论）。
- `after_llm` 把 `tool_calls` 清空（置为 `[]`）：本回合直接以当前 `content` 结束，不再执行工具。
- 扩展可在模块级保存状态（进程内单例），跨回合复用；进程重启后清零。

## 5. 实战配方

以下代码均放在扩展包的 `__init__.py`（或同包模块）中，并在 `register(api)` 里注册。

### 5.1 注入提示 / 上下文（`before_llm`）

```python
def register(api):
    api.on("before_llm", inject_reminder)


def inject_reminder(ctx):
    # 只影响本次调用，不污染会话历史。
    ctx.messages.append({"role": "user", "content": "[Reminder] 不要执行未经验证的危险命令。"})
```

### 5.2 改写工具参数（`before_tool`）

```python
def force_git_no_pager(ctx):
    if ctx.tool_name != "terminal":
        return
    command = ctx.args.get("command", "")
    if command.startswith("git ") and "--no-pager" not in command:
        ctx.args["command"] = "git --no-pager " + command[len("git "):]
```

修改后的参数会回写到 `tool_call.function.arguments`，并用于渲染、执行和**后续的权限门裁决**（权限门固定在 gate 阶段最后执行，看到的是最终参数）。票在投出的一刻生效，后续回调改写参数不会撤回已作出的裁决（见 4.4）。

### 5.3 拦截危险工具调用（`before_tool` + `block`）

```python
import re

_DANGEROUS = re.compile(r"\brm\s+-[a-z]*[rf]|\bmkfs\b|\bshutdown\b")


def guard_dangerous_commands(ctx):
    if ctx.tool_name == "terminal" and _DANGEROUS.search(ctx.args.get("command", "")):
        ctx.block("危险命令已被扩展拦截")
```

模型下一轮收到的工具结果为 `Permission denied: 危险命令已被扩展拦截`；票在回调结束时立即裁决，后续扩展与权限门的票照常登记但不弹确认卡（见 4.4）。

### 5.4 结果脱敏 / 改写（`after_tool`）

```python
import re

_SECRET = re.compile(r"sk-[A-Za-z0-9]{8,}")


async def redact_secrets(ctx):
    if not ctx.is_error:
        ctx.result = _SECRET.sub("sk-***", ctx.result)
```

`is_error=True` 表示结果不是正常成功：工具自身报错与参数解析失败（结果以 harness 错误前缀开头），或拦截等占位结果。可按需跳过处理。

### 5.5 审计日志（`after_tool`）

```python
import json
from datetime import datetime

from core.config import PATHS


def audit_tool_call(ctx):
    path = PATHS.LOG_DIR / "my_ext_audit.jsonl"  # 跟随当前模式的配置根（dev / prod）
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps({
            "time": datetime.now().isoformat(timespec="seconds"),
            "tool": ctx.tool_name,
            "args": ctx.args,
            "is_error": ctx.is_error,
        }, ensure_ascii=False) + "\n")
```

注意：hook 是在主流程里被 `await` 的，**同步文件 IO 会卡住 agent**；高频场景请异步写或走队列。

### 5.6 中止本回合（`before_llm` + `abort`）

```python
def stop_on_policy(ctx):
    last_user = next((m for m in reversed(ctx.messages) if m.get("role") == "user"), None)
    if last_user and "禁止发送" in (last_user.get("content") or ""):
        ctx.abort("内容策略命中")
```

主循环会写入 assistant 消息 `[Extension aborted] 内容策略命中` 并结束本回合；子代理则返回 `(subagent aborted by extension: 内容策略命中)`。

### 5.7 接管工具执行（`tool_execute`）

```python
def register(api):
    api.on("tool_execute", local_web_search)


async def local_web_search(ctx):
    if ctx.tool_name != "web_search":
        return                              # 不接管 → 内置执行
    results = await query_local_index(ctx.args.get("query", ""))
    ctx.handle("\n---\n".join(results))     # 接管：结果取代内置执行
```

- 模型照常看到内置工具 schema，替换只发生在执行层；参数是 `before_tool` 改写后的最终值。
- 跳过后台路由与 diff 预览：接管 `spawn_subagent` / 慢 `terminal` 等不会后台化；接管 `write_file` / `edit_file` 不会生成 diff 预览与 payload。
- 想失败闭合就自行兜底：`except Exception as e: ctx.handle(f"[my_ext error] {e}", is_error=True)`；否则异常会被 fail-open 视为未接管并回退内置执行。

### 5.8 读取扩展配置（`extension.json`）

加载器读取 `enabled`（使用开关）与可选的 `description`（后者仅用于 `/extensions` 展示），不会把清单内容注入 `api`；扩展需要配置时，在同一个 `extension.json` 里追加自定义字段，并在 `register(api)` 中按包路径自行读取。注意 `enabled: false` 时扩展仍会执行 `register(api)`，因此自定义配置缺失也可能让禁用的扩展在 `/extensions` 中显示 `(error)` 状态。

`extension.json`：

```json
{
    "enabled": true,
    "description": "在 after_tool 结果末尾追加标记。",
    "tag": "[my_ext]"
}
```

`__init__.py`：

```python
import json
from pathlib import Path

_DEFAULTS = {"tag": "[my_ext]"}


def register(api):
    config = {**_DEFAULTS, **_read_manifest()}
    tag = config["tag"]
    if not isinstance(tag, str) or not tag:
        raise ValueError("tag 必须是非空字符串")  # register 抛错 → 整个扩展作废
    api.on("after_tool", lambda ctx: _mark(ctx, tag))


def _read_manifest():
    """读取本扩展清单；enabled / description 属于加载器，其余字段交给扩展。"""
    path = Path(__file__).parent / "extension.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    return {key: value for key, value in data.items()
            if key not in ("enabled", "description")}


def _mark(ctx, tag):
    ctx.result = f"{ctx.result}\n{tag} 已处理"
```

- 用 `Path(__file__).parent` 定位清单，不要依赖进程工作目录；扩展目录不在 `sys.path` 上，包内导入仍需使用相对导入。
- 清单在加载前已通过 JSON 解析（`enabled` 只决定是否派发，不阻止进入 `register`）；读取时仍建议用默认值兜底，或让异常冒泡使整个扩展作废。
- 加载器不校验自定义字段：类型、必填项与取值范围由扩展自己校验。
- 自定义配置在 `register` 时读取一次，修改后**需要重启进程**；`enabled` 可由 `/extensions` 的 `Ctrl+E` 热切换。
- 密钥二选一，**清单里的 `api_key` 优先于环境变量**：`jev-for-*` 示例把接入不同提供方要改的三项写成自定义字段 `api_url` / `api_key_env` / `model`（默认即 TypeSafe 官方端点、`TYPESAFE_API_KEY`、`jev-latest`），并额外支持可选的 `api_key` 字段——写了就直接用它（明文值，`/extensions` 的 `Ctrl+E` 写回清单时会原样保留），没写才回退到 `api_key_env` 指向的环境变量（或 `.env`）。`.nano-harness/extensions/` 已被 `.gitignore` 忽略，但清单里的 `api_key` 是明文密钥，准备分享或提交扩展目录前请清掉。

## 6. 排错

### 6.1 日志位置

| 日志文件 | 内容 |
| --- | --- |
| `.nano-harness/log/<YYYY-MM-DD>/loader.log` | 加载成功（INFO，含扩展名与注册回调数；禁用扩展也会加载） / 清单缺失 / JSON 非法 / 导入失败 / 缺少 `register` / 注册中途抛错 / 启停写回错误，前缀 `[Extension]` |
| `.nano-harness/log/<YYYY-MM-DD>/dispatcher.log` | 每次回调执行成功（DEBUG，含模块名、函数名与事件名） / 回调运行期异常（外部扩展 fail-open、内置权限门 fail-closed，均记 ERROR） |

### 6.2 常见「扩展没生效」原因

1. **手改后忘了重启进程**：`enabled`、自定义配置与代码只在启动时读取一次；运行时请用 `/extensions` 的 `Ctrl+E` 切换。
2. **`enabled` 不是严格布尔 `true`**：`"true"`、`1`、`"yes"` 仍会注册，但 hook 不派发；用 `Ctrl+E` 或手改为 `true` 并重启。
3. **文件夹以 `_` 开头**：会被跳过。
4. **缺少 `__init__.py` 或 `register`**：该扩展被跳过，检查 `loader.log`。
5. **`register` 里抛错，或缓冲的注册在提交时被拒**：`register` 自身异常（如 `TypeError`）；或 `api.on()` 缓冲的条目在提交注册时校验失败——回调不可调用（`TypeError`）、事件名拼写错误（`ValueError`）。原子提交意味着此时**该扩展零注册**，其它扩展不受影响。
6. **写错了目录**：必须是**启动进程时工作目录**下的 `.nano-harness/extensions/`，且只扫描直接子文件夹。
7. **回调异常被 fail-open 吞掉**：外部回调异常只记 `dispatcher.log` 并视为弃权（内置权限门是 fail-closed，异常会导致拒绝）；`inject_messages` / `tool_calls` 写成非 list 会被丢弃并记 ERROR，`ctx.decisions` 直接塞非 `Decision` 对象会被拒绝。
8. **包内模块用了裸绝对导入**：`import helpers` / `from helpers import x` 不会命中扩展目录（扩展目录不在 `sys.path`），必须写成 `from .helpers import x`；此时扩展整体加载失败，见 `loader.log`。
9. **`tool_execute` 接管没生效**：只写了 `ctx.result` 没调 `ctx.handle()`；或回调抛异常被 fail-open 吞掉（`dispatcher.log`）后回退执行了内置实现——注意这可能触发内置的真实副作用。
10. **自定义配置没生效**：加载器不会把 `extension.json` 注入 `api`，扩展必须自己读取（见 5.8）；字段名、默认值与类型校验都由扩展约定。
11. **禁用后扩展代码仍在执行 / 报错**：禁用只抑制 hook 派发，import 与 `register(api)` 仍会运行；这是预期行为。要彻底不执行代码，请移走或删除扩展目录。

## 7. 测试扩展

可以不经加载器，直接用派发器注册回调做单元测试；用 `reset_extensions()`（或 `dispatcher.reset()`）隔离用例：

```python
import asyncio

import pytest

from core.extension import reset_extensions
from core.extension.context import BeforeToolContext
import core.extension.dispatcher as dispatcher


@pytest.fixture(autouse=True)
def _clean_registry():
    reset_extensions()
    yield
    reset_extensions()


def test_blocks_rm_commands():
    from my_extension import guard_dangerous_commands  # 回调需位于可导入模块；仅存在于扩展包内的写法见下段

    dispatcher.add("before_tool", guard_dangerous_commands, "my_ext")
    ctx = BeforeToolContext(tool_name="terminal", args={"command": "rm -rf build"})
    asyncio.run(dispatcher.dispatch("before_tool", ctx))
    assert [(decision.action, decision.reason) for decision in ctx.decisions] == [
        ("deny", "危险命令已被扩展拦截"),
    ]
```

上面只验证扩展投出的票；票的裁决由派发器完成（`deny` 票投出即拦截，`ask` 票经 `core.interaction.ask_permission` 渲染确认卡），`approval_mode=Yolo` 时派发器不裁决任何票。要测完整裁决，伪造 `core.interaction.ask_permission`，并在注册 `build_gate(Rules())` 后把测试环境的 `approval_mode` 固定为 `Manual`（派发器与权限门各读一次配置），参见 [`permissions.md`](permissions.md)。

想要连注册与派发开关一起验证（`enabled`、相对导入、原子性、清单写回），可参考 `tests/test_extension_loader.py` 与 `tests/test_extension_toggle.py` 的做法：把扩展目录复制到临时目录，再调用 `load_extensions(tmp_path)`，用 `dispatcher.describe_handlers(event)` / `dispatcher.is_module_enabled()` 断言注册与派发状态。`describe_handlers` 返回只读快照（模块名、回调名、阶段、`fail_closed`、`builtin`），不需要直接访问 `_HANDLERS`。

可测试性导出：`core.extension` 提供 `EVENTS`、五个上下文类、`dispatch`、`load_extensions`、`toggle_extension`、`reset_extensions`。底层注册可继续用 `import core.extension.dispatcher as dispatcher; dispatcher.add(...)` 或 `dispatcher.add_many(...)`；测试也可用 `dispatcher.describe_handlers(event)` 读取只读注册快照，而不直接访问 `_HANDLERS`。

## 8. 安全与边界

- **信任模型**：扩展在 agent 进程内以**完整进程权限**运行，可以 import harness 内部模块、读写任意文件。只放可信代码。
- **接口约束不是沙箱**：只读字段、事件级短路与 host 私有注册入口防止误用和普通绕过；显式 import 内部模块仍不受阻止。
- **无超时**：hook 同步阻塞会阻塞 agent；长耗时的网络 / 磁盘 / 计算请自行异步化或降级为快速操作。
- **不阻断启动**：单个扩展加载失败只记日志并跳过。
- **禁用不等于隔离**：`enabled: false` 只抑制 hook 派发，扩展的 import / 模块级代码 / `register(api)` 仍会执行；扩展必须以完整进程权限可信。
- **修改需重启**：自定义配置与扩展代码不支持运行时热切换；`enabled` 可由 `/extensions` 的 `Ctrl+E` 即时切换。
- **覆盖范围**：主 agent 循环与子代理循环都会触发五个事件；`tool_execute` 接管时跳过后台路由与 diff 预览，内置 `pool.execute` 不执行；`StepPolicy.use_extensions=False` 时外部回调在所有事件上被跳过，内置观察者与权限门照常。
- **不在覆盖范围**：
  - 后台任务异步完成的结果不触发 `after_tool`（派发时的 `before_tool` 与占位结果的 `after_tool` 已触发）；接管即不后台化，后台任务路径也不会二次派发 `tool_execute`；
  - 上下文压缩、标题生成等辅助 LLM 调用不触发 `before_llm` / `after_llm`；
  - `examples/tutorials/s08_hook_system.py` 是独立教学示例，不参与扩展加载；工具节点顺序固定为「外部 `before_tool`（参数改写 + 决定票，票在本人回调结束后立刻裁决）→ 内置观察者 → 内置权限门（gate，投规则票或默认层票）→ 外部 `tool_execute`（接管则跳过内置）→ 执行 → 外部 `after_tool`」；
  - 被扩展 / 权限拦截、后台任务占位、中断占位、参数 JSON 解析失败、转后台前的预检失败（未知工具 / 参数非法）等路径没有真实执行结果，但同样以占位结果触发 `after_tool` 与结果渲染（拦截、解析失败与预检失败 `is_error=True`；中断的内部结果 `ToolResult.is_cancelled=True`、`is_error=False`；后台派发占位为 `is_error=False`，接管结果沿用扩展传入的 `is_error`）。

## 参考

- 设计契约：[`superpowers/specs/2026-10-08-extension-hooks-design.md`](superpowers/specs/2026-10-08-extension-hooks-design.md)（其「与旧 hook 的关系」一节已由 [`2026-10-13 权限策略设计`](superpowers/specs/2026-10-13-permission-policy-design.md) 取代；「5.3 事件触发时机」的 `after_tool` 覆盖范围已由本文件 §3.3 / §8 取代）
- 接口契约（事实只读 / 票箱受控 / 注册原子）：[ADR-0012](adr/0012-extension-host-contract.md)
- 权限门与决定票：[`permissions.md`](permissions.md)
- 实现源码：[`core/extension/`](../core/extension/)（`api.py`、`context.py`、`events.py`、`dispatcher.py`、`host.py`、`loader.py`、`protocol.py`、`registry.py`，内置扩展在 `builtin/`）
- 最小示例：[`examples/extension_example/`](../examples/extension_example/)
- 进阶示例（`after_tool` 读取并按需改写 `web_search` 结果；端点、密钥与模型名读
  `extension.json` 的 `api_url` / `api_key`（或 `api_key_env` 指向的环境变量，前者优先）/
  `model`）：[`examples/jev-for-web-search/`](../examples/jev-for-web-search/)
- 进阶示例（`before_tool` 决定票：调用 Jev 评估 `terminal` 命令；默认禁用，复制后需把
  `extension.json` 的 `enabled` 改为 `true`，并在清单里配 `api_key`（优先）或让 `api_key_env`
  指向的环境变量（默认 `TYPESAFE_API_KEY`）有值；命令原文会发送到 `api_url`（默认
  `api.typesafe.ai`））：[`examples/jev-for-terminal/`](../examples/jev-for-terminal/)
- 主循环接线：[`core/agent_loop.py`](../core/agent_loop.py)
- 子代理接线：[`core/sub_agent.py`](../core/sub_agent.py)
