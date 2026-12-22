"""web search API key 的落盘读写：``.nano-harness/.web_search_auth.json``。

文件结构与模型凭证 ``.auth.json`` 同形（``{provider: {"api_key": ...}}``），但独立成文件：
模型注册表（core.client）与本模块互不读写对方的凭证，新增搜索提供方也不影响模型侧。
读文件是唯一真源：每次现读磁盘，不做进程内缓存——配置 / 删除后下一次调用即生效。
"""

from __future__ import annotations

import json

from core.config import PATHS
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


def _save(data: dict[str, dict]) -> None:
    """整份回写凭证文件（UTF-8 / 中文不转义 / 4 空格缩进，同模型注册表）。

    Args:
        data: 要写入的完整凭证表。

    Raises:
        OSError: 写盘失败（目录不可写等），由调用方处理。
    """
    path = PATHS.WEB_SEARCH_AUTH_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.write_text(json.dumps(data, ensure_ascii=False, indent=4), encoding="utf-8")
    except Exception:
        _LOGGER.exception(f"[Web Search Auth] write failed: {path} ({len(data)} provider(s))")
        raise


def save_api_key(provider: str, api_key: str) -> None:
    """写入 / 覆盖某提供方的 API key 并落盘。

    Args:
        provider: 提供方名称。
        api_key: 要保存的 API key。

    Raises:
        OSError: 写盘失败（透传 _save）。
    """
    data = load_api_keys()
    data[provider] = {"api_key": api_key}
    _save(data)
    _LOGGER.info(f"[Web Search Auth] saved credential for {provider} to {PATHS.WEB_SEARCH_AUTH_FILE}")


def delete_api_key(provider: str) -> None:
    """删除某提供方的 API key（幂等：文件里没有该项时为空操作、不写盘）。

    Args:
        provider: 提供方名称。

    Raises:
        OSError: 写盘失败（透传 _save）。
    """
    data = load_api_keys()
    if data.pop(provider, None) is None:
        return
    _save(data)
    _LOGGER.info(f"[Web Search Auth] removed credential for {provider} from {PATHS.WEB_SEARCH_AUTH_FILE}")
