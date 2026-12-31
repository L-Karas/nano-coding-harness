"""会话文件落盘格式：session-*.jsonl，一行一条消息，每条记录以换行结尾，无空行。"""
import json

import core.config as config


def _lines(session_manager):
    """当前会话文件 → 逐行解析出的消息列表（不含首行 session_meta 记录）。"""
    path = config.PATHS.SESSION_DIR / session_manager.current_session
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    return path, [record for record in records if record.get("type") != "session_meta"]


def test_session_file_is_jsonl(session_manager):
    session_manager.new_session()
    session_manager.add_message({"role": "user", "content": "u1"})
    session_manager.add_message({"role": "assistant", "content": "a1"})
    assert session_manager.current_session.endswith(".jsonl")

    path, messages = _lines(session_manager)
    text = path.read_text(encoding="utf-8")
    assert text.endswith("\n") and "\n\n" not in text, "每条记录以换行结尾，且不留空行"
    assert [message["content"] for message in messages] == ["u1", "a1"]


def test_rewrite_keeps_jsonl_shape(session_manager):
    session_manager.add_message({"role": "user", "content": "u1"})
    session_manager.update_messages(session_manager.load_messages())
    path, messages = _lines(session_manager)
    text = path.read_text(encoding="utf-8")
    assert text.endswith("\n") and "\n\n" not in text
    assert [message["content"] for message in messages] == ["u1"]
