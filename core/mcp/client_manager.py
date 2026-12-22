"""MCP 连接管理：每个 server 一个常驻 task 独占它的 connect / disconnect，并把已连工具的
OpenAI schema 与 handler 合成一张表供 `ToolPool` 装配。

anyio 的 cancel scope 要求进入与退出在同一 task，所以配置变更 / 启用 / 禁用 / 删除都只把指令
排进该 server 的队列，由常驻 task 自己断旧连新（或退出），调用方不等待建连。
"""
import asyncio
import time
from concurrent.futures import Future
from contextlib import AsyncExitStack

from mcp import ClientSession, ClientSessionGroup

from core.runtime_context import AgentRunContext
from core.shared.logger import get_logger, preview
from core.tools.tool_result import ToolResult
from . import config, naming, result_mapping, runtime, transport

_LOGGER = get_logger(__name__)

# 有界等待：一次调用最多阻塞这么久；服务端自报超时也走这条上限
_TOOL_CALL_TIMEOUT = 60.0

# 放进 server 指令队列、让常驻 task 断连退出的哨兵（见 _manage_server）
_STOP = object()


class McpToolError(RuntimeError):
    """MCP 工具调用失败：已带上工具名与原因的可读信息，原始异常保留在 __cause__。"""


def _mcp_error(tool_name: str, exc: Exception) -> McpToolError:
    """把调用失败格式化成一条能直接进 [Tool Error] 的信息。

    Args:
        tool_name: 工具名。
        exc: 原始异常。

    Returns:
        带工具名与原因的 McpToolError。
    """
    if isinstance(exc, TimeoutError):
        detail = f"timed out after {_TOOL_CALL_TIMEOUT:g}s"
    else:
        detail = f"failed: {exc}" if str(exc) else f"failed: {type(exc).__name__}"
    return McpToolError(f"MCP tool '{tool_name}' {detail}")


