import asyncio
import shutil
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
from core.tools.shell import build_argv_invocation, start_process
from core.tools.tool_base import BaseTool
from core.tools.utils import _to_text
from core.tools.web_search.utils import NO_CONTENT

_LOGGER = get_logger(__name__)


class WebExtract(BaseTool):
    """A web extraction tool used to extract content from web URLs. Call this tool when you need to extract content from a specific URL."""
    url: str = Field(
        description="The URL of the web page to extract content from.")
    agent_type: set = {"main", "sub-agent"}
    parallel_safe: bool = True

    async def arun(self, tctx: ToolContext | None = None) -> str:
        """按提供方优先级提取网页正文。

        Args:
            tctx: 运行时上下文；本工具未使用。

        Returns:
            提取到的正文；全部提供方失败时返回错误信息或 "(No content)"。
        """
        if not self.url:
            _LOGGER.warning("[WebExtract] empty url, nothing to extract")
            return NO_CONTENT

        content = ""
        try:
            start = time.monotonic()
            ok, content = await defuddle_extract(self.url)
            elapsed = time.monotonic() - start
            if ok:
                _LOGGER.info(f"[WebExtract] defuddle ok: {len(content)} chars, {elapsed:.2f}s, "
                             f"url={preview(self.url)}")
                return content
            _LOGGER.warning(f"[WebExtract] defuddle failed, trying providers: {preview(content)}")
            for provider, extract in _EXTRACT_FUNCS.items():
                if not is_search_provider_enabled(provider):
                    continue
                start = time.monotonic()
                ok, content = await extract(self.url)
                elapsed = time.monotonic() - start
                if ok:
                    _LOGGER.info(f"[WebExtract] {provider} ok: {len(content)} chars, {elapsed:.2f}s")
                    return content
                _LOGGER.warning(f"[WebExtract] {provider} failed: {preview(content)}")
            _LOGGER.info("[WebExtract] falling back to ddgs extract")
            ok, content = await ddgs_extract(self.url)
            if ok:
                return content
        except Exception as e:
            _LOGGER.exception(f"[WebExtract] extract chain aborted: {type(e).__name__}")
            content = str(e)

        # todo: tool output budget
        if len(content or "") > 15000:
            _LOGGER.info(f"[WebExtract] output truncated to 15000 chars (was {len(content)})")
        return (content or NO_CONTENT)[:15000]


async def defuddle_extract(url: str) -> tuple[bool, str]:
    """通过 npx defuddle 提取网页正文。

    Args:
        url: 目标网页 URL。

    Returns:
        (是否成功, 正文或错误信息)。

    Raises:
        Exception: npx 启动失败等非 RuntimeError 异常原样上抛。
    """
    try:
        npx = shutil.which("npx")
        if not npx:
            _LOGGER.warning("[WebExtract] npx not found, defuddle unavailable")
            raise RuntimeError("[Web Extraction] npx not found; use another method to extract the URL content")
        # 与 terminal 工具同源的优先 shell（git-bash > wsl-bash > pwsh > powershell）：
        # URL 按方言安全引用后再拼接，shell 元字符无注入/截断风险；无优先 shell 时保持 argv 分离直接执行
        process = await start_process(build_argv_invocation(
            ["npx", "defuddle", "parse", url, "--md"], executable_path=npx))
        stdout, stderr = await process.communicate()
        if process.returncode != 0:
            _LOGGER.warning(f"[WebExtract] defuddle exit={process.returncode}: {preview(_to_text(stderr))}")
            raise RuntimeError(_to_text(stderr))

        content = _to_text(stdout)
        return True, content
    except RuntimeError as e:
        return False, str(e)
    except Exception as e:
        raise


