"""web search / extract 的共用常量与结果格式化（提供方清单 / key / 启用状态见 core.search_providers）。"""

from typing import Literal

NO_CONTENT = "(No content)"

_RESULT_FORMAT = "**TITLE**: {title}\n**URL**: {url}\n**DESCRIPTION**: {description}"
_NO_VALUE = "(none)"
# provider -> 结果里承载 url 的字段；ddgs 用 href，其余用 url
_URL_FIELD = {"firecrawl": "url", "tavily": "url", "exa": "url", "ddgs": "href"}
_DESC_FIELD = {"firecrawl": "description", "tavily": "content", "ddgs": "body"}


def format_search_result(
        search_results: list[dict],
        provider: Literal["firecrawl", "tavily", "exa", "brave_search", "ddgs"]
) -> str:
    """把不同提供方的搜索结果归一为统一的 Markdown 文本。

    Args:
        search_results: 提供方返回的结果列表。
        provider: 结果所属的搜索提供方。

    Returns:
        以分隔线连接的格式化结果；无结果时为 "(no search result)"；
        brave_search 未实现，返回空串。
    """
    if not search_results:
        return "(no search result)"
    if provider == "brave_search":  # 未实现：保持旧行为返回空串
        return ""

    results = []
    for result in search_results:
        if provider == "exa":
            description = "\n".join(result.get("highlights", [_NO_VALUE]))
        else:
            description = result.get(_DESC_FIELD[provider], _NO_VALUE)
        formatted = _RESULT_FORMAT.format(
            title=result.get("title", _NO_VALUE),
            url=result.get(_URL_FIELD[provider], _NO_VALUE),
            description=description,
        )
        if provider == "exa":
            formatted += f"\n**PUBLISHED DATE**: {result.get('publishedDate', _NO_VALUE)}"
        results.append(formatted)

    return "\n---\n".join(results)
