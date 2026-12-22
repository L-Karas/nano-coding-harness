import time
from typing import Any, Callable, Literal, Mapping

from core.runtime_context import ToolContext
from core.shared.logger import get_logger, preview
from core.tools.base_tools import *  # noqa: F401  # 导入内置工具类以注册 BaseTool 子类
from core.tools.extra_tools import *  # noqa: F401  # 导入扩展工具类以注册 BaseTool 子类
from core.tools.tool_base import BaseTool
from core.tools.tool_result import ToolResult
from core.tools.utils import _camel_to_snake
from core.tools.web_search import *  # noqa: F401  # 导入 web 工具类以注册 BaseTool 子类

_LOGGER = get_logger(__name__)
_TOOLS: dict[str, type[BaseTool]] = {}


def _validate_tool_class(cls: type[BaseTool]) -> None:
    """工具至少覆写 run / arun 之一；两个都靠基类缺省会在运行期互相递归。"""
    if cls.run is BaseTool.run and cls.arun is BaseTool.arun:
        raise RuntimeError(f"Tool {cls.__name__} implements neither run() nor arun()")


def _register_tools() -> None:
    """Index every BaseTool subclass by snake_case tool name (read_file) — the name callers pass in."""
    for cls in BaseTool.__subclasses__():
        _validate_tool_class(cls)
        name = _camel_to_snake(cls.__name__)
        if name in _TOOLS:
            raise RuntimeError(f"Duplicate tool name '{name}': {cls.__name__} vs {_TOOLS[name].__name__}")
        _TOOLS[name] = cls


_register_tools()


class _McpEntry:
    """MCP 工具的 pool 条目：schema + 同步 / 异步实现，由装配处适配。"""

    parallel_safe = False

    def __init__(
        self,
        schema: dict,
        sync_handler: Callable[..., Any],
        async_handler: Callable[..., Any],
    ) -> None:
        """记录 MCP 工具的 schema 与两种执行入口。

        Args:
            schema: OpenAI function schema。
            sync_handler: 同步执行函数。
            async_handler: 异步执行函数。
        """
        self.schema = schema
        self._sync_handler = sync_handler
        self._async_handler = async_handler

    def execute_sync(self, args: dict, tctx: ToolContext | None) -> str | ToolResult:
        """调用 MCP 工具的同步实现。

        Args:
            args: 工具参数。
            tctx: 运行时上下文；本入口未使用。

        Returns:
            工具结果。
        """
        return self._sync_handler(**args)

    async def execute_async(self, args: dict, tctx: ToolContext | None) -> str | ToolResult:
        """调用 MCP 工具的异步实现。

        Args:
            args: 工具参数。
            tctx: 运行时上下文；提供 agent run。

        Returns:
            工具结果。
        """
        return await self._async_handler(ctx=tctx.agent_run if tctx else None, **args)


