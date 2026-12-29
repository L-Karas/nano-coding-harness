"""流式 chunk 累积：主循环与子代理共用同一份增量解析。"""
from typing import Callable

from openai import AsyncStream
from openai.types.chat import ChatCompletionChunk

from core.shared.logger import get_logger

_LOGGER = get_logger(__name__)


def _noop(_chunk: str) -> None:
    """正文回调的缺省实现：不渲染（子代理与无渲染调用方）。"""
    pass


async def streaming_message(
        stream: AsyncStream[ChatCompletionChunk],
        on_text: Callable[[str], None] = _noop
) -> tuple[str, str, list[dict], str, dict]:
    """单遍解析流式响应并累积增量。

    Args:
        stream: OpenAI 兼容的流式响应。
        on_text: 正文增量回调（主循环边收边渲染；子代理不传）。

    Returns:
        (content, reasoning, tool_calls, finish_reason, usage)。
    """
    content = ""
    reasoning = ""
    tool_calls: list[dict] = []
    finish_reason = ""
    usage = {}
    chunks = 0
    try:
        async for chunk in stream:
            chunks += 1
            if chunk.usage:
                # completion_tokens_details 部分 provider 不返回（可能为 None）
                details = chunk.usage.completion_tokens_details
                usage = {
                    "prompt_tokens": chunk.usage.prompt_tokens or 0,
                    "completion_tokens": chunk.usage.completion_tokens or 0,
                    "reasoning_tokens": (details.reasoning_tokens or 0) if details else 0,
                    "total_tokens": chunk.usage.total_tokens or 0,
                }
            if not chunk.choices:
                continue

            choice = chunk.choices[0]
            delta = choice.delta
            if getattr(delta, "reasoning_content", None):
                reasoning += delta.reasoning_content
            if delta.content:
                content += delta.content
                on_text(delta.content)

            for tool_call in delta.tool_calls or ():
                if tool_call.index is None:  # 纯留痕：原有行为（None 会 TypeError）不变，修复见另开单
                    _LOGGER.warning(f"[Stream] tool_call index missing at chunk {chunks}")
                while len(tool_calls) <= tool_call.index:
                    tool_calls.append({
                        "id": "",
                        "type": "function",
                        "function": {"name": "", "arguments": ""}
                    })
                entry = tool_calls[tool_call.index]
                if tool_call.id:
                    entry["id"] = tool_call.id
                if tool_call.function:
                    if tool_call.function.name and not entry["function"]["name"]:
                        entry["function"]["name"] = tool_call.function.name
                    if tool_call.function.arguments:
                        entry["function"]["arguments"] += tool_call.function.arguments

            if choice.finish_reason:
                finish_reason = choice.finish_reason
        if not finish_reason:
            _LOGGER.warning(f"[Stream] ended without finish_reason after {chunks} chunk(s)")
        if not usage:
            _LOGGER.warning("[Stream] provider returned no usage; token accounting stays 0")
    finally:
        try:
            await stream.close()
        except Exception as e:
            _LOGGER.warning(f"[Stream] close failed: {type(e).__name__}: {e}")
            raise

    _LOGGER.info(f"[Stream] done chunks={chunks} finish={finish_reason} content={len(content)}ch "
                 f"reasoning={len(reasoning)}ch tools={len(tool_calls)} usage={'yes' if usage else 'none'}")
    return content, reasoning, tool_calls, finish_reason, usage
