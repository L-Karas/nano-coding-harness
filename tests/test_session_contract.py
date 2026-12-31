"""SessionManager 契约：Message 货币、只读 current_session、reset()、load_messages 无写副作用、
load_session_list 只刷新元数据且内存里只保留当前会话的消息；元数据在会话文件首行 session_meta。"""
import json
import os

import pytest

import core.config as config
from core.context.message import Message


def _meta_record(session_manager):
    """当前会话文件首行解析出的 session_meta 记录。"""
    path = config.PATHS.SESSION_DIR / session_manager.current_session
    return json.loads(path.read_text(encoding="utf-8").splitlines()[0])


def test_load_messages_without_session_is_pure_read(session_manager):
    assert session_manager.load_messages() == []
    assert session_manager.current_session == ""
    assert not list(config.PATHS.SESSION_DIR.glob("session-*.jsonl")), "读不应落会话文件"


def test_current_session_is_read_only(session_manager):
    with pytest.raises(AttributeError):
        session_manager.current_session = "session-x.jsonl"


def test_reset_clears_current_session(session_manager):
    session_manager.new_session()
    assert session_manager.current_session
    session_manager.reset()
    assert session_manager.current_session == ""
    assert session_manager.load_messages() == []


def test_session_title_set_by_first_user_message_and_then_fixed(session_manager):
    session_manager.add_message({"role": "user", "content": "first"})
    session_manager.add_message({"role": "user", "content": "second"})
    session_manager.add_message({"role": "user", "content": "third"})

    assert session_manager.session_map[session_manager.current_session].title == "first"
    meta = _meta_record(session_manager)
    assert meta["type"] == "session_meta" and meta["title"] == "first", \
        "会话文件首行 session_meta 的标题须为首条用户消息确定的固定标题"


def test_session_title_saves_full_content_without_truncation(session_manager):
    """标题保存完整内容（不截断）；显示端的截断由渲染按可用宽度处理。"""
    content = "a" * 50 + "\n" + "b" * 40
    session_manager.add_message({"role": "user", "content": content})

    assert session_manager.session_map[session_manager.current_session].title == content
    assert _meta_record(session_manager)["title"] == content, \
        "会话文件首行 session_meta 的标题须为首条用户消息的完整内容"


def test_synthetic_first_user_message_does_not_lock_title(session_manager):
    session_manager.add_message({"role": "user", "content": "<compacted_messages>\nsummary\n</compacted_messages>"})
    session_manager.add_message({"role": "user", "content": "real request"})
    session_manager.add_message({"role": "user", "content": "follow-up"})

    assert session_manager.session_map[session_manager.current_session].title == "real request"


def test_add_message_accepts_message_object_and_dict(session_manager):
    session_manager.add_message(Message(role="user", content="typed"))
    session_manager.add_message({"role": "assistant", "content": "plain"})
    messages = session_manager.load_messages()
    assert [(m.role, m.content) for m in messages] == [("user", "typed"), ("assistant", "plain")]


def test_update_messages_normalizes_and_keeps_objects(session_manager):
    session_manager.add_message({"role": "user", "content": "fix"})
    messages = session_manager.load_messages()
    assert all(isinstance(m, Message) for m in messages)
    messages[0].payload = [["+", 1, "line"]]
    session_manager.update_messages(messages)
    assert session_manager.load_messages()[0].payload == [["+", 1, "line"]]


def test_load_session_list_keeps_only_current_session_messages(session_manager):
    session_manager.new_session()
    session_manager.add_message({"role": "user", "content": "old"})
    old_id = session_manager.current_session

    session_manager.new_session()
    session_manager.add_message({"role": "user", "content": "u1"})
    session_manager.add_message({"role": "assistant", "content": "a1"})
    current_id = session_manager.current_session

    session_manager.load_session_list()

    assert [m.content for m in session_manager.load_messages()] == ["u1", "a1"], "刷新列表不得清空当前会话"
    assert session_manager.session_map[old_id].messages == [], "非当前会话的消息不留在内存"


