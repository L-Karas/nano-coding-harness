"""MCP 工具结果 → `ToolResult`：TextContent 拼正文，每个 ImageContent 单独成一条图片附件。

图文可以共存（服务端常见形态）；未知块类型忽略。失败按 `is_error` 转成错误结果，与内置工具
同一个口径。
"""
import base64
from typing import Any

from mcp_types import ImageContent, TextContent

from core.shared.logger import get_logger, preview
from core.tools import vision
from core.tools.tool_result import ImageAttachment, ToolResult

_LOGGER = get_logger(__name__)


def to_tool_result(result: Any, tool_name: str, tool_args: dict | None) -> ToolResult:
    """把一次 MCP 调用结果归一成 ToolResult。

    图片先校类型（不在支持列表即报错），再校单图 `MAX_IMAGE_BYTES` 上限（与 read_file 同一条
    规则）：超限的等比缩小，缩不下来（解不开 / 动图）则整个调用报错、不返回附件；缩小过的
    图片在正文里单独一行说明。

    Args:
        result: MCP 工具返回结果。
        tool_name: 工具名。
        tool_args: 工具参数，用于图片来源说明。

    Returns:
        归一后的 ToolResult。
    """
    blocks = getattr(result, "content", None) or []
    text = "\n".join(block.text for block in blocks if isinstance(block, TextContent))
    unsupported = [
        block for block in blocks
        if not isinstance(block, (TextContent, ImageContent))
    ]
    if unsupported:
        _LOGGER.warning(
            f"[MCP Result] tool={tool_name} dropped {len(unsupported)} unsupported content block(s) "
            f"types={sorted({type(block).__name__ for block in unsupported})}")
    if getattr(result, "is_error", False):
        _LOGGER.info(f"[MCP Result] tool={tool_name} is_error=true -> error result "
                     f"text={preview(text)}")
        return ToolResult.error(text or f"{tool_name} failed")

    source = _image_source(tool_name, tool_args)
    images: list[ImageAttachment] = []
    downscaled = 0
    for index, block in enumerate((b for b in blocks if isinstance(b, ImageContent)), 1):
        mime = vision.declared_image_mime(block.mime_type)
        if mime is None:
            _LOGGER.warning(f"[MCP Result] tool={tool_name} unsupported image "
                            f"mime_type={block.mime_type!r} (image {index}) -> whole call is error")
            return vision.unsupported_type_result(f"{source} (image {index})", block.mime_type)
        try:
            data = base64.b64decode(block.data)
        except Exception:
            _LOGGER.exception(
                f"[MCP Result] tool={tool_name} image {index} base64 decode failed")
            raise
        fitted = vision.fit_image(mime, data)
        if fitted is None:
            _LOGGER.warning(f"[MCP Result] tool={tool_name} image {index} too large "
                            f"({len(data)} bytes), whole call is error")
            return vision.too_large_result(f"{source} (image {index})", len(data))
        mime, data, original_size = fitted
        if original_size is not None:
            downscaled += 1
        images.append(
            ImageAttachment(source=source, mime=mime, image_url=vision.data_url(mime, data)))

    if images and not text:
        count = f"{len(images)} image" + ("s" if len(images) > 1 else "")
        text = f"Image returned by {tool_name} ({count})."
    if downscaled:
        text = "\n".join(part for part in (text, vision.downscaled_note(downscaled)) if part)
    return ToolResult(content=text, images=tuple(images))


def _image_source(tool_name: str, tool_args: dict | None) -> str:
    """图片注入消息里列出的来源：工具名，有参数时带参数。

    Args:
        tool_name: 工具名。
        tool_args: 工具参数。

    Returns:
        来源描述字符串。
    """
    return f"{tool_name}({tool_args})" if tool_args else tool_name
