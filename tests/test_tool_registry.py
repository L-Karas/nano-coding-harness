"""注册期校验：至少覆写 run / arun 之一；装配按 agent_type 过滤并支持 exclude。"""
import pytest

import core.mcp as mcp
from core.tools import assemble_tool_pool
from core.tools.tool_base import BaseTool
from core.tools.tool_pool import _validate_tool_class


def test_tool_without_implementation_is_rejected():
    class NoImpl(BaseTool):
        """No impl."""

    with pytest.raises(RuntimeError, match="neither run"):
        _validate_tool_class(NoImpl)


def test_tool_with_one_implementation_passes():
    class OnlyRun(BaseTool):
        """Only run."""

        def run(self, tctx=None):
            return "ok"

    _validate_tool_class(OnlyRun)


def test_assemble_filters_agent_type_and_exclude(monkeypatch):
    monkeypatch.setattr(mcp, "get_client_manager", lambda: None)  # 装配体内延迟导入，patch 定义处
    pool = assemble_tool_pool("sub-agent", exclude=frozenset({"terminal"}))
    names = [s["function"]["name"] for s in pool.schemas()]
    assert "read_file" in names
    assert "web_search" in names
    assert "terminal" not in names
    assert "save_memory" not in names     # main-only
    assert "update_memory" not in names
    assert "delete_memory" not in names
    assert "load_memory" not in names
