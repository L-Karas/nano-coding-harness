"""内置权限扩展：规则文件解析与三层权限门（地板 → 规则票 → 默认层票）。

本扩展只产出决定票，不做任何渲染：`allow` / `ask` / `deny` 的确认卡与拦截
都由 core.extension.dispatcher 统一裁决（地板例外，它是直接写入的硬拦截）。
规则只覆盖 terminal 与三个文件工具（read_file / write_file / edit_file）；
文件整体非法时忽略全部规则并记 ERROR，单条规则非法只丢弃自身，未知键记 WARN。
地板（硬拒绝）与危险命令模式表在 core.extension.builtin.permission_patterns；
`approval_mode` 为 Yolo 时只执行地板校验、其余全部跳过（该模式即信任 LLM 的输出）；
Manual 对危险命令与越界访问投 ask 票。越界命中统一用「标题 + 触发数据」文案。
完整语义见 docs/permissions.md。
"""
import json
import os
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterator
from urllib.parse import urlsplit

from core.config import CONFIGMANAGER, WORKDIR
from core.extension.builtin.permission_patterns import floor_denial, is_destructive
from core.extension.context import BeforeToolContext, Decision
from core.extension.protocol import ACTIONS, ACTION_SEVERITY
from core.shared.logger import get_logger, preview

if TYPE_CHECKING:
    from core.extension.builtin import _BuiltinExtensionAPI

_LOGGER = get_logger(__name__)

_FILE_TOOLS = ("read_file", "write_file", "edit_file")
_PATTERN_KEYS = {"terminal": "command", **{tool: "path" for tool in _FILE_TOOLS}}

_OUTSIDE_TITLE = "Access outside working directory:"
_MAX_SHOWN_OUTSIDE_PATHS = 3  # 确认卡与规则拒绝文案统一的最多展示路径数


@dataclass
class Rules:
    """规则文件解析结果。

    - `terminal`：`terminal.command` 的 (正则, action)，按文件顺序。
    - `paths`：文件工具名 → `path` 的 (正则, action)，按文件顺序。
    - `external_directory`：工具名 → 越界访问策略 action。
    """

    terminal: list[tuple[re.Pattern, str]] = field(default_factory=list)
    paths: dict[str, list[tuple[re.Pattern, str]]] = field(default_factory=dict)
    external_directory: dict[str, str] = field(default_factory=dict)


def load_rules(path: Path) -> Rules:
    """读取并校验规则文件；文件缺失或整体非法时返回空规则（不抛异常）。

    Args:
        path: 规则文件路径。

    Returns:
        解析出的规则集；文件不可用或内容非法时为空规则。
    """
    if not path.exists():
        _LOGGER.info(f"[Permission] rules file not found, using empty rules: {path}")
        return Rules()
    try:
        text = path.read_text(encoding="utf-8")
    except Exception:
        _LOGGER.exception(f"[Permission] rules file read failed, all rules ignored: {path}")
        return Rules()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        _LOGGER.exception(f"[Permission] rules JSON decode failed, all rules ignored: {path}")
        return Rules()
    if not isinstance(data, dict):
        _LOGGER.error(
            f"[Permission] rules file top level must be object, all rules ignored: {path}")
        return Rules()
    rules = _parse_sections(data)
    _LOGGER.info(f"[Permission] rules loaded: terminal={len(rules.terminal)} "
                 f"paths={ {key: len(value) for key, value in rules.paths.items()} } "
                 f"external_directory={sorted(rules.external_directory)}")
    return rules


def match_command(rules: Rules, command: str) -> list[tuple[str, str]]:
    """按文件顺序返回命令规则的全部命中 (action, 正则原文)。

    Args:
        rules: 已解析的规则集。
        command: shell 命令原文。

    Returns:
        (action, 正则原文) 列表。
    """
    return [(action, pattern.pattern) for pattern, action in rules.terminal
            if pattern.search(command)]


