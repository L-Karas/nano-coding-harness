"""上下文压缩：两层预算管线。

- 第一层（`truncate_large_tool_outputs`）：工具输出超限时截断 + 全文落盘。正常路径已在 step
  收尾段定型（`core.context.tool_output`），这里只兜底旧会话 / 中途退出留下的未定型消息；
- 第二层（`compact_history`）：历史估算 token 超过有效阈值时按 turn 切分，其余交给模型摘要；
  手动 `/compact`（`auto_compact=False`）跳过阈值判断，直接做全量摘要。
"""
import inspect
from collections.abc import Callable
from functools import wraps
from typing import Any

from core.client import (
    ModelClient,
    model_supports_vision,
    shared_model_client,
)
from core.config import CONFIGMANAGER
from core.context import to_llm_messages
from core.context.message import Message, message_get, message_set
from core.context.tool_output import bound_tool_output
from core.context.token import estimate_size
from core.shared.logger import get_logger
from core.template import SUMMARY_PROMPT_TEMPLATE

_LOGGER = get_logger(__name__)


def log_compact_step(func: Callable) -> Callable:
    """给压缩步骤加开始/结束日志（同步/异步函数通用）。

    Args:
        func: 被包装的同步或异步函数。

    Returns:
        包装后的函数。
    """
    if inspect.iscoroutinefunction(func):
        @wraps(func)
        async def async_wrapper(*args, **kwargs):
            """异步函数的日志包装。"""
            _LOGGER.debug(f"[Compact] {func.__name__} start (messages={len(args[0]) if args else 'n/a'})")
            try:
                result = await func(*args, **kwargs)
            except Exception:
                _LOGGER.exception(f"[Compact] {func.__name__} failed")
                raise
            _LOGGER.debug(f"[Compact] {func.__name__} done")
            return result

        return async_wrapper

    @wraps(func)
    def sync_wrapper(*args, **kwargs):
        """同步函数的日志包装。"""
        _LOGGER.debug(f"[Compact] {func.__name__} start")
        try:
            result = func(*args, **kwargs)
        except Exception:
            _LOGGER.exception(f"[Compact] {func.__name__} failed")
            raise
        _LOGGER.debug(f"[Compact] {func.__name__} done")
        return result

    return sync_wrapper


def _tool_names_by_call_id(messages: list) -> dict[str, str]:
    """assistant.tool_calls → {tool_call_id: 工具名}；工具结果消息本身不带工具名字段。

    Args:
        messages: 会话消息列表。

    Returns:
        tool_call_id 到工具名的映射。
    """
    names: dict[str, str] = {}
    for message in messages:
        for tool_call in message_get(message, "tool_calls") or []:
            call_id = tool_call.get("id", "")
            name = (tool_call.get("function") or {}).get("name", "")
            if call_id:
                names[call_id] = name
    return names


def truncate_large_tool_outputs(messages: list) -> list:
    """按 read 的行数 / 字节上限定型所有工具消息（原地修改并返回）。

    正常路径上工具结果已在 step 收尾段定型（`core.context.tool_output.bound_tool_output`）；
    这里只兜底旧会话 / 中途退出留下的未定型消息，已定型的消息原样跳过。

    - read_file 输出已在工具侧截断并自带 offset 续读提示，不落盘、不二次截断；
    - 其余工具超限时全文落盘，正文回填 <persisted-output>（截断预览 + 保存路径），
      需要全文时可用 read_file <saved-path> offset=N 续读。

    Args:
        messages: 会话消息列表。

    Returns:
        同一消息列表（原地修改后）。
    """
    tool_names = _tool_names_by_call_id(messages)
    for message in messages:
        if message_get(message, "role", "") != "tool":
            continue
        tool_call_id = message_get(message, "tool_call_id", "")
        content = message_get(message, "content", "")
        bounded_output = bound_tool_output(tool_call_id, tool_names.get(tool_call_id, ""), content)
        if bounded_output != content:
            _LOGGER.info(f"[Compact] bounded stale tool output: tool={tool_names.get(tool_call_id, '')} "
                         f"call_id={tool_call_id} {len(content)} -> {len(bounded_output)} chars")
            message_set(message, "content", bounded_output)

    return messages


def find_index_to_split(messages: list, reserve_tokens: int) -> int:
    """找出压缩时保留尾部消息的切分下标。

    优先按 turn（user 消息分界）切，保留从该 user 开始的后缀且不超过 reserve_tokens；
    单个 turn 就超预算时退化为按 assistant 消息切，并保证 tool_calls 与对应 tool 结果
    不被拆开。

    Args:
        messages: 会话消息列表。
        reserve_tokens: 尾部保留的 token 预算。

    Returns:
        切分下标：messages[:index] 待总结，messages[index:] 保留；无法切分时返回
        len(messages)。
    """
    # 1. 优先按 turn（user 消息分界）切：从最早的 user 开始，保留部分不超过 reserve_tokens
    # 2. 单个 turn 就超预算时，退化为按 assistant 消息切：尽量多地保留 assistant - tool 组
    #    （tool_calls 与其对应的 tool 结果不得被拆开）
    # reserve_tokens 由调用方按当前模型封顶（见 ModelClient.compact_reserve_tokens）。
    n = len(messages)
    # suffix_tokens[i] = messages[i:] 的 token 总数；user_index 按出现顺序记录 user 消息下标
    suffix_tokens = [0] * n
    user_index = []
    total = 0
    for i in range(n - 1, -1, -1):
        total += estimate_size(messages[i:i + 1])
        suffix_tokens[i] = total
        if message_get(messages[i], "role") == "user":
            user_index.append(i)
    user_index.reverse()

    for index in user_index:
        if suffix_tokens[index] <= reserve_tokens:
            return index

    # 任意单个 turn 均大于 reserve_tokens：从最后一个 turn 开始找可切分的 assistant 下标
    if not user_index:
        _LOGGER.warning(f"[Compact] no turn boundary within reserve={reserve_tokens}; "
                        f"falling back to assistant split")
    end = user_index[-1] if user_index else 0
    while end < n:
        if suffix_tokens[end] <= reserve_tokens and message_get(messages[end], "role") == "assistant":
            return end
        end += 1

    # 没有满足需求的划分索引，返回 n，不进行划分
    _LOGGER.warning(f"[Compact] no split index found (reserve={reserve_tokens}, messages={n}); "
                    f"all messages will be summarized")
    return n


