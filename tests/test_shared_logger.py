"""logger 的契约：preview / log_once、按天分目录、跨天切换、旧日期目录清理、LOG_DIR 跟随。"""
import logging
from pathlib import Path

from core.config import PATHS
from core.shared import daily_log_handler as daily_mod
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


def _detach_handlers(logger: logging.Logger) -> None:
    """测试收尾：摘除并关闭探测用 logger 的句柄，避免续写已还原/已删除的临时目录。"""
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()


def test_get_logger_rebinds_when_log_dir_changes(tmp_path, monkeypatch):
    """LOG_DIR 变更后 get_logger() 把后续记录写进新目录：句柄不再绑定首次调用时的目录。"""
    first, second = tmp_path / "first", tmp_path / "second"
    day = daily_mod.today()
    monkeypatch.setattr(PATHS, "LOG_DIR", first)
    logger = get_logger("log_dir_rebind_probe")
    logger.info("to-first")
    monkeypatch.setattr(PATHS, "LOG_DIR", second)
    assert get_logger("log_dir_rebind_probe") is logger
    logger.info("to-second")
    for handler in logger.handlers:
        handler.flush()
    first_text = (first / day / "log_dir_rebind_probe.log").read_text(encoding="utf-8")
    second_text = (second / day / "log_dir_rebind_probe.log").read_text(encoding="utf-8")
    _detach_handlers(logger)
    assert "to-first" in first_text and "to-second" not in first_text
    assert "to-second" in second_text and "to-first" not in second_text


def test_get_logger_reuses_single_handler_when_log_dir_unchanged(tmp_path, monkeypatch):
    """LOG_DIR 未变时同名重复调用复用同一个 logger 与单个 handler，不重复挂载。"""
    monkeypatch.setattr(PATHS, "LOG_DIR", tmp_path)
    logger = get_logger("idempotent_probe")
    handler = logger.handlers[0]
    assert get_logger("idempotent_probe") is logger
    assert logger.handlers == [handler]
    _detach_handlers(logger)


def test_logs_go_to_today_directory(tmp_path, monkeypatch):
    """记录落在 <LOG_DIR>/<YYYY-MM-DD>/<name>.log。"""
    monkeypatch.setattr(PATHS, "LOG_DIR", tmp_path)
    logger = get_logger("day_dir_probe")
    logger.info("hello-day")
    for handler in logger.handlers:
        handler.flush()
    path = tmp_path / daily_mod.today() / "day_dir_probe.log"
    _detach_handlers(logger)
    assert "hello-day" in path.read_text(encoding="utf-8")


def test_day_rollover_switches_directory_on_emit(tmp_path, monkeypatch):
    """跨天后后续记录写进新日期目录：emit 时切换，不做 rename。"""
    monkeypatch.setattr(PATHS, "LOG_DIR", tmp_path)
    monkeypatch.setattr(daily_mod, "today", lambda: "2026-01-01")
    logger = get_logger("day_rollover_probe")
    logger.info("day-one")
    monkeypatch.setattr(daily_mod, "today", lambda: "2026-01-02")
    logger.info("day-two")
    for handler in logger.handlers:
        handler.flush()
    _detach_handlers(logger)
    day_one = (tmp_path / "2026-01-01" / "day_rollover_probe.log").read_text(encoding="utf-8")
    day_two = (tmp_path / "2026-01-02" / "day_rollover_probe.log").read_text(encoding="utf-8")
    assert "day-one" in day_one and "day-two" not in day_one
    assert "day-two" in day_two and "day-one" not in day_two


def test_prune_keeps_latest_retention_days_directories(tmp_path, monkeypatch):
    """清理只保留最近 LOG_RETENTION_DAYS 个日期目录；非日期命名的目录不动。"""
    monkeypatch.setattr(PATHS, "LOG_DIR", tmp_path)
    monkeypatch.setattr(daily_mod, "today", lambda: "2026-01-12")
    for day in range(1, 13):
        (tmp_path / f"2026-01-{day:02d}").mkdir()
    (tmp_path / "keep-me").mkdir()
    logger = get_logger("prune_probe")
    _detach_handlers(logger)
    remaining = sorted(p.name for p in tmp_path.iterdir() if p.is_dir())
    assert "keep-me" in remaining
    kept_days = [n for n in remaining if n.startswith("2026-01-")]
    assert kept_days == [f"2026-01-{d:02d}" for d in range(3, 13)]