class ToolPool:
    """装配好的一组 Tool：取 schema 与执行调用的唯一入口。"""

    def __init__(self, entries: Mapping[str, type[BaseTool] | _McpEntry]) -> None:
        """用工具名到实现的映射初始化 pool。

        Args:
            entries: 工具名与内置 / MCP 实现的映射。
        """
        self._entries: dict[str, type[BaseTool] | _McpEntry] = dict(entries)

    def __len__(self) -> int:
        """返回 pool 中的工具数量。

        Returns:
            工具数量。
        """
        return len(self._entries)

    def schemas(self) -> list[dict[str, Any]]:
        """返回全部工具的 OpenAI function schema。

        Returns:
            schema 列表。
        """
        return [entry.to_openai_tool() if isinstance(entry, type) else entry.schema
                for entry in self._entries.values()]

    def has(self, name: str) -> bool:
        """判断工具是否存在。

        Args:
            name: 工具名。

        Returns:
            存在时为 True。
        """
        return name in self._entries

    def has_native_async(self, name: str) -> bool:
        """该工具是否有原生异步实现（缺省 arun 仍是同步实现，不应挂到事件循环上跑）。

        Args:
            name: 工具名。

        Returns:
            有原生异步实现时为 True；未知工具返回 False。
        """
        entry = self._entries.get(name)
        if entry is None:
            return False
        if not isinstance(entry, type):
            return True
        return entry.arun is not BaseTool.arun

    def is_parallel_safe(self, name: str) -> bool:
        """该工具是否声明可与同轮兄弟调用并发执行；未声明或未知工具一律 False。

        Args:
            name: 工具名。

        Returns:
            可并发执行时为 True。
        """
        entry = self._entries.get(name)
        if entry is None:
            return False
        if not isinstance(entry, type):
            return entry.parallel_safe
        return bool(entry.model_fields["parallel_safe"].get_default())

    def _get_tool(self, name: str, args: dict) -> BaseTool | _McpEntry | ToolResult:
        """取得本次调用要执行的工具；未知工具或参数非法时返回错误结果。

        Args:
            name: 工具名。
            args: 工具参数。

        Returns:
            内置工具实例、MCP 条目，或错误结果。
        """
        entry = self._entries.get(name)
        if entry is None:
            _LOGGER.warning(f"[ToolPool] unknown tool: {name} (available={len(self._entries)})")
            return ToolResult.unknown(name)
        if not isinstance(entry, type):
            return entry
        try:
            return entry.model_validate(args)
        except Exception as e:
            _LOGGER.warning(f"[ToolPool] args rejected for {name}: {type(e).__name__}: {preview(args)}")
            return ToolResult.error(str(e))

    def precheck_call(self, name: str, args: dict) -> ToolResult | None:
        """准备阶段预检：未知工具或内置工具参数非法时返回错误结果。

        与执行入口共用 `_get_tool`，错误值与实际执行完全同源；预检只判定错误，
        后台执行时仍会重新校验并实例化。MCP 工具无法本地校验，返回 None 交给执行端。

        Args:
            name: 工具名。
            args: 工具参数。

        Returns:
            未发现错误时为 None；未知工具或参数非法时为错误结果。
        """
        tool = self._get_tool(name, args)
        return tool if isinstance(tool, ToolResult) else None

    async def execute(
        self,
        name: str,
        args: dict,
        tctx: ToolContext | None = None,
    ) -> ToolResult:
        """异步执行工具并把异常统一转成错误结果。

        Args:
            name: 工具名。
            args: 工具参数。
            tctx: 运行时上下文。

        Returns:
            工具结果；未知工具、参数非法或执行异常时返回错误结果。
        """
        tool = self._get_tool(name, args)
        if isinstance(tool, ToolResult):
            return tool
        started = time.monotonic()
        try:
            # 两类工具（内置 / MCP）统一入口日志；参数走 preview——read / write 的 args 含整篇文件内容
            _LOGGER.info(f"[ToolPool] executing {name} args={preview(args)}")
            if isinstance(tool, BaseTool):
                content = await tool.arun(tctx)
            else:
                content = await tool.execute_async(args, tctx)
            if isinstance(content, ToolResult):
                _LOGGER.info(f"[ToolPool] {name} -> {'error' if content.is_error else 'ok'}, "
                             f"out={len(content.content)} chars, {time.monotonic() - started:.2f}s")
                return content
            _LOGGER.info(f"[ToolPool] {name} -> ok, out={len(str(content))} chars, "
                         f"{time.monotonic() - started:.2f}s")
            return ToolResult(content=str(content))
        except Exception as e:  # AgentInterrupted 是 CancelledError（BaseException），不会被这里吃掉
            _LOGGER.warning(f"[ToolPool] {name} raised: {type(e).__name__}: {e}", exc_info=True)
            return ToolResult.error(str(e))

    def execute_sync(
        self,
        name: str,
        args: dict,
        tctx: ToolContext | None = None,
    ) -> ToolResult:
        """同步执行工具并把异常统一转成错误结果。

        Args:
            name: 工具名。
            args: 工具参数。
            tctx: 运行时上下文。

        Returns:
            工具结果；未知工具、参数非法或执行异常时返回错误结果。
        """
        tool = self._get_tool(name, args)
        if isinstance(tool, ToolResult):
            return tool
        try:
            if isinstance(tool, BaseTool):
                content = tool.run(tctx)
            else:
                content = tool.execute_sync(args, tctx)
            if isinstance(content, ToolResult):
                return content
            _LOGGER.info(f"[ToolPool] {name} (sync) -> ok, out={len(str(content))} chars")
            return ToolResult(content=str(content))
        except Exception as e:
            _LOGGER.warning(f"[ToolPool] {name} (sync) raised: {type(e).__name__}: {e}", exc_info=True)
            return ToolResult.error(str(e))


def assemble_tool_pool(
        agent_type: Literal["main", "sub-agent"] = "main",
        enable_experimental: bool = False,
        exclude: frozenset[str] = frozenset(),
) -> ToolPool:
    """合并内置工具与全部 MCP 工具，装配成一个 ToolPool。

    Args:
        agent_type: 目标代理类型，用于过滤工具。
        enable_experimental: 是否包含 experimental 工具。
        exclude: 要排除的工具名集合。

    Returns:
        装配后的 ToolPool。
    """
    entries: dict[str, type[BaseTool] | _McpEntry] = {
        name: cls for name, cls in _TOOLS.items()
        if name not in exclude
           and agent_type in cls.model_fields["agent_type"].get_default()
           and (enable_experimental or not cls.model_fields["experimental"].get_default())
    }

    try:
        # 延迟导入：core.mcp 在模块级依赖 core.tools（vision / ToolResult），
        # 与 tool_pool 的模块级导入成环。
        from core.mcp import get_client_manager
        mcp_client_manager = get_client_manager()
    except Exception:
        _LOGGER.exception("[MCP error] Init failed, falling back to builtin tools")
        mcp_client_manager = None

    if mcp_client_manager:
        sync_handlers = mcp_client_manager.tool_handlers
        async_handlers = mcp_client_manager.async_tool_handlers
        for schema in mcp_client_manager.list_tools():
            name = schema["function"]["name"]
            if name in entries or name in exclude:
                _LOGGER.info(f"[ToolPool] MCP tool skipped (name collision/excluded): {name}")
                continue
            sync_handler = sync_handlers.get(name)
            async_handler = async_handlers.get(name)
            if sync_handler is None or async_handler is None:
                _LOGGER.warning(f"[ToolPool] MCP tool {name} registered without handler: "
                                f"sync={bool(sync_handler)}, async={bool(async_handler)}")
            entries[name] = _McpEntry(schema, sync_handler, async_handler)

    return ToolPool(entries)


if __name__ == '__main__':
    pool = assemble_tool_pool("main")
    names = [schema["function"]["name"] for schema in pool.schemas()]
    assert names and len(names) == len(set(names)) and len(names) == len(pool)
    print(names)