def match_path(rules: Rules, tool_name: str, relative_path: str) -> list[tuple[str, str]]:
    """按文件顺序返回该工具 path 规则的全部命中 (action, 正则原文)。

    Args:
        rules: 已解析的规则集。
        tool_name: 文件工具名。
        relative_path: 用于匹配的路径串（工作区相对路径；图片 URL 时直接传 URL 原文）。

    Returns:
        (action, 正则原文) 列表。
    """
    return [(action, pattern.pattern) for pattern, action in rules.paths.get(tool_name, [])
            if pattern.search(relative_path)]


def resolve_matches(matches: list[tuple[str, str]]) -> tuple[str, str] | None:
    """按 deny > ask > allow 取最严；同 severity 取列表中最后一条；空列表返回 None。

    Args:
        matches: (action, 正则原文) 列表。

    Returns:
        胜出的 (action, 正则原文)；无命中时返回 None。
    """
    winner = None
    for match in matches:
        if winner is None or ACTION_SEVERITY[match[0]] <= ACTION_SEVERITY[winner[0]]:
            winner = match
    return winner


def external_directory_action(rules: Rules, tool_name: str) -> str | None:
    """返回该工具的越界目录策略；未配置或工具未覆盖时返回 None。

    Args:
        rules: 已解析的规则集。
        tool_name: 工具名。

    Returns:
        越界访问策略 action；未配置时返回 None。
    """
    return rules.external_directory.get(tool_name)


def _parse_sections(data: dict) -> Rules:
    """解析所有工具段并汇总为规则集。

    Args:
        data: 规则文件顶层对象。

    Returns:
        解析出的 Rules。
    """
    rules = Rules()
    for tool_name, section in data.items():
        if tool_name in _PATTERN_KEYS:
            _parse_tool_section(tool_name, section, rules)
        else:
            _LOGGER.warning(f"[Permission] unknown tool key, ignored: {tool_name}")
    return rules


def _parse_tool_section(tool_name: str, section: object, rules: Rules) -> None:
    """解析一个工具段：external_directory + command/path 规则表；非法条目只丢自身。

    Args:
        tool_name: 工具名。
        section: 该工具的配置对象。
        rules: 汇总目标规则集。
    """
    pattern_key = _PATTERN_KEYS[tool_name]
    if not isinstance(section, dict):
        _LOGGER.error(f"[Permission] section {tool_name} must be object, section ignored")
        return
    for key in section:
        if key not in ("external_directory", pattern_key):
            _LOGGER.warning(f"[Permission] unknown field in section {tool_name}, ignored: {key}")

    produced = 0
    if "external_directory" in section:
        action = section["external_directory"]
        if action in ACTIONS:
            rules.external_directory[tool_name] = action
            produced += 1
        else:
            _LOGGER.error(
                f"[Permission] invalid action, {tool_name}.external_directory ignored: {action!r}")
    if pattern_key in section:
        parsed = _parse_pattern_table(f"{tool_name}.{pattern_key}", section[pattern_key])
        if tool_name == "terminal":
            target = rules.terminal
        else:
            target = rules.paths.setdefault(tool_name, [])
        target.extend(parsed)
        produced += len(parsed)
    if produced == 0:
        _LOGGER.warning(f"[Permission] section {tool_name} produced no valid rule")


def _parse_pattern_table(label: str, table: object) -> list[tuple[re.Pattern, str]]:
    """解析 `{正则: action}` 表并逐条校验；非法条目只丢自身，其余照常返回。

    Args:
        label: 配置段标签，用于日志。
        table: `{正则: action}` 映射。

    Returns:
        编译后的 (正则, action) 列表。
    """
    if not isinstance(table, dict):
        _LOGGER.error(f"[Permission] {label} must be object, table ignored")
        return []
    parsed = []
    for pattern_text, action in table.items():
        if action not in ACTIONS:
            _LOGGER.error(
                f"[Permission] invalid action, rule ignored {pattern_text!r}: {action!r}")
            continue
        try:
            compiled = re.compile(pattern_text, re.IGNORECASE)
        except re.error as exc:
            _LOGGER.error(f"[Permission] bad regex, rule dropped: {pattern_text!r} ({exc})")
            continue
        parsed.append((compiled, action))
    return parsed


