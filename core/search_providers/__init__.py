"""web search 提供方配置模块（与模型 provider 的 core.client 互不依赖）。

对外只暴露跨模块要用的 registry API；落盘细节（storage）与其余细节留在包内，
测试 / 内部需要时直接 ``from core.search_providers.registry import ...``。
"""

from .registry import (
    configure_search_provider,
    disable_search_provider,
    get_search_api_key,
    get_search_provider_list,
    is_search_provider_enabled,
    unconfigure_search_provider,
)

__all__ = [
    "configure_search_provider",
    "disable_search_provider",
    "get_search_api_key",
    "get_search_provider_list",
    "is_search_provider_enabled",
    "unconfigure_search_provider",
]
