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


# ---------- 内置 error_rules.json 的分类 ----------
# 各 provider 均按其官方错误码文档配置：
#   Deepseek   api-docs.deepseek.com/quick_start/error_codes/            （按 HTTP 状态码匹配）
#   Qwen       docs.bailian.console.aliyun.com/zh/model-studio/error-code（按错误码 / error.type 标识匹配）
#   Z.AI       docs.bigmodel.cn/cn/api/api-code                          （按业务错误码匹配）
#   Kimi       platform.kimi.com/docs/api/errors                         （按 error.type 标识匹配）
#   Xiaomi     mimo.mi.com/docs/zh-CN/api/guidance/error-codes           （按 HTTP 状态码匹配）
#   MiniMax    platform.minimax.cn/docs/api-reference/errorcode          （按数字错误码匹配）
# 重叠串见下方优先级用例。

BUILTIN_CASES = [
    # Deepseek（官方错误码文档）：408 / 429 → RateLimit；500 / 503 / 504 → ModelOverload；
    # 413 → PromptTooLong；400 / 401 / 402 / 422 → UnRecoverable；其余 UnRecoverable
    ("Deepseek", "Error code: 400 - Invalid Format", ErrorType.UnRecoverable),
    ("Deepseek", "Error code: 401 - Authentication Fails", ErrorType.UnRecoverable),
    ("Deepseek", "Error code: 402 - Insufficient Balance", ErrorType.UnRecoverable),
    ("Deepseek", "Error code: 408 - Request Timeout", ErrorType.RateLimit),
    ("Deepseek", "Error code: 413 - Request Too Large", ErrorType.PromptTooLong),
    ("Deepseek", "Error code: 422 - Invalid Parameters", ErrorType.UnRecoverable),
    ("Deepseek", "Error code: 429 - Rate Limit Reached", ErrorType.RateLimit),
    ("Deepseek", "Error code: 500 - Server Error", ErrorType.ModelOverload),
    ("Deepseek", "Error code: 503 - Server Overloaded", ErrorType.ModelOverload),
    ("Deepseek", "Error code: 504 - Gateway Timeout", ErrorType.ModelOverload),
    ("Deepseek", "Connection reset by peer", ErrorType.UnRecoverable),
    # Qwen（官方错误码文档）：按错误码 / error.type 标识匹配；429 限流类 → RateLimit，5xx 服务类 → ModelOverload
    ("Qwen", "Error code: 429 - {'error': {'type': 'limit_requests', "
             "'message': 'Requests rate limit exceeded, please try again later.'}}",
     ErrorType.RateLimit),
    ("Qwen", "Error code: 429 - {'error': {'code': 'Throttling.RateQuota', "
             "'message': 'You have exceeded your request limit.'}}",
     ErrorType.RateLimit),
    ("Qwen", "Error code: 429 - {'error': {'code': 'Throttling.AllocationQuota', "
             "'message': 'Allocated quota exceeded, please increase your quota limit.'}}",
     ErrorType.RateLimit),
    ("Qwen", "Error code: 429 - {'error': {'code': 'Throttling.BurstRate', "
             "'message': 'Request rate increased too quickly.'}}",
     ErrorType.RateLimit),
    ("Qwen", "Error code: 429 - {'error': {'code': 'Throttling.Concurrency', "
             "'message': 'Too many concurrent requests.'}}",
     ErrorType.RateLimit),
    ("Qwen", "Error code: 429 - {'error': {'code': 'Throttling.data_inspection', "
             "'message': 'Output inspection rate limit exceeded.'}}",
     ErrorType.RateLimit),
    ("Qwen", "Error code: 429 - {'error': {'code': 'insufficient_quota', "
             "'message': 'You exceeded your current quota, please check your plan and billing details.'}}",
     ErrorType.RateLimit),
    ("Qwen", "Error code: 429 - {'error': {'type': 'rate_limit_exceeded', "
             "'message': 'Running requests reach the limit 112'}}",
     ErrorType.RateLimit),
    ("Qwen", "Error code: 500 - {'error': {'code': 'InternalError', "
             "'message': 'An internal error has occured, please try again later.'}}",
     ErrorType.ModelOverload),
    ("Qwen", "Error code: 500 - {'error': {'code': 'internal_error', 'message': 'Internal server error!'}}",
     ErrorType.ModelOverload),
    ("Qwen", "Error code: 500 - {'error': {'code': 'SystemError', "
             "'message': 'An system error has occured, please try again later.'}}",
     ErrorType.ModelOverload),
    ("Qwen", "Error code: 500 - {'error': {'code': 'ModelServiceFailed', "
             "'message': 'Failed to request model service.'}}",
     ErrorType.ModelOverload),
    ("Qwen", "Error code: 500 - {'error': {'code': 'RequestTimeOut', "
             "'message': 'Request timed out, please try again later.'}}",
     ErrorType.ModelOverload),
    ("Qwen", "Error code: 503 - {'error': {'code': 'ServiceUnavailable', 'message': 'Server is shutting down'}}",
     ErrorType.ModelOverload),
    ("Qwen", "Error code: 503 - {'error': {'code': 'service_unavailable', 'message': 'Server is shutting down'}}",
     ErrorType.ModelOverload),
    ("Qwen", "Error code: 503 - {'error': {'code': 'ModelUnavailable', "
             "'message': 'Model is unavailable, please try again later.'}}",
     ErrorType.ModelOverload),
    ("Qwen", "Error code: 504 - {'error': {'code': 'timeout.data_inspection', 'message': 'Output inspection timed out.'}}",
     ErrorType.ModelOverload),
    ("Qwen", "Error code: 400 - {'error': {'code': 'context_length_exceeded', "
             "'message': 'Request validation failed: request->getInputTokenNum() must be smaller than "
             "max_model_seq_len_, 200000 vs 131072'}}",
     ErrorType.PromptTooLong),
    ("Qwen", "Error code: 400 - {'error': {'code': 'InvalidParameter', "
             "'message': 'Range of max_tokens should be [1, 8192]'}}",
     ErrorType.UnRecoverable),
    ("Qwen", "Error code: 400 - {'error': {'type': 'invalid_request_error', "
             "'message': 'you must provide a model parameter.'}}",
     ErrorType.UnRecoverable),
    ("Qwen", "Error code: 400 - {'error': {'code': 'invalid_parameter_error', "
             "'message': 'The product is not activated'}}",
     ErrorType.UnRecoverable),
    ("Qwen", "Error code: 400 - {'error': {'code': 'DataInspectionFailed', "
             "'message': 'Input data may contain inappropriate content.'}}",
     ErrorType.UnRecoverable),
    ("Qwen", "Error code: 429 - {'error': {'code': 'Arrearage', "
             "'message': 'Access denied, please make sure your account is in good standing.'}}",
     ErrorType.UnRecoverable),
    ("Qwen", "Error code: 401 - {'error': {'code': 'InvalidApiKey', 'message': 'Invalid API-key provided.'}}",
     ErrorType.UnRecoverable),
    ("Qwen", "Error code: 401 - {'error': {'type': 'invalid_api_key', 'message': 'Incorrect API key provided.'}}",
     ErrorType.UnRecoverable),
    ("Qwen", "Error code: 403 - {'error': {'code': 'AccessDenied', 'message': 'Access denied.'}}",
     ErrorType.UnRecoverable),
    ("Qwen", "Error code: 404 - {'error': {'code': 'ModelNotFound', 'message': 'Model not exist.'}}",
     ErrorType.UnRecoverable),
    ("Qwen", "Error code: 400 - {'error': {'code': 'InternalError.Algo.InvalidParameter', "
             "'message': 'Repetitive tool calls detected in the conversation history.'}}",
     ErrorType.UnRecoverable),
    ("Qwen", "Error code: 502 - {'error': {'code': 'internal_error.data_inspection', "
             "'message': 'Output inspection service unavailable.'}}",
     ErrorType.ModelOverload),
    ("Qwen", "Error code: 500 - {'error': {'code': 'not_implemented', 'message': 'unsupported scalar type'}}",
     ErrorType.UnRecoverable),
    ("Qwen", "Error code: 429 - {'error': {'code': 'BudgetLimitExceeded', "
             "'message': 'The budget configured in Budget Management has been exhausted.'}}",
     ErrorType.UnRecoverable),
    ("Qwen", "Error code: 400 - {'error': {'code': 'unknown_code', 'message': 'unknown'}}",
     ErrorType.UnRecoverable),
    # Z.AI（官方错误码文档）：业务错误码 + `Error code: 500` HTTP 兜底
    ("Z.AI", "Error code: 429 - {'error': {'code': '1302', 'message': '您的账户已达到速率限制，请您控制请求频率'}}",
     ErrorType.RateLimit),
    ("Z.AI", "Error code: 429 - {'error': {'code': '1308', 'message': '已达到 100 次 每分钟 的使用上限'}}",
     ErrorType.RateLimit),
    ("Z.AI", "Error code: 429 - {'error': {'code': '1310', 'message': '您已达到每周/每月使用上限'}}",
     ErrorType.RateLimit),
    ("Z.AI", "Error code: 429 - {'error': {'code': '1305', 'message': '该模型当前访问量过大，请您稍后再试'}}",
     ErrorType.ModelOverload),
    ("Z.AI", "Error code: 500 - {'error': {'code': '1200', 'message': 'API 调用失败'}}",
     ErrorType.ModelOverload),
    ("Z.AI", "Error code: 500 - {'error': {'code': '1230', 'message': 'API 调用流程出错'}}",
     ErrorType.ModelOverload),
    ("Z.AI", "Error code: 500 - {'error': {'code': '1234', 'message': '网络错误，错误id：xxx'}}",
     ErrorType.ModelOverload),
    ("Z.AI", "Error code: 500 - {'error': {'message': '内部错误'}}", ErrorType.ModelOverload),
    ("Z.AI", "Error code: 400 - {'error': {'code': '1261', 'message': 'Prompt 超长'}}", ErrorType.PromptTooLong),
    ("Z.AI", "Error code: 429 - {'error': {'code': '1113', 'message': '您的账户已欠费，请充值后重试'}}",
     ErrorType.UnRecoverable),
    ("Z.AI", "Error code: 400 - {'error': {'code': '1214', 'message': '${field} 参数非法'}}",
     ErrorType.UnRecoverable),
    ("Z.AI", "Error code: 400 - {'error': {'code': '1211', 'message': '模型不存在，请检查模型代码'}}",
     ErrorType.UnRecoverable),
    ("Z.AI", "Error code: 400 - {'error': {'code': '1221', 'message': 'API 已下线'}}", ErrorType.UnRecoverable),
    ("Z.AI", "Error code: 400 - {'error': {'code': '1301', 'message': '系统检测到输入或生成内容可能包含不安全或敏感内容'}}",
     ErrorType.UnRecoverable),
    ("Z.AI", "Error code: 401 - {'error': {'code': '1000', 'message': '身份验证失败'}}", ErrorType.UnRecoverable),
    ("Z.AI", "Error code: 401 - {'error': {'code': '1001', 'message': 'Header 中未收到 Authentication 参数'}}",
     ErrorType.UnRecoverable),
    ("Z.AI", "Error code: 401 - {'error': {'code': '1003', 'message': 'Authentication Token 已过期'}}",
     ErrorType.UnRecoverable),
    ("Z.AI", "Error code: 403 - {'error': {'code': '1220', 'message': '您无权访问 xxx'}}", ErrorType.UnRecoverable),
    ("Z.AI", "Error code: 429 - {'error': {'code': '1309', 'message': '您的 GLM Coding Plan 套餐已到期'}}",
     ErrorType.UnRecoverable),
    ("Z.AI", "Error code: 429 - {'error': {'code': '1311', 'message': '当前订阅套餐暂未开放 glm-x 权限'}}",
     ErrorType.UnRecoverable),
    ("Z.AI", "Error code: 429 - {'error': {'code': '1313', 'message': '您的账户当前使用模式不符合公平使用策略'}}",
     ErrorType.UnRecoverable),
    ("Z.AI", "Error code: 429 - {'error': {'code': '1316', 'message': '已达到 5 小时使用上限。主账号余额不足'}}",
     ErrorType.UnRecoverable),
    ("Z.AI", "Error code: 429 - {'error': {'code': '1321', 'message': '已达到 7 天使用上限，且已达企业级月消费上限'}}",
     ErrorType.UnRecoverable),
    ("Z.AI", "Connection reset", ErrorType.UnRecoverable),
    # Z.AI GLM Coding Plan：与 Z.AI 同一套业务错误码
    ("Z.AI GLM Coding Plan", "Error code: 429 - {'error': {'code': '1302', 'message': '您的账户已达到速率限制'}}",
     ErrorType.RateLimit),
    ("Z.AI GLM Coding Plan", "Error code: 500 - {'error': {'code': '1234', 'message': '网络错误'}}",
     ErrorType.ModelOverload),
    ("Z.AI GLM Coding Plan", "Error code: 429 - {'error': {'code': '1309', 'message': '您的 GLM Coding Plan 套餐已到期'}}",
     ErrorType.UnRecoverable),
    # Kimi（官方错误码文档）：按 error.type 区分（429 同时覆盖过载 / 额度 / 限流三类）
    ("Kimi", "Error code: 429 - {'error': {'type': 'rate_limit_reached_error', 'message': 'RPM limit reached'}}",
     ErrorType.RateLimit),
    ("Kimi", "Error code: 499 - {'error': {'type': 'client_closed_request'}}", ErrorType.RateLimit),
    ("Kimi", "Error code: 429 - {'error': {'type': 'engine_overloaded_error', "
             "'message': 'The engine is currently overloaded, please try again later'}}",
     ErrorType.ModelOverload),
    ("Kimi", "Error code: 500 - {'error': {'type': 'server_error'}}", ErrorType.ModelOverload),
    ("Kimi", "Error code: 500 - {'error': {'type': 'unexpected_output'}}", ErrorType.ModelOverload),
    ("Kimi", "Error code: 503 - {'error': {'type': 'server_unavailable'}}", ErrorType.ModelOverload),
    ("Kimi", "Error code: 504 - <html><title>504 Gateway Time-out</title></html>", ErrorType.ModelOverload),
    ("Kimi", "Error code: 400 - {'error': {'type': 'invalid_request_error', "
             "'message': 'Input token length too long'}}",
     ErrorType.PromptTooLong),
    ("Kimi", "Error code: 429 - {'error': {'type': 'exceeded_current_quota_error', "
             "'message': 'account balance insufficient'}}",
     ErrorType.UnRecoverable),
    ("Kimi", "Error code: 400 - {'error': {'type': 'content_filter', "
             "'message': 'The request was rejected because it was considered high risk'}}",
     ErrorType.UnRecoverable),
    ("Kimi", "Error code: 400 - {'error': {'type': 'invalid_request_error', "
             "'message': 'Invalid purpose: xxx'}}",
     ErrorType.UnRecoverable),
    ("Kimi", "Error code: 401 - {'error': {'type': 'invalid_authentication_error'}}", ErrorType.UnRecoverable),
    ("Kimi", "Error code: 401 - {'error': {'type': 'incorrect_api_key_error'}}", ErrorType.UnRecoverable),
    ("Kimi", "Error code: 403 - {'error': {'type': 'permission_denied_error'}}", ErrorType.UnRecoverable),
    ("Kimi", "Error code: 404 - {'error': {'type': 'resource_not_found_error'}}", ErrorType.UnRecoverable),
    ("Kimi", "timeout", ErrorType.UnRecoverable),
    # Xiaomi MiMo / Token Plan（官方错误码文档）：429 → RateLimit；500 / 503 → ModelOverload；
    # 400 / 401 / 402 / 403 / 404 / 421 → UnRecoverable；其余 UnRecoverable
    ("Xiaomi MiMo", "Error code: 400 - 格式错误", ErrorType.UnRecoverable),
    ("Xiaomi MiMo", "Error code: 401 - 认证失败", ErrorType.UnRecoverable),
    ("Xiaomi MiMo", "Error code: 402 - 余额不足", ErrorType.UnRecoverable),
    ("Xiaomi MiMo", "Error code: 403 - 拒绝访问", ErrorType.UnRecoverable),
    ("Xiaomi MiMo", "Error code: 404 - 资源未找到", ErrorType.UnRecoverable),
    ("Xiaomi MiMo", "Error code: 421 - 内容拦截", ErrorType.UnRecoverable),
    ("Xiaomi MiMo", "Error code: 429 - 请求超限", ErrorType.RateLimit),
    ("Xiaomi MiMo", "Error code: 500 - 服务器失败", ErrorType.ModelOverload),
    ("Xiaomi MiMo", "Error code: 503 - 服务器故障", ErrorType.ModelOverload),
    ("Xiaomi MiMo", "timeout", ErrorType.UnRecoverable),
    ("Xiaomi MiMo Token Plan", "Error code: 429 - 请求超过频率限制，额度耗尽", ErrorType.RateLimit),
    ("Xiaomi MiMo Token Plan", "Error code: 500 - 服务器失败", ErrorType.ModelOverload),
    ("Xiaomi MiMo Token Plan", "Error code: 503 - 服务器故障", ErrorType.ModelOverload),
    ("Xiaomi MiMo Token Plan", "Error code: 402 - 余额不足", ErrorType.UnRecoverable),
    ("Xiaomi MiMo Token Plan", "timeout", ErrorType.UnRecoverable),
    # MiniMax / Token Plan（官方错误码文档）：按数字错误码匹配（两侧加数字边界防误伤）
    ("MiniMax", "Error code: 429 - {'base_resp': {'status_code': 1002, 'status_msg': '请求频率超限'}}",
     ErrorType.RateLimit),
    ("MiniMax", "Error code: 400 - {'base_resp': {'status_code': 1001, 'status_msg': '请求超时'}}",
     ErrorType.RateLimit),
    ("MiniMax", "Error code: 429 - {'base_resp': {'status_code': 1045, 'status_msg': '任务并发数超限'}}",
     ErrorType.RateLimit),
    ("MiniMax", "Error code: 429 - {'base_resp': {'status_code': 2046, 'status_msg': 'Token 用量增长超限'}}",
     ErrorType.RateLimit),
    ("MiniMax", "Error code: 429 - {'base_resp': {'status_code': 2064, 'status_msg': '服务集群负载较高'}}",
     ErrorType.ModelOverload),
    ("MiniMax", "Error code: 500 - {'base_resp': {'status_code': 1000, 'status_msg': '未知错误'}}",
     ErrorType.ModelOverload),
    ("MiniMax", "Error code: 500 - {'base_resp': {'status_code': 1024, 'status_msg': '内部错误'}}",
     ErrorType.ModelOverload),
    ("MiniMax", "Error code: 500 - {'base_resp': {'status_code': 1033, 'status_msg': '系统错误/下游服务错误'}}",
     ErrorType.ModelOverload),
    ("MiniMax", "Error code: 500 - {'base_resp': {'status_code': 2066, 'status_msg': '请求处理超时'}}",
     ErrorType.ModelOverload),
    ("MiniMax", "Error code: 500 - {'base_resp': {'status_code': 2160, 'status_msg': '语音识别服务暂时不可用'}}",
     ErrorType.ModelOverload),
    ("MiniMax", "Error code: 401 - {'base_resp': {'status_code': 1004, 'status_msg': '未授权'}}",
     ErrorType.UnRecoverable),
    ("MiniMax", "Error code: 402 - {'base_resp': {'status_code': 1008, 'status_msg': '余额不足'}}",
     ErrorType.UnRecoverable),
    ("MiniMax", "Error code: 400 - {'base_resp': {'status_code': 2013, 'status_msg': '参数错误'}}",
     ErrorType.UnRecoverable),
    ("MiniMax", "Error code: 400 - {'base_resp': {'status_code': 20132, 'status_msg': '语音克隆参数错误'}}",
     ErrorType.UnRecoverable),
    ("MiniMax", "Error code: 400 - {'base_resp': {'status_code': 1039, 'status_msg': 'Token 限制'}}",
     ErrorType.UnRecoverable),
    ("MiniMax", "Error code: 429 - {'base_resp': {'status_code': 1041, 'status_msg': '连接数限制'}}",
     ErrorType.UnRecoverable),
    ("MiniMax", "Error code: 402 - {'base_resp': {'status_code': 2053, 'status_msg': '积分不足'}}",
     ErrorType.UnRecoverable),
    ("MiniMax", "Error code: 400 - {'base_resp': {'status_code': 2069, 'status_msg': '模型已下线'}}",
     ErrorType.UnRecoverable),
    ("MiniMax", "Error code: 400 - {'base_resp': {'status_code': 9999, 'status_msg': 'unknown'}}",
     ErrorType.UnRecoverable),
    ("MiniMax", "Error code: 500 - {'trace_id': 210021}", ErrorType.UnRecoverable),  # 长数字里的 1002 不算命中
    ("MiniMax Token Plan", "Error code: 429 - {'base_resp': {'status_code': 2062, 'status_msg': '超出 M Plan 速率限制'}}",
     ErrorType.RateLimit),
    ("MiniMax Token Plan", "Error code: 429 - {'base_resp': {'status_code': 2056, 'status_msg': '超出 M Plan 资源限制'}}",
     ErrorType.RateLimit),
    ("MiniMax Token Plan", "Error code: 500 - {'base_resp': {'status_code': 2047, 'status_msg': '连接数增长超限'}}",
     ErrorType.RateLimit),
    ("MiniMax Token Plan", "Error code: 403 - {'base_resp': {'status_code': 2057, 'status_msg': '非 M Plan 订阅 Key'}}",
     ErrorType.UnRecoverable),
    ("MiniMax Token Plan", "Error code: 403 - {'base_resp': {'status_code': 2061, 'status_msg': '当前套餐不支持该模型'}}",
     ErrorType.UnRecoverable),
    ("MiniMax Token Plan", "Error code: 400 - {'base_resp': {'status_code': 2068, 'status_msg': '当前套餐等级不支持该模型'}}",
     ErrorType.UnRecoverable),
    # 未配置规则的 provider：一律 UnRecoverable
    ("Tencent TokenHub", "Error code: 400 - bad request", ErrorType.UnRecoverable),
    ("SomeCustomProvider", "Error code: 429 - rate limit", ErrorType.UnRecoverable),
]


