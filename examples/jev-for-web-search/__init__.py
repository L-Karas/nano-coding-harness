import asyncio
import os

import httpx

from core.shared.logger import get_logger

_API_URL = "https://api.typesafe.ai/v1/systemone"
MAX_RESULTS = 30
_DEFAULT_MAX_RESULTS = 10
_RETRY_STATUS_CODES = {429, 529}
_MAX_RETRIES = 2  # 重试次数，不含首次请求
_BACKOFF_SECONDS = 0.5
# 每个 web_search 调用请求的结果数：before_tool 依次追加，after_tool 按同一顺序取出。
# 同一并发组里所有 before_tool 先执行，ContextVar 只保留最后一次 set，故用列表排队。
_PENDING_MAX_RESULTS: list[int] = []

_LOGGER = get_logger("jev-for-jugg")


def register(api):
    if not os.getenv("TYPESAFE_API_KEY"):
        raise ValueError("缺少 Typesafe AI API KEY，无法使用该扩展")

    api.on("before_tool", on_before_web_search)
    api.on("after_tool", on_after_web_search)


def build_request_body(query: str, search_result: str):
    return {
        "state": search_result,
        "model": "jev-latest",
        "questions": {
            "is_relevant": {
                "type": "noul",
                "instructions": f"The search result content is relevant to {query}?"
            }
        }
    }


def filter_results(jev_results: list[dict | Exception], search_results: list[str], max_results: int):
    """按 jev 相关性分数排序，返回前 max_results 个搜索结果（jev 失败项按 0.5 分兜底）。"""
    result_tuples = []
    for jev_result, search_result in zip(jev_results, search_results):
        if isinstance(jev_result, Exception):
            _LOGGER.warning(f"Jev re-rank failed for one search result: {jev_result!r}")
            result_tuples.append((0.5, search_result))
            continue

        is_relevant = jev_result.get("answers", {}).get("is_relevant", {})
        result_tuples.append(
            (is_relevant.get("noul", 0.5), search_result)
        )

    _LOGGER.debug(f"result tuples: {result_tuples[:3]}")

    ranked = sorted(result_tuples, key=lambda pair: pair[0], reverse=True)
    return [result for _, result in ranked[:max_results]]


async def request_jev(client: httpx.AsyncClient, request_body: dict) -> dict:
    """用调用方给出的 client 发请求；限流或过载时退避重试。"""
    headers = {
        "Authorization": f"Bearer {os.getenv('TYPESAFE_API_KEY')}",
        "Content-Type": "application/json",
    }
    for attempt in range(_MAX_RETRIES + 1):
        response = await client.post(_API_URL, headers=headers, json=request_body)
        if (attempt == _MAX_RETRIES
                or response.status_code not in _RETRY_STATUS_CODES):
            break
        await asyncio.sleep(_BACKOFF_SECONDS * 2 ** attempt)
    response.raise_for_status()
    return response.json()


async def on_before_web_search(ctx):
    if ctx.tool_name != "web_search":
        return

    _PENDING_MAX_RESULTS.append(ctx.args.get("max_results", _DEFAULT_MAX_RESULTS))
    ctx.args["max_results"] = MAX_RESULTS


async def on_after_web_search(ctx):
    if ctx.tool_name != "web_search":
        return
    # 先消费再判断其他条件：任何提前 return 都不能把队列里的条目留给下一次调用。
    requested_max_results = (
        _PENDING_MAX_RESULTS.pop(0) if _PENDING_MAX_RESULTS else _DEFAULT_MAX_RESULTS
    )
    if not ctx.args.get("query"):
        return
    if "\n---\n" not in ctx.result:
        return

    _LOGGER.debug(f"search results preview: {ctx.result[:100]}")
    _LOGGER.debug(f"split results len: {len(ctx.result.split('\n---\n'))}")

    search_results = [result.strip()
                      for result in ctx.result.split("\n---\n")
                      if result.strip()]

    _LOGGER.debug(f"search results len: {len(search_results)}")

    request_bodies = [
        build_request_body(ctx.args["query"], search_result)
        for search_result in search_results
    ]
    async with httpx.AsyncClient(timeout=5) as client:
        jev_results = await asyncio.gather(
            *(request_jev(client, request_body) for request_body in request_bodies),
            return_exceptions=True,
        )

    filtered_results = filter_results(jev_results, search_results, requested_max_results)
    _LOGGER.debug(f"filtered results len: {len(filtered_results)}")

    if not filtered_results:
        _LOGGER.debug("return without filter")
        return
    else:
        ctx.result = "\n---\n".join(["## Jev filtered results"] + filtered_results)
