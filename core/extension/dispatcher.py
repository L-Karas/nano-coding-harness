"""扩展事件派发器：按阶段排序调用，逐票裁决并渲染确认卡，支持短路、异步与 fail-open/fail-closed。

决定票的裁决与 TUI 渲染都在本模块完成：扩展只登记票（`ctx.decide`），
确认卡经 `core.interaction.ask_permission` 弹出，扩展内部不得自行渲染。
每个回调执行完立刻裁决它投出的票，票按登记顺序依次处理（allow 直接通过、
ask 弹确认卡、deny 直接拒绝），不做跨扩展的静默合并。
"""
import copy
import inspect
from dataclasses import dataclass
from typing import Callable, Iterable

from core import interaction
from core.config import CONFIGMANAGER
from core.extension.context import BeforeToolContext, Decision
from core.extension.events import EventSpec, spec_for
from core.extension.protocol import Registration, STAGE_ORDER, validate_registration
from core.shared.logger import get_logger, preview

_LOGGER = get_logger(__name__)

# 确认卡调用摘要按工具区分（与工具卡参数行同构）：terminal → command，文件工具 → path
_FILE_TOOLS = ("read_file", "write_file", "edit_file")


@dataclass
class _Handler:
    module_name: str
    callback: Callable
    stage: str = "user"
    fail_closed: bool = False
    builtin: bool = False


@dataclass(frozen=True)
class HandlerInfo:
    """只读注册快照：供测试 / 诊断断言阶段、来源与回调名，不暴露回调对象。"""

    module_name: str
    callback_name: str
    stage: str
    fail_closed: bool
    builtin: bool


_HANDLERS: dict[str, list[_Handler]] = {}
# 扩展级派发开关：loader 注册完一个模块后按 extension.json.enabled 设置；
# 禁用只影响后续派发，已注册回调保留，重新启用无需再次 register。
_DISABLED_MODULES: set[str] = set()


def add_many(
        module_name: str,
        registrations: Iterable[Registration],
        *,
        builtin: bool = False,
) -> None:
    """原子注册一批回调：全部校验通过后才写入注册表，避免半个扩展生效。

    Args:
        module_name: 注册来源模块名。
        registrations: 待提交的注册记录。
        builtin: 是否按内置扩展校验与登记。

    Raises:
        ValueError: 任一条事件名 / 阶段非法，或外部扩展声明内置能力。
        TypeError: 任一条回调不可调用。
    """
    prepared: list[tuple[str, _Handler]] = []
    for registration in registrations:
        validate_registration(
            registration.event,
            registration.callback,
            stage=registration.stage,
            fail_closed=registration.fail_closed,
            builtin=builtin,
        )
        prepared.append((
            registration.event,
            _Handler(
                module_name,
                registration.callback,
                registration.stage,
                registration.fail_closed,
                builtin,
            ),
        ))
    for event, handler in prepared:
        _HANDLERS.setdefault(event, []).append(handler)


def add(
        event: str,
        callback: Callable,
        module_name: str,
        *,
        stage: str = "user",
        fail_closed: bool = False,
        builtin: bool = False,
) -> None:
    """注册一个事件回调；底层入口，host 侧优先使用 `add_many` / `commit_extension`。

    stage 决定派发顺序，fail_closed 让异常短路为拒绝。只有内置回调可以声明
    非 user 阶段，保证外部扩展无法排到权限门之后。

    Args:
        event: 事件名。
        callback: 事件回调。
        module_name: 注册来源模块名。
        stage: 派发阶段。
        fail_closed: 回调异常时是否短路为拒绝。
        builtin: 是否按内置扩展登记。

    Raises:
        ValueError: 事件名 / 阶段非法，或外部扩展声明内置能力。
        TypeError: 回调不可调用。
    """
    add_many(
        module_name,
        [Registration(event, callback, stage, fail_closed)],
        builtin=builtin,
    )


def _set_module_enabled(module_name: str, enabled: bool) -> None:
    """切换一个扩展模块的派发开关。

    外部扩展禁用后回调仍保留在注册表中，只在下一次派发时跳过，重新启用无需重新
    import / register。内置模块不在此开关范围内：生产代码只有 loader 以 `nano_extension_`
    前缀的模块名调用本函数，`builtin:` 前缀的模块名不会进入禁用集合。

    Args:
        module_name: 扩展模块名。
        enabled: True 允许派发；False 跳过该模块的回调。
    """
    if enabled:
        _DISABLED_MODULES.discard(module_name)
    else:
        _DISABLED_MODULES.add(module_name)
    _LOGGER.info(f"[Extension Toggle] module={module_name} enabled={enabled}")


def is_module_enabled(module_name: str) -> bool:
    """该模块是否未被显式禁用。

    Args:
        module_name: 扩展模块名。

    Returns:
        未被禁用时为 True。
    """
    return module_name not in _DISABLED_MODULES


