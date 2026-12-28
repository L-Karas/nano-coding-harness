"""扩展事件派发器：按阶段排序调用，支持短路、异步、决定票与 fail-open/fail-closed。"""
import copy
import inspect
from dataclasses import dataclass
from typing import Callable, Iterable

from core.extension.context import Ballot
from core.extension.events import EventSpec, spec_for
from core.extension.protocol import Registration, STAGE_ORDER, validate_registration
from core.shared.logger import get_logger, preview

_LOGGER = get_logger(__name__)
_MISSING = object()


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
    fail_closed 回调在可拦截事件上抛错时会置 blocked 并短路后续回调。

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

    for handler in handlers:
        if spec.decisions and handler.stage == "gate":
            # 每个 gate 回调前都作废旧票：前一个 gate 回调也可能改写参数。
            _drop_stale_decisions(ctx)

        before = _decision_count(ctx, spec)
        before_args = copy.copy(getattr(ctx, "args", None))
        try:
            result = handler.callback(ctx)
            if inspect.isawaitable(result):
                await result
        except Exception as exc:
            _LOGGER.exception(
                f"[Extension] {handler.module_name}:{_callback_name(handler.callback)} failed at {event}")
            # 异常 = 该回调弃权：回滚本次调用新登记的票，不能让崩溃回调的半票进入裁决。
            _rollback_decisions(ctx, spec, before)
            if handler.fail_closed and spec.stop_field == "blocked":
                _LOGGER.error(f"[Extension Dispatch] fail-closed block event={event} "
                              f"handler={handler.module_name}:{_callback_name(handler.callback)} "
                              f"exc={type(exc).__name__}")
                ctx._set_blocked(f"Permission check failed: {type(exc).__name__}")
                break
            continue
        _commit_decisions(ctx, spec, handler.module_name, before)
        _LOGGER.debug(
            f"[Extension Dispatch] ok event={event} "
            f"handler={handler.module_name}:{_callback_name(handler.callback)} "
            f"decisions_added={_decision_count(ctx, spec) - before} "
            f"args_changed={getattr(ctx, 'args', None) != before_args}")
        if spec.stop_field and getattr(ctx, spec.stop_field, False):
            _LOGGER.info(f"[Extension Dispatch] short-circuit event={event} "
                         f"by={handler.module_name}:{_callback_name(handler.callback)} "
                         f"field={spec.stop_field} "
                         f"reason={preview(getattr(ctx, 'block_reason', '') or getattr(ctx, 'abort_reason', ''))}")
            break
    if spec.decisions:
        _drop_stale_decisions(ctx)
    _normalize(ctx, spec)


def _callback_name(callback: Callable) -> str:
    """取回调可读名；lambda / 可调用对象回退到 str(callback)。

    Args:
        callback: 事件回调。

    Returns:
        回调的 __name__ 或字符串表示。
    """
    return getattr(callback, "__name__", str(callback))


def _decision_count(ctx: object, spec: EventSpec) -> int:
    """返回当前决定票数量；非票箱上下文视作 0。

    Args:
        ctx: 事件上下文。
        spec: 当前事件规格。

    Returns:
        当前票数；该事件不收集决定票时为 0。
    """
    if not spec.decisions:
        return 0
    decisions = getattr(ctx, "decisions", None)
    return len(decisions) if isinstance(decisions, Ballot) else 0


def _rollback_decisions(ctx: object, spec: EventSpec, before: int) -> None:
    """丢弃一次失败回调新增的票。

    Args:
        ctx: 事件上下文。
        spec: 当前事件规格。
        before: 回调开始前的票数。
    """
    if not spec.decisions:
        return
    decisions = getattr(ctx, "decisions", None)
    if isinstance(decisions, Ballot):
        decisions.rollback_from(before)


def _commit_decisions(ctx: object, spec: EventSpec, module_name: str, before: int) -> None:
    """把本次回调新增的票归一：只保留最后一条，并记录来源与参数快照。

    Args:
        ctx: 事件上下文。
        spec: 当前事件规格。
        module_name: 回调来源模块名。
        before: 回调开始前的票数。
    """
    if not spec.decisions:
        return
    decisions = getattr(ctx, "decisions", None)
    if not isinstance(decisions, Ballot):
        return
    if len(decisions) <= before:
        return
    try:
        args_snapshot = copy.deepcopy(getattr(ctx, "args", None))
    except Exception:
        _LOGGER.exception(
            f"[Extension Ballot] decision args snapshot failed, vote dropped module={module_name}")
        decisions.rollback_from(before)
        return
    decisions.commit_from(before, module_name, args_snapshot)


def _drop_stale_decisions(ctx: object) -> None:
    """作废基于旧参数作出的决定票；参数被后续回调改写时不再参与裁决。

    Args:
        ctx: 事件上下文。
    """
    decisions = getattr(ctx, "decisions", None)
    if not isinstance(decisions, Ballot):
        return
    dropped = decisions.drop_stale(getattr(ctx, "args", None))
    if dropped:
        _LOGGER.warning(
            f"[Extension Ballot] dropped {dropped} stale decision(s) ctx={type(ctx).__name__}")


def _normalize(ctx: object, spec: EventSpec) -> None:
    """把钩子可能改坏的可写字段归一为下游期望的类型。

    Args:
        ctx: 事件上下文。
        spec: 当前事件规格。
    """
    for field_name in spec.str_fields:
        value = getattr(ctx, field_name, _MISSING)
        if value is _MISSING:
            continue
        if value is None and field_name in spec.preserve_none:
            continue
        if not isinstance(value, str):
            _LOGGER.warning(
                f"[Extension Normalize] {type(ctx).__name__}.{field_name} coerced to str, "
                f"got {type(value).__name__} value={preview(value)}")
        setattr(ctx, field_name, str(value))
    for field_name in spec.list_fields:
        value = getattr(ctx, field_name, _MISSING)
        if value is _MISSING:
            continue
        if not isinstance(value, list):
            _LOGGER.error(
                f"[Extension Normalize] {type(ctx).__name__}.{field_name} must be list, "
                f"got {type(value).__name__} value={preview(value)}, reset to []")
            setattr(ctx, field_name, [])
