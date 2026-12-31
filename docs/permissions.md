# 权限策略

工具调用是否放行由**决定票**裁决：内置权限扩展与外部扩展各自投出 `allow` / `ask` / `deny`
一票，`core.extension.dispatcher` 在投出票的那个回调执行完后立刻裁决。扩展（含内置）内部
不做任何渲染，确认卡统一由派发器弹出。

判定分三层：

1. **地板（floor）**：仅 `terminal`。硬编码规则分两类（模式表在 `permission_patterns.py`），
   命中即由权限门直接写入 `blocked` 的**硬拦截**（不是票，不受裁决顺序与 `approval_mode`
   影响）；匹配大小写不敏感，匹配前把 tab 与连续空格归一为单空格。
   - `DENY_LIST`：灾难子串，命令任意位置命中即拒绝。清根只匹配根目录本身
     （`rm -rf /tmp/foo` 降为确认卡）；此外包括 `--no-preserve-root`、`> /dev/<块设备>`、
     结构匹配的 fork bomb。
   - `DENY_COMMAND_LIST`：危险词，只在命令位命中（行首或 `;` `&&` `||` `|` `(` `{` 换行、
     `$(`、反引号之后，允许前置 `VAR=x` 与命令路径前缀，如 `/usr/bin/sudo`）：提权
     `sudo`/`doas`、关机重启（含 `systemctl reboot|poweroff|halt`）、`mkfs`/`wipefs`、
     `dd of=/dev/<块设备>` 写裸设备、Windows `diskpart`/`format <盘符>:`/`clear-disk`。
     因此 `echo sudo`、`man reboot` 不再被硬拒；wrapper 调用（`env`/`nice`/`xargs sudo`）
     与 `sh -c 'sudo ...'` 内层这类非命令位写法不再单独覆盖（灾难后果仍由清根等子串兜底）。
   子串条目首尾为字母或数字时要求单词边界（`sudo` 不命中 `sudoku`）。
2. **规则票**：用户规则文件命中时产出一票（规则层内部先按「deny > ask > allow，同 severity 取
   文件内靠后一条」收敛为最多一票）。
3. **默认层票（defaults）**：没有规则命中时产出。默认层受 `approval_mode` 控制：
   - `Manual`（默认）：`terminal` 命中危险命令模式（删除类、系统目录重定向（含 `>/etc`
     粘连写法）、递归 chmod/chown、世界可写 chmod、强杀进程、`git reset --hard` /
     `git clean -fd` / 强推、`crontab -r`、`curl | sh` / `| python3` 等管道执行、`dd` 等）
     或命令中显式引用了工作目录之外的路径 → 投 `ask` 票；文件工具路径越界 → 投 `ask` 票；
     否则不投票（放行）。
   - `LLM` / `Decision Model` 尚未实现，暂按 `Manual` 处理。
   `approval_mode` 每次裁决实时读取，设置窗落盘后即生效。越界扫描是尽力而为的文本解析：
   变量拼接、`sh -c` 内层脚本与粘连 flag（`-o/tmp/x`）不覆盖。

## 票的裁决

每个回调执行完，派发器立刻处理它刚投的票（每个回调一次事件至多一票，多票按
deny > ask > allow 收敛并记 WARNING）：

- `allow`：直接通过，不询问。
- `ask`：经 `core.interaction.ask_permission` 弹确认卡；用户答 `y` / `yes` → 通过，
  其余（含无 UI 的 headless 场景）→ 拒绝，结果 `Permission denied by user`。
- `deny`：直接拒绝，结果 `Permission denied: <reason>`（票的 `details` 逐行附在后面）。

票**按登记顺序依次处理，不做静默合并**：各扩展与规则/默认层的票互不抵消，依次生效；
一旦被拒（`deny` 票或确认卡答 no），`ctx.blocked` 锁定第一次的原因，后续回调照常执行、
票照常登记，但不再弹确认卡，后面的 `allow` 不翻案。已有票的动作不一致时只在派发末尾记一条
WARNING（不弹冲突卡）。