def test_load_session_list_keeps_current_session_as_is(session_manager):
    """当前会话的内存对象即最新：刷新列表不重建它、不覆盖标题时间戳、不动消息。"""
    session_manager.new_session()
    session_manager.add_message({"role": "user", "content": "u1"})
    sid = session_manager.current_session
    before = session_manager.session_map[sid]
    stamp = before.timestamp

    path = config.PATHS.SESSION_DIR / sid
    lines = path.read_text(encoding="utf-8").splitlines()
    meta = json.loads(lines[0])
    meta["title"] = "stale"
    path.write_text("\n".join([json.dumps(meta, ensure_ascii=False), *lines[1:]]) + "\n",
                    encoding="utf-8")

    session_manager.load_session_list()

    session = session_manager.session_map[sid]
    assert session is before
    assert (session.title, session.timestamp) == ("u1", stamp)
    assert [m.content for m in session.messages] == ["u1"]


def test_message_roundtrip_preserves_all_fields(session_manager):
    session_manager.add_message(Message(
        role="assistant",
        content="a",
        reasoning_content="r",
        tool_calls=[{"id": "c1", "type": "function",
                                             "function": {"name": "read_file", "arguments": "{}"}}],
        usage={"total_tokens": 5},
        payload={"k": "v"},
    ))
    session_manager.reset()
    reloaded = session_manager.load_session(session_manager.session_map and next(iter(session_manager.session_map)))
    assert reloaded is not None
    message = reloaded.messages[0]
    assert message.reasoning_content == "r" and message.usage == {"total_tokens": 5}
    assert message.payload == {"k": "v"} and message.tool_calls[0]["id"] == "c1"


def test_load_session_list_reads_timestamp_from_session_meta(session_manager):
    """列表时间戳取 session_meta 的 timestamp，不读文件 mtime。"""
    session_manager.add_message({"role": "user", "content": "hello"})
    sid = session_manager.current_session
    path = config.PATHS.SESSION_DIR / sid
    meta = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    assert meta["timestamp"], "首行 session_meta 带会话时间戳"
    session_manager.reset()
    os.utime(path, (0, 0))  # 文件 mtime 改到与 meta 不同的时刻

    sessions = session_manager.load_session_list()

    assert [(s.id, s.timestamp) for s in sessions] == [(sid, meta["timestamp"])]


def test_load_session_list_drops_sessions_missing_from_disk(session_manager):
    session_manager.add_message({"role": "user", "content": "one"})
    sid = session_manager.current_session
    session_manager.reset()
    assert [s.id for s in session_manager.load_session_list()] == [sid]

    (config.PATHS.SESSION_DIR / sid).unlink()

    assert session_manager.load_session_list() == []
    assert sid not in session_manager.session_map


def test_session_file_starts_with_meta_record(session_manager):
    session_manager.add_message({"role": "user", "content": "hello"})
    path = config.PATHS.SESSION_DIR / session_manager.current_session
    lines = path.read_text(encoding="utf-8").splitlines()
    meta = json.loads(lines[0])
    assert meta["type"] == "session_meta" and meta["title"] == "hello"
    assert json.loads(lines[1])["content"] == "hello"


def test_meta_title_updated_after_synthetic_first_message(session_manager):
    """首条为合成消息时标题为空；首条真实用户消息到达后首行 meta 标题被更新。"""
    session_manager.add_message({"role": "user", "content": "<compacted_messages>\nsummary\n</compacted_messages>"})
    path = config.PATHS.SESSION_DIR / session_manager.current_session
    assert json.loads(path.read_text(encoding="utf-8").splitlines()[0])["title"] == ""

    session_manager.add_message({"role": "user", "content": "real request"})

    lines = path.read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[0])["title"] == "real request"
    assert len(lines) == 3, "meta + 两条消息"
