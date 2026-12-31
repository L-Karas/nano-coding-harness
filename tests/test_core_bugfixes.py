"""core 重构回归：实现与意图不符的 5 处（rg 路径 NameError / grep 回退参数错位 /
cron 未知 job KeyError / 会话索引写失败 NameError / ddgs extract 返回类型不匹配）。"""
import asyncio
import shutil
import pytest

from core.runtime_context import ToolContext
from tests.support import install_fake_ddgs


def test_glob_async_with_ripgrep_lists_matches(monkeypatch, tmp_path):
    if not shutil.which("rg"):
        pytest.skip("ripgrep not installed")

    import core.tools.base_tools.glob as glob_mod

    monkeypatch.setattr(glob_mod, "has_ripgrep", lambda: True)
    monkeypatch.setattr(glob_mod, "WORKDIR", tmp_path)
    (tmp_path / "a.py").write_text("x", encoding="utf-8")

    assert "a.py" in asyncio.run(glob_mod.Glob(pattern="*.py").arun())
    assert asyncio.run(glob_mod.Glob(pattern="*.nope").arun()) == "(No matches)"


def test_glob_no_matches_placeholder(monkeypatch, tmp_path):
    import core.tools.base_tools.glob as glob_mod

    monkeypatch.setattr(glob_mod, "WORKDIR", tmp_path)
    assert glob_mod.Glob(pattern="*.nope").run() == "(No matches)"


def test_grep_async_python_fallback_searches(monkeypatch, tmp_path):
    import core.tools.base_tools.grep as grep_mod

    monkeypatch.setattr(grep_mod, "has_ripgrep", lambda: False)
    (tmp_path / "a.py").write_text("needle\n", encoding="utf-8")

    out = asyncio.run(grep_mod.Grep(pattern="needle", path=str(tmp_path)).arun(ToolContext(cwd=tmp_path)))

    assert "needle" in out


def test_grep_relative_path_resolves_against_tool_cwd(monkeypatch, tmp_path):
    """相对 path 按 tctx.cwd 解析（子代理可在自定义工作目录里 grep），不是进程 cwd。"""
    import core.tools.base_tools.grep as grep_mod

    monkeypatch.setattr(grep_mod, "has_ripgrep", lambda: False)
    (tmp_path / "a.py").write_text("needle\n", encoding="utf-8")

    out = asyncio.run(grep_mod.Grep(pattern="needle", path=".").arun(ToolContext(cwd=tmp_path)))

    assert "needle" in out


def test_cancel_unknown_cron_reports_not_found():
    from core.cron_scheduler import cancel_job

    assert cancel_job("cron-nonexistent") == "Job cron-nonexistent not found"


def test_session_write_failure_returns_false(monkeypatch, tmp_path):
    import core.config as config
    import core.context.session.session as session_module

    monkeypatch.setattr(config.PATHS, "SESSION_DIR", tmp_path)

    def _fail(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(session_module, "atomic_write_text", _fail)
    manager = session_module.SessionManager()
    manager.new_session()

    assert manager._update_session_messages(append=False) is False


def test_ddgs_extract_returns_content(monkeypatch):
    import core.tools.web_search.web_extract as web_extract

    install_fake_ddgs(monkeypatch)

    content = asyncio.run(web_extract.ddgs_extract("http://example.com"))

    assert content == "page text"
