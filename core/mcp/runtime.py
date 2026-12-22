"""MCP 进程级运行时：一个常驻事件循环线程 + 单例 `ClientManager` 的建连与取用。

为什么常驻：每次 `asyncio.run()` 都会在调用结束时关掉 loop，而 stdio / HTTP 传输还开着，
取消永远等不到（子进程还捏着管道）。所以所有 MCP 会话只活在这个 daemon 线程的 loop 上，
别的线程通过 `run_coroutine_threadsafe` 把协程丢进来。

为什么有界等待：建连可能很慢，而调用方每轮都要装配工具池，不能被无限期卡住 —— 首次最多等
`_MANAGER_WAIT_TIMEOUT`，且每个 `_RETRY_INTERVAL` 窗口内至多等一次；仍未就绪时抛
RuntimeError，调用方回退到内置工具，下一轮建连完成再带上 MCP 工具。
"""
import asyncio
import threading
import time
from concurrent.futures import Future
from typing import TYPE_CHECKING

from core.shared.logger import get_logger
from . import config

if TYPE_CHECKING:  # 只为类型标注：client_manager 反过来要用本模块的 get_loop
    from .client_manager import ClientManager

_LOGGER = get_logger(__name__)

_MANAGER_WAIT_TIMEOUT = 5.0
_RETRY_INTERVAL = 30.0

_loop: asyncio.AbstractEventLoop | None = None
_loop_lock = threading.Lock()
_manager_future: Future | None = None
_manager_lock = threading.Lock()
_last_attempt_at = 0.0

# 建连完成后由 MCP loop 线程赋值：UI 取数走它（非阻塞），不参与建连触发
_ready_manager: "ClientManager | None" = None


def get_loop() -> asyncio.AbstractEventLoop:
    """常驻 MCP 事件循环：首次调用时创建线程，之后复用（已关则重建）。

    Returns:
        常驻 MCP 事件循环。
    """
    global _loop
    with _loop_lock:
        if _loop is None or _loop.is_closed():
            if _loop is not None:
                _LOGGER.warning("[MCP Runtime] previous loop was closed, recreating")
            _loop = asyncio.new_event_loop()
            threading.Thread(target=_loop.run_forever, name="mcp-event-loop", daemon=True).start()
            _LOGGER.info("[MCP Runtime] event loop thread started (name=mcp-event-loop)")
        return _loop


def peek_client_manager() -> "ClientManager | None":
    """非阻塞取已就绪的 manager（UI 取数用）；建连未完成/失败时返回 None。

    Returns:
        ClientManager 或 None。
    """
    return _ready_manager


def publish_ready_manager(manager: "ClientManager") -> None:
    """发布建连完成的 manager，供 `peek_client_manager` 与后续轮次取用。

    Args:
        manager: 已建连的 manager。
    """
    global _ready_manager
    _ready_manager = manager
    _LOGGER.info(f"[MCP Runtime] manager published servers={len(manager.session_map)} "
                 f"tools={len(manager.tool_handlers)}")


def reload_live_config_in_background() -> None:
    """配置已落盘：请已建连的 manager 在 MCP loop 上重读；未就绪时 init 会直接读到新文件。"""
    if manager := peek_client_manager():
        get_loop().call_soon_threadsafe(manager.apply_latest_config)


async def aget_client_manager() -> "ClientManager":
    """读取并校验配置，建连，然后发布为单例。

    Returns:
        建连后的 ClientManager。

    Raises:
        ValueError: 配置非法。
        FileNotFoundError: MCP 配置文件不存在。
        Exception: 建连失败；失败时会先关闭已建资源。
    """
    from .client_manager import ClientManager  # 延迟导入：client_manager 在模块级要用 get_loop

    server_configs = config.read_config()
    config.validate_config(server_configs)
    servers_cfg = server_configs.get("mcpServers", {})
    enabled_count = sum(1 for cfg in servers_cfg.values() if config.is_enabled(cfg))
    _LOGGER.info(f"[MCP Init] config loaded servers={len(servers_cfg)} enabled={enabled_count}")
    manager = ClientManager(server_configs)
    try:
        await manager.connect_all()
        # init 期间 _ready_manager 还是 None，落盘通知会被 reload_live_config_in_background
        # 丢掉（peek 为 None 直接 return）；发布前补读一次，保证建连完成即用最新配置
        manager.apply_latest_config()
    except Exception:
        _LOGGER.exception("[MCP Init] connect_all failed, releasing already-built resources")
        await manager.aclose()
        raise
    publish_ready_manager(manager)
    return manager


def _reset_manager_future() -> None:
    """清空单例建连缓存，使下次调用重新尝试。"""
    global _manager_future, _ready_manager
    with _manager_lock:
        _manager_future = None
    _ready_manager = None
    _LOGGER.warning("[MCP Runtime] manager cache cleared, next call will retry init from scratch")


def _ensure_manager_started() -> Future:
    """Start the singleton init coroutine once, on the MCP loop.

    Returns:
        建连任务的 Future。
    """
    global _manager_future
    with _manager_lock:
        if _manager_future is None:
            _manager_future = asyncio.run_coroutine_threadsafe(aget_client_manager(), get_loop())
        return _manager_future


def get_client_manager() -> "ClientManager":
    """Lazily build and cache the singleton ClientManager on the background loop.

    调用方不会被无限期卡住：首次获取最多等 _MANAGER_WAIT_TIMEOUT，且每个
    _RETRY_INTERVAL 窗口内至多等一次；建连仍未完成时抛 RuntimeError（由调用方
    记录日志并回退到内置工具）——工具池每轮都会重组装，下一轮建连完成自然带上 MCP 工具。
    配置变化不再同步等待：交给 MCP loop 后台处理，本轮用当前已连工具。

    Returns:
        已就绪的 ClientManager。

    Raises:
        RuntimeError: 建连仍未完成，调用方应回退到内置工具。
        FileNotFoundError: 首次建连时 MCP 配置文件不存在（异常原样上抛并清空缓存）。
    """
    global _last_attempt_at

    future = _ensure_manager_started()
    with _manager_lock:
        wait = 0.0 if time.monotonic() - _last_attempt_at < _RETRY_INTERVAL else _MANAGER_WAIT_TIMEOUT
    try:
        manager = future.result(wait)
    except TimeoutError:
        # 建连仍在后台进行：保留 pending future；刚等过一轮，窗口内后续轮次不再等
        with _manager_lock:
            _last_attempt_at = time.monotonic()
        _LOGGER.warning(
            f"[MCP Runtime] manager not ready within {wait:.1f}s, falling back to builtin tools "
            f"this round status={peek_client_manager().status if peek_client_manager() else 'init'}")
        raise RuntimeError(
            "MCP manager still connecting, falling back to builtin tools this round"
        ) from None
    except Exception:
        _LOGGER.exception("[MCP Runtime] manager init failed, cache cleared for retry")
        _reset_manager_future()  # 建连失败：清缓存，下次调用重试
        raise

    # 已就绪：配置变化交给 MCP loop 后台处理（立即返回），本轮先用当前已连上的工具
    reload_live_config_in_background()
    return manager


def warmup() -> None:
    """阻塞直到建连完成或失败；由 start_agent_runtime() 在 daemon 线程调用，使首个 agent 轮次通常已就绪。"""
    try:
        _ensure_manager_started().result()
    except Exception:
        _LOGGER.exception("[MCP Runtime] warmup failed")