`approval_mode` 为 `Yolo` 时**只执行地板校验**：派发器不裁决任何票（规则票 / 扩展票 / 默认层
票都被跳过，`dispatcher.log` 记一条 INFO），权限门也不产出规则票与默认层票。
该模式即「完全相信 LLM 的输出结果」——`.nano-harness/.permissions.json` 的规则与扩展的
`decide` / `block` 票在此模式下都不再生效。

越界判定的基准是**调用方工作目录**：即 `BeforeToolContext.cwd`（`ToolContext.cwd`），
主代理为 `WORKDIR`，子代理为其 `working_directory`（缺省与主代理一致）。

确认卡统一由派发器组装：问题取票的 `reason`（空则 `Decision from <票来源>`），触发数据段落
第一行为 `source: <票来源>`（规则票与默认层票为 `builtin:permission`，外部扩展为
`nano_extension_<名字>`），其后是该票的 `details` 与调用摘要（`command: <命令原文>` /
`path: <路径>`，其余工具为 `<工具名>: <参数>`）。`details` 承载越界路径清单（最多三条，
其余记为 `- ... and N more`）等触发数据，按工具卡正文样式（dim）着色；规则命中
`external_directory` 时与默认层同格式：确认文本只留标题
`Access outside working directory:`，路径清单进 `details`。

| 场景 | 结果 |
| --- | --- |
| 地板命中（无论规则/扩展投什么票） | 硬拦截 |
| 同一次调用命中多条规则 | 规则层内部按 deny > ask > allow；同 severity 取文件内靠后一条，产出一票 |
| 扩展投 `allow`、默认层命中破坏性命令 | 扩展票通过后默认层票照常弹出确认卡（依次处理，不互相抑制） |
| 扩展投 `deny`、规则投 `allow` | 扩展票先被裁决为拒绝；后续规则票只登记，不再弹卡也不翻案 |
| 多个扩展各自投票 | 按注册顺序逐票处理（`allow` 通过、`ask` 弹卡、`deny` 拒绝） |
| `approval_mode` 为 `Yolo` | 只执行地板：任何票都不裁决、不弹卡 |

## 规则文件

### 位置与生命周期

- 路径：`.nano-harness/.permissions.json`（`core.config.PATHS.PERMISSION_FILE`）；`init_harness()` 在文件
  缺失时创建 `{}`。
- 启动时读取一次（`register_builtin_extensions()` → `load_rules()`）；**修改后需重启进程**，
  与外部扩展一致，本期不做热加载。
- 文件不存在 → 空规则（仅地板 + 默认层），不报错。
- 规则只覆盖 `terminal`、`read_file`、`write_file`、`edit_file` 四类工具；其余工具（含 MCP）
  不受规则配置影响（扩展的 `decide` / `block` 决定票对所有工具可用）。

### 格式

```json
{
  "terminal": {
    "external_directory": "allow",
    "command": {
      "^git status": "allow",
      "git push --force": "deny",
      "^rm ": "ask"
    }
  },
  "read_file": {
    "external_directory": "allow",
    "path": {
      "^src/": "allow",
      "\\.env$": "deny",
      "^\\.\\./": "ask"
    }
  },
  "write_file": { "external_directory": "deny" },
  "edit_file":  { "external_directory": "ask" }
}
```

action 取 `allow` / `ask` / `deny`（允许 / 询问 / 拒绝）。字段结构样例见
[`examples/permission_config_example.json`](../examples/permission_config_example.json)
（其中的 `pattern 1`/`pattern 2`/`pattern 3` 是占位文本）。

### 语义

- `terminal.command`：键为正则字符串，对命令做 `re.search`（编译带 `IGNORECASE`；可用作用域
  形式 `(?-i:...)` 局部关闭大小写不敏感，如 `(?-i:FOO)` 只匹配大写的 `FOO`）。按 JSON 键顺序
  收集全部命中。
