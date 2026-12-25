"""Jev 搜索结果重排扩展：端点 / key 环境变量 / 模型名从 extension.json 读取，便于换提供方。"""
import asyncio
import json
import os
import time
from pathlib import Path

import dotenv
import httpx

from core.shared.logger import get_logger, preview

MAX_RESULTS = 30
_DEFAULT_MAX_RESULTS = 10
_RETRY_STATUS_CODES = {429, 529}
_MAX_RETRIES = 2  # 重试次数，不含首次请求
_BACKOFF_SECONDS = 0.5
# extension.json 可覆盖的字段及默认值（TypeSafe 官方端点）。
# 密钥二选一：清单里的 api_key（优先，明文）或 api_key_env 指向的环境变量；见 docs/extensions.md 5.8。
_DEFAULTS = {
    "api_url": "https://api.typesafe.ai/v1/systemone",
    "api_key_env": "TYPESAFE_API_KEY",
    "model": "jev-latest",
}
# 清单路径按本文件定位，不依赖进程工作目录。
_MANIFEST = Path(__file__).parent / "extension.json"
# register(api) 时用清单覆盖；直接调用回调 / 请求函数（如单元测试）时使用默认值。
_CONFIG = dict(_DEFAULTS)
# 每个 web_search 调用请求的结果数：before_tool 依次追加，after_tool 按同一顺序取出。
# 同一并发组里所有 before_tool 先执行，ContextVar 只保留最后一次 set，故用列表排队。
_PENDING_MAX_RESULTS: list[int] = []

_LOGGER = get_logger("jev-for-web-search")


def load_config() -> dict:
    """读 extension.json 覆盖默认值并校验；抛错即让加载器把本扩展标记为 error。

    Returns:
        `_DEFAULTS` 三个键都已填充、去空白的配置；清单写了 `api_key` 时额外带上该键。

    Raises:
        ValueError: 出现未知字段，或字段不是非空字符串 / api_url 不是 http(s) 地址。
    """
    manifest = json.loads(_MANIFEST.read_text(encoding="utf-8"))
    unknown = sorted(set(manifest) - set(_DEFAULTS) - {"api_key", "enabled", "description"})
    if unknown:
        # 拼错字段名（如 api_urls）不能静默退回默认端点：检索内容会发给错误的一方
        raise ValueError(f"unknown extension.json field(s): {unknown}")
    config = {key: manifest.get(key, default) for key, default in _DEFAULTS.items()}
    if "api_key" in manifest:
        config["api_key"] = manifest["api_key"]  # 可选：明文密钥，优先于 api_key_env
    for key, value in config.items():
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"extension.json field {key!r} must be a non-empty string")
        config[key] = value.strip()
    if not config["api_url"].startswith(("http://", "https://")):
        raise ValueError("extension.json field 'api_url' must start with http:// or https://")
    return config


def _api_key() -> str | None:
    """取 API key：extension.json 的 api_key 优先，否则读 api_key_env 指向的环境变量。"""
    return _CONFIG.get("api_key") or os.getenv(_CONFIG["api_key_env"])


def register(api):
    global _CONFIG
    dotenv.load_dotenv()

    _CONFIG = load_config()
    if not _api_key():
        raise ValueError(
            "Missing Typesafe AI API KEY: set api_key in extension.json "
            f"or the {_CONFIG['api_key_env']} environment variable")

    _LOGGER.info(
        f"[Jev Web Search] registered api_url={_CONFIG['api_url']} model={_CONFIG['model']} "
        f"key_source={'manifest' if _CONFIG.get('api_key') else _CONFIG['api_key_env']}")
    api.on("before_tool", on_before_web_search)
    api.on("after_tool", on_after_web_search)


def build_request_body(query: str, search_result: str):
    return {
        "state": search_result,
        "model": _CONFIG["model"],
        "questions": {
            "is_relevant": {
                "type": "noul",
                "instructions": f"The search result content is relevant to {query}?"
            }
        }
    }


def _noul_score(jev_result) -> float:
    """取 answers.is_relevant.noul 分数；结构不对或非数值时按 0.5 兜底。

    Args:
        jev_result: Jev 响应（正常是 dict，第三方网关也可能返回别的 JSON 形状）。

    Returns:
        相关性分数；取不到合法数值时为 0.5（与请求失败同档）。
    """
    answers = jev_result.get("answers") if isinstance(jev_result, dict) else None
    is_relevant = answers.get("is_relevant") if isinstance(answers, dict) else None
    score = is_relevant.get("noul") if isinstance(is_relevant, dict) else None
    if isinstance(score, (int, float)) and not isinstance(score, bool):
        return score
    _LOGGER.warning(
        f"[Jev Web Search] noul score missing or invalid, using 0.5: {preview(jev_result)}")
    return 0.5


