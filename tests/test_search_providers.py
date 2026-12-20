"""web search 提供方配置模块（core.search_providers）：清单 / 落盘 / 状态机 / 不吃环境变量。

凭证文件与进程内自动禁用位由 tests/conftest.py 的 autouse fixture 每用例隔离复位。
"""
import asyncio
import json

import core.config as config
import core.tools.web_search.web_search as web_search
from core.search_providers import (
    configure_search_provider,
    disable_search_provider,
    get_search_api_key,
    get_search_provider_list,
    is_search_provider_enabled,
    unconfigure_search_provider,
)
from core.search_providers.registry import (
    CONFIGURABLE_PROVIDERS,
    get_search_provider_status,
    has_search_api_key,
)
from tests.support import FakeHttpxResponse, patch_httpx_post

_ENV_KEYS = ("FIRECRAWL_API_KEY", "TAVILY_API_KEY", "EXA_API_KEY", "BRAVE_SEARCH_API_KEY")


def _file_entries() -> dict:
    """当前凭证文件内容（文件还不存在时为空表）。"""
    path = config.PATHS.WEB_SEARCH_AUTH_FILE
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def test_configurable_list_is_firecrawl_tavily_exa_brave():
    assert CONFIGURABLE_PROVIDERS == ("Firecrawl", "Tavily", "Exa", "Brave Search")
    assert "ddgs" not in CONFIGURABLE_PROVIDERS  # 免 key，不进配置列表
    assert [name for name, _ in get_search_provider_list()] == list(CONFIGURABLE_PROVIDERS)


def test_missing_file_is_empty_config():
    assert not config.PATHS.WEB_SEARCH_AUTH_FILE.exists()
    assert get_search_provider_list() == [(name, "unconfigured") for name in CONFIGURABLE_PROVIDERS]
    assert get_search_api_key("Firecrawl") == ""
    assert not is_search_provider_enabled("Firecrawl")


def test_corrupt_file_is_treated_as_empty():
    config.PATHS.WEB_SEARCH_AUTH_FILE.write_text("{not json", encoding="utf-8")
    assert get_search_provider_list() == [(name, "unconfigured") for name in CONFIGURABLE_PROVIDERS]
    assert not is_search_provider_enabled("Tavily")

    config.PATHS.WEB_SEARCH_AUTH_FILE.write_text('["a list"]', encoding="utf-8")
    assert get_search_provider_list() == [(name, "unconfigured") for name in CONFIGURABLE_PROVIDERS]


def test_configure_writes_file_and_enables():
    configure_search_provider("Tavily", "tvly-123")

    assert _file_entries() == {"Tavily": {"api_key": "tvly-123"}}
    assert get_search_api_key("Tavily") == "tvly-123"
    assert has_search_api_key("Tavily") and is_search_provider_enabled("Tavily")
    assert get_search_provider_status("Tavily") == "configured"
    assert get_search_provider_status("Firecrawl") == "unconfigured"


def test_configure_overwrites_key_and_keeps_others():
    configure_search_provider("Tavily", "old")
    configure_search_provider("Exa", "exa-key")
    configure_search_provider("Tavily", "new")

    assert get_search_api_key("Tavily") == "new"
    assert get_search_api_key("Exa") == "exa-key"


def test_unconfigure_removes_entry_and_is_idempotent():
    configure_search_provider("Firecrawl", "fc-key")
    unconfigure_search_provider("Firecrawl")

    assert get_search_provider_status("Firecrawl") == "unconfigured"
    assert not is_search_provider_enabled("Firecrawl")
    assert "Firecrawl" not in _file_entries()

    unconfigure_search_provider("Firecrawl")  # 幂等：再删一次不报错
    unconfigure_search_provider("never-configured")


def test_auto_disable_is_in_memory_only_and_new_key_reenables():
    configure_search_provider("Exa", "exa-key")
    disable_search_provider("Exa")  # 401/403 后自动禁用

    assert get_search_provider_status("Exa") == "disabled"
    assert not is_search_provider_enabled("Exa")
    assert get_search_api_key("Exa") == "exa-key"  # key 仍在文件里
    assert _file_entries() == {"Exa": {"api_key": "exa-key"}}  # 禁用状态不落盘

    configure_search_provider("Exa", "exa-new-key")  # 重新填 key 即恢复
    assert get_search_provider_status("Exa") == "configured"
    assert is_search_provider_enabled("Exa")


def test_env_vars_are_ignored(monkeypatch):
    for name in _ENV_KEYS:
        monkeypatch.setenv(name, "from-env")

    assert get_search_provider_list() == [(name, "unconfigured") for name in CONFIGURABLE_PROVIDERS]
    assert get_search_api_key("Firecrawl") == ""
    assert not is_search_provider_enabled("Firecrawl")

    configure_search_provider("Firecrawl", "from-file")
    assert get_search_api_key("Firecrawl") == "from-file"  # 只认文件


def test_request_header_uses_configured_key_not_env(monkeypatch):
    monkeypatch.setenv("FIRECRAWL_API_KEY", "env-key")
    captured = patch_httpx_post(
        monkeypatch, web_search, FakeHttpxResponse({"success": True, "data": {"web": []}}))
    configure_search_provider("Firecrawl", "file-key")

    ok, _ = asyncio.run(web_search.firecrawl_search("q", max_results=1))

    assert ok is True
    assert captured["headers"]["Authorization"] == "Bearer file-key"


def test_arun_skips_unconfigured_and_uses_ddgs_fallback(monkeypatch):
    calls = []

    async def fake_firecrawl(query, max_results=10):
        calls.append("Firecrawl")
        return True, "fc-result"

    async def fake_ddgs(query, max_results=10):
        calls.append("ddgs")
        return True, "ddgs-result"

    monkeypatch.setitem(web_search._SEARCH_FUNCS, "Firecrawl", fake_firecrawl)
    monkeypatch.setattr(web_search, "ddgs_search", fake_ddgs)

    result = asyncio.run(web_search.WebSearch(query="q").arun())

    assert result == "ddgs-result"
    assert calls == ["ddgs"]  # 没配 key：付费提供方一个都不调
