"""
Prompt Assemble
"""
import os
import platform
import re
from functools import cache
from pathlib import Path
from typing import Literal

from core.config import WORKDIR
from core.context.memory import MEMORY_MANAGER
from core.shared.logger import get_logger
from core.skill import load_skills
from core.template import SYSTEM_PROMPT_TEMPLATE
from core.template.prompt_template import SUB_AGENT_PROMPT_TEMPLATE

_LOGGER = get_logger(__name__)

# 内容里的反斜杠会反吃掉竖线转义（"\|" 被解析成 "反斜杠 + 列分隔符"）；
# 匹配竖线前的连续反斜杠并翻倍，保证竖线始终处于被转义状态。
_PIPE_IN_CELL_RE = re.compile(r"(\\*)[|]")


# 记忆表注入预算：每行正文只注入前这么多字符（完整正文经 load_memory 工具按 id 读取）。
MEMORY_TABLE_PREVIEW_CHARS = 200


def _escape_table_cell(value: object) -> str:
    """转义 Markdown 表格单元格：竖线拆列、换行断行，都会破坏表格结构。

    Args:
        value: 单元格原始值。

    Returns:
        可安全嵌入表格的字符串。
    """
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    text = _PIPE_IN_CELL_RE.sub(lambda match: match.group(1) * 2 + r"\|", text)
    return text.replace("\n", "<br>")


def _row(*cells: object) -> str:
    """转义各单元格并拼成表格行（列数与表头对齐由调用方负责）。

    Args:
        cells: 该行的各列值。

    Returns:
        Markdown 表格行。
    """
    return "|" + "|".join(_escape_table_cell(cell) for cell in cells) + "|"


def build_tools_table(tools: list[dict] | None = None) -> str:
    """构建系统提示中的工具表格。

    Args:
        tools: OpenAI function schema 列表；为空时返回 "(none)"。

    Returns:
        Markdown 表格文本。
    """
    if not tools:
        return "(none)"
    sections = ["|Tool|Description|", "|---|---|"]
    for tool in tools:
        function = tool['function']
        sections.append(_row(f"`{function['name']}`", function['description']))

    return "\n".join(sections)


def _preview(text: str, limit: int) -> str:
    """截取记忆正文预览：统一换行后超过 limit 字符的部分以省略号收尾。

    Args:
        text: 原始正文。
        limit: 最大字符数（含省略号）。

    Returns:
        长度不超过 limit 的预览文本。
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if len(text) <= limit:
        return text
    return text[:limit - 1].rstrip() + "…"


def _is_main_workdir(work_directory: Path | None) -> bool:
    """判断给定工作目录是否即主代理的 WORKDIR（归一大小写与分隔符，兼容 Windows）。

    Args:
        work_directory: 待比较的目录；None 表示 WORKDIR 本身。

    Returns:
        是否与 WORKDIR 指向同一目录。
    """
    target = WORKDIR if work_directory is None else Path(work_directory)
    return os.path.normcase(str(target.resolve())) == os.path.normcase(str(WORKDIR.resolve()))


def build_memories_table(agent_type: Literal["main", "sub-agent"] = "main",
                         work_directory: Path | None = None) -> str:
    """构建系统提示中的记忆表格。

    正文只注入前 `MEMORY_TABLE_PREVIEW_CHARS` 个字符（完整正文经 `load_memory` 工具按 id
    读取）。主代理注入全部记忆；非主代理（子代理）只在其工作目录与主 `WORKDIR` 不同时丢弃
    local 记忆——local 记忆目录始终按主 `WORKDIR` 派生（ADR-0015），别的目录的子代理用不上。

    Args:
        agent_type: 代理类型；非 ``main`` 时按工作目录过滤 local 记忆。
        work_directory: 该代理的工作目录；None 表示 WORKDIR。

    Returns:
        Markdown 表格文本；无记忆时返回 "(none)"。
    """
    memories = MEMORY_MANAGER.load_memories()
    if agent_type != "main" and not _is_main_workdir(work_directory):
        memories = [memory for memory in memories if memory.scope == "global"]
    if not memories:
        return "(none)"
    sections = ["|ID|Memory title|Memory content|Memory type|Scope|Updated|",
                "|---|---|---|---|---|---|"]
    for memory in memories:
        sections.append(_row(memory.id, memory.title,
                             _preview(memory.content, MEMORY_TABLE_PREVIEW_CHARS),
                             memory.mem_type, memory.scope, memory.updated_at))

    return "\n".join(sections)


def build_skills_table() -> str:
    """构建系统提示中的技能表格。

    Returns:
        Markdown 表格文本；无技能时返回 "(none)"。
    """
    skills = load_skills()
    if not skills:
        return "(none)"
    sections = ["|Skill name|Skill description|Location|", "|---|---|---|"]
    for skill in skills.values():
        sections.append(_row(f"`{skill.name}`", skill.description, f"`{skill.location}`"))

    return "\n".join(sections)


@cache
def build_guidelines() -> str:
    """shell / 平台指南：运行期不变量，进程内只构建一次。

    Returns:
        以换行连接的指南条目。
    """
    # 函数级导入打破循环：core.tools 包初始化会经 subagent → core.sub_agent 回头导入本模块
    from core.tools.shell import find_shell, shell_kind

    sections = ["- Be concise in your responses", "- Show file paths clearly when working with files"]

    # shell_kind 为 None 时 terminal 走系统默认 shell（cmd/sh），不声称具体方言
    kind = shell_kind(find_shell())
    if kind == "bash":
        sections.append("- The `terminal` tool executes commands with bash: use bash syntax")
    elif kind == "pwsh":
        sections.append("- The `terminal` tool executes commands with PowerShell 7 `pwsh`: use PowerShell syntax")
    elif kind == "powershell":
        sections.append("- The `terminal` tool executes commands with Windows PowerShell: use PowerShell syntax")

    # 文件工具走 Python，不认 terminal 的 shell 方言路径，提示统一使用平台原生路径格式
    sections.append("- Use the platform-native path format for `read_file` / `write_file` / `edit_file`")
    sections.append(f"- Current platform: `{platform.platform(terse=True)}`")

    return "\n".join(sections)


def build_system_prompt(
        agent_type: Literal["main", "sub-agent"] = "main",
        tools: list[dict] | None = None,
        work_directory: Path | None = None
) -> str:
    """按代理类型组装系统提示。

    Args:
        agent_type: ``main`` 使用主代理模板；``sub-agent`` 使用子代理模板。
        tools: 工具 schema 列表，用于生成工具表格。
        work_directory: 工作目录；省略时使用全局 WORKDIR。

    Returns:
        组装完成的系统提示文本。
    """
    tools = tools or []
    tools_table = build_tools_table(tools)
    memories_table = build_memories_table(agent_type, work_directory)
    skills_table = build_skills_table()
    guidelines = build_guidelines()
    _LOGGER.debug(f"[Prompt] build system prompt: agent_type={agent_type} tools={len(tools)} "
                  f"memories={len(MEMORY_MANAGER.memories)} skills={len(load_skills() or {})}")

    if agent_type == "main":
        return SYSTEM_PROMPT_TEMPLATE.format(
            tool_list=tools_table,
            memory_list=memories_table,
            skill_list=skills_table,
            guidelines=guidelines,
            working_directory=work_directory or WORKDIR
        )
    else:
        return SUB_AGENT_PROMPT_TEMPLATE.format(
            tool_list=tools_table,
            memory_list=memories_table,
            guidelines=guidelines,
            working_directory=work_directory or WORKDIR
        )