# 重定向前缀：>/tmp/f、2>>log、&>out、<in
_REDIRECT_PREFIX_RE = re.compile(r"^(?:&|[0-9])?(?:>>?|<)\s*")


def _clean_token(raw: str) -> str:
    """剥掉 token 外层的重定向前缀、引号与尾部命令分隔符，贴近真实路径。

    Args:
        raw: shell 词法切分出的原始 token。

    Returns:
        清理后的 token。
    """
    token = raw.strip().rstrip(";")
    token = _REDIRECT_PREFIX_RE.sub("", token).strip()
    if len(token) >= 2 and token[0] == token[-1] and token[0] in ("'", '"'):
        token = token[1:-1]
    return token


def _split_tokens(command: str) -> list[str]:
    """按 shell 词法切分；引号不闭合等非法输入退化为空白切分。

    Args:
        command: shell 命令原文。

    Returns:
        切分后的 token 列表。
    """
    try:
        return shlex.split(command, posix=False)
    except ValueError:
        _LOGGER.warning(
            f"[Permission] shlex failed, falling back to whitespace split: {preview(command)}")
        return command.split()


def _is_bare_cd(tokens: list[str], index: int) -> bool:
    """裸 `cd` / `cd -`：目标由 shell 解析（家目录、上次目录），token 级看不到，按越界处理。

    Args:
        tokens: 已切分的命令 token。
        index: `cd` 所在下标。

    Returns:
        是否为没有显式目标目录的 cd。
    """
    following = _clean_token(tokens[index + 1]) if index + 1 < len(tokens) else ""
    return (not following or following == "-"
            or following.startswith(("&&", "||", "|", "&", ";")))


def _command_path_candidates(command: str) -> Iterator[str]:
    """从 shell 命令提取可能是路径的候选：独立 token + `=` 后的值（`--file=/etc/x`）。

    尽力而为的文本解析：变量拼接、脚本内部路径、粘连 flag（`-o/tmp/x`）不覆盖。

    Args:
        command: shell 命令原文。

    Yields:
        可能是路径的候选字符串。
    """
    tokens = _split_tokens(command)
    for index, raw in enumerate(tokens):
        token = _clean_token(raw)
        if not token:
            continue
        if token.lower() == "cd" and _is_bare_cd(tokens, index):
            yield "~"
            continue
        yield token
        if "=" in token:
            value = _clean_token(token.split("=", 1)[1])
            if value:
                yield value


# Git Bash 盘符写法：/e/foo 指 E:\foo（terminal 在 Windows 上优先走 Git Bash，见 core.tools.shell）。
# pathlib 会把它误解析为 E:\e\foo，需先还原盘符；POSIX 下 /e 是真实绝对路径，仅 Windows 翻译。
_MSYS_DRIVE_RE = re.compile(r"^/([A-Za-z])(?:/|$)")


def _msys_drive_to_windows(path: str) -> str:
    """Windows 上将 /e/foo 还原为 e:/foo；其余路径原样返回。

    Args:
        path: 待转换的路径。

    Returns:
        转换后的路径；非 Windows 或非 MSYS 盘符写法原样返回。
    """
    if os.name != "nt":
        return path
    return _MSYS_DRIVE_RE.sub(lambda match: f"{match.group(1)}:/", path, count=1)


def _workdir(ctx: BeforeToolContext) -> Path:
    """调用方工作目录（`ToolContext.cwd`，缺省 `WORKDIR`）；resolve 与文件工具的路径解析口径一致。

    Args:
        ctx: before_tool 事件上下文。

    Returns:
        解析为绝对路径的工作目录。
    """
    return (ctx.cwd or WORKDIR).resolve()


def _resolve_path(raw: str, workdir: Path) -> Path:
    """按工具口径解析路径：相对路径基于工作目录，符号链接解析到真实位置。

    Args:
        raw: 原始路径。
        workdir: 工作目录。

    Returns:
        解析后的绝对路径。
    """
    return (workdir / raw).resolve()


def _is_http_url(path: str) -> bool:
    """图片 URL 不是本地文件系统访问：跳过越界判定。

    Args:
        path: 待判断的路径或 URL。

    Returns:
        scheme 为 http / https 时为 True。
    """
    return urlsplit(path).scheme.lower() in ("http", "https")


