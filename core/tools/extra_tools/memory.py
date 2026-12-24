from typing import Literal

from pydantic import Field

from core.context import memory
from core.context.memory import MemoryScope
from core.runtime_context import ToolContext
from core.tools.tool_base import BaseTool


class SaveMemory(BaseTool):
    """Save a memory for future sessions."""
    title: str = Field(description="Short name, e.g. prefer tabs")
    content: str = Field(description="Full text of the memory.")
    mem_type: Literal["user", "feedback", "project", "reference"] = Field(
        description="Kind of memory: `user` for preferences, `feedback` for corrections, "
                    "`project` for conventions or decisions, `reference` for external resources")
    scope: MemoryScope = Field(
        default="local",
        description="`local` (default) restricts the memory to the current working directory; "
                    "`global` shares it across all working directories, for facts that apply "
                    "to any project")

    agent_type: set = {"main"}
    parallel_safe: bool = True

    def run(self, tctx: ToolContext | None = None) -> tuple[str, str]:
        """保存一条长期记忆。

        Args:
            tctx: 运行时上下文；本工具未使用。

        Returns:
            (创建结果提示, 新记忆 id)。
        """
        return memory.run_save_memory(self.title, self.content, self.mem_type, scope=self.scope)