def describe_handlers(event: str) -> tuple[HandlerInfo, ...]:
    """返回某事件当前注册的只读快照；未知事件立即报错。供测试与诊断使用，不属于派发接口。

    Args:
        event: 事件名。

    Returns:
        该事件全部回调的只读描述。

    Raises:
        ValueError: 事件名未登记。
    """
    spec_for(event)
    return tuple(
        HandlerInfo(handler.module_name, _callback_name(handler.callback),
                    handler.stage, handler.fail_closed, handler.builtin)
        for handler in _HANDLERS.get(event, ())
    )


def reset() -> None:
    """清空全部注册与模块开关，供测试隔离使用。"""
    for handlers in _HANDLERS.values():
        handlers.clear()
    _DISABLED_MODULES.clear()


async def dispatch(event: str, ctx: object, *, include_external: bool = True) -> None:
    """按 user → observer → gate 顺序调用事件回调，原地修改 ctx；普通回调异常只影响自身，
    fail_closed 回调（仅 before_tool）抛错时置 blocked 并短路后续回调。

    before_tool 的票在**每个回调执行完**立刻裁决（`allow` 通过、`ask` 弹确认卡、
    `deny` 直接拒绝），已被拦截后不再弹卡但后续回调照常执行。`approval_mode` 为
    `Yolo` 时只保留内置地板的硬拦截，任何票都不裁决。

    被禁用模块的回调不参与派发；禁用集合只记录外部扩展的模块名（`nano_extension_` 前缀），
    内置模块始终参与派发。

    Args:
        event: 事件名。
        ctx: 对应事件的上下文对象，回调原地修改。
        include_external: False 只派发内置回调。

    Raises:
        TypeError: ctx 与事件声明的上下文类型不匹配。
        ValueError: 事件名未登记。
    """
    spec = spec_for(event)
    if not isinstance(ctx, spec.context):
        raise TypeError(
            f"{event} 需要 {spec.context.__name__}，收到 {type(ctx).__name__}")

    handlers = [
        handler for handler in _HANDLERS.get(event, ())
        if (include_external or handler.builtin)
        and is_module_enabled(handler.module_name)
    ]
    handlers.sort(key=lambda handler: STAGE_ORDER[handler.stage])
    # Yolo 只保留内置地板的硬拦截：任何票都不裁决（票仍记录在 ctx.decisions）
    votes_enabled = spec.decisions and str(CONFIGMANAGER.config.approval_mode) != "Yolo"

    for handler in handlers:
        before = len(ctx.decisions) if spec.decisions else 0
        before_args = copy.copy(getattr(ctx, "args", None))
        try:
            result = handler.callback(ctx)
            if inspect.isawaitable(result):
                await result
        except Exception as exc:
            _LOGGER.exception(
                f"[Extension] {handler.module_name}:{_callback_name(handler.callback)} failed at {event}")
            # 异常 = 该回调弃权：回滚本次调用新登记的票，不能让崩溃回调的半票进入裁决。
            if spec.decisions:
                ctx.decisions.rollback_from(before)
            if handler.fail_closed:
                _LOGGER.error(f"[Extension Dispatch] fail-closed block event={event} "
                              f"handler={handler.module_name}:{_callback_name(handler.callback)} "
                              f"exc={type(exc).__name__}")
                ctx._set_blocked(f"Permission check failed: {type(exc).__name__}")
                break
            continue
        vote = _commit_vote(ctx, handler.module_name, before) if spec.decisions else None
        _LOGGER.debug(
            f"[Extension Dispatch] ok event={event} "
            f"handler={handler.module_name}:{_callback_name(handler.callback)} "
            f"decisions_added={int(vote is not None)} "
            f"args_changed={getattr(ctx, 'args', None) != before_args}")
        if vote is not None and not votes_enabled:
            _LOGGER.info(f"[Extension Vote] skipped approval_mode=Yolo event={event} "
                         f"source={vote.source} action={vote.action} "
                         f"reason={preview(vote.reason)}")
        elif vote is not None:
            _handle_vote(ctx, vote)
        if spec.stop_field and getattr(ctx, spec.stop_field, False):
            _LOGGER.info(f"[Extension Dispatch] short-circuit event={event} "
                         f"by={handler.module_name}:{_callback_name(handler.callback)} "
                         f"field={spec.stop_field}")
            break
    if spec.decisions and votes_enabled:
        _log_conflict(ctx)
    _normalize(ctx, spec)


def _callback_name(callback: Callable) -> str:
    """取回调可读名；lambda / 可调用对象回退到 str(callback)。

    Args:
        callback: 事件回调。

    Returns:
        回调的 __name__ 或字符串表示。
    """
    return getattr(callback, "__name__", str(callback))


def _commit_vote(ctx: BeforeToolContext, module_name: str, before: int) -> Decision | None:
    """收敛本次回调新增的票（至多一张，取最严）并写入来源，返回该票。

    Args:
        ctx: before_tool 事件上下文。
        module_name: 回调来源模块名。
        before: 回调开始前的票数。

    Returns:
        本次回调产出的决定票；没投票时返回 None。
    """
    decisions = ctx.decisions
    cast = list(decisions)[before:]
    if not cast:
        return None
    if len(cast) > 1:
        _LOGGER.warning(
            f"[Extension Vote] handler cast {len(cast)} votes, converged to strictest "
            f"module={module_name} votes={[(vote.action, preview(vote.reason)) for vote in cast]}")
    decisions.commit_from(before, module_name)
    return list(decisions)[before]


