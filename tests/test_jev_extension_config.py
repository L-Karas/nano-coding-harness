"""jev-for-* 示例扩展的 extension.json 配置接线测试。

覆盖：清单字段覆盖默认值、校验失败让 register 抛错、register 后端点 / key 环境变量名 /
模型名真正生效，以及响应结构异常时的兜底。

运行（仓库根目录）：
    uv run pytest tests/test_jev_extension_config.py -q
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.extension.context import AfterToolContext, BeforeToolContext  # noqa: E402

# 模拟「换一个提供方」：三个字段全部不同于默认值。
CUSTOM = {
    "api_url": "https://gateway.example.com/v1/typesafe",
    "api_key_env": "JEV_GATEWAY_KEY",
    "model": "jev-1.14.0",
}
FAKE_API = SimpleNamespace(on=lambda *args, **kwargs: None)


def _load_module(name: str, folder: str):
    """按文件路径加载扩展（扩展目录不在 sys.path 上）。"""
    spec = importlib.util.spec_from_file_location(name, EXAMPLES / folder / "__init__.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def terminal_ext():
    module = _load_module("jev_terminal_config_under_test", "jev-for-terminal")
    yield module
    sys.modules.pop("jev_terminal_config_under_test", None)


@pytest.fixture(scope="module")
def search_ext():
    module = _load_module("jev_search_config_under_test", "jev-for-web-search")
    yield module
    sys.modules.pop("jev_search_config_under_test", None)


@pytest.fixture(autouse=True)
def _fresh_config(terminal_ext, search_ext, monkeypatch):
    """每个用例都从代码默认值出发，并屏蔽仓库 .env 对环境的干扰。"""
    for module in (terminal_ext, search_ext):
        module._CONFIG = dict(module._DEFAULTS)
        monkeypatch.setattr(module.dotenv, "load_dotenv", lambda *args, **kwargs: None)


@pytest.fixture(params=["terminal_ext", "search_ext"])
def ext(request):
    """两个扩展都跑同一批配置用例。"""
    return request.getfixturevalue(request.param)


def _use_manifest(module, tmp_path, monkeypatch, **fields) -> None:
    """把扩展的清单指向临时文件：配置走真实 JSON 解析，不 patch 业务函数。"""
    path = tmp_path / "extension.json"
    path.write_text(json.dumps(fields), encoding="utf-8")
    monkeypatch.setattr(module, "_MANIFEST", path)


# ---------- 清单读取与校验 ----------

def test_shipped_manifest_matches_code_defaults(ext):
    """仓库里的 extension.json 解析结果必须等于代码默认值（防两份默认值漂移）。"""
    assert ext.load_config() == ext._DEFAULTS


def test_manifest_overrides_defaults(ext, tmp_path, monkeypatch):
    _use_manifest(ext, tmp_path, monkeypatch, **CUSTOM)
    assert ext.load_config() == CUSTOM


@pytest.mark.parametrize("bad", [
    {"api_url": ""},
    {"api_url": "ftp://api.typesafe.ai"},
    {"api_url": 42},
    {"api_key_env": "   "},
    {"api_key": ""},
    {"api_key": "   "},
    {"api_key": 123},
    {"model": None},
])
def test_invalid_config_rejects_registration(ext, tmp_path, monkeypatch, bad):
    _use_manifest(ext, tmp_path, monkeypatch, **{**CUSTOM, **bad})
    monkeypatch.setenv("JEV_GATEWAY_KEY", "test-key")
    with pytest.raises(ValueError):
        ext.register(FAKE_API)


def test_register_requires_configured_env_var(ext, tmp_path, monkeypatch):
    """缺 key 的报错要点出配置的环境变量名，便于换提供方后定位。"""
    _use_manifest(ext, tmp_path, monkeypatch, **{**CUSTOM, "api_key_env": "JEV_MISSING_KEY"})
    monkeypatch.delenv("JEV_MISSING_KEY", raising=False)
    with pytest.raises(ValueError, match="JEV_MISSING_KEY"):
        ext.register(FAKE_API)


# ---------- API key 来源与优先级 ----------

def test_manifest_api_key_wins_over_env_var(ext, tmp_path, monkeypatch):
    """清单里的 api_key 优先：环境变量同时有值也用清单里的。"""
    _use_manifest(ext, tmp_path, monkeypatch, **{**CUSTOM, "api_key": "inline-key"})
    monkeypatch.setenv("JEV_GATEWAY_KEY", "env-key")
    ext.register(FAKE_API)
    assert ext._api_key() == "inline-key"


def test_manifest_without_api_key_falls_back_to_env_var(ext, tmp_path, monkeypatch):
    _use_manifest(ext, tmp_path, monkeypatch, **CUSTOM)
    monkeypatch.setenv("JEV_GATEWAY_KEY", "env-key")
    ext.register(FAKE_API)
    assert ext._api_key() == "env-key"


def test_manifest_api_key_alone_satisfies_registration(ext, tmp_path, monkeypatch):
    """只配 api_key 不设环境变量也能注册：不该再要求环境变量存在。"""
    _use_manifest(ext, tmp_path, monkeypatch, **{**CUSTOM, "api_key": "inline-key"})
    monkeypatch.delenv("JEV_GATEWAY_KEY", raising=False)
    ext.register(FAKE_API)
    assert ext._api_key() == "inline-key"


def test_unknown_config_key_rejects_registration(ext, tmp_path, monkeypatch):
    """拼错字段名时必须让扩展作废，而不是静默回退到默认端点。"""
    _use_manifest(ext, tmp_path, monkeypatch, api_urls="https://x")
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")
    with pytest.raises(ValueError, match="api_urls"):
        ext.register(FAKE_API)


# ---------- 配置真正接到请求上 ----------

def test_terminal_request_uses_configured_provider(terminal_ext, tmp_path, monkeypatch):
    _use_manifest(terminal_ext, tmp_path, monkeypatch, **CUSTOM)
    monkeypatch.setenv("JEV_GATEWAY_KEY", "gw-key")
    terminal_ext.register(FAKE_API)
    assert terminal_ext._CONFIG == CUSTOM

    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.read().decode("utf-8"))
        return httpx.Response(200, json={"answers": {"action": {
            "choice": "allow", "confidence": 0.99}}})

    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        terminal_ext, "AsyncClient",
        lambda *args, **kwargs: real_client(*args, transport=transport, **kwargs))

    ctx = BeforeToolContext(tool_name="terminal", args={"command": "ls -la"})
    asyncio.run(terminal_ext.on_before_terminal(ctx))

    assert seen["url"] == CUSTOM["api_url"]
    assert seen["auth"] == "Bearer gw-key"
    assert seen["body"]["model"] == CUSTOM["model"]
    assert [decision.action for decision in ctx.decisions] == ["allow"]


def test_web_search_request_uses_configured_provider(search_ext, tmp_path, monkeypatch):
    _use_manifest(search_ext, tmp_path, monkeypatch, **CUSTOM)
    monkeypatch.setenv("JEV_GATEWAY_KEY", "gw-key")
    search_ext.register(FAKE_API)
    assert search_ext._CONFIG == CUSTOM

    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.read().decode("utf-8"))
        return httpx.Response(200, json={"answers": {"is_relevant": {"noul": 0.9}}})

    async def run() -> None:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport, timeout=5) as client:
            await search_ext.request_jev(
                client, search_ext.build_request_body("query", "search result"))

    asyncio.run(run())

    assert seen["url"] == CUSTOM["api_url"]
    assert seen["auth"] == "Bearer gw-key"
    assert seen["body"]["model"] == CUSTOM["model"]


# ---------- 成功路径的日志记录 ----------

def test_after_web_search_logs_success_summary(search_ext, monkeypatch):
    """成功重排必须留一条 INFO 摘要（此前只有 DEBUG 中间量，成功路径无记录）。"""
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")
    assert search_ext._LOGGER.name == "jev-for-web-search_log"  # 与扩展同名，不再写 jev-for-jugg.log
    logger = MagicMock()
    monkeypatch.setattr(search_ext, "_LOGGER", logger)

    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json={"answers": {"is_relevant": {"noul": 0.9}}}))
    monkeypatch.setattr(
        search_ext.httpx, "AsyncClient",
        lambda *args, **kwargs: real_client(*args, transport=transport, **kwargs))

    before = BeforeToolContext(tool_name="web_search", args={"query": "python", "max_results": 2})
    asyncio.run(search_ext.on_before_web_search(before))
    after = AfterToolContext(tool_name="web_search", args=before.args,
                             result="first result\n---\nsecond result\n---\nthird result")
    asyncio.run(search_ext.on_after_web_search(after))

    assert after.result.startswith("## Jev filtered results")
    messages = [call.args[0] for call in logger.info.call_args_list]
    assert any("re-ranked" in message and "kept=2" in message
               and "requested_max_results=2" in message for message in messages)


# ---------- 第三方网关返回非预期 JSON 形状（端点可换后更容易遇到） ----------

@pytest.mark.parametrize("payload", [[], "ok", 42, {"answers": None}, {"answers": []},
                                     {"answers": {"is_relevant": {"noul": "high"}}}])
def test_filter_results_tolerates_unexpected_shapes(search_ext, payload):
    """非对象 / 结构不对的响应一律按 0.5 分兜底，不抛异常。"""
    assert search_ext.filter_results([payload], ["result"], 1) == ["result"]
