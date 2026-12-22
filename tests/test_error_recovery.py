"""错误恢复：外部规则表 error_rules.json 的加载 / 匹配，与 with_retry_async 的 handler 分发。"""
import asyncio
import json
from types import SimpleNamespace

import pytest

from core.recovery import error_recovery, error_rules
from core.recovery.error_recovery import (
    ErrorType,
    get_error_type,
    is_prompt_too_long_error,
    with_retry_async,
)
from core.recovery.error_rules import classify, load_error_rules, reset_error_rules


class _LogRecorder:
    """替代模块 logger：只记 error / exception 文本（真实 logger propagate=False，caplog 抓不到）。"""

    def __init__(self) -> None:
        self.errors: list[str] = []

    def error(self, msg, *args, **kwargs):
        self.errors.append(msg % args if args else str(msg))

    def exception(self, msg, *args, **kwargs):
        self.error(msg, *args, **kwargs)

    def info(self, msg, *args, **kwargs):
        pass


@pytest.fixture
def log_recorder(monkeypatch):
    recorder = _LogRecorder()
    monkeypatch.setattr(error_rules, "_LOGGER", recorder)
    return recorder


@pytest.fixture(autouse=True)
def _reset_rules():
    reset_error_rules()
    yield
    reset_error_rules()


@pytest.fixture
def write_rules(tmp_path):
    """把（dict 或原始文本）规则写进临时文件并加载；用例结束由 _reset_rules 清缓存。"""
    path = tmp_path / "rules.json"

    def write(data):
        path.write_text(
            data if isinstance(data, str) else json.dumps(data, ensure_ascii=False),
            encoding="utf-8",
        )
        return load_error_rules(path)

    return write


# ---------- 内置 error_rules.json：单信号串与旧 if 链逐分支等价 ----------
# 注意：重叠串（同时含可恢复与终态信号）不再与旧实现等价，见下方优先级用例。

