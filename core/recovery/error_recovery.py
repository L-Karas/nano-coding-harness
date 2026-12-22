"""错误恢复：按错误类型分发处理方法，可恢复错误指数退避重试。"""
import asyncio
import random
from typing import Awaitable, Callable

from core.client import shared_model_client
from core.config import CONFIGMANAGER
from core.recovery.error_rules import ErrorType, classify
from core.shared.logger import get_logger, preview

_LOGGER = get_logger(__name__)


class RecoveryState:

    def __init__(self) -> None:
        """初始化恢复状态计数。"""
        super().__init__()
        self.has_escalated = False
        self.recovery_count = 0
        # ---- 模型 overload fallback 字段  ----
        # 待 core/model/model.py 扩展出 fallback 模型能力后恢复：


def retry_delay(attempt: int) -> float:
    """计算第 attempt 次重试前的退避时间（指数增长 + 抖动）。

    Args:
        attempt: 重试序号（0 起始）。

    Returns:
        退避秒数，封顶 32 秒再加最多 25% 抖动。
    """
    base = min(CONFIGMANAGER.config.base_retry_delay_ms * (2 ** attempt), 32000) / 1000
    return base + random.randint(0, int(base * 0.25))


def get_error_type(error: Exception, provider: str = "") -> ErrorType:
    """按异常文本与 provider 查外部规则表分类错误；provider 空时取主 client 的当前 provider。

    Args:
        error: 捕获到的异常。
        provider: 提供方名称；空字符串表示自动取当前主模型。

    Returns:
        错误类型；规则表无匹配时一律 UnRecoverable。
    """
    current_provider = provider or shared_model_client().current_provider
    return classify(current_provider, str(error))


async def _handle_retry(error: Exception, attempt: int, max_retries: int) -> None:
    """可恢复错误：仍有重试额度时按退避时间等待，返回后由重试循环继续下一次调用；额度用尽时抛出 RuntimeError。

    Args:
        error: 捕获到的异常。
        attempt: 本次失败的尝试序号（0 起始）。
        max_retries: 最大重试次数。

    Raises:
        RuntimeError: 重试次数用尽；`__cause__` 为最后一次失败的原异常。
    """
    if attempt >= max_retries:
        _LOGGER.error(f"[Error Recovery] max retries ({max_retries}) exhausted at attempt {attempt}; "
                      f"giving up: {preview(str(error))}")
        raise RuntimeError(f"Max retries ({max_retries}) exceeded: {error}") from error
    delay = retry_delay(attempt)
    _LOGGER.warning(
        f"[Error Recovery] retry {attempt + 1}/{max_retries} after {delay:.1f}s")
    await asyncio.sleep(delay)


async def _handle_raise(error: Exception, attempt: int, max_retries: int) -> None:
    """终态错误：原样上抛（保留原回溯），不再重试。

    Args:
        error: 捕获到的异常。
        attempt: 本次失败的尝试序号（0 起始，未使用）。
        max_retries: 最大重试次数（未使用）。

    Raises:
        Exception: 传入的 error 本身。
    """
    _LOGGER.warning(f"[Error Recovery] non-retryable error at attempt {attempt}/{max_retries}; "
                    f"raising immediately: {preview(str(error))}")
    raise error


# 错误类型 -> 处理方法：规则表判定错误类型，本表决定处理方式
_HANDLERS: dict[ErrorType, Callable[[Exception, int, int], Awaitable[None]]] = {
    ErrorType.RateLimit: _handle_retry,
    ErrorType.ModelOverload: _handle_retry,  # fallback 模型能力未接入，暂与 RateLimit 共用同一处理方法
    ErrorType.PromptTooLong: _handle_raise,
    ErrorType.UnRecoverable: _handle_raise,
}


async def with_retry_async(fn: Callable, provider: str = ""):
    """在可恢复错误上按指数退避重试（最多 max_retries 次重试）；不可恢复错误立即上抛。

    Args:
        fn: 返回 awaitable 的调用。
        provider: 提供方名称；空字符串表示自动取当前主模型。

    Returns:
        fn 的成功返回值。

    Raises:
        Exception: 不可恢复错误 / PromptTooLong 原样上抛。
        RuntimeError: 达到最大重试次数仍失败，`__cause__` 为最后一次异常。
    """
    max_retries = CONFIGMANAGER.config.max_retries
    attempt = 0
    while True:
        try:
            result = await fn()
            if attempt:
                _LOGGER.info(f"[Error Recovery] call succeeded after {attempt} retry(ies)")
            return result
        except Exception as e:
            _LOGGER.exception(f"[Error Recovery] call failed at attempt {attempt}/{max_retries} "
                              f"(provider={provider or 'auto'})")
            error_type = get_error_type(e, provider)
            _LOGGER.info(f"[Error Recovery] classified {error_type.name} "
                         f"for provider={provider or 'auto'} at attempt {attempt}")
            await _HANDLERS[error_type](e, attempt, max_retries)
            attempt += 1


def is_prompt_too_long_error(e: Exception) -> bool:
    """判断异常是否为上下文超长错误。

    Args:
        e: 捕获到的异常。

    Returns:
        分类为 PromptTooLong 时为 True。
    """
    return get_error_type(e) == ErrorType.PromptTooLong
