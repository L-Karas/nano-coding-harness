from pathlib import Path

import aiofiles
from pydantic import Field

from core.runtime_context import ToolContext
from core.shared.diff import resolve_path
from core.shared.file_io import atomic_write, match_eol, normalize_newlines
from core.shared.logger import get_logger
from core.tools.tool_base import BaseTool

_LOGGER = get_logger(__name__)

DESCRIPTION = (
    "Write a whole text file, creating parent directories as needed. `content` replaces the file entirely, "
    "so use `edit_file` for a small change to an existing file. Content is UTF-8; `\\r\\n` is normalized to "
    "the target's line-ending style (an existing file keeps its own style, a new file gets LF) and the "
    "existing file's permissions are preserved."
)


class WriteFile(BaseTool):
    __doc__ = DESCRIPTION
    path: str = Field(description="File path; relative paths resolve against the working directory.")
    content: str = Field(description="Complete file content (UTF-8); it replaces the file.")

    agent_type: set = {"main", "sub-agent"}

    # 不覆写 run：BaseTool.run 即 asyncio.run(arun)，同步与异步入口只有一套语义。

    async def arun(self, tctx: ToolContext | None = None) -> str:
        """写入完整文件内容，按需创建父目录。

        Args:
            tctx: 运行时上下文；提供工作目录与取消检查。

        Returns:
            写入结果文本；内容无变化时返回 "No changes to ..."。

        Raises:
            IsADirectoryError: 目标路径是目录。
            OSError: 写入 / 替换失败。
        """
        path = resolve_path(self.path, tctx.cwd if tctx else None)
        if path.is_dir():
            raise IsADirectoryError(f"is a directory: {self.path}")
        if tctx:
            tctx.raise_if_cancelled()

        # 先归一再比较：read_file 给出的也是归一后的内容，否则每个 CRLF 文件都会被重写一遍。
        text = normalize_newlines(self.content)
        old = await _read_existing(path)
        if old is not None and normalize_newlines(old) == text:
            return f"No changes to {self.path}."

        body = match_eol(text, old)
        path.parent.mkdir(parents=True, exist_ok=True)
        await atomic_write(path, body, tctx)
        _LOGGER.info(f"[Write] wrote {len(body.encode('utf-8'))} bytes to {path} (created={old is None})")
        return f"Wrote {len(body.encode('utf-8'))} bytes to {self.path}."


async def _read_existing(path: Path) -> str | None:
    """原样读取已存在的文件（保留 \\r\\n，用于判断无变化与沿用换行风格）；读不到就按新文件处理。

    Args:
        path: 目标文件路径。

    Returns:
        文件原文；不存在或不可读时返回 None。
    """
    try:
        async with aiofiles.open(path, mode="r", encoding="utf-8", newline="") as f:
            return await f.read()
    except (OSError, UnicodeDecodeError) as e:  # 不存在 / 是目录 / 不可读 / 非 UTF-8
        if not isinstance(e, FileNotFoundError):  # 不存在是常态（新建文件），只有读不了才值得留痕
            _LOGGER.warning(f"[Write] existing file unreadable, treated as new: {path} ({type(e).__name__})")
        return None