PARITY_CASES = [
    # Deepseek: 含 "40" / "422" → UnRecoverable，其余一律 RateLimit
    ("Deepseek", "Error code: 400 - bad request", ErrorType.UnRecoverable),
    ("Deepseek", "Error code: 422 - unprocessable entity", ErrorType.UnRecoverable),
    ("Deepseek", "Error code: 429 - rate limit", ErrorType.RateLimit),
    ("Deepseek", "503 service unavailable", ErrorType.RateLimit),
    ("Deepseek", "Connection reset by peer", ErrorType.RateLimit),
    # Qwen: 429 含 bill → UnRecoverable；429 → RateLimit；500 / 503 → RateLimit；
    # "40" / 430 → UnRecoverable；其余 UnRecoverable
    ("Qwen", "Error code: 400 - invalid parameter", ErrorType.UnRecoverable),
    ("Qwen", "Error code: 404 - not found", ErrorType.UnRecoverable),
    ("Qwen", "Error code: 429 - account balance insufficient, bill overdue", ErrorType.UnRecoverable),
    ("Qwen", "Error code: 429 - too many requests", ErrorType.RateLimit),
    ("Qwen", "Error code: 430 - access denied", ErrorType.UnRecoverable),
    ("Qwen", "Error code: 500 - internal error", ErrorType.RateLimit),
    ("Qwen", "Error code: 503 - service unavailable", ErrorType.RateLimit),
    ("Qwen", "Request timeout", ErrorType.UnRecoverable),
    # Z.AI: 429 且 1302 / 1305 → RateLimit；429 其它 → UnRecoverable；
    # 400 且 1261 → PromptTooLong；400 其它 → UnRecoverable；401 / 403 / 500 → UnRecoverable
    ("Z.AI", "Error code: 429, 1302 rate limit reached", ErrorType.RateLimit),
    ("Z.AI", "Error code: 429, 1305 model overloaded", ErrorType.RateLimit),
    ("Z.AI", "Error code: 429, 1113 unknown error", ErrorType.UnRecoverable),
    ("Z.AI", "Error code: 400, 1261 prompt too long", ErrorType.PromptTooLong),
    ("Z.AI", "Error code: 400, 1214 invalid parameter", ErrorType.UnRecoverable),
    ("Z.AI", "Error code: 401 - unauthorized", ErrorType.UnRecoverable),
    ("Z.AI", "Error code: 403 - forbidden", ErrorType.UnRecoverable),
    ("Z.AI", "Error code: 500 - internal error", ErrorType.UnRecoverable),
    ("Z.AI", "Connection reset", ErrorType.UnRecoverable),
    # Kimi: 400 / 401 → UnRecoverable，其余 RateLimit
    ("Kimi", "Error code: 400 - bad request", ErrorType.UnRecoverable),
    ("Kimi", "Error code: 401 - unauthorized", ErrorType.UnRecoverable),
    ("Kimi", "Error code: 429 - rate limit", ErrorType.RateLimit),
    ("Kimi", "Error code: 503 - service unavailable", ErrorType.RateLimit),
    ("Kimi", "timeout", ErrorType.RateLimit),
    # Xiaomi MiMo / Token Plan: 429 / 500 / 503 → RateLimit；400~404 / 421 → UnRecoverable；其余 UnRecoverable
    ("Xiaomi MiMo", "Error code: 400 - bad request", ErrorType.UnRecoverable),
    ("Xiaomi MiMo", "Error code: 421 - misdirected request", ErrorType.UnRecoverable),
    ("Xiaomi MiMo", "Error code: 429 - rate limit", ErrorType.RateLimit),
    ("Xiaomi MiMo", "Error code: 500 - internal error", ErrorType.RateLimit),
    ("Xiaomi MiMo", "Error code: 503 - unavailable", ErrorType.RateLimit),
    ("Xiaomi MiMo", "timeout", ErrorType.UnRecoverable),
    ("Xiaomi MiMo Token Plan", "Error code: 402 - payment required", ErrorType.UnRecoverable),
    ("Xiaomi MiMo Token Plan", "Error code: 429 - rate limit", ErrorType.RateLimit),
    ("Xiaomi MiMo Token Plan", "timeout", ErrorType.UnRecoverable),
    # 旧 if 链没有覆盖的 provider：一律 UnRecoverable
    ("Z.AI GLM Coding Plan", "Error code: 429, 1302 rate limit reached", ErrorType.UnRecoverable),
    ("MiniMax", "Error code: 429 - rate limit", ErrorType.UnRecoverable),
    ("Tencent TokenHub", "Error code: 400 - bad request", ErrorType.UnRecoverable),
    ("SomeCustomProvider", "Error code: 429 - rate limit", ErrorType.UnRecoverable),
]


@pytest.mark.parametrize("provider,message,expected", PARITY_CASES)
def test_builtin_rules_match_legacy_classification(provider, message, expected):
    assert get_error_type(RuntimeError(message), provider) is expected


def test_builtin_rules_load_without_errors(log_recorder):
    assert classify("Deepseek", "anything") is ErrorType.RateLimit  # Deepseek 的 ".*" 默认项
    assert log_recorder.errors == []


def test_builtin_rules_prefer_recoverable_on_overlap():
    """可恢复规则排在终态规则之前：重叠串按可恢复处理（多重试，有 max_retries 上限）。"""
    assert get_error_type(
        RuntimeError("Error code: 429 - rate limit, request id 40"), "Qwen") is ErrorType.RateLimit
    assert get_error_type(
        RuntimeError("Error code: 500 - internal error 40"), "Qwen") is ErrorType.RateLimit
    assert get_error_type(
        RuntimeError("Error code: 500 - internal error 400"), "Xiaomi MiMo") is ErrorType.RateLimit


