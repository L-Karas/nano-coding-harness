"""Agent step：一次模型调用及其触发的工具派发（main / sub-agent 共享）。

step 不改调用方的 messages，不碰 cron / 阶段标记 / 协议门控；返回 StepOutcome 由外层决定
append、落盘与重试。唯一例外：``StepPolicy.record_request_context`` 开启时，模型调用前把请求上下文
写入当前会话的记录行（ADR-0018）。差异经 StepPolicy 与 StepRenderer 显式化（见 docs/adr/0003-agent-step.md）。
"""
import asyncio
import json
import time
from contextlib import nullcontext
from dataclasses import dataclass, field
from itertools import groupby
from typing import Callable, ContextManager

from openai.types.chat import ChatCompletionMessageToolCall

from core.background_task import is_slow_operation, should_run_background, start_background_task
from core.client import ModelClient, model_supports_vision
from core.context import to_llm_messages
from core.context.request_context import RequestContext
from core.context.session import SESSION_MANAGER
from core.context.tool_output import bound_tool_output
from core.extension import (
    AfterLLMContext,
    AfterToolContext,
    BeforeLLMContext,
    BeforeToolContext,
    ToolExecuteContext,
    dispatch,
)
from core.recovery.error_recovery import with_retry_async
from core.runtime_context import ToolContext
from core.shared.diff import DIFF_TOOLS, preview_edit, preview_write
from core.shared.logger import get_logger, preview
from core.streaming import streaming_message
from core.template import (
    BACKGROUND_STARTED_PROMPT,
    INJECTION_MESSAGES_TEMPLATE,
    TOOL_ABORTED_PROMPT,
    USER_INTERRUPT_PROMPT,
)
from core.tools import ImageAttachment, ToolPool, ToolResult

_LOGGER = get_logger(__name__)


def _noop(*_args, **_kwargs) -> None:
    """渲染槽的默认 no-op 实现。"""
    pass


def _null_cm() -> ContextManager:
    """渲染槽的默认空上下文。

    Returns:
        不执行任何操作的上下文管理器。
    """
    return nullcontext()


def _tool_message(tool_call_id: str, content: str) -> dict:
    """tool 角色消息：每个 tool_call_id 必须有且仅有一条结果消息。

    Args:
        tool_call_id: 对应的工具调用 id。
        content: 工具结果正文。

    Returns:
        tool 角色的消息 dict。
    """
    return {"role": "tool", "tool_call_id": tool_call_id, "content": content}


def _call_name(tool_call: dict) -> str:
    """从原始 tool_call 取工具名（不依赖参数 JSON 解析）。

    Args:
        tool_call: 原始工具调用。

    Returns:
        工具名；缺失时为空字符串。
    """
    return (tool_call.get("function") or {}).get("name", "")


def _record_request_context(
    messages: list[dict], tools: list[dict] | None, max_tokens: int,
    client: ModelClient
) -> None:
    """把本次模型请求的上下文写入当前会话的请求上下文记录（ADR-0018，/export 使用）。

    调用点在 ``before_llm`` 扩展之后、调用模型之前：system 提示取扩展改写后的 ``messages[0]``，
    max_tokens 取钳制后实际发送的值。写入失败只记日志，不影响模型调用。

    Args:
        messages: 请求视图消息（``before_llm`` 之后的 messages，首条为 system）。
        tools: 请求携带的工具 schema 列表。
        max_tokens: 本次实际发送的 max_tokens（已按模型输出上限钳制）。
        client: 模型客户端（提供 provider / model / 思考档位）。
    """
    first = messages[0] if messages else {}
    system_prompt = first.get("content") if first.get("role") == "system" else ""
    context = RequestContext(
        system_prompt=system_prompt if isinstance(system_prompt, str) else str(system_prompt or ""),
        tools=list(tools or []),
        provider=client.current_provider or "",
        model=client.current_model or "",
        thinking_level=client.current_thinking_level or "",
        max_tokens=max_tokens,
    )
    try:
        SESSION_MANAGER.save_request_context(context)
    except Exception:  # 记录失败只记日志：不得影响模型调用
        _LOGGER.exception("[Request Context] saving request context failed")


