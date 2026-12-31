"""web search API key 的落盘读写：``.nano-harness/.web_search_auth.json``。

文件结构与模型凭证 ``.auth.json`` 同形（``{provider: {"api_key": ...}}``），但独立成文件：
模型注册表（core.client）与本模块互不读写对方的凭证，新增搜索提供方也不影响模型侧。
读文件是唯一真源：每次现读磁盘，不做进程内缓存——配置 / 删除后下一次调用即生效。
"""

from __future__ import annotations

import json
from typing import Callable

from core.config import PATHS
from core.shared.file_io import update_json
from core.shared.logger import get_logger

_LOGGER = get_logger(__name__)


def load_api_keys() -> dict[str, dict]:
    """读取全部已保存的 web search 凭证。

    Returns:
        ``{provider: {"api_key": ...}}``；文件缺失视为空配置，文件损坏（记 error 日志）
        或顶层不是 JSON 对象时同样返回空 dict，不阻塞启动、不阻断工具调用。
    """
    path = PATHS.WEB_SEARCH_AUTH_FILE
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        _LOGGER.exception(f"[Web Search Auth] failed to read {path}; treating as empty credentials")
        return {}
    if not isinstance(data, dict):
        _LOGGER.error(f"[Web Search Auth] {path} top level is {type(data).__name__}, expected object; ignoring")
        return {}
    return data


def _update(mutate: Callable[[dict], None]) -> None:
    """写前先读并原子写回凭证文件；失败记日志后上抛。

    Args:
        mutate: 接收磁盘最新凭证表并原地修改本次改动。

    Raises:
        OSError: 写盘失败。
    """
    path = PATHS.WEB_SEARCH_AUTH_FILE
    try:
        update_json(path, mutate)
    except Exception:
        _LOGGER.exception(f"[Web Search Auth] write failed: {path}")
        raise


def save_api_key(provider: str, api_key: str) -> None:
    """写入 / 覆盖某提供方的 API key 并落盘（写前先读：只动该 provider 的条目）。

    Args:
        provider: 提供方名称。
        api_key: 要保存的 API key。

    Raises:
        OSError: 写盘失败。
    """
    def mutate(data: dict) -> None:
        data[provider] = {"api_key": api_key}

    _update(mutate)
    _LOGGER.info(f"[Web Search Auth] saved credential for {provider} to {PATHS.WEB_SEARCH_AUTH_FILE}")


def delete_api_key(provider: str) -> None:
    """删除某提供方的 API key（写前先读：只删该 provider 的条目；幂等）。

    文件里没有该项时为空操作、不写盘。

    Args:
        provider: 提供方名称。

    Raises:
        OSError: 写盘失败。
    """
    if provider not in load_api_keys():
        return
    _update(lambda data: data.pop(provider, None))
    _LOGGER.info(f"[Web Search Auth] removed credential for {provider} from {PATHS.WEB_SEARCH_AUTH_FILE}")
