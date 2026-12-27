from typing import Optional

from pydantic import Field

from core.context import memory
from core.context.memory import MemoryScope, MemoryType
from core.runtime_context import ToolContext
from core.tools.tool_base import BaseTool


class SaveMemory(BaseTool):
    """Save durable knowledge to persistent memory. The Memories table in every future session's
    system prompt shows it (first 200 characters of content), so keep entries compact and
    high-signal.

    WHEN: only facts that stay true across sessions regardless of task — who the user is
    (preferences, style rules, corrections), stable environment facts, standing project
    conventions or decisions, and external references.

    SKIP: task progress, work logs, to-do state, uncommitted-change notes, commit hashes,
    code-review records, and anything else recoverable from the repository or session history
    (git log and session history already hold those).

    To revise an existing memory, call `update_memory` with its ID instead of saving a
    near-duplicate."""
    title: str = Field(description="Short name (max 100 chars), e.g. `prefer tabs`.")
    content: str = Field(description="Full text of the memory (max 2000 chars); lead with the key fact — "
                                      "only the first 200 characters are shown in the system prompt. "
                                      "Self-contained and concise, no session-specific context.")
    mem_type: MemoryType = Field(
        description="Kind of memory: `user` for preferences and other facts about the user, "
                    "`feedback` for corrections to your behavior, `project` for conventions or "
                    "decisions, `reference` for external resources")
    scope: MemoryScope = Field(
        default="local",
        description="`local` (default) restricts the memory to the current working directory; "
                    "`global` shares it across all working directories — use `global` for `user` / "
                    "`feedback` entries")

    agent_type: set = {"main"}
    parallel_safe: bool = True

    def run(self, tctx: ToolContext | None = None) -> str:
        """保存一条长期记忆。

        Args:
            tctx: 运行时上下文；本工具未使用。

        Returns:
            创建成功提示（含记忆 id 与 scope）。
        """
        return memory.run_save_memory(self.title, self.content, self.mem_type, scope=self.scope)


class UpdateMemory(BaseTool):
    """Revise an existing memory by ID: pass only the fields that change, the rest keep their
    current value.

    Use it when a standing preference, convention or reference needs correcting or expanding
    instead of saving a near-duplicate. Do NOT use it for task progress or work logs, and do not
    try to move a memory between scopes (delete it and save again with the other scope)."""
    id: str = Field(description="ID of the memory to update, as shown in the Memories table.")
    title: Optional[str] = Field(default=None, description="New title; omit to keep the current one.")
    content: Optional[str] = Field(default=None, description="New content; omit to keep the current one.")
    mem_type: Optional[MemoryType] = Field(default=None, description="New memory type; omit to keep the current one.")

    agent_type: set = {"main"}

    def run(self, tctx: ToolContext | None = None) -> str:
        """按 id 修改既有记忆。

        Args:
            tctx: 运行时上下文；本工具未使用。

        Returns:
            更新成功提示（含记忆 id 与 scope）。
        """
        return memory.run_update_memory(self.id, title=self.title, content=self.content,
                                        mem_type=self.mem_type)


class DeleteMemory(BaseTool):
    """Delete an existing memory by ID.

    Use it when a memory is stale, wrong or superseded and the knowledge no longer holds. Do NOT
    delete entries that still capture a standing user preference or project convention."""
    id: str = Field(description="ID of the memory to delete.")

    agent_type: set = {"main"}

    def run(self, tctx: ToolContext | None = None) -> str:
        """按 id 删除既有记忆。

        Args:
            tctx: 运行时上下文；本工具未使用。

        Returns:
            删除成功提示。
        """
        return memory.run_delete_memory(self.id)


class LoadMemory(BaseTool):
    """Read the full content of one memory by ID.

    Use it when the memory's row in the Memories table ends with `…` (a truncated preview) and
    you need the complete text or exact wording. Do NOT call it for rows that are already shown
    in full, nor to list memories (the table already lists them all)."""
    id: str = Field(description="ID of the memory to read.")

    agent_type: set = {"main"}
    parallel_safe: bool = True

    def run(self, tctx: ToolContext | None = None) -> str:
        """按 id 读取单条记忆的完整内容。

        Args:
            tctx: 运行时上下文；本工具未使用。

        Returns:
            元信息行 + 标题 + 完整正文。
        """
        return memory.run_load_memory(self.id)