def _handle_vote(ctx: BeforeToolContext, vote: Decision) -> None:
    """裁决一张票：allow 通过、ask 弹确认卡、deny 直接拒绝。

    已被拦截时票只记日志：不再弹确认卡，后面的 allow 也不改变已确定的拦截。

    Args:
        ctx: before_tool 事件上下文。
        vote: 待裁决的决定票。
    """
    if ctx.blocked:
        _LOGGER.info(f"[Extension Vote] ignored (already blocked) tool={ctx.tool_name} "
                     f"source={vote.source} action={vote.action} "
                     f"reason={preview(vote.reason)}")
        return
    if vote.action == "allow":
        _LOGGER.info(f"[Extension Vote] allow tool={ctx.tool_name} "
                     f"source={vote.source} reason={preview(vote.reason)}")
    elif vote.action == "deny":
        _LOGGER.info(f"[Extension Vote] deny tool={ctx.tool_name} "
                     f"source={vote.source} reason={preview(vote.reason)} "
                     f"detail_lines={len(vote.details)}")
        ctx._set_blocked(_deny_reason(vote))
    else:
        _ask(ctx, vote)


def _deny_reason(vote: Decision) -> str:
    """拒绝票写入 ctx.blocked 的文案（模型可见）：reason 与触发数据逐行拼接。

    Args:
        vote: deny 票。

    Returns:
        拦截文案。
    """
    lines = [f"Permission denied: {vote.reason}" if vote.reason else "Permission denied"]
    lines.extend(vote.details)
    return "\n".join(lines)


def _ask(ctx: BeforeToolContext, vote: Decision) -> None:
    """ask 票：经 UI 端口渲染确认卡，用户拒绝则写入统一的拦截文案。

    Args:
        ctx: before_tool 事件上下文。
        vote: ask 票。
    """
    summary = _call_summary(ctx.tool_name, ctx.args)
    details = [f"source: {vote.source}", *vote.details]
    if summary not in details:  # 文件工具的规则票 details 就是它自己的 `path:` 行，不重复展示
        details.append(summary)
    answer = interaction.ask_permission(vote.reason or f"Decision from {vote.source}", details)
    allowed = answer.strip().lower() in ("y", "yes")
    _LOGGER.info(f"[Extension Vote] ask tool={ctx.tool_name} source={vote.source} "
                 f"reason={preview(vote.reason)} answered={'yes' if allowed else 'no'} "
                 f"detail_lines={len(details)}")
    if not allowed:
        _LOGGER.info(f"[Extension Vote] blocked by user tool={ctx.tool_name} "
                     f"summary={preview(summary)}")
        ctx._set_blocked("Permission denied by user")


def _call_summary(tool_name: str, args: object) -> str:
    """确认卡的调用摘要：terminal / 文件工具与工具卡参数行同构
    （`command: <命令原文>` / `path: <路径>`），其余回显参数。

    Args:
        tool_name: 工具名。
        args: 工具参数。

    Returns:
        单行调用摘要。
    """
    if isinstance(args, dict):
        if tool_name == "terminal":
            return f"command: {args.get('command', '')}"
        if tool_name in _FILE_TOOLS:
            return f"path: {args.get('path', '')}"
    return f"{tool_name}: {args}"


def _log_conflict(ctx: BeforeToolContext) -> None:
    """整次调用的票动作不一致时写一条 WARNING；只留诊断痕迹，不改变裁决。

    Args:
        ctx: before_tool 事件上下文。
    """
    votes = list(ctx.decisions)
    if len({vote.action for vote in votes}) <= 1:
        return
    _LOGGER.warning(f"[Extension Vote] conflict tool={ctx.tool_name} "
                    f"votes={[(vote.source, vote.action, preview(vote.reason)) for vote in votes]}")


def _normalize(ctx: object, spec: EventSpec) -> None:
    """把钩子可能改坏的可写字段归一为下游期望的类型。

    Args:
        ctx: 事件上下文。
        spec: 当前事件规格。
    """
    for field_name in spec.str_fields:
        value = getattr(ctx, field_name)
        if value is None and field_name in spec.preserve_none:
            continue
        if not isinstance(value, str):
            _LOGGER.warning(
                f"[Extension Normalize] {type(ctx).__name__}.{field_name} coerced to str, "
                f"got {type(value).__name__} value={preview(value)}")
        setattr(ctx, field_name, str(value))
    for field_name in spec.list_fields:
        value = getattr(ctx, field_name)
        if not isinstance(value, list):
            _LOGGER.error(
                f"[Extension Normalize] {type(ctx).__name__}.{field_name} must be list, "
                f"got {type(value).__name__} value={preview(value)}, reset to []")
            setattr(ctx, field_name, [])
