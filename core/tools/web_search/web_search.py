import asyncio
import time

import httpx
from pydantic import Field

from core.runtime_context import ToolContext
from core.search_providers import (
    disable_search_provider,
    get_search_api_key,
    is_search_provider_enabled,
)
from core.shared.logger import get_logger, preview
from core.tools.tool_base import BaseTool
from core.tools.web_search.utils import format_search_result

_LOGGER = get_logger(__name__)


class WebSearch(BaseTool):
    """Web search tool. Use this tool when you need real-time or external information."""
    query: str = Field(description="The web query to search for.")
    max_results: int = Field(default=10, ge=1,
                            description="Maximum number of search results to return (default: 10).")
    agent_type: set = {"main", "sub-agent"}
    parallel_safe: bool = True

    async def arun(self, tctx: ToolContext | None = None) -> str:
        """按提供方优先级执行网页搜索。

        只尝试「已配置 key 且未被本次会话自动禁用」的提供方（见 core.search_providers），
        全部跳过或失败时由免 key 的 ddgs 兜底。

        Args:
            tctx: 运行时上下文；本工具未使用。

        Returns:
            格式化的搜索结果；全部提供方失败时返回最后一条错误信息。
        """
        try:
            for provider, search in _SEARCH_FUNCS.items():
                if not is_search_provider_enabled(provider):
                    continue
                started = time.monotonic()
                ok, result = await search(self.query, self.max_results)
                elapsed = time.monotonic() - started
                if ok:
                    _LOGGER.info(f"[WebSearch] {provider} ok: results={len(result)} chars, "
                                 f"{elapsed:.2f}s, q={preview(self.query)}")
                    return result
                _LOGGER.warning(f"[WebSearch] {provider} failed, trying next: {preview(result)}")
            # Brave Search 已在 /provider 可配置清单里，但尚未实现（不在 _SEARCH_FUNCS 里）
            _LOGGER.info(f"[WebSearch] all providers failed/skipped, falling back to ddgs: "
                         f"{preview(self.query)}")
            _, result = await ddgs_search(self.query, self.max_results)
            return result
        except Exception as e:
            _LOGGER.exception(f"[WebSearch] provider chain aborted: {type(e).__name__}")
            return str(e)


async def firecrawl_search(query: str, max_results: int = 10) -> tuple[bool, str]:
    """调用 Firecrawl 搜索接口。

    Args:
        query: 搜索关键词。
        max_results: 最大结果数。

    Returns:
        (是否成功, 格式化结果或错误信息)。
    """
    url = "https://api.firecrawl.dev/v2/search"
    payload = {
        "query": query,
        "sources": ["web"],
        "limit": max_results
    }
    headers = {
        "Authorization": f"Bearer {get_search_api_key('Firecrawl')}",
        "Content-Type": "application/json"
    }
    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                url=url,
                headers=headers,
                json=payload
            )
        response_json = response.json()
        if not response_json["success"]:
            _LOGGER.warning(f"[WebSearch] Firecrawl HTTP {response.status_code}: "
                            f"{preview(response_json)}")
            if response.status_code in (400,):
                return False, str(response.json()["error"])
            if response.status_code in (401, 402, 403):
                _LOGGER.warning(f"[WebSearch] provider disabled for this session after HTTP {response.status_code}: Firecrawl")
                disable_search_provider("Firecrawl")
            return False, str(response.json()["error"])
        else:
            formated_results = format_search_result(response_json["data"]["web"], provider="Firecrawl")
            return True, formated_results
    except Exception as e:
        _LOGGER.exception(f"[WebSearch] Firecrawl request raised: {type(e).__name__}")
        return False, str(e)


async def tavily_search(query: str, max_results: int = 10) -> tuple[bool, str]:
    """调用 Tavily 搜索接口。

    Args:
        query: 搜索关键词。
        max_results: 最大结果数。

    Returns:
        (是否成功, 格式化结果或错误信息)。
    """
    url = "https://api.tavily.com/search"
    payload = {
        "query": query,
        "search_depth": "advanced",
        "max_results": max_results
    }
    headers = {
        "Authorization": f"Bearer {get_search_api_key('Tavily')}",
        "Content-Type": "application/json"
    }
    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                url=url,
                headers=headers,
                json=payload
            )
        response_json = response.json()
        if response.status_code != 200:
            _LOGGER.warning(f"[WebSearch] Tavily HTTP {response.status_code}: {preview(response_json)}")
            if response.status_code in (401, 429, 433):
                _LOGGER.warning(f"[WebSearch] provider disabled for this session after HTTP {response.status_code}: Tavily")
                disable_search_provider("Tavily")
            return False, str(response_json)
        else:
            return True, format_search_result(response_json.get("results", []), provider="Tavily")
    except Exception as e:
        _LOGGER.exception(f"[WebSearch] Tavily request raised: {type(e).__name__}")
        return False, str(e)


async def exa_search(query: str, max_results: int = 10) -> tuple[bool, str]:
    """调用 Exa 搜索接口。

    Args:
        query: 搜索关键词。
        max_results: 最大结果数。

    Returns:
        (是否成功, 格式化结果或错误信息)。
    """
    url = "https://api.exa.ai/search"
    payload = {
        "query": query,
        "numResults": max_results,
        "type": "auto",
        "contents": {
            "highlights": True
        }
    }
    headers = {
        "content-type": "application/json",
        "x-api-key": get_search_api_key("Exa")
    }
    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                url=url,
                headers=headers,
                json=payload
            )
        response_json = response.json()
        if response.status_code == 200:
            return True, format_search_result(response_json.get("results", []), provider="Exa")
        else:
            _LOGGER.warning(f"[WebSearch] Exa HTTP {response.status_code}: {preview(response_json)}")
            if response.status_code in (401, 402):
                _LOGGER.warning(f"[WebSearch] provider disabled for this session after HTTP {response.status_code}: Exa")
                disable_search_provider("Exa")
            return False, response_json.get("error", "")
    except Exception as e:
        _LOGGER.exception(f"[WebSearch] Exa request raised: {type(e).__name__}")
        return False, str(e)


async def ddgs_search(query: str, max_results: int = 10) -> tuple[bool, str]:
    """调用 ddgs 搜索接口（在线程中执行同步客户端）。

    Args:
        query: 搜索关键词。
        max_results: 最大结果数。

    Returns:
        (是否成功, 格式化结果或错误信息)。
    """
    import ddgs

    try:
        with ddgs.DDGS() as client:
            # 不指定 backend：ddgs 默认 auto，按当前版本选择可用引擎
            response = await asyncio.to_thread(client.text, query=query, max_results=max_results)
        if not response:
            return False, "(No search results)"
        return True, format_search_result(response, "ddgs")
    except Exception as e:
        _LOGGER.exception(f"[WebSearch] ddgs request raised: {type(e).__name__}")
        return False, str(e)


# 提供方名 -> 搜索函数（插入顺序即调用优先级）；是否可用由 core.search_providers 判定
_SEARCH_FUNCS = {
    "Firecrawl": firecrawl_search,
    "Tavily": tavily_search,
    "Exa": exa_search,
}