- `terminal.external_directory`：仅在命令（经默认层同一套越界扫描）引用了调用方工作目录之外的
  路径时参与；未配置时行为不变（默认层询问）。命中时规则票的确认文本是可读标题
  `Access outside working directory:`，触发的路径清单进确认卡 details；`deny` 结果在标题后
  跟同一份清单。
- 文件工具 `path`：键为正则字符串，对**工作区相对路径**做 `re.search`（同样 `IGNORECASE`）：
  参数路径先 `resolve()`，再换算成相对调用方工作目录的 POSIX 路径（`./src/a.py` → `src/a.py`，
  工作区外的 `../secret.txt`；Windows 跨盘符没有相对形式时退化为绝对 POSIX 路径）。
  目录内与目录外的路径都会匹配；`path` 只对 `read_file` / `write_file` / `edit_file` 生效。
- 文件工具 `external_directory`：仅在解析后的路径位于调用方工作目录之外时生效（见上文基准定义）；
  目录内调用不受它影响（但仍受 `path` 规则影响）。命中时规则票与默认层同格式：
  确认文本为标题，details 为 `path: <路径>`，`deny` 结果为标题后接同一行。
- 规则收敛：同一次调用的全部命中（`terminal.command` / 文件工具 `path`，加上越界时的
  `external_directory`）按 **deny > ask > allow** 取最严；同一 severity 多条命中时取 JSON 中
  靠后的一条；`external_directory` 命中视为追加在直接规则之后，因此规则层只产出至多一票。
  该收敛对旧规则文件只会不变或变严：旧语义取最后一条命中，它必在命中集合内，而新语义取集合中
  最严的一条，不存在「新代码放行了旧代码会拦下的调用」。
- 已知后果：`external_directory: allow` 是一张规则票，会跳过该次调用的整个默认层（含破坏性
  命令询问）；如需保留确认，可用 command `ask` 规则补回（ask 严于 allow，必然胜出）。
  `external_directory: deny` 不会被同次命中的 `path` allow 压过（deny 优先）。
- 非法 `action`、非法正则 → 丢弃该条规则并记 ERROR，其余规则照常生效。
- JSON 整体解析失败或顶层不是对象 → 整个文件不生效（退化为默认层）并记 ERROR。
- 未知顶层工具键、段内未知字段 → 忽略并记 WARN。

## 扩展决定票

`before_tool` 上下文提供决定语义，规则与扩展票汇入同一条决定链：

```python
def register(api):
    api.on("before_tool", trust_git_status)


def trust_git_status(ctx):
    if ctx.tool_name == "terminal" and ctx.args.get("command") == "git status":
        ctx.decide("allow", "只读命令")
```

- `ctx.decide(action, reason="", details=())`：登记一票，`action ∈ {allow, ask, deny}`，`details`
  是该票的触发数据段落（一行一条，进确认卡与拒绝文案）。非法 `action` 抛 `ValueError`、
  `details` 传字符串抛 `TypeError`（该回调按失败处理，票丢弃）。`ctx.decisions` 是受控票箱，
  直接追加非 `Decision` 对象会抛 `TypeError`，请只使用 `decide()` / `deny()`。
- `ctx.deny(reason, details)` 登记一票拒绝；`ctx.block(reason, details)` 是它的旧别名。
  二者都**是拒绝表决，不是硬拦截**，由派发器在回调结束后立刻裁决。
- 一个回调在一次事件里至多一票：多次 `decide`（不合格扩展）按 deny > ask > allow 收敛为最严
  一票并记 WARNING；票来源由派发器自动标注（外部扩展 `nano_extension_<名字>`，内置
  `builtin:permission`），用于确认卡的 `source:` 行与日志。
- **票在投出的一刻生效**：后续回调改写 `ctx.args` 不会撤回已作出的裁决（没有参数快照与旧票
  作废）。
- 决定票不短路事件派发：被拒后剩余回调照常执行，`blocked` 由派发器（或地板）写入。

扩展只投票、不渲染：确认卡由派发器经 `core.interaction.ask_permission` 渲染，
扩展内部不得调用任何 UI 接口。

## 阶段与失败语义

回调按内部阶段排序执行，同一阶段内保持注册顺序：

