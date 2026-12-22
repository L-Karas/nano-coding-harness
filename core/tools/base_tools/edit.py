import aiofiles
from pydantic import Field

from core.runtime_context import ToolContext
from core.shared.diff import resolve_path
from core.shared.file_io import atomic_write, match_eol, normalize_newlines
from core.shared.logger import get_logger, preview
from core.tools.tool_base import BaseTool

_LOGGER = get_logger(__name__)

DESCRIPTION = (
    "Replace one exact, unique occurrence of old_text with new_text in an existing text file. "
    "old_text must match exactly (including whitespace / indentation) and must occur only once; "
    "include enough surrounding context to make it unique. An empty new_text deletes the match."
)


class EditFile(BaseTool):
    __doc__ = DESCRIPTION

    path: str = Field(description="Path to the file to edit.")
    old_text: str = Field(description="Exact non-empty text to replace; it must occur exactly once.")
    new_text: str = Field(description="Replacement text; an empty string deletes old_text.")

    agent_type: set = {"main", "sub-agent"}

    # 不覆写 run：BaseTool.run 即 asyncio.run(arun)，同步与异步入口只有一套语义。

    async def arun(self, tctx: ToolContext | None = None) -> str:
        """把文件中唯一匹配的 old_text 替换为 new_text。

        Args:
            tctx: 运行时上下文；提供工作目录与取消检查。

        Returns:
            编辑结果文本；内容无变化时返回 "No changes to ..."。

        Raises:
            ValueError: old_text 为空、未找到或出现多次。
            IsADirectoryError: 目标路径是目录。
            FileNotFoundError: 目标文件不存在。
            OSError: 写入 / 替换失败。
        """
        path = resolve_path(self.path, tctx.cwd if tctx else None)
        if path.is_dir():
            raise IsADirectoryError(f"is a directory: {self.path}")
        if not self.old_text:
            raise ValueError("old_text must not be empty")
        if tctx:
            tctx.raise_if_cancelled()

        try:
            async with aiofiles.open(path, mode="r", encoding="utf-8", newline="") as f:
                original = await f.read()
        except FileNotFoundError:
            raise FileNotFoundError(f"file not found: {self.path}") from None

        # read_file 把 CRLF 归一成 \n，这里匹配前同样归一，写回时再还原原文件的换行风格。
        text = normalize_newlines(original)
        old = normalize_newlines(self.old_text)
        new = normalize_newlines(self.new_text)

        first = text.find(old)
        if first < 0:
            _LOGGER.warning(f"[Edit] old_text not found: {path} ({len(old)} chars, {preview(old)})")
            raise ValueError(
                f"old_text not found in {self.path}; "
                "old_text must match all characters exactly, including whitespace."
            )
        second = text.find(old, first + 1)  # +1 而非 +len：重叠匹配同样算多义
        if second >= 0:
            first_line = text.count("\n", 0, first) + 1
            second_line = text.count("\n", 0, second) + 1
            _LOGGER.warning(f"[Edit] ambiguous old_text rejected: {path} "
                            f"lines {first_line},{second_line} ({preview(old)})")
            raise ValueError(
                f"old_text occurs multiple times in {self.path} "
                f"(lines {first_line}, {second_line}); include more surrounding context to make it unique"
            )

        updated = text[:first] + new + text[first + len(old):]
        if updated == text:
            return f"No changes to {self.path}."

        # 按多数行选择整文件 EOL：纯 LF / 纯 CRLF 原样保留，混合换行统一为多数风格。
        body = match_eol(updated, original)
        await atomic_write(path, body, tctx)
        _LOGGER.info(f"[Edit] {path}: replaced {len(old)} chars at line "
                     f"{text.count(chr(10), 0, first) + 1} "
                     f"(eol={'crlf' if chr(13) in body else 'lf'})")
        return f"Edited {self.path}."