@dataclass(frozen=True)
class StepPolicy:
    """step 的行为差异：扩展四节点 / 后台路由 / diff 预览 / 请求上下文记录。

    use_extensions=False 只跳过外部回调（所有事件），内置观察者与权限门照常。
    defer_tools_on_length：finish_reason == "length" 时先不执行工具，把恢复决定留给外层（主循环的
    扩窗与续写重试必须在工具执行前发生）。
    record_request_context：模型调用前把本次请求的上下文写入当前会话的请求上下文记录（ADR-0018）；
    主循环开启，子代理保持默认关闭（子代理与主代理共用 SESSION_MANAGER，写记录会覆盖主会话）。
    """
    use_extensions: bool = True
    background: bool = False
    diff_preview: bool = False
    defer_tools_on_length: bool = False
    record_request_context: bool = False


@dataclass(frozen=True)
class StepRenderer:
    """step 的渲染槽：默认全 no-op；主循环从 TUI render 组装（候选 5 会把它挪到 interaction port 后面）。"""
    on_text: Callable[[str], None] | None = None
    # 参数依次为 (tool_call_id, tool_name, args) / (tool_call_id, output, is_error, diff)
    on_tool_call: Callable[[str, str, dict], None] = _noop
    on_tool_result: Callable[[str, str, bool, list | None], None] = _noop
    thinking_status: Callable[[], ContextManager] = _null_cm
    working_status: Callable[[], ContextManager] = _null_cm
    scope: Callable[[], ContextManager] = _null_cm


@dataclass
class StepOutcome:
    assistant_message: dict
    followup_messages: list[dict]
    tool_calls: list[dict]
    finish_reason: str
    usage: dict
    aborted: bool = False
    abort_reason: str = ""


