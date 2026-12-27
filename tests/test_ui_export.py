"""/export 指令：导出当前会话为自包含 HTML，toast 给出导出文件路径；
忙时 / 未接 manager / 无当前会话 / 空会话只提示，加载失败与写盘失败为 error toast。"""
from types import SimpleNamespace

import core.config as config
import core.export as export_mod
import core.tui.commands as commands
from core.context.request_context import RequestContext
from core.tui.ui_textual import ChatApp
from core.tui.utils import SLASH_COMMANDS
from tests.support import mark_busy

SESSION_ID = "session-2026-12-27_10-00-00-2746272e719545d78342a7fb5fe48234.jsonl"


class _FakeManager:
    """与 SessionManager 同契约（``/export`` 只用 ``current_session`` 与 ``load_session``）。"""

    def __init__(self, session=None, current_session=SESSION_ID):
        self._session = session
        self.current_session = current_session

    def load_session(self, session_id=""):
        return self._session


def _app(events):
    """不跑事件循环的 ChatApp：toast 打桩，返回 (app, events)。"""
    app = ChatApp(handle_query=lambda query: None, on_interrupt=lambda: None)
    app.notify = lambda message, title="", severity="information", **kw: events.append(
        ("notice", title, message, severity))
    return app


def _session(*messages, request_context=None):
    return SimpleNamespace(id=SESSION_ID, title="测试会话", messages=list(messages),
                           request_context=request_context)


def test_export_registered_right_after_fork():
    assert SLASH_COMMANDS[SLASH_COMMANDS.index("/fork") + 1] == "/export"
    assert commands._CommandFlow._OPENERS["/export"] == "_export_session"


def test_export_guards():
    events = []
    app = _app(events)
    message = SimpleNamespace(id="message-u1", content="hi")

    mark_busy(app, True)
    app._manager = _FakeManager(session=_session(message))
    app._export_session()  # 回合进行中：拒绝
    assert events == [("notice", "⏳ Busy", "Previous turn is still running, please wait…", "information")]

    events.clear()
    mark_busy(app, False)
    app._manager = None
    app._export_session()
    assert "unavailable" in events[-1][2]

    events.clear()
    app._manager = _FakeManager(session=_session(message), current_session="")
    app._export_session()
    assert "No current session" in events[-1][2] and events[-1][3] == "information"

    events.clear()
    app._manager = _FakeManager(session=_session())
    app._export_session()
    assert "empty" in events[-1][2] and events[-1][3] == "information"

    events.clear()
    app._manager = _FakeManager(session=None)
    app._export_session()
    assert events[-1][1] == "⚠️ Export" and events[-1][3] == "error"


def test_export_success_notifies_path(monkeypatch, tmp_path):
    events = []
    app = _app(events)
    message = SimpleNamespace(id="message-u1", content="hi")
    session = _session(message, request_context=RequestContext(system_prompt="S"))
    app._manager = _FakeManager(session=session)
    target = tmp_path / "out.html"
    calls = []

    def fake_export(exported):
        calls.append(exported)
        return target

    monkeypatch.setattr(export_mod, "export_session", fake_export)
    app._export_session()

    assert calls == [session]
    assert events[-1][1] == "📤 Export"
    assert str(target) in events[-1][2] and events[-1][3] == "information"


def test_export_failure_is_error_toast(monkeypatch):
    events = []
    app = _app(events)
    message = SimpleNamespace(id="message-u1", content="hi")
    app._manager = _FakeManager(session=_session(message))

    def boom(session):
        raise OSError("cannot write")

    monkeypatch.setattr(export_mod, "export_session", boom)
    app._export_session()
    assert events[-1][1] == "⚠️ Export" and events[-1][3] == "error"
    assert "cannot write" in events[-1][2]


def test_dispatch_query_routes_slash_export(monkeypatch, tmp_path):
    events = []
    app = _app(events)
    message = SimpleNamespace(id="message-u1", content="hi")
    app._manager = _FakeManager(session=_session(message))
    monkeypatch.setattr(export_mod, "export_session", lambda exported: tmp_path / "x.html")
    app._dispatch_query("/EXPORT")  # 指令大小写不敏感
    assert events[-1][1] == "📤 Export" and str(tmp_path / "x.html") in events[-1][2]


def test_export_writes_real_file_and_notifies_path(session_manager, tmp_path, monkeypatch):
    monkeypatch.setattr(config.PATHS, "EXPORT_DIR", tmp_path / "exports")
    session_manager.add_message({"role": "user", "content": "hello export"})
    session_manager.save_request_context(RequestContext(
        system_prompt="SYS PROMPT", tools=[], provider="p", model="m", thinking_level="high",
        max_tokens=1000))
    events = []
    app = _app(events)
    app._manager = session_manager

    app._export_session()

    assert events[-1][1] == "📤 Export"
    written = events[-1][2].split("Session exported to ", 1)[1]
    path = tmp_path / "exports" / written.replace("\\", "/").split("/")[-1]
    assert path.exists() and path.suffix == ".html"
    html = path.read_text(encoding="utf-8")
    assert "hello export" in html and "SYS PROMPT" in html