def filter_results(jev_results: list[dict | Exception], search_results: list[str], max_results: int):
    """按 jev 相关性分数排序，返回前 max_results 个搜索结果（失败项 / 结构异常按 0.5 分兜底）。"""
    result_tuples = []
    for jev_result, search_result in zip(jev_results, search_results):
        if isinstance(jev_result, Exception):
            _LOGGER.warning(
                f"[Jev Web Search] re-rank failed for one search result, scoring 0.5: "
                f"{preview(f'{type(jev_result).__name__}: {jev_result}')}")
            result_tuples.append((0.5, search_result))
            continue

        result_tuples.append((_noul_score(jev_result), search_result))

    _LOGGER.debug(f"[Jev Web Search] top scored result tuples: {preview(result_tuples[:3])}")

    ranked = sorted(result_tuples, key=lambda pair: pair[0], reverse=True)
    return [result for _, result in ranked[:max_results]]


async def request_jev(client: httpx.AsyncClient, request_body: dict) -> dict:
    """用调用方给出的 client 发请求；限流或过载时退避重试。"""
    headers = {
        "Authorization": f"Bearer {_api_key()}",
        "Content-Type": "application/json",
    }
    for attempt in range(_MAX_RETRIES + 1):
        response = await client.post(_CONFIG["api_url"], headers=headers, json=request_body)
        if (attempt == _MAX_RETRIES
                or response.status_code not in _RETRY_STATUS_CODES):
            break
        _LOGGER.warning(
            f"[Jev Web Search] retryable status={response.status_code} "
            f"attempt={attempt + 1}/{_MAX_RETRIES + 1} "
            f"backoff={_BACKOFF_SECONDS * 2 ** attempt:g}s")
        await asyncio.sleep(_BACKOFF_SECONDS * 2 ** attempt)
    response.raise_for_status()
    return response.json()


async def on_before_web_search(ctx):
    if ctx.tool_name != "web_search":
        return

    requested_max_results = ctx.args.get("max_results", _DEFAULT_MAX_RESULTS)
    _PENDING_MAX_RESULTS.append(requested_max_results)
    ctx.args["max_results"] = MAX_RESULTS
    _LOGGER.debug(
        f"[Jev Web Search] before hook: requested_max_results={requested_max_results} "
        f"capped_to={MAX_RESULTS} pending={len(_PENDING_MAX_RESULTS)}")


async def on_after_web_search(ctx):
    if ctx.tool_name != "web_search":
        return
    # 先消费再判断其他条件：任何提前 return 都不能把队列里的条目留给下一次调用。
    requested_max_results = (
        _PENDING_MAX_RESULTS.pop(0) if _PENDING_MAX_RESULTS else _DEFAULT_MAX_RESULTS
    )
    if not ctx.args.get("query"):
        _LOGGER.debug("[Jev Web Search] after hook skipped: empty query")
        return
    if "\n---\n" not in ctx.result:
        _LOGGER.debug(
            f"[Jev Web Search] after hook skipped: no result separator in output, "
            f"result={preview(ctx.result)}")
        return

    search_results = [result.strip()
                      for result in ctx.result.split("\n---\n")
                      if result.strip()]

    _LOGGER.debug(
        f"[Jev Web Search] after hook: query={preview(ctx.args['query'])} "
        f"split_parts={len(ctx.result.split('\n---\n'))} results={len(search_results)} "
        f"requested_max_results={requested_max_results}")

    request_bodies = [
        build_request_body(ctx.args["query"], search_result)
        for search_result in search_results
    ]
    start = time.monotonic()
    async with httpx.AsyncClient(timeout=5) as client:
        jev_results = await asyncio.gather(
            *(request_jev(client, request_body) for request_body in request_bodies),
            return_exceptions=True,
        )
    elapsed = time.monotonic() - start
    failed = sum(isinstance(jev_result, Exception) for jev_result in jev_results)

    filtered_results = filter_results(jev_results, search_results, requested_max_results)

    if not filtered_results:
        _LOGGER.warning(
            f"[Jev Web Search] no result kept after re-rank, keeping original output: "
            f"results={len(search_results)} failed={failed} "
            f"requested_max_results={requested_max_results} elapsed={elapsed:.2f}s")
        return
    else:
        ctx.result = "\n---\n".join(["## Jev filtered results"] + filtered_results)
        _LOGGER.info(
            f"[Jev Web Search] re-ranked results={len(search_results)} failed={failed} "
            f"kept={len(filtered_results)} requested_max_results={requested_max_results} "
            f"elapsed={elapsed:.2f}s")