class ClientManager:
    """一个 MCP 后台 loop 上的会话集合。

    每个 server 有一个常驻 task（_manage_server）独占它的 connect / disconnect。
    """

    def __init__(self, server_configs: dict) -> None:
        """初始化会话集合与派生数据缓存。

        Args:
            server_configs: 已校验的完整 MCP 配置对象（含 mcpServers 键）。
        """
        self.server_configs = server_configs
        self.exit_stack = AsyncExitStack()
        self.session_group: ClientSessionGroup | None = None
        # config_server_name -> session
        self.session_map: dict[str, ClientSession] = {}
        # config_server_name -> connecting / connected / failed；禁用或无 task 时不在此表
        # （/mcp 的 disabled 状态由 get_mcp_server_list 按配置推导）
        self.status: dict[str, str] = {}
        # config_server_name -> [{tool_name, tool_description}]（/mcp 展示用）
        self.tools_by_server: dict[str, list[dict]] = {}
        self.tool_handlers: dict = {}
        self.async_tool_handlers: dict = {}
        self._tools: list[dict] = []
        # 每个 server 的指令队列与常驻 task（key = 配置里的 server 名）
        self._server_commands: dict[str, asyncio.Queue] = {}
        self._server_tasks: dict[str, asyncio.Task] = {}

    def _submit(self, tool_name: str, tool_args: dict | None) -> Future:
        """调度回拥有 MCP 会话的后台 loop 上执行（本 loop 只 await 结果，取消也能传出）。

        Args:
            tool_name: 全局工具名。
            tool_args: 工具参数。

        Returns:
            后台 loop 上的 Future。
        """
        return asyncio.run_coroutine_threadsafe(
            self.session_group.call_tool(tool_name, tool_args), runtime.get_loop()
        )

    def tool_call(self, tool_name: str, tool_args: dict | None = None) -> ToolResult:
        """同步入口：调用失败抛异常，工具自报 is_error 转成错误结果；两者最终都由 ToolPool 编码。

        Args:
            tool_name: 全局工具名。
            tool_args: 工具参数。

        Returns:
            工具结果。

        Raises:
            ValueError: 工具不存在。
            McpToolError: 调用超时或失败。
        """
        if tool_name not in self.tool_handlers:
            raise ValueError(f"Tool '{tool_name}' not found")
        future = self._submit(tool_name, tool_args)
        try:
            raw = future.result(_TOOL_CALL_TIMEOUT)
            return result_mapping.to_tool_result(raw, tool_name, tool_args)
        except TimeoutError as e:
            future.cancel()  # 超时后底层调用仍在 MCP loop 上运行，取消掉再抛
            _LOGGER.warning(
                f"[MCP Timeout] tool={tool_name} exceeded {_TOOL_CALL_TIMEOUT:g}s, "
                f"cancel requested (server may still be running)")
            raise _mcp_error(tool_name, e) from e
        except Exception as e:
            _LOGGER.warning(f"[MCP Call] failed tool={tool_name} err={type(e).__name__}: {e}")
            raise _mcp_error(tool_name, e) from e

    async def tool_call_async(
        self,
        tool_name: str,
        ctx: AgentRunContext | None = None,
        tool_args: dict | None = None,
    ) -> ToolResult:
        """异步入口：同 `tool_call`；超时 / 取消 / 服务端异常都向上抛，不在这一层转成文本。

        Args:
            tool_name: 全局工具名。
            ctx: 回合上下文；用于取消检查。
            tool_args: 工具参数。

        Returns:
            工具结果。

        Raises:
            ValueError: 工具不存在。
            McpToolError: 调用超时或失败。
        """
        if tool_name not in self.tool_handlers:
            raise ValueError(f"Tool '{tool_name}' not found")

        if ctx:
            ctx.raise_if_cancelled()

        start = time.monotonic()
        call = asyncio.wrap_future(self._submit(tool_name, tool_args))
        try:
            raw = await asyncio.wait_for(call, _TOOL_CALL_TIMEOUT)
            # 图片解码 / 重编码是 CPU 活，别占住事件循环
            result = await asyncio.to_thread(
                result_mapping.to_tool_result, raw, tool_name, tool_args
            )
        except Exception as e:  # CancelledError / AgentInterrupted 是 BaseException，照旧向上抛
            _LOGGER.warning(f"[MCP Call] failed tool={tool_name} err={type(e).__name__}: {e}")
            raise _mcp_error(tool_name, e) from e
        _LOGGER.info(
            f"[MCP Call] ok tool={tool_name} elapsed={time.monotonic() - start:.2f}s "
            f"images={len(result.images)} content={preview(result.content)}")
        return result

    def list_tools(self) -> list[dict]:
        """MCP tools in the OpenAI function schema：当前连接的工具快照（只读）。

        Returns:
            OpenAI function schema 列表。
        """
        return self._tools

    def _refresh_tools(self) -> None:
        """按当前已连会话重建全部派生数据：handler、OpenAI schema、/mcp 快照。

        都是整表替换引用：别的线程读到的是完整旧表或完整新表，不会与后台的连接变化并发迭代。
        """
        handlers, async_handlers, schema, tools_by_server = {}, {}, [], {}
        for server_name, session in self.session_map.items():
            prefix = naming.tool_name_prefix(session.server_info.name)
            rows = []
            for tool_name, tool in self.session_group.tools.items():
                if not tool_name.startswith(prefix):
                    continue
                rows.append(
                    {
                        "tool_name": tool_name[len(prefix):],
                        "tool_description": tool.description
                    }
                )
                schema.append(
                    {
                        "type": "function",
                        "function": {
                            "name": tool_name,
                            "description": tool.description,
                            "parameters": tool.input_schema,
                        },
                    }
                )
                if tool_name in handlers:
                    _LOGGER.warning(
                        f"[MCP Tools] duplicate global tool name {tool_name}, "
                        f"previous handler overwritten")
                handlers[tool_name] = lambda *, _name=tool_name, **kwargs: self.tool_call(_name, kwargs)
                async_handlers[tool_name] = (
                    lambda *, _name=tool_name, ctx=None, **kwargs: self.tool_call_async(_name, ctx, kwargs))
            tools_by_server[server_name] = rows
        self.tool_handlers, self.async_tool_handlers = handlers, async_handlers
        self._tools, self.tools_by_server = schema, tools_by_server
        _LOGGER.info(f"[MCP Tools] refreshed servers={len(self.session_map)} tools={len(handlers)} "
                     f"per_server={ {name: len(rows) for name, rows in tools_by_server.items()} }")

    def _register_session(self, server_name: str, session: ClientSession) -> None:
        """连接成功后登记会话：状态转 connected，工具表立刻带上它的工具。

        Args:
            server_name: 配置里的 server 名。
            session: 已建立的 MCP 会话。
        """
        self.status[server_name] = "connected"
        self.session_map[server_name] = session
        self._refresh_tools()
        _LOGGER.info(
            f"[MCP Connect] server={server_name} connected "
            f"tools={len(self.tools_by_server.get(server_name, []))}")

    async def _close_session(self, server_name: str) -> None:
        """断开并注销该 server 的会话（本来没有会话则为空操作）；随后移除它的工具。

        Args:
            server_name: 配置里的 server 名。
        """
        session = self.session_map.pop(server_name, None)
        if session is None:
            return
        try:
            await self.session_group.disconnect_from_server(session)
            _LOGGER.info(f"[MCP Disconnect] server={server_name} closed")
        except Exception:
            _LOGGER.exception(f"[MCP Disconnect] server={server_name} close failed")
        self._refresh_tools()

    async def _manage_server(
        self,
        server_name: str,
        server_config: dict,
        commands: asyncio.Queue,
        ready: asyncio.Event,
    ) -> None:
        """该 server 的常驻 task：它的 connect / disconnect 只在本 task 内执行。

        ready 在首个连接结果（成功或失败）落地后置位，供 connect_all 判断"首次尝试已结束"。

        Args:
            server_name: 配置里的 server 名。
            server_config: 该 server 的配置。
            commands: 接收重连 / 停止指令的队列。
            ready: 首个连接结果落地时置位的事件。
        """
        task = asyncio.current_task()  # 记下自己：finally 可能在 loop 外（解释器收尾）执行
        task._log_destroy_pending = False  # 进程级常驻 task：随进程回收，不要「destroyed but pending」告警
        try:
            while True:
                self.status[server_name] = "connecting"
                try:
                    session = await self.session_group.connect_to_server(
                        transport.build_server_params(server_name, server_config)
                    )
                except Exception:
                    self.status[server_name] = "failed"
                    _LOGGER.exception(
                        f"[MCP Connect] server={server_name} connect failed "
                        f"transport={transport.get_transport_type(server_config)}")
                else:
                    self._register_session(server_name, session)
                ready.set()
                server_config = await commands.get()
                _LOGGER.info(f"[MCP Reconnect] server={server_name} command received, "
                             f"closing old session then reconnecting")
                await self._close_session(server_name)  # 收到新配置 / 停止：先断旧
                # 等旧连接断开期间可能又排入新的禁用 / 启用 / 改配置（例如禁用后立刻
                # 启用）。只保留最新一条，避免为同一个 server 起第二个并发连接。
                dropped = 0
                while not commands.empty():
                    server_config = commands.get_nowait()
                    dropped += 1
                if dropped:
                    _LOGGER.warning(
                        f"[MCP Reconnect] server={server_name} dropped {dropped} superseded "
                        f"command(s), keeping latest")
                if server_config is _STOP:
                    return
        finally:
            ready.set()  # 首个连接结果落地前就退出，也不能让 init 一直等
            if self._server_tasks.get(server_name) is task:
                self._server_tasks.pop(server_name, None)  # 已被新 task 顶替时不删掉它的槽位
            if self._server_commands.get(server_name) is commands:
                self._server_commands.pop(server_name, None)

    def _start_server_task(self, server_name: str, server_config: dict) -> asyncio.Event:
        """为 server 建专属指令队列并启动常驻 task（只在 MCP loop 上调用）。

        队列随创建一起传入 task；task 退出时按 identity 只清理自己的队列 / 槽位，
        不会碰到后来接替它的 task。

        Args:
            server_name: 配置里的 server 名。
            server_config: 该 server 的配置。

        Returns:
            首个连接结果落地时置位的事件。
        """
        commands: asyncio.Queue = asyncio.Queue()
        ready = asyncio.Event()
        self._server_commands[server_name] = commands
        self.status[server_name] = "connecting"
        _LOGGER.info(f"[MCP Connect] server={server_name} task started "
                     f"transport={transport.get_transport_type(server_config)}")
        self._server_tasks[server_name] = asyncio.create_task(
            self._manage_server(
                server_name,
                server_config,
                commands,
                ready,
            )
        )
        return ready

    async def connect_all(self) -> None:
        """创建会话组，并为每个启用的 server 启动常驻连接 task；首连全部落地后返回。"""
        self.session_group = await self.exit_stack.enter_async_context(
            ClientSessionGroup(component_name_hook=naming.component_name)
        )

        # 每个启用的 server 一个常驻 task，首连彼此并发；禁用项不建连，等重新启用时再由
        # apply_config 启动。
        ready_events = []
        disabled_names = sorted(name for name, cfg in self.server_configs["mcpServers"].items()
                                if not config.is_enabled(cfg))
        for server_name, server_config in self.server_configs["mcpServers"].items():
            if not config.is_enabled(server_config):
                continue
            ready_events.append(self._start_server_task(server_name, server_config))
        _LOGGER.info(f"[MCP Init] connecting {len(ready_events)} of "
                     f"{len(self.server_configs['mcpServers'])} server(s), "
                     f"disabled skipped: {disabled_names}")
        await asyncio.gather(*(event.wait() for event in ready_events))

    def apply_latest_config(self) -> None:
        """读盘 + 校验 + 同步配置；只在 MCP loop 上调用（无 await，天然串行）。"""
        if self.session_group is None:  # 尚未建连完成 / 已关闭：init 或下次调用会兜底
            return
        try:
            configs = config.read_config()
            config.validate_config(configs)
        except Exception as e:
            _LOGGER.warning(f"[MCP] config reload skipped, keeping current servers: {e!r}")
            return
        self._apply_config(configs)

    def _apply_config(self, new_server_configs: dict) -> None:
        """对比新旧配置，把新增 / 改配置 / 启用 / 禁用 / 删除交给各 server 的常驻 task。

        禁用项保留在 server_configs 里，但不持有 task / 连接；重新启用时再启动。
        已有常驻 task 时只排队，不新建第二个 task：同一 server 的并发连接会互相覆盖
        session_map 与共享工具表。

        Args:
            new_server_configs: 新读取的完整 MCP 配置对象（含 mcpServers 键）。
        """
        old_configs = self.server_configs.get("mcpServers", {})
        new_configs = new_server_configs.get("mcpServers", {})
        if old_configs == new_configs:
            return
        old_names = set(old_configs)
        new_names = set(new_configs)

        for server_name in new_names - old_names:
            if not config.is_enabled(new_configs[server_name]):
                continue
            _LOGGER.info(
                f"[MCP Config] connect server={server_name} "
                f"transport={transport.get_transport_type(new_configs[server_name])} enabled=True")
            self._start_or_queue(server_name, new_configs[server_name])

        for server_name in old_names & new_names:
            old_cfg, new_cfg = old_configs[server_name], new_configs[server_name]
            if old_cfg == new_cfg:
                continue
            old_enabled, new_enabled = config.is_enabled(old_cfg), config.is_enabled(new_cfg)
            if old_enabled and not new_enabled:
                _LOGGER.info(
                    f"[MCP Config] disable server={server_name} "
                    f"transport={transport.get_transport_type(new_cfg)} enabled=False")
                self._send(server_name, _STOP)
                self.status.pop(server_name, None)
            elif new_enabled and not old_enabled:
                _LOGGER.info(
                    f"[MCP Config] enable server={server_name} "
                    f"transport={transport.get_transport_type(new_cfg)} enabled=True")
                self._start_or_queue(server_name, new_cfg)
            elif old_enabled and new_enabled:
                _LOGGER.info(
                    f"[MCP Config] update server={server_name} "
                    f"transport={transport.get_transport_type(new_cfg)} enabled=True")
                self._start_or_queue(server_name, new_cfg)
            else:
                self.status.pop(server_name, None)  # 两边都禁用：只更新配置

        for server_name in old_names - new_names:
            _LOGGER.info(f"[MCP Config] disconnect server={server_name} (removed from config)")
            self._send(server_name, _STOP)
            self.status.pop(server_name, None)
        self.server_configs = new_server_configs

    def _send(self, server_name: str, command: object) -> None:
        """把指令排进该 server 的常驻 task；没有 task 时丢弃（禁用 / 删除无需启动）。

        Args:
            server_name: 配置里的 server 名。
            command: 新配置或 _STOP 哨兵。
        """
        if commands := self._server_commands.get(server_name):
            commands.put_nowait(command)
        else:
            _LOGGER.warning(
                f"[MCP Config] command dropped, no live task for server={server_name}")

    def _start_or_queue(self, server_name: str, server_config: dict) -> None:
        """有常驻 task 就排队（由它串行重启），否则新建一个。

        禁用后立刻启用时旧 task 可能仍在 connect / 退出；排队到同一队列可避免同一
        server 出现两个并发连接（会互相覆盖 session_map 与共享工具表）。

        Args:
            server_name: 配置里的 server 名。
            server_config: 该 server 的新配置。
        """
        if commands := self._server_commands.get(server_name):
            self.status[server_name] = "connecting"  # 排队即置状态，UI 不显示旧连接的 connected
            commands.put_nowait(server_config)
        else:
            self._start_server_task(server_name, server_config)

    async def aclose(self) -> None:
        """停止全部 server task 并释放会话组。"""
        for commands in self._server_commands.values():
            while not commands.empty():  # 关停优先于已排队的重连配置
                commands.get_nowait()
            commands.put_nowait(_STOP)
        if self._server_tasks:
            await asyncio.gather(*self._server_tasks.values(), return_exceptions=True)

        self.session_map = {}
        self.status = {}
        self.tools_by_server = {}
        self.tool_handlers = {}
        self.async_tool_handlers = {}
        self._tools = []
        self._server_commands = {}
        self._server_tasks = {}

        await self.exit_stack.aclose()
        self.session_group = None


def get_mcp_server_list() -> dict[str, dict]:
    """MCP server snapshot for the /mcp UI (non-blocking).

    Returns:
        dict: {server_name: {"status": "connecting|connected|failed|disabled", "tools": [
              {"tool_name": "...", "tool_description": "..."}]}}

    行以配置文件为准（增删立即反映）；disabled 由配置里的 enabled=false 判定，其余
    status / tools 来自后台 loop 维护的快照。
    """
    manager = runtime.peek_client_manager()
    if manager is None:
        raise RuntimeError("MCP still connecting")
    servers = {}
    for server_name, server_config in config.read_config().get("mcpServers", {}).items():
        if isinstance(server_config, dict) and not config.is_enabled(server_config):
            servers[server_name] = {"status": "disabled", "tools": []}
        else:
            servers[server_name] = {
                "status": manager.status.get(server_name, "connecting"),
                "tools": manager.tools_by_server.get(server_name, []),
            }
    return servers