async def run_agent_step(
    history: list[dict],
    system_prompt: str,
    *,
    client: ModelClient,
    pool: ToolPool,
    tctx: ToolContext,
    max_tokens: int,
    policy: StepPolicy = StepPolicy(),
    renderer: StepRenderer = StepRenderer(),
) -> StepOutcome:
    """一次模型调用（扩展 → 重试请求 → 流式解析 → 扩展）与其工具派发（扩展（含权限门）→ 执行 → 扩展）。

    ``policy.record_request_context`` 为 True 时（主循环的 ``MAIN_STEP_POLICY``），在 ``before_llm`` 之后、
    调用模型之前把本次请求的上下文写入当前会话的请求上下文记录（ADR-0018）；子代理默认不落记录。

    Args:
        history: 不含 system 的消息历史。
        system_prompt: 本次调用的 system 提示。
        client: 模型客户端。
        pool: 当前工具池。
        tctx: 工具执行上下文（ToolContext：取消信号 / cwd / 视觉能力）。
        max_tokens: 本次调用的 max_tokens。
        policy: step 行为开关。
        renderer: 渲染槽。

    Returns:
        本轮模型输出与工具结果的 StepOutcome。
    """
    tools = pool.schemas()
    vision = model_supports_vision(client)
    messages = [{"role": "system", "content": system_prompt}] + to_llm_messages(history, vision=vision)

    llm_ctx = BeforeLLMContext(messages=messages, tools=tools, max_tokens=max_tokens)
    await dispatch("before_llm", llm_ctx, include_external=policy.use_extensions)
    if llm_ctx.aborted:
        _LOGGER.warning(f"[Extension Abort] before_llm: {preview(llm_ctx.abort_reason)}")
        return StepOutcome(
            assistant_message={},
            followup_messages=[],
            tool_calls=[],
            finish_reason="",
            usage={},
            aborted=True,
            abort_reason=llm_ctx.abort_reason,
        )

    clamped_max_tokens = client.clamp_max_tokens(llm_ctx.max_tokens)
    if policy.record_request_context:  # 请求上下文记录：before_llm 之后、调用模型之前（含扩展改写）
        _record_request_context(llm_ctx.messages, llm_ctx.tools, clamped_max_tokens, client)

    started = time.monotonic()
    with renderer.working_status():
        try:
            stream = await with_retry_async(
                lambda: client.get_model_client()(
                    messages=llm_ctx.messages,
                    tools=llm_ctx.tools,
                    max_tokens=clamped_max_tokens,
                    stream=True,
                ),
                provider=client.current_provider,
            )
        except Exception:
            _LOGGER.exception(
                f"[Model Call] failed provider={client.current_provider} "
                f"model={client.current_model} max_tokens={llm_ctx.max_tokens}"
            )
            raise

    with renderer.thinking_status(), renderer.scope():
        content, reasoning_content, tool_calls, finish_reason, usage = await streaming_message(
            stream, on_text=renderer.on_text
        )

    token_usage = usage or {}
    _LOGGER.info(
        f"[Model Call] finish={finish_reason} prompt={token_usage.get('prompt_tokens')} "
        f"completion={token_usage.get('completion_tokens')} "
        f"reasoning={token_usage.get('reasoning_tokens')} tools={len(tool_calls)} "
        f"chars={len(content)} elapsed={time.monotonic() - started:.1f}s"
    )

    assistant_message = {
        "role": "assistant",
        "content": content,
        "reasoning_content": reasoning_content,
        "usage": usage,
    }

    result_ctx = AfterLLMContext(
        content=content,
        tool_calls=tool_calls or [],
        finish_reason=finish_reason or "",
        usage=usage,
    )
    await dispatch("after_llm", result_ctx, include_external=policy.use_extensions)
    assistant_message["content"] = result_ctx.content
    tool_calls = result_ctx.tool_calls or []
    injected = list(result_ctx.inject_messages)

    if not tool_calls:
        return StepOutcome(
            assistant_message=assistant_message,
            followup_messages=injected,
            tool_calls=[],
            finish_reason=finish_reason or "",
            usage=usage,
        )

    if finish_reason == "length" and policy.defer_tools_on_length:
        _LOGGER.info(f"[Length] deferring {len(tool_calls)} tool call(s) to outer loop")
        return StepOutcome(
            assistant_message=assistant_message,
            followup_messages=injected,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            usage=usage,
        )

    assistant_message["tool_calls"] = tool_calls
    tool_messages, tool_injected = await _run_tools(
        tool_calls,
        pool,
        tctx,
        policy,
        renderer,
        vision,
    )
    return StepOutcome(
        assistant_message=assistant_message,
        followup_messages=injected + tool_messages + tool_injected,
        tool_calls=tool_calls,
        finish_reason=finish_reason or "",
        usage=usage,
    )


@dataclass
class _PreparedCall:
    """一次工具调用的中间态。

    准备阶段定型的调用（中断 / 解析失败 / 被 block / 扩展接管 / 预检失败 / 后台已启动）写好 outcome，只是不再执行；
    执行失败记在 exception：非中断失败直接上抛，中断的 CancelledError 先转成 outcome 占位再进收尾段。
    所有结局都走同一收尾段：after_tool → 渲染 → 回填消息。
    """
    tool_call_id: str
    tool_name: str = ""
    tool_args: dict = field(default_factory=dict)
    outcome: ToolResult | None = None  # 唯一结局载体（含占位结果），统一走收尾段
    diff: list[tuple[str, int, str]] | str = ""
    exception: BaseException | None = None