def _is_outside_workdir(path: str, workdir: Path) -> bool:
    """路径是否落在调用方工作目录之外。

    Args:
        path: 待判断的路径。
        workdir: 工作目录。

    Returns:
        路径解析后不在 workdir 下时为 True。
    """
    return not _resolve_path(path, workdir).is_relative_to(workdir)


def _relative_path(resolved: Path, workdir: Path) -> str:
    """path 规则的匹配串：工作区相对 POSIX 路径；跨盘符没有相对形式，退化为绝对路径。

    Args:
        resolved: 已解析的绝对路径。
        workdir: 工作目录。

    Returns:
        用于 path 规则匹配的路径字符串。
    """
    try:
        return Path(os.path.relpath(resolved, workdir)).as_posix()
    except ValueError:
        return resolved.as_posix()


def _outside_paths(command: str, workdir: Path) -> list[str]:
    """命令中显式引用、且解析到调用方工作目录之外的路径（去重、保持出现顺序）。

    Args:
        command: shell 命令原文。
        workdir: 工作目录。

    Returns:
        越界路径的原始候选列表。
    """
    outside = []
    for candidate in _command_path_candidates(command):
        expanded = os.path.expandvars(os.path.expanduser(candidate))
        if not expanded or candidate in outside:
            continue
        # 只有 terminal 候选按 Git Bash 语义还原盘符：Python 文件工具不认 /e/...，
        # 在这里翻译可避免「误报越界」，同时不放宽文件工具的路径检查。
        if _is_outside_workdir(_msys_drive_to_windows(expanded), workdir):
            outside.append(candidate)
    return outside


def _outside_listing(paths: list[str]) -> str:
    """越界路径清单（确认卡 details 与规则 deny 文案共用）：最多三条，其余只报数量。

    Args:
        paths: 越界路径列表。

    Returns:
        多行 Markdown 清单。
    """
    shown = paths[:_MAX_SHOWN_OUTSIDE_PATHS]
    listing = "\n".join(f"- {path}" for path in shown)
    if len(paths) > len(shown):
        listing += f"\n- ... and {len(paths) - len(shown)} more"
    return listing


# ---------- 权限门（只投票，不渲染） ----------

def _rule_vote(rules: Rules, ctx: BeforeToolContext) -> Decision | None:
    """规则层每次调用最多一票：全部命中按 deny > ask > allow 收敛。

    文件工具 path 规则按工作区相对路径匹配；external_directory 仅在路径越界时参与，
    其命中追加在直接规则之后（同 severity 取最后一条），胜出时 details 带上触发数据。

    Args:
        rules: 已解析的规则集。
        ctx: before_tool 事件上下文。

    Returns:
        规则层的决定票（details 携带越界命中的触发数据）；无命中时返回 None。
    """
    tool_name, args = ctx.tool_name, ctx.args
    outside_match: tuple[str, str] | None = None
    outside_details: list[str] = []
    if tool_name == "terminal":
        command = args.get("command", "")
        matches = match_command(rules, command)
        action = external_directory_action(rules, tool_name)
        if action is not None:
            paths = _outside_paths(command, _workdir(ctx))
            if paths:
                outside_match = (action, _OUTSIDE_TITLE)
                outside_details = [_outside_listing(paths)]
    elif tool_name in _FILE_TOOLS:
        raw_path = args.get("path", "")
        if _is_http_url(raw_path):
            # 图片 URL 不触碰本地文件系统：不做越界判定，规则按原始 URL 匹配
            matches = match_path(rules, tool_name, raw_path)
        else:
            workdir = _workdir(ctx)
            resolved = _resolve_path(raw_path, workdir)
            matches = match_path(rules, tool_name, _relative_path(resolved, workdir))
            action = external_directory_action(rules, tool_name)
            if action is not None and not resolved.is_relative_to(workdir):
                outside_match = (action, _OUTSIDE_TITLE)
                # 与工具卡的参数行同构：拒绝文案要带上触发路径（确认卡的摘要是同一行，派发器去重）
                outside_details = [f"path: {raw_path}"]
    else:
        return None

    if outside_match is not None:
        matches.append(outside_match)
    winner = resolve_matches(matches)
    if winner is None:
        return None
    # outside_match 在末位且同 severity 取最后一条：winner is outside_match 即越界命中胜出
    details = outside_details if winner is outside_match else []
    _LOGGER.info(f"[Permission] rule hit tool={tool_name} action={winner[0]} "
                 f"pattern={preview(winner[1])} outside_hit={winner is outside_match} "
                 f"details={len(details)}")
    return Decision(action=winner[0], reason=winner[1], details=tuple(details))


