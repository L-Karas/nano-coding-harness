"""logger.preview / log_once 的契约：截断可读、敏感键脱敏、永不抛、log_once 进程内只记一条。"""
import logging
from pathlib import Path

from core.config import PATHS
from core.shared.logger import get_logger, log_once, preview


def test_preview_truncates_with_size_and_suffix():
    out = preview("x" * 200)
    assert out.startswith("str[200] ")
    assert out.endswith("...(+80)")
    assert len(out) < 200


def test_preview_redacts_sensitive_dict_keys_before_truncation():
    out = preview({"api_key": "sk-secret", "nested": {"authorization": "Bearer t"}, "path": "a.py"})
    assert "sk-secret" not in out
    assert "Bearer t" not in out
    assert "<redacted>" in out
    assert "a.py" in out


def test_preview_never_raises_on_hostile_repr():
    class Boom:
        def __repr__(self) -> str:
            raise RuntimeError("no repr")

    assert preview(Boom()) == "<unpreviewable Boom>"


def test_log_once_writes_only_first_message(tmp_path, monkeypatch):
    monkeypatch.setattr(PATHS, "LOG_DIR", tmp_path)  # 不在真实的 log/ 目录里留测试产物
    logger = get_logger("preview_log_once_probe")  # logger 不 propagate，直接读它自己的文件
    key = "test.shared_logger.once"
    log_once(logger, logging.WARNING, key, "first only")
    log_once(logger, logging.WARNING, key, "dropped")
    for handler in logger.handlers:
        handler.flush()
    text = Path(logger.handlers[0].baseFilename).read_text(encoding="utf-8")
    assert "first only" in text
    assert "dropped" not in text