async def _prepare_tool_call(
    tool_call: dict,
    pool: ToolPool,
    tctx: ToolContext,
    policy: StepPolicy,
    renderer: StepRenderer,
) -> _PreparedCall:
    """准备阶段（串行）：中断检查 → 解析 → before_tool（含权限门）→ 渲染调用 → tool_execute → 后台路由（命中时先预检）。

    立即定型的调用（中断 / 解析失败 / 被 block / 扩展接管 / 预检失败 / 后台已启动）写好 outcome 返回，其余留给执行阶段；
    定型结果与真实执行结果一样走 after_tool 与结果渲染。

    Args:
        tool_call: 单次工具调用。
        pool: 当前工具池。
        tctx: 工具执行上下文（ToolContext：取消信号 / cwd / 视觉能力）。
        policy: step 行为开关。
        renderer: 渲染槽。

    Returns:
        带定型结果或待执行状态的中间态。
    """
    tool_call_id = tool_call.get("id", "")
    item = _PreparedCall(tool_call_id, tool_name=_call_name(tool_call))

    if tctx.interrupted:
        item.outcome = ToolResult.cancelled(USER_INTERRUPT_PROMPT)
        return item

    try:
        call = ChatCompletionMessageToolCall(**tool_call)
        tool_args = json.loads(call.function.arguments or "{}")
    except json.JSONDecodeError as e:
        _LOGGER.warning(
            f"[Tool Parse] {item.tool_name} args parse failed: {e} "
            f"raw={preview(call.function.arguments)}"
        )
        item.outcome = ToolResult.error(f"{type(e).__name__}: {e}")
        return item
    tool_name = call.function.name

    tool_ctx = BeforeToolContext(tool_name=tool_name, args=tool_args, cwd=tctx.cwd)
    await dispatch("before_tool", tool_ctx, include_external=policy.use_extensions)
    tool_args = tool_ctx.args
    call.function.arguments = json.dumps(tool_args, ensure_ascii=False)
    item.tool_args = tool_args
    if tool_ctx.blocked:
        _LOGGER.warning(f"[Tool Blocked] {tool_name} reason={preview(tool_ctx.block_reason)}")
        # 拦截文案由权限门给定（模型可见），不加工具错误前缀：回放时按普通结果卡显示
        item.outcome = ToolResult(content=tool_ctx.block_reason, is_error=True)
        return item

    renderer.on_tool_call(item.tool_call_id, tool_name, tool_args)

    exec_ctx = ToolExecuteContext(tool_name=tool_name, args=tool_args, tctx=tctx)
    with renderer.working_status():
        await dispatch("tool_execute", exec_ctx, include_external=policy.use_extensions)
    if exec_ctx.handled:
        _LOGGER.info(f"[Tool Handled] {tool_name} executed by extension is_error={exec_ctx.is_error}")
        item.outcome = ToolResult(content=exec_ctx.result, is_error=exec_ctx.is_error)
        return item

    if policy.background and should_run_background(tool_name, tool_args):
        _LOGGER.info(
            f"[Background Route] {tool_name} -> background "
            f"(explicit={tool_args.get('should_run_in_background') is True} "
            f"slow={is_slow_operation(tool_name, tool_args)})"
        )
        # 先预检工具名与参数再转后台：否则未知工具 / 参数错误只能作为后台结果异步回报
        invalid = pool.precheck_call(tool_name, tool_args)
        if invalid is not None:
            _LOGGER.warning(f"[Background Route] precheck rejected {tool_name}: {preview(invalid.content)}")
            item.outcome = invalid
            return item
        bg_id = start_background_task(call, pool, tctx)
        item.outcome = ToolResult(content=BACKGROUND_STARTED_PROMPT.format(tool=tool_name, task_id=bg_id))
        return item

    return item


