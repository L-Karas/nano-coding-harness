"""SessionManager 契约：Message 货币、只读 current_session、reset()、load_messages 无写副作用、
load_session_list 只刷新元数据且内存里只保留当前会话的消息。"""
import json

import pytest

import core.config as config
from core.context.message import Message


def test_load_messages_without_session_is_pure_read(session_manager):
    assert session_manager.load_messages() == []
    assert session_manager.current_session == ""
    assert not (config.PATHS.SESSION_INDEX_FILE).exists(), "读不应落索引"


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
    rows = [json.loads(line) for line in config.PATHS.SESSION_INDEX_FILE.read_text(encoding="utf-8").splitlines()
            if line.strip()]
    assert rows[0]["title"] == "first", "落盘索引中的标题须为首条用户消息确定的固定标题"


def test_session_title_saves_full_content_without_truncation(session_manager):
    """标题保存完整内容（不截断）；显示端的截断由渲染按可用宽度处理。"""
    content = "a" * 50 + "\n" + "b" * 40
    session_manager.add_message({"role": "user", "content": content})

    assert session_manager.session_map[session_manager.current_session].title == content
    rows = [json.loads(line) for line in config.PATHS.SESSION_INDEX_FILE.read_text(encoding="utf-8").splitlines()
            if line.strip()]
    assert rows[0]["title"] == content, "落盘索引中的标题须为首条用户消息的完整内容"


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
    """当前会话的内存对象即最新：刷新索引不重建它、不覆盖标题时间戳、不动消息。"""
    session_manager.new_session()
    session_manager.add_message({"role": "user", "content": "u1"})
    sid = session_manager.current_session
    before = session_manager.session_map[sid]
    stamp = before.timestamp

    index_path = config.PATHS.SESSION_INDEX_FILE
    rows = [json.loads(line) for line in index_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    rows[0]["title"] = "stale"
    rows[0]["timestamp"] = "1999-01-01 00:00:00"
    index_path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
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
