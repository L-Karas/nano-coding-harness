"""MCP 传输层：配置 dict ⇄ SDK 传输参数，以及 stdio 会话的 stderr 落盘。

为什么自带 stdio 客户端：mcp 的 `errlog` 默认值是 import 时绑定的 `sys.stderr`，而 Textual
运行期把 `sys.stderr` 换成 `fileno() == -1` 的捕获对象 —— 建子进程直接
`OSError(9, 'Bad file descriptor')`（Windows 的 get_osfhandle 与 POSIX 的 open_process
同样中招），所有 stdio server 都连不上（HTTP 传输不受影响）。
"""
import os
from contextlib import asynccontextmanager
from typing import Any

import mcp
from mcp import StdioServerParameters
from mcp.client import stdio as _mcp_stdio
from mcp.client.session_group import SseServerParameters, StreamableHttpParameters

from core.config import PATHS
from core.shared.logger import get_logger

_LOGGER = get_logger(__name__)

# 每种传输的配置键：(必填键, 可选项)；可选项原样透传给底层传输参数类
TRANSPORT_CONFIG_KEYS = {
    "stdio": ({"command"}, {"args", "env", "cwd"}),
    "sse": ({"type", "url"}, {"headers", "timeout"}),
    "streamable_http": ({"type", "url"}, {"headers", "timeout"}),
}


def get_transport_type(config: object) -> str | None:
    """stdio 由 command 判定，其余按 type；未知/非法类型返回 None。

    Args:
        config: 单个 server 配置。

    Returns:
        传输类型；非法时返回 None。
    """
    if not isinstance(config, dict):
        return None
    transport_type = "stdio" if config.get("command") else config.get("type")
    return (
        transport_type
        if isinstance(transport_type, str) and transport_type in TRANSPORT_CONFIG_KEYS
        else None
    )


def build_server_params(server_name: str, config: dict) -> Any:
    """按单个 mcpServers 配置构造传输参数。

    Args:
        server_name: 配置里的 server 名。
        config: 该 server 的配置。

    Returns:
        stdio / sse / streamable_http 传输参数对象。

    Raises:
        ValueError: 传输类型或必填字段非法。
    """
    if not isinstance(config, dict):
        raise ValueError(f"MCP server '{server_name}' config type invalid: {type(config)}")
    transport_type = get_transport_type(config)
    if transport_type is None:
        raise ValueError(f"MCP server '{server_name}' type invalid: {config.get('type')!r}")
    # 可选键仅在配置里实际存在时透传：pydantic 的 float 字段不接受显式 None
    _, optional = TRANSPORT_CONFIG_KEYS[transport_type]
    extra = {key: config[key] for key in optional if key in config}
    if transport_type == "stdio":
        return StdioServerParameters(command=config["command"], **extra)
    cls = SseServerParameters if transport_type == "sse" else StreamableHttpParameters
    return cls(url=config["url"], **extra)


@asynccontextmanager
async def _stdio_client(server: StdioServerParameters):
    """stdio 会话的 stderr 显式落盘（原因见模块说明）。

    Args:
        server: stdio 传输参数。

    Yields:
        已建立的 stdio 读写流。
    """
    try:
        PATHS.LOG_DIR.mkdir(parents=True, exist_ok=True)
        errlog = open(PATHS.LOG_DIR / "mcp-stderr.log", "a", encoding="utf-8", errors="replace")
    except OSError as e:  # 落盘失败不能拖累建连：宁丢服务端 stderr，也要连得上
        _LOGGER.warning(
            f"[MCP Transport] stderr log unavailable ({e!r}), falling back to devnull; "
            f"all stdio server stderr will be discarded")
        errlog = open(os.devnull, "w", encoding="utf-8")
    with errlog:
        async with _mcp_stdio.stdio_client(server, errlog=errlog) as streams:
            yield streams


def install_stdio_stderr_log() -> None:
    """把 `mcp.stdio_client` 换成上面的 stdio 客户端；由 `core.mcp` 在 import 时调用。

    ClientSessionGroup 建 stdio 会话时按运行期属性查 `mcp.stdio_client`，所以补丁必须在
    任何 stdio 建连之前装好，而不是在函数定义时就顺手改（那样读代码看不到这层副作用）。
    """
    mcp.stdio_client = _stdio_client
    _LOGGER.info(f"[MCP Transport] stdio stderr log installed: "
                 f"errlog={PATHS.LOG_DIR / 'mcp-stderr.log'}")