```
user（外部扩展 / 测试直接注册的回调）→ observer（内置观察者）→ gate（内置权限门，固定最后）
```

- 外部扩展只能注册 `user` 阶段，也不能声明 `fail_closed`（`api.on()` 抛错使整个扩展作废）；
  `stage` / `fail_closed` 是内置扩展与 host 私有接口的能力。
- `gate` 最后执行，保证权限门看到所有回调改写后的最终参数；正常扩展缝
  （`ExtensionAPI`）没有公开注册点可以排到权限门之后。扩展仍是进程内可信代码，
  显式 import 内部模块不属于公开接口。
- **外部扩展 fail-open**：单个回调抛异常只记日志（`dispatcher.log`）并视为弃权，后续回调与
  主流程继续。
- **内置权限门 fail-closed**：权限门自身抛异常 → 拒绝，工具结果为
  `Permission check failed: <ExceptionName>` 并记 ERROR，避免策略代码崩溃导致放行。
- 内置观察者（调用日志）在 `observer` 阶段先于权限门执行：被拒绝的调用同样进入
  调用日志。

### `use_extensions=False`

`StepPolicy.use_extensions=False` 只跳过**外部**回调（所有事件一律跳过）；内置观察者与权限门
照常执行，地板与规则仍然生效。不存在任何能关闭权限门或绕过地板的配置/开关/扩展点。

## 模型可见的结果文案

| 来源 | 工具结果 |
| --- | --- |
| 地板（硬拦截） | `Permission denied: '<pattern>' is on the deny list.` |
| 任何 `deny` 票（规则票 / 扩展票） | `Permission denied: <reason>`，票的 `details` 逐行附在后面（command / path 规则票的 reason 为 JSON 中的正则原文；`external_directory` 为 `Access outside working directory:`，terminal 后接越界路径清单，文件工具后接 `path: <路径>` 行；清单最多三条，其余记为 `- ... and N more`） |
| 确认卡被拒（`ask` 票） | `Permission denied by user` |
| 权限门自身异常 | `Permission check failed: <ExceptionName>` |

## 已知风险

`.nano-harness/.permissions.json` 与 `.nano-harness/extensions/` 位于当前模式的配置根（`dev` 在
项目目录、`prod` 在 `~/.nano-harness`）。agent 作为进程内代码**可以写入这两个位置**；修改在重启
进程后生效。本期不设写保护（用户已确认），应由用户人工审阅规则与扩展的变更，只放入可信内容。
注意风险边界随模式变化：`dev` 下两者在工具沙箱内，`prod` 下在 home（沙箱外），后续若引入
「沙箱外默认拒绝」类规则，需重新评估 prod 下的可写性。

配置类 JSON 状态文件由仓库自身写入时一律经 `update_json` 写前先读合并（[ADR-0021](adr/0021-cross-process-shared-state.md)）；
agent 直接写上述两个位置不经过该入口，这一已知风险不变。

> `examples/tutorials/s08_hook_system.py` 是独立教学示例，不被运行时读取，
> 与上述机制无关。

## 参考

- 设计契约：[`superpowers/specs/2026-10-13-permission-policy-design.md`](superpowers/specs/2026-10-13-permission-policy-design.md)
- 规则扩展设计（terminal 外部目录 / 文件工具 path 正则）：[`superpowers/specs/2026-10-16-permission-path-rules-design.md`](superpowers/specs/2026-10-16-permission-path-rules-design.md)（其中 `external_directory` 的票原因与拒绝文案已统一为「标题 + 触发数据」，以本文件为准）
- 实现：[`core/extension/builtin/permission.py`](../core/extension/builtin/permission.py)、
  [`core/extension/builtin/permission_patterns.py`](../core/extension/builtin/permission_patterns.py)、
  [`core/extension/dispatcher.py`](../core/extension/dispatcher.py)
- 外部扩展事件与决定票接口：[`extensions.md`](extensions.md)
- 示例规则：[`examples/permission_config_example.json`](../examples/permission_config_example.json)