def test_builtin_rules_bill_exception_precedes_rate_limit():
    """例外限定规则紧挨其本体之前：429 且含 bill 仍判 UnRecoverable。"""
    assert get_error_type(
        RuntimeError("Error code: 429 - bill overdue"), "Qwen") is ErrorType.UnRecoverable


# ---------- 规则表加载 / 匹配语义 ----------

def test_first_match_wins_by_file_order(write_rules):
    write_rules({"P": {".*": "RateLimit", "429": "UnRecoverable"}})
    assert classify("P", "429") is ErrorType.RateLimit

    write_rules({"P": {"429": "UnRecoverable", ".*": "RateLimit"}})
    assert classify("P", "429") is ErrorType.UnRecoverable


def test_pattern_is_case_insensitive_regex(write_rules):
    write_rules({"P": {"rate\\s?limit": "RateLimit", ".*": "UnRecoverable"}})
    assert classify("P", "Rate Limit exceeded") is ErrorType.RateLimit
    assert classify("P", "RateLimit exceeded") is ErrorType.RateLimit


def test_no_pattern_matched_falls_back_to_unrecoverable(write_rules):
    write_rules({"P": {"429": "RateLimit"}})
    assert classify("P", "timeout") is ErrorType.UnRecoverable


def test_unknown_provider_falls_back_to_unrecoverable(write_rules):
    # 只给实际存在的 provider 写条目；没匹配到 provider → 代码直接返回 UnRecoverable，无 "*" 兜底项
    write_rules({"P": {"429": "RateLimit", ".*": "RateLimit"}})
    assert classify("Nobody", "Error code: 429") is ErrorType.UnRecoverable
    assert classify("Nobody", "timeout") is ErrorType.UnRecoverable


def test_empty_provider_entry_is_used_verbatim(write_rules):
    write_rules({"P": {}, "Q": {".*": "RateLimit"}})
    assert classify("P", "429") is ErrorType.UnRecoverable


def test_unknown_type_name_classifies_as_unrecoverable_and_logs_once(write_rules, log_recorder):
    write_rules({"P": {"boom": "RateLimt", ".*": "RateLimit"}})

    # 该条仍然命中（不往下掉进 ".*"），类型名非法 → fail-safe 的 UnRecoverable
    assert classify("P", "boom!") is ErrorType.UnRecoverable
    assert classify("P", "boom!") is ErrorType.UnRecoverable
    assert len(log_recorder.errors) == 1
    assert "RateLimt" in log_recorder.errors[0]
    assert "P" in log_recorder.errors[0]


def test_invalid_regex_is_dropped_and_logged(write_rules, log_recorder):
    write_rules({"P": {"[unclosed": "UnRecoverable", "boom": "PromptTooLong", ".*": "RateLimit"}})

    assert classify("P", "boom!") is ErrorType.PromptTooLong
    assert len(log_recorder.errors) == 1
    assert "[unclosed" in log_recorder.errors[0]


def test_missing_file_logs_and_yields_empty_table(tmp_path, log_recorder):
    assert load_error_rules(tmp_path / "nope.json") == {}
    assert log_recorder.errors != []
    assert classify("Deepseek", "429") is ErrorType.UnRecoverable


def test_malformed_json_logs_and_yields_empty_table(write_rules, log_recorder):
    assert write_rules("{not json") == {}
    assert log_recorder.errors != []
    assert classify("Deepseek", "429") is ErrorType.UnRecoverable


def test_non_object_top_level_logs_and_yields_empty_table(write_rules, log_recorder):
    assert write_rules(["429"]) == {}
    assert log_recorder.errors != []
    assert classify("Deepseek", "429") is ErrorType.UnRecoverable


def test_non_object_provider_entry_yields_no_rules(write_rules, log_recorder):
    write_rules({"P": ["429"], "Q": {".*": "RateLimit"}})
    assert classify("P", "429") is ErrorType.UnRecoverable
    assert log_recorder.errors != []


# ---------- get_error_type / is_prompt_too_long_error ----------