@pytest.mark.parametrize("provider,message,expected", BUILTIN_CASES)
def test_builtin_rules_classification(provider, message, expected):
    assert get_error_type(RuntimeError(message), provider) is expected


def test_builtin_rules_load_without_errors(log_recorder):
    assert classify("Deepseek", "anything") is ErrorType.UnRecoverable  # 未命中任何错误码 → 默认 UnRecoverable
    assert log_recorder.errors == []


def test_duplicated_provider_rules_stay_in_sync():
    """套餐变体与主 provider 共用同一份规则：JSON 里两份副本须一致（含顺序），防止只改一份造成漂移。"""
    raw = json.loads(error_rules.DEFAULT_RULES_PATH.read_text(encoding="utf-8"))
    for provider, variant in (
        ("Z.AI", "Z.AI GLM Coding Plan"),
        ("Xiaomi MiMo", "Xiaomi MiMo Token Plan"),
        ("MiniMax", "MiniMax Token Plan"),
    ):
        assert raw[provider] == raw[variant], f"{variant} 的规则与 {provider} 不一致"
        assert list(raw[provider]) == list(raw[variant]), f"{variant} 的规则顺序与 {provider} 不一致"


def test_builtin_rules_prefer_recoverable_on_overlap():
    """可恢复规则排在终态规则之前：同时含可恢复与终态标识时按可恢复处理（多重试，有 max_retries 上限）。"""
    assert get_error_type(
        RuntimeError("Error code: 429 - {'error': {'code': 'Throttling.RateQuota'}, "
                     "'detail': 'InvalidParameter'}"),
        "Qwen") is ErrorType.RateLimit
    assert get_error_type(
        RuntimeError("Error code: 500 - {'error': {'code': 'InternalError'}, 'detail': 'invalid_request_error'}"),
        "Qwen") is ErrorType.ModelOverload
    assert get_error_type(
        RuntimeError("Error code: 500 - internal error 400"), "Xiaomi MiMo") is ErrorType.ModelOverload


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

    assert get_error_type(RuntimeError(
        "Error code: 401 - {'error': {'type': 'invalid_authentication_error'}}")) is ErrorType.UnRecoverable
    assert get_error_type(RuntimeError(
        "Error code: 429 - {'error': {'type': 'rate_limit_reached_error'}}")) is ErrorType.RateLimit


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
    retry_msg = "Error code: 429 - {'error': {'type': 'rate_limit_reached_error'}}"

    async def fn():
        calls.append(1)
        raise ConnectionError(retry_msg)

    max_retries = error_recovery.CONFIGMANAGER.config.max_retries
    with pytest.raises(RuntimeError, match="Max retries") as exc_info:
        asyncio.run(with_retry_async(fn, provider="Kimi"))
    assert len(calls) == max_retries + 1, "初次调用 + max_retries 次重试"
    assert len(sleeps) == max_retries, "最后一次失败后不再睡眠"
    cause = exc_info.value.__cause__
    assert isinstance(cause, ConnectionError), "RuntimeError 须链上最后一次异常"
    assert retry_msg in str(exc_info.value), "最终错误信息须带根因文本"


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
            raise ConnectionError("Error code: 429 - {'error': {'type': 'rate_limit_reached_error'}}")
        raise ValueError("Error code: 400 - {'error': {'type': 'invalid_request_error'}}")

    with pytest.raises(ValueError, match="400"):
        asyncio.run(with_retry_async(fn, provider="Kimi"))
    assert len(calls) == max_retries + 1