def _default_vote(ctx: BeforeToolContext) -> Decision | None:
    """默认层：没有规则命中时按启发式投 ask 票，不触发任何询问。

    Manual（含未实现的 LLM / Decision Model）对危险命令与越界访问投 ask 票；
    Yolo 在 gate 里已提前放行，不会走到这里。

    Args:
        ctx: before_tool 事件上下文。

    Returns:
        默认层的 ask 票；无命中时返回 None。
    """
    tool_name, args = ctx.tool_name, ctx.args
    if tool_name == "terminal":
        command = args.get("command", "")
        destructive = is_destructive(command)
        outside = _outside_paths(command, _workdir(ctx))
        if not destructive and not outside:
            return None
        _LOGGER.info(f"[Permission] default layer tool=terminal destructive={destructive} "
                     f"outside={len(outside)} paths={preview(outside)}")
        reasons, details = [], []
        if destructive:
            reasons.append("Destructive command detected")
        if outside:
            reasons.append(_OUTSIDE_TITLE)
            details.append(_outside_listing(outside))  # 路径清单属触发数据，与确认文本分开着色
        return Decision(action="ask", reason="\n\n".join(reasons), details=tuple(details))

    if (tool_name in _FILE_TOOLS
            and not _is_http_url(args.get("path", ""))
            and _is_outside_workdir(args.get("path", ""), _workdir(ctx))):
        _LOGGER.info(f"[Permission] default layer tool={tool_name} "
                     f"outside path={preview(args.get('path', ''))} workdir={_workdir(ctx)}")
        return Decision(action="ask", reason=_OUTSIDE_TITLE)
    return None


def build_gate(rules: Rules) -> Callable[[BeforeToolContext], None]:
    """构造权限门回调：地板（硬拦截）→ 规则票或默认层票；Yolo 只留地板。

    回调只登记决定票；`allow` / `ask` / `deny` 的裁决与确认卡由
    core.extension.dispatcher 完成（每投一票立刻裁决）。审批模式每次裁决实时读取
    CONFIGMANAGER 配置（设置变更无需重启）。

    Args:
        rules: 已解析的规则集。

    Returns:
        gate 阶段的 before_tool 回调。
    """

    def gate(ctx: BeforeToolContext) -> None:
        """对一次工具调用产出至多一张决定票（地板命中时直接硬拦截）。

        Args:
            ctx: before_tool 事件上下文。
        """
        if ctx.tool_name == "terminal":
            denial = floor_denial(ctx.args.get("command", ""))
            if denial is not None:
                _LOGGER.warning(f"[Permission] floor deny rule={denial} tool=terminal "
                                f"cmd={preview(ctx.args.get('command', ''))}")
                ctx._set_blocked(
                    f"Permission denied: '{denial}' is on the deny list.")
                return

        # Yolo 相信 LLM 的输出结果：地板之外不再投票（规则票 / 默认层票都不投）
        if str(CONFIGMANAGER.config.approval_mode) == "Yolo":
            return

        vote = _rule_vote(rules, ctx) or _default_vote(ctx)
        if vote is not None:
            ctx.decisions.append(vote)

    return gate


def register(api: "_BuiltinExtensionAPI", rules: Rules) -> None:
    """注册内置权限门：固定 gate 阶段并声明 fail-closed。

    Args:
        api: 内置扩展注册缓冲对象。
        rules: 已解析的规则集。
    """
    api.on("before_tool", build_gate(rules), stage="gate", fail_closed=True)