def test_provider_defaults_to_current_provider(monkeypatch):
    client = SimpleNamespace(current_provider="Kimi")
    monkeypatch.setattr(error_recovery, "shared_model_client", lambda: client)

    assert get_error_type(RuntimeError("Error code: 401")) is ErrorType.UnRecoverable
    assert get_error_type(RuntimeError("Error code: 429")) is ErrorType.RateLimit


def test_is_prompt_too_long_error(monkeypatch):
    client = SimpleNamespace(current_provider="Z.AI")
    monkeypatch.setattr(error_recovery, "shared_model_client", lambda: client)

    assert is_prompt_too_long_error(RuntimeError("Error code: 400, 1261 prompt too long")) is True
    assert is_prompt_too_long_error(RuntimeError("Error code: 429, 1302 rate limit")) is False


# ---------- handler 表与 with_retry_async ----------


def test_every_error_type_has_handler():
    assert set(error_recovery._HANDLERS) == set(ErrorType)
    assert error_recovery._HANDLERS[ErrorType.ModelOverload] is error_recovery._HANDLERS[ErrorType.RateLimit]


def test_retryable_error_sleeps_and_succeeds(monkeypatch):
    sleeps: list[float] = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(error_recovery.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(error_recovery, "retry_delay", lambda attempt: 2.5)

    calls: list[int] = []

    async def fn():
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("Error code: 429 - too many requests")
        return "ok"

    assert asyncio.run(with_retry_async(fn, provider="Qwen")) == "ok"
    assert len(calls) == 3
    assert sleeps == [2.5, 2.5]


@pytest.mark.parametrize("provider,message", [
    ("Deepseek", "Error code: 400 - bad request"),          # UnRecoverable
    ("Z.AI", "Error code: 400, 1261 prompt too long"),      # PromptTooLong
])
def test_terminal_error_reraises_original(provider, message):
    calls: list[int] = []

    async def fn():
        calls.append(1)
        raise ValueError(message)

    with pytest.raises(ValueError, match="400"):
        asyncio.run(with_retry_async(fn, provider=provider))
    assert len(calls) == 1


def test_exhausted_retries_raise_runtime_error_with_cause(monkeypatch):
    sleeps: list[float] = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(error_recovery.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(error_recovery, "retry_delay", lambda attempt: 0)

    calls: list[int] = []

    async def fn():
        calls.append(1)
        raise ConnectionError("Error code: 429 - rate limit")

    max_retries = error_recovery.CONFIGMANAGER.config.max_retries
    with pytest.raises(RuntimeError, match="Max retries") as exc_info:
        asyncio.run(with_retry_async(fn, provider="Kimi"))
    assert len(calls) == max_retries + 1, "初次调用 + max_retries 次重试"
    assert len(sleeps) == max_retries, "最后一次失败后不再睡眠"
    cause = exc_info.value.__cause__
    assert isinstance(cause, ConnectionError), "RuntimeError 须链上最后一次异常"
    assert "Error code: 429 - rate limit" in str(exc_info.value), "最终错误信息须带根因文本"


def test_terminal_error_on_last_attempt_reraises_original(monkeypatch):
    """重试额度用尽的最后一次尝试若遇到终态错误，仍按原异常上抛而非 Max retries。"""
    async def fake_sleep(seconds):
        pass

    monkeypatch.setattr(error_recovery.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(error_recovery, "retry_delay", lambda attempt: 0)
    max_retries = error_recovery.CONFIGMANAGER.config.max_retries
    calls: list[int] = []

    async def fn():
        calls.append(1)
        if len(calls) <= max_retries:
            raise ConnectionError("Error code: 429 - rate limit")
        raise ValueError("Error code: 400 - bad request")

    with pytest.raises(ValueError, match="400"):
        asyncio.run(with_retry_async(fn, provider="Kimi"))
    assert len(calls) == max_retries + 1