@log_compact_step
async def summarize_history(messages: list, ctx: Any = None,
                            client: ModelClient | None = None) -> str:
    """总结历史消息。

    调用方显式传入本次对话实际使用的 client（主代理或子代理），保证摘要模型与
    对话模型一致、缓存命中；省略时用主 client。

    Args:
        messages: 待总结的消息列表。
        ctx: 回合上下文，用于中断检查；手动 /compact 时为 None。
        client: 对话实际使用的模型客户端；None 时用主 client。

    Returns:
        模型生成的摘要文本。
    """
    summary_text = ""
    if client is None:
        client = shared_model_client()
    vision = model_supports_vision(client)
    request_messages = to_llm_messages(messages, vision=vision) + [
        {
            "role": "user",
            "content": SUMMARY_PROMPT_TEMPLATE,
        }
    ]
    summary_max_tokens = client.clamp_max_tokens(CONFIGMANAGER.config.summary_max_tokens)
    _LOGGER.info(f"[Compact] summarizing {len(messages)} message(s) with "
                 f"{getattr(client, 'current_provider', '?')}/{getattr(client, 'current_model', '?')} "
                 f"max_tokens={summary_max_tokens}")
    stream = await client.get_model_client()(
        messages=request_messages,
        max_tokens=summary_max_tokens,
        stream=True
    )
    try:
        async for chunk in stream:
            if ctx is not None:  # 手动 /compact 不带回合上下文：无中断检查
                ctx.raise_if_cancelled()
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            if choice.delta.content:
                summary_text += choice.delta.content
    finally:
        await stream.close()

    return summary_text


@log_compact_step
async def compact_history(
    messages: list,
    ctx: Any = None,
    auto_compact: bool = True,
    client: ModelClient | None = None,
) -> tuple[list, bool]:
    """压缩历史消息；阈值/保留预算按传入 client 的模型窗口解析，阈值封顶到窗口 80%。

    auto_compact=False（手动 /compact）跳过 token 阈值判断，直接压缩；未选择模型
    （无可用上下文窗口）仍然无法压缩。

    Args:
        messages: 待压缩的消息列表。
        ctx: 回合上下文，用于中断检查；手动 /compact 时为 None。
        auto_compact: True 先判断阈值并按 turn 切分；False 跳过阈值判断、总结全部消息。
        client: 对话实际使用的模型客户端；None 时用主 client。

    Returns:
        (messages, compacted)：空列表入参返回新的 []（compacted=False）；未触发压缩
        （低于阈值 / 无可用上下文窗口）时返回原 list 且 compacted=False；触发时返回
        新 list 且 compacted=True。
    """
    if not messages:
        return [], False
    if client is None:
        client = shared_model_client()
    # 未选择模型 / 上下文未知 → 无法压缩，原样返回
    threshold = client.compact_trigger_tokens()
    if threshold <= 0:
        _LOGGER.warning(f"[Compact] skipped: no usable context window for current model "
                        f"(threshold={threshold})")
        return messages, False
    # 自动压缩只在历史超过阈值时触发；手动 /compact（auto_compact=False）跳过阈值判断
    if auto_compact and estimate_size(messages) < threshold:
        return messages, False

    if auto_compact:
        split_index = find_index_to_split(messages, client.compact_reserve_tokens())
        to_summarize, tail = messages[:split_index], messages[split_index:]
    else:
        to_summarize, tail = messages, []
    tokens = estimate_size(messages)
    _LOGGER.info(f"[Compact] triggered: tokens={tokens} threshold={threshold} auto={auto_compact} "
                 f"summarize={len(to_summarize)} keep_tail={len(tail)}")
    summary = await summarize_history(to_summarize, ctx, client)
    compacted_messages = [
                             Message(role="user", content=f"<compacted_messages>\n{summary}\n</compacted_messages>")
                         ] + tail
    if not summary:
        _LOGGER.error("[Compact] summary is empty; history is being replaced by an empty <compacted_messages> block")
    _LOGGER.info(f"[Compact] done: {len(messages)} -> {len(compacted_messages)} message(s), "
                 f"summary={len(summary)} chars")
    return compacted_messages, True


async def prepare_messages(messages: list, ctx: Any = None,
                           client: ModelClient | None = None) -> list:
    """每轮 LLM 调用前的统一上下文预算管线。

    压缩总结与预算按传入 client 的模型解析：主代理传主 client，子代理传它自己的 client
    （动态模型下两者可能不同）。auto_compact 关闭时只裁剪工具结果，不做模型总结。

    Args:
        messages: 会话消息列表（原地处理）。
        ctx: 回合上下文，用于中断检查。
        client: 对话实际使用的模型客户端；None 时用主 client。

    Returns:
        处理后的消息列表。
    """
    truncate_large_tool_outputs(messages)
    if CONFIGMANAGER.config.auto_compact:
        messages[:], compacted = await compact_history(messages, ctx, client=client)
        if compacted:
            _LOGGER.info(f"[Compact] prepare_messages compacted history -> {len(messages)} message(s)")

    return messages
