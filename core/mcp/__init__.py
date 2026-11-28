"""MCP：配置里的 server 在独立后台 loop 上建连，工具以 `mcp__server__tool` 重命名并入 ToolPool。

对外只从本包取用；实现按功能分文件：

- `config.py` 配置文件的读取 / 校验 / 三个写入口（配置、启停、删除）
- `transport.py` 配置 dict ⇄ SDK 传输参数；stdio 会话的 stderr 落盘
- `naming.py` `mcp__<server>__<tool>` 命名清洗
- `result_mapping.py` MCP content → `ToolResult`
- `client_manager.py` 连接管理（每 server 一个常驻 task）与工具表
- `runtime.py` 常驻 loop 线程与单例 manager
"""
from .client_manager import McpToolError, get_mcp_server_list
from .config import configure_mcp_server, set_mcp_server_enabled, unconfigure_mcp_server
from .runtime import get_client_manager, peek_client_manager, warmup
from .transport import install_stdio_stderr_log as _install_stdio_stderr_log

_install_stdio_stderr_log()  # 必须早于任何 stdio 建连；不属于包的公开 API

__all__ = [
    "McpToolError",
    "configure_mcp_server",
    "get_client_manager",
    "get_mcp_server_list",
    "peek_client_manager",
    "set_mcp_server_enabled",
    "unconfigure_mcp_server",
    "warmup",
]
