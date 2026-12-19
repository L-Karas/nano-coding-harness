"""WebSearch 新增 max_results：schema 默认 10、4 个 provider 负载、arun 透传。"""
import asyncio

import pytest
from pydantic import ValidationError

import core.tools.web_search.web_search as web_search
from core.search_providers import configure_search_provider
from core.tools.web_search.web_search import WebSearch
from tests.support import FakeHttpxResponse, install_fake_ddgs, patch_httpx_post


def test_web_search_defaults_max_results_to_10():
    assert WebSearch.model_validate({"query": "q"}).max_results == 10
    schema = WebSearch.to_openai_tool()["function"]["parameters"]["properties"]["max_results"]
    assert schema["default"] == 10


def test_web_search_rejects_max_results_below_one():
    with pytest.raises(ValidationError):
        WebSearch.model_validate({"query": "q", "max_results": 0})


def test_firecrawl_search_sends_max_results_as_limit(monkeypatch):
    captured = patch_httpx_post(
        monkeypatch, web_search, FakeHttpxResponse({"success": True, "data": {"web": []}}))

    ok, _ = asyncio.run(web_search.firecrawl_search("q", max_results=3))

    assert ok is True
    assert captured["payload"]["limit"] == 3


def test_tavily_search_sends_max_results(monkeypatch):
    captured = patch_httpx_post(monkeypatch, web_search, FakeHttpxResponse({"results": []}))

    ok, _ = asyncio.run(web_search.tavily_search("q", max_results=4))

    assert ok is True
    assert captured["payload"]["max_results"] == 4


def test_exa_search_sends_max_results_as_numresults(monkeypatch):
    captured = patch_httpx_post(monkeypatch, web_search, FakeHttpxResponse({"results": []}))

    ok, _ = asyncio.run(web_search.exa_search("q", max_results=5))

    assert ok is True
    assert captured["payload"]["numResults"] == 5


def test_ddgs_search_sends_max_results(monkeypatch):
    fake = install_fake_ddgs(monkeypatch)

    ok, _ = asyncio.run(web_search.ddgs_search("q", max_results=6))

    assert ok is True
    assert fake.captured["max_results"] == 6


def test_run_web_search_async_passes_max_results_to_provider(monkeypatch):
    calls = {}

    async def fake_tavily(query, max_results=10):
        calls["tavily"] = (query, max_results)
        return True, "ok"

    configure_search_provider("tavily", "tvly-test")  # 只配了 tavily，firecrawl 跳过
    monkeypatch.setitem(web_search._SEARCH_FUNCS, "tavily", fake_tavily)

    result = asyncio.run(web_search.WebSearch(query="q", max_results=7).arun())

    assert result == "ok"
    assert calls["tavily"] == ("q", 7)
