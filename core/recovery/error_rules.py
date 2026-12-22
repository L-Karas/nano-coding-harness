"""错误规则表：加载 error_rules.json（provider -> {pattern: ErrorType}）并按 provider + 错误信息分类。

实现：规则表首次使用时懒加载一次并缓存（reset_error_rules() 清空）；pattern 是忽略大小写的正则，
按文件顺序返回首个命中的规则，provider 无规则或无命中时返回 UnRecoverable。非法条目在加载时记录日志：
类型名非法时按 UnRecoverable 处理，正则非法时丢弃该条，文件缺失 / JSON 语法错误 / 顶层结构非法时使用空规则表。
"""

import json
import re
from enum import Enum
from pathlib import Path
from typing import Optional

from core.shared.logger import get_logger

_LOGGER = get_logger(__name__)

DEFAULT_RULES_PATH: Path = Path(__file__).parent / "error_rules.json"


class ErrorType(Enum):
    RateLimit = "rate limit"
    ModelOverload = "model overload"
    PromptTooLong = "prompt too long"
    UnRecoverable = "unrecoverable"


# provider -> [(预编译正则, 错误类型)]，保持文件顺序（优先级）
RuleTable = dict[str, list[tuple[re.Pattern, ErrorType]]]

_RULES: Optional[RuleTable] = None  # 懒加载缓存，reset_error_rules() 清空


def _parse_rules(raw: dict) -> RuleTable:
    """把原始 JSON 解析为编译后的规则表；非法条目逐条记录日志。

    Args:
        raw: json.load 得到的顶层对象（provider -> {pattern: 类型名}）。

    Returns:
        provider → [(预编译正则, 错误类型)]，保持文件顺序。
    """
    table: RuleTable = {}
    for provider, mapping in raw.items():
        if not isinstance(mapping, dict):
            _LOGGER.error(f"[Error Rules] rules for provider {provider!r} is not an object, provider has no rules")
            continue
        entries: list[tuple[re.Pattern, ErrorType]] = []
        for pattern, type_name in mapping.items():
            try:
                compiled = re.compile(pattern, re.IGNORECASE)
            except re.error as e:
                _LOGGER.error(
                    f"[Error Rules] pattern {pattern!r} of provider {provider!r} is not a valid regex ({e}), dropped")
                continue
            try:
                error_type = ErrorType[type_name]
            except (KeyError, TypeError):
                _LOGGER.error(
                    f"[Error Rules] pattern {pattern!r} of provider {provider!r} uses unknown error type "
                    f"{type_name!r}, treated as UnRecoverable")
                error_type = ErrorType.UnRecoverable
            entries.append((compiled, error_type))
        table[provider] = entries
    return table


def load_error_rules(path: Optional[Path] = None) -> RuleTable:
    """从磁盘加载并缓存错误规则表；配置非法时仅记录日志，不抛出异常。

    Args:
        path: 规则文件路径；省略时用内置的 error_rules.json。

    Returns:
        编译后的规则表；文件缺失 / 语法错 / 顶层不是对象时为 ``{}``。
    """
    global _RULES
    source = path or DEFAULT_RULES_PATH
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        _LOGGER.exception(f"[Error Rules] failed to load {source}; all errors treated as UnRecoverable")
        _RULES = {}
        return _RULES
    if not isinstance(raw, dict):
        _LOGGER.error(
            f"[Error Rules] {source} top level is {type(raw).__name__}, expected object; "
            f"all errors treated as UnRecoverable")
        _RULES = {}
        return _RULES
    _RULES = _parse_rules(raw)
    return _RULES


def reset_error_rules() -> None:
    """清空懒加载缓存。"""
    global _RULES
    _RULES = None


def _current_rules() -> RuleTable:
    """取当前规则表；首次调用触发懒加载。"""
    return _RULES if _RULES is not None else load_error_rules()


def classify(provider: str, message: str) -> ErrorType:
    """按 provider 的规则表匹配错误信息，返回错误类型。

    Args:
        provider: 提供方名称（与 models.json 的 key 严格相等）。
        message: 错误信息文本。

    Returns:
        首个命中的 pattern 对应的错误类型；provider 无规则 / 无命中时为 ``UnRecoverable``。
    """
    for pattern, error_type in _current_rules().get(provider, []):
        if pattern.search(message):
            return error_type
    return ErrorType.UnRecoverable