def _preview_diff(item: _PreparedCall) -> list[tuple[str, int, str]] | str:
    """执行前预览 write / edit 将产生的变化行；失败记日志并返回空串。

    Args:
        item: 已准备的工具调用。

    Returns:
        变化行列表或空字符串。
    """
    if item.tool_name not in DIFF_TOOLS:
        return ""
    try:
        if item.tool_name == "write_file":
            return preview_write(item.tool_args["path"], item.tool_args["content"])
        return preview_edit(item.tool_args["path"], item.tool_args["old_text"], item.tool_args["new_text"])
    except Exception:
        _LOGGER.exception(
            f"[Diff] preview failed tool={item.tool_name} "
            f"path={item.tool_args.get('path')}"
        )
        return ""


def _image_followup_message(attachments: list[ImageAttachment], vision: bool) -> dict:
    """把本轮读取的图片汇总成一条 user 注入消息：来源列表与 image part 同序。

    Args:
        attachments: 本轮返回的图片附件。
        vision: 当前模型是否支持图片输入。

    Returns:
        带注入前后缀的 user 消息。
    """
    lines = ["The following images were returned by tools for visual inspection (in order):"]
    lines += [f"{index}. {attachment.source}" for index, attachment in enumerate(attachments, 1)]
    if not vision:
        lines.append("[Images not attached: the current model does not support vision input.]")
    text = INJECTION_MESSAGES_TEMPLATE.format(content="\n".join(lines))
    if not vision:
        return {"role": "user", "content": text}  # 纯文本，仍带注入前后缀
    parts = [{"type": "text", "text": text}]
    parts += [{"type": "image_url", "image_url": {"url": attachment.image_url}}
              for attachment in attachments]
    return {"role": "user", "content": parts}