async def firecrawl_extract(url: str) -> tuple[bool, str]:
    """调用 Firecrawl 抓取接口。

    Args:
        url: 目标网页 URL。

    Returns:
        (是否成功, 正文或错误信息)。
    """
    api_url = "https://api.firecrawl.dev/v2/scrape"
    payload = {
        "url": url,
        "onlyMainContent": True,
        "maxAge": 172_800_000,
        "parsers": [
            "pdf"
        ],
        "formats": [
            "markdown"
        ]
    }
    headers = {
        "Authorization": f"Bearer {get_search_api_key('Firecrawl')}",
        "Content-Type": "application/json"
    }
    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                url=api_url,
                headers=headers,
                json=payload
            )
        response_json = response.json()
        if response.status_code == 200:
            if response_json.get("success"):
                return True, response_json.get("data").get("markdown", NO_CONTENT)
            else:
                error = response_json.get("error", NO_CONTENT)
                _LOGGER.warning(f"[WebExtract] Firecrawl HTTP 200 but success=false: {preview(error)}")
                return True, error
        elif response.status_code in (400, 401, 402, 403):
            _LOGGER.warning(f"[WebExtract] provider disabled for this session after HTTP {response.status_code}: Firecrawl")
            disable_search_provider("Firecrawl")
        return False, response_json.get("error", NO_CONTENT) + response_json.get("details", "")
    except Exception as e:
        _LOGGER.exception(f"[WebExtract] Firecrawl raised: {type(e).__name__}")
        return False, str(e)


async def tavily_extrack(url: str) -> tuple[bool, str]:
    """调用 Tavily 提取接口。

    Args:
        url: 目标网页 URL。

    Returns:
        (是否成功, 正文或错误信息)。
    """
    api_url = "https://api.tavily.com/extract"
    payload = {
        "urls": [url],
    }
    headers = {
        "Authorization": f"Bearer {get_search_api_key('Tavily')}",
        "Content-Type": "application/json"
    }
    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                url=api_url,
                headers=headers,
                json=payload
            )
        response_json = response.json()
        if response.status_code == 200:
            if response_json.get("results", []):
                return True, response_json.get("results")[0].get("raw_content", NO_CONTENT)
            else:
                error = response_json.get("failed_results")[0].get("error", NO_CONTENT)
                if "Error fetching content" in error:
                    return False, error
                return True, error
        elif response.status_code in (401, 432, 433):
            _LOGGER.warning(f"[WebExtract] provider disabled for this session after HTTP {response.status_code}: Tavily")
            disable_search_provider("Tavily")
        return False, response_json.get("detail", {}).get("error", NO_CONTENT)
    except Exception as e:
        _LOGGER.exception(f"[WebExtract] Tavily raised: {type(e).__name__}")
        return False, str(e)


async def exa_extract(url: str) -> tuple[bool, str]:
    """调用 Exa 内容提取接口。

    Args:
        url: 目标网页 URL。

    Returns:
        (是否成功, 正文或错误信息)。
    """
    api_url = "https://api.exa.ai/contents"
    headers = {
        "content-type": "application/json",
        "x-api-key": get_search_api_key("Exa")
    }
    payload = {
        "ids": [url],
    }
    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                url=api_url,
                headers=headers,
                json=payload
            )
        response_json = response.json()
        if response.status_code == 200:
            status = response_json.get("statuses", {})
            if status.get("status") == "success":
                return True, response_json.get("results")[0].get("text", NO_CONTENT)
            else:
                return True, str(status)
        else:
            if response.status_code in (400, 401, 402):
                _LOGGER.warning(f"[WebExtract] provider disabled for this session after HTTP {response.status_code}: Exa")
                disable_search_provider("Exa")
            return False, response_json.get("error", NO_CONTENT)
    except Exception as e:
        _LOGGER.exception(f"[WebExtract] Exa raised: {type(e).__name__}")
        return False, str(e)


async def ddgs_extract(url: str) -> tuple[bool, str]:
    """调用 ddgs 提取接口（在线程中执行同步客户端）。

    Args:
        url: 目标网页 URL。

    Returns:
        (True, 正文)；失败不返回失败元组，异常原样上抛给调用方兜底。
    """
    import ddgs
    try:
        with ddgs.DDGS() as client:
            response = await asyncio.to_thread(client.extract, url)
        return True, response.get("content", NO_CONTENT)
    except Exception:
        raise


# 提供方名 -> 提取函数（插入顺序即调用优先级）；是否可用由 core.search_providers 判定
_EXTRACT_FUNCS = {
    "Firecrawl": firecrawl_extract,
    "Tavily": tavily_extrack,
    "Exa": exa_extract,
}
