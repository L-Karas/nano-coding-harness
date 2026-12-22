"""工具输出定型：超限截断 + 全文落盘，返回模型最终看到的正文。

两条消费路径共用同一份实现：

- step 收尾段（`core/agent_step.py`）：渲染与写消息之前定型，屏幕所见即模型输入；
- 上下文预算管线（`prepare_messages`）：只兜底旧会话 / 中途退出留下的未定型工具消息。
"""

from __future__ import annotations

import uuid

from core.config import PATHS
from core.context.truncate import truncate_tool_output
from core.shared.logger import get_logger
from core.template import (
    PERSIST_TOOL_MESSAGE_PREFIX,
    PERSIST_TOOL_MESSAGE_SUFFIX,
    PERSIST_TOOL_MESSAGE_TEMPLATE,
)

_LOGGER = get_logger(__name__)

READ_FILE_TOOL_NAME = "read_file"


def is_persisted_output(content: str) -> bool:
    """判断工具输出是否已被 <persisted-output> 包裹。

    Args:
        content: 工具消息正文。

    Returns:
        是否为已落盘的包裹文本。
    """
    return content.startswith(PERSIST_TOOL_MESSAGE_PREFIX) and content.endswith(PERSIST_TOOL_MESSAGE_SUFFIX)


def persist_tool_output(tool_call_id: str, full_output: str, preview: str) -> str:
    """全文落盘并返回内联替换文本（保存路径 + 预览）；已是 persisted 包裹时原样返回。

    preview 由调用方传入（调用方已按上限截断），保证内联正文有界。

    Args:
        tool_call_id: 对应的工具调用 id；为空时生成随机文件名。
        full_output: 工具输出全文。
        preview: 内联展示的截断预览。

    Returns:
        可直接作为工具消息正文的 persisted 包裹文本。
    """
    if is_persisted_output(full_output):
        return full_output

    path = PATHS.TOOL_RESULTS_DIR / (f"{tool_call_id}.text" if tool_call_id else f"call-{uuid.uuid4().hex[:8]}.text")
    if not path.exists():
        path.write_text(full_output, encoding="utf-8")
        _LOGGER.info(f"[Tool Output] persisted {len(full_output)} char(s) to {path} "
                     f"(call_id={tool_call_id or 'random'})")

    return PERSIST_TOOL_MESSAGE_TEMPLATE.format(path=path, preview=preview)


def bound_tool_output(tool_call_id: str, tool_name: str, content: str) -> str:
    """把工具输出压到内联预算内，返回可直接写入消息的正文。

    - 已是 `<persisted-output>` 包裹的正文原样返回（幂等，不二次包裹）；
    - read_file 的输出已在工具侧截断并自带 offset 续读提示，不落盘、不二次截断；
    - 其余工具超限时全文落盘，正文替换为 `<persisted-output>` 包裹（截断预览 + 保存路径）。

    Args:
        tool_call_id: 对应的工具调用 id。
        tool_name: 工具名。
        content: 工具输出原文。

    Returns:
        模型最终看到的工具消息正文；未超限时原样返回。
    """
    if is_persisted_output(content):
        return content
    if tool_name == READ_FILE_TOOL_NAME:
        return content
    truncated_output, was_truncated = truncate_tool_output(content)
    if not was_truncated:
        return content
    return persist_tool_output(tool_call_id, content, preview=truncated_output)