async def _run_tools(
    tool_calls: list[dict],
    pool: ToolPool,
    tctx: ToolContext,
    policy: StepPolicy,
    renderer: StepRenderer,
    vision: bool,
) -> tuple[list[dict], list[dict]]:
    """按组派发工具：parallel_safe 声明组内用 asyncio.gather，不可并发工具自成一组形成屏障。

    每组三段：准备（串行，含扩展 / 权限 / 后台路由）→ 执行（组内并发）→ 收尾（串行，按原调用
    顺序回填消息、触发 after_tool 与渲染）。所有结局（含中断 / 解析失败 / 拦截 / 后台占位）都走收尾段。

    Args:
        tool_calls: 本轮 assistant 返回的 tool_calls。
        pool: 当前工具池。
        tctx: 工具执行上下文（ToolContext：取消信号 / cwd / 视觉能力）。
        policy: step 行为开关。
        renderer: 渲染槽。
        vision: 当前模型是否支持图片输入。

    Returns:
        (tool 结果消息列表, 额外注入消息列表)。
    """
    results: list[dict] = []
    injected: list[dict] = []
    attachments: list[ImageAttachment] = []
    executed_ids: set[str] = set()
    try:
        for group in group_parallel_tool_calls(tool_calls, pool):
            prepared = [
                await _prepare_tool_call(
                    tool_call,
                    pool,
                    tctx,
                    policy,
                    renderer,
                )
                for tool_call in group
            ]

            runnable = [item for item in prepared if item.outcome is None]
            started_at: dict[int, float] = {}
            if runnable:
                with renderer.working_status():
                    for item in runnable:
                        if policy.diff_preview:
                            item.diff = _preview_diff(item)

                    tasks = []
                    for item in runnable:
                        started_at[id(item)] = time.monotonic()
                        task = asyncio.create_task(pool.execute(item.tool_name, item.tool_args, tctx))
                        if tctx.agent_run:
                            tctx.agent_run.track(task)
                        tasks.append(task)
                    try:
                        outcomes = await asyncio.gather(*tasks, return_exceptions=True)
                    except asyncio.CancelledError:
                        # Esc 同时取消 turn task 与组内 task：按中断占位收尾，不随 CancelledError 丢弃整轮消息
                        if not tctx.interrupted:
                            raise
                        outcomes = [asyncio.CancelledError()] * len(runnable)
                for item, outcome in zip(runnable, outcomes):
                    if isinstance(outcome, BaseException):
                        item.exception = outcome
                    else:
                        item.outcome = outcome

            for item in prepared:
                if item.exception is not None:
                    if (isinstance(item.exception, asyncio.CancelledError)
                        and tctx.interrupted):
                        item.outcome = ToolResult.cancelled(USER_INTERRUPT_PROMPT)
                    else:
                        _LOGGER.error(
                            f"[Tool Error] {item.tool_name} raised",
                            exc_info=item.exception
                        )
                        raise item.exception

                outcome = item.outcome
                output = outcome.content
                is_error = outcome.is_error
                if id(item) in started_at:
                    _LOGGER.info(
                        f"[Tool] {item.tool_name} {'error' if is_error else 'ok'} "
                        f"in {time.monotonic() - started_at[id(item)]:.2f}s out={len(output)}ch"
                    )
                if not is_error and not outcome.is_cancelled:
                    attachments.extend(outcome.images)
                # 失败 / 取消的结果没有落盘：预览 diff 既不渲染也不落 payload
                show_diff = bool(item.diff) and not is_error and not outcome.is_cancelled
                result_ctx = AfterToolContext(
                    tool_name=item.tool_name,
                    args=item.tool_args,
                    result=output,
                    is_error=is_error,
                )
                await dispatch("after_tool", result_ctx, include_external=policy.use_extensions)
                output = result_ctx.result
                injected.extend(result_ctx.inject_messages)

                # 定型：超限截断 + 全文落盘；同一份正文交给渲染与消息，屏幕所见即模型输入
                output = bound_tool_output(item.tool_call_id, item.tool_name, output)

                # 结果按调用 id 交回渲染槽：并进该调用已建好的卡片（含 write / edit 的 diff）
                renderer.on_tool_result(
                    item.tool_call_id, output, is_error,
                    item.diff if show_diff else None
                )

                message = _tool_message(item.tool_call_id, output)
                if show_diff:
                    message["payload"] = item.diff
                results.append(message)
                executed_ids.add(item.tool_call_id)

        if attachments:
            injected.append(_image_followup_message(attachments, vision))

    finally:
        # 未执行的 tool call 补占位：消息历史必须给每个 tool_call_id 一个结果；同一段占位
        # 文案也交给渲染槽，屏上已建好的调用卡才能收到结局（与回放按错误前缀判色的结果一致）
        missing_ids = [tool_call.get("id", "") for tool_call in tool_calls
                       if tool_call.get("id", "") not in executed_ids]
        if missing_ids:
            _LOGGER.warning(f"[Tool Abort] {len(missing_ids)} tool call(s) never executed: {missing_ids}")
        for tool_call in tool_calls:
            tool_call_id = tool_call.get("id", "")
            if tool_call_id not in executed_ids:
                results.append(_tool_message(tool_call_id, TOOL_ABORTED_PROMPT))
                renderer.on_tool_result(tool_call_id, TOOL_ABORTED_PROMPT, True, None)
    return results, injected


def group_parallel_tool_calls(tool_calls: list[dict], pool: ToolPool) -> list[list[dict]]:
    """按工具声明的 parallel_safe 分组。

    连续的并发安全工具合成一组（组内可并发执行），其余工具各自单成一组的屏障，
    组间保持串行。

    Args:
        tool_calls: 本轮 tool_calls。
        pool: 当前工具池。

    Returns:
        保持原调用顺序的调用分组。
    """

    def is_parallel(tool_call: dict) -> bool:
        """该调用是否可与其他调用并发执行。

        Args:
            tool_call: 单次工具调用。

        Returns:
            工具声明 parallel_safe 时为 True。
        """
        return pool.is_parallel_safe(_call_name(tool_call))

    groups: list[list[dict]] = []
    for parallel, chunk in groupby(tool_calls, key=is_parallel):
        chunk = list(chunk)
        if parallel:
            groups.append(chunk)
        else:
            groups.extend([[call] for call in chunk])
    return groups
