"""MCP 工具命名：全局工具名 = `mcp__<server>__<tool>`。

server 名与工具名里允许空格、点、冒号等字符，但 OpenAI function schema 的 name 只接受
字母、数字、下划线与连字符；统一清洗成下划线，同时保证不与内置工具重名。
"""
import re
from typing import Any

_DISALLOWED_CHARS = re.compile(r"[^a-zA-Z0-9_-]")


def sanitize_name(name: str) -> str:
    """把 MCP 名称中的非法字符替换为下划线。

    Args:
        name: 原始名称。

    Returns:
        只含字母、数字、下划线与连字符的名称。
    """
    return _DISALLOWED_CHARS.sub("_", name)


def tool_name_prefix(server_name: str) -> str:
    """mcp__<server>__ 前缀：清洗非法字符，避免 MCP 工具与内置工具重名。

    Args:
        server_name: 配置里的 server 名。

    Returns:
        工具名前缀。
    """
    return f"mcp__{sanitize_name(server_name)}__"


def component_name(tool_name: str, server: Any) -> str:
    """ClientSessionGroup 的工具命名钩子。

    Args:
        tool_name: 服务端原始工具名。
        server: 服务端信息对象。

    Returns:
        带 mcp__<server>__ 前缀的全局工具名。
    """
    return tool_name_prefix(server.name) + sanitize_name(tool_name)
