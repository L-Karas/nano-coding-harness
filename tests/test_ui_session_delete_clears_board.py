"""删除当前会话时先交宿主接管：SessionPickerScreen 删除当前会话回调 on_delete_current(session_id)；
返回 False 时宿主已清板、弹窗继续删除并刷新；返回 True 时宿主接管（如关窗弹确认），弹窗停止本流程。"""
import core.tui.commands as commands
from core.tui import ui_textual
from core.tui.screens import SessionPickerScreen


class _Session:
    def __init__(self, sid, title="", timestamp="2026-01-01 00:00:00"):
        self.id = sid
        self.title = title
        self.timestamp = timestamp


class _FakeOptionList:
    """未挂载路径的 OptionList 替身：记录 set_options 的选项与高亮位置"""

    def __init__(self):
        self.options = []
        self.highlighted = None

    def set_options(self, options):
        self.options = list(options)


class _FakeManager:
    """与 SessionManager.delete_session 同契约：删当前会话会把 current_session 置空。"""

    def __init__(self, ids, current):
        self.sessions = [_Session(i) for i in ids]
        self.current_session = current

    def load_session_list(self):
        return list(self.sessions)

    def delete_session(self, sid):
        if self.current_session == sid:
            self.current_session = ""
        self.sessions = [s for s in self.sessions if s.id != sid]


def _picker(manager, calls, *, handled: bool = False):
    def _on_delete_current(sid):
        calls.append(("clear", sid))
        return handled

    scr = SessionPickerScreen(manager, on_delete_current=_on_delete_current)
    scr._reload = lambda: calls.append("reload")  # 未挂载：不查询部件
    return scr


def test_delete_current_session_clears_board_immediately():
    calls = []
    manager = _FakeManager(["s1", "s2"], current="s1")
    _picker(manager, calls)._delete_session("s1")
    assert calls == [("clear", "s1"), "reload"], "删除当前会话应立即清板，弹窗不必关闭"
    assert manager.current_session == ""

    calls.clear()
    manager = _FakeManager(["s1", "s2"], current="s1")
    _picker(manager, calls)._delete_session("s2")
    assert calls == ["reload"], "删除非当前会话不应动聊板"
    assert manager.current_session == "s1"


def test_delete_current_session_host_takeover_stops_flow():
    """宿主接管（返回 True，如关窗弹确认）：弹窗不再删除、不刷新列表。"""
    calls = []
    manager = _FakeManager(["s1", "s2"], current="s1")
    _picker(manager, calls, handled=True)._delete_session("s1")
    assert calls == [("clear", "s1")]
    assert manager.current_session == "s1"
    assert [s.id for s in manager.sessions] == ["s1", "s2"]


def test_delete_current_without_callback_is_noop():
    manager = _FakeManager(["s1", "s2"], current="s1")
    scr = SessionPickerScreen(manager)
    scr._reload = lambda: None
    scr._delete_session("s1")  # 未接线不应报错
    assert manager.current_session == ""


def test_list_emptied_renders_placeholder(monkeypatch):
    calls = []
    monkeypatch.setattr(commands, "render_sessions", lambda: calls.append("empty-card"))
    app = ui_textual.ChatApp(handle_query=lambda query: None)
    app._manager = _FakeManager([], current="")
    app._on_session_picked((None, True))
    assert calls == ["empty-card"]


def test_picker_search_matches_flattened_full_title():
    """存储的标题是完整内容（可含换行 / 超长）：搜索对压平后的整条标题匹配（与列表渲染一致）。"""
    manager = _FakeManager(["s1", "s2"], current="")
    manager.sessions = [
        _Session("s1", title="first line\nsecond   part of the long first user message"),
        _Session("s2", title="other"),
    ]
    scr = SessionPickerScreen(manager)
    fake = _FakeOptionList()
    scr._list = lambda: fake
    scr._query = "first line second part"
    scr._reload()
    assert [o.id for o in fake.options] == ["s1"]

    scr._query = "long first user message"
    scr._reload()
    assert [o.id for o in fake.options] == ["s1"], "按完整标题匹配（不受旧 30 字截断限制）"

    scr._query = "line\nsecond"
    scr._reload()
    assert [o.id for o in fake.options] == ["s1"], "跨换行的查询按压平后的标题匹配"
