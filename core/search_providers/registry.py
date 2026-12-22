"""web search 提供方注册表：清单、key 读取、进程内启用状态。

- key 只来自配置文件（见 ``core.search_providers.storage``），**不读环境变量**。
- 三态：``unconfigured``（文件里没有 key）/ ``configured``（有 key 且可用）/
  ``disabled``（有 key，但本次会话被鉴权失败自动禁用；只在内存，重启复位）。
- 模型 provider 的注册表 / 凭证在 ``core.client``，与本模块互不依赖。
"""

from __future__ import annotations

import logging
from typing import Literal

from core.search_providers.storage import delete_api_key, load_api_keys, save_api_key
from core.shared.logger import get_logger, log_once

# 显式 logger 名：get_logger 取模块名末段，用 __name__ 会和 core.client.registry 共用 registry.log
_LOGGER = get_logger("search_registry")

# /provider 列出的可配置提供方（顺序即列表顺序）；ddgs 免 key，始终兜底，不在配置列表里。
# 名称即展示名 + 凭证文件键（同模型 provider：``Deepseek`` / ``Z.AI``），首字母大写、无下划线。
CONFIGURABLE_PROVIDERS: tuple[str, ...] = ("Firecrawl", "Tavily", "Exa", "Brave Search")

# /provider 行的三态之一
SearchProviderStatus = Literal["unconfigured", "configured", "disabled"]

# 本次进程内因鉴权失败（401/402/403 等）被自动禁用的提供方
_AUTO_DISABLED: set[str] = set()


def get_search_api_key(provider: str) -> str:
    """读取提供方的 API key（只认配置文件）。

    Args:
        provider: 提供方名称。

    Returns:
        API key；未配置（或文件里该项格式不对）时为空串。
    """
    entry = load_api_keys().get(provider)
    if not isinstance(entry, dict):
        if entry is not None:  # 缺失是常态（未配置），只有「有该项但格式不对」才告警
            log_once(_LOGGER, logging.WARNING, f"search_providers.registry.credential_not_object.{provider}",
                     f"[Web Search] {provider} credential entry is not an object; treated as unconfigured")
        return ""
    return str(entry.get("api_key", "") or "")


def has_search_api_key(provider: str) -> bool:
    """提供方是否已在配置文件里配置了非空 key（不看是否被自动禁用）。

    Args:
        provider: 提供方名称。

    Returns:
        key 非空时为 True。
    """
    return bool(get_search_api_key(provider))


def get_search_provider_status(provider: str) -> SearchProviderStatus:
    """提供方的配置状态（/provider 行的三态之一）。

    Args:
        provider: 提供方名称。

    Returns:
        unconfigured / configured / disabled。
    """
    if not has_search_api_key(provider):
        return "unconfigured"
    return "disabled" if provider in _AUTO_DISABLED else "configured"


def is_search_provider_enabled(provider: str) -> bool:
    """提供方本次调用是否可用（已配置 key 且没被进程内自动禁用）。

    Args:
        provider: 提供方名称。

    Returns:
        状态为 configured 时为 True。
    """
    return get_search_provider_status(provider) == "configured"


def get_search_provider_list() -> list[tuple[str, SearchProviderStatus]]:
    """UI（/provider）provider 列表。

    Returns:
        ``[(provider, 状态)...]``，按 ``CONFIGURABLE_PROVIDERS`` 顺序。
    """
    return [(provider, get_search_provider_status(provider)) for provider in CONFIGURABLE_PROVIDERS]


def configure_search_provider(provider: str, api_key: str) -> None:
    """写入 / 覆盖提供方的 API key 并落盘，同时清除它的自动禁用状态（新 key 立即生效）。

    Args:
        provider: 提供方名称。
        api_key: 要保存的 API key。

    Raises:
        OSError: 写盘失败，由调用方处理。
    """
    save_api_key(provider, api_key)
    was_disabled = provider in _AUTO_DISABLED
    _AUTO_DISABLED.discard(provider)
    _LOGGER.info(f"[Web Search] configured {provider}; auto-disable cleared={was_disabled}")


def unconfigure_search_provider(provider: str) -> None:
    """删除提供方的 API key（幂等）。

    Args:
        provider: 提供方名称。

    Raises:
        OSError: 写盘失败，由调用方处理。
    """
    delete_api_key(provider)
    _LOGGER.info(f"[Web Search] removed api key for {provider}")


def disable_search_provider(provider: str) -> None:
    """本次会话内禁用提供方（搜索 / 提取遇到 401/403 等鉴权失败时调用；不落盘）。

    重新配置 key 即恢复可用（见 configure_search_provider）。

    Args:
        provider: 提供方名称。
    """
    _AUTO_DISABLED.add(provider)
    _LOGGER.warning(f"[Web Search] {provider} auto-disabled for this session (auth failure); "
                    f"re-configure key to restore")
