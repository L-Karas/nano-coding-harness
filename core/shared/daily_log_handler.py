"""按天分目录的日志句柄：`<LOG_DIR>/<YYYY-MM-DD>/<name>.log`，跨天自动切目录，旧目录定期清理。

为什么不用标准库的 `RotatingFileHandler`：它的 rollover 依赖 `os.rename(name.log, name.log.1)`。
Windows 上被任一进程持有句柄的文件无法重命名，而多实例常驻是常态，rollover 必然 `PermissionError`；
且 `doRollover()` 已先 `close()` 自己的流，之后每条记录都会走 `handleError` 刷栈。
这里改为「跨天时 close 自己的流、open 新日期目录下的新文件」，不做 rename，多进程同时写也无竞态。
"""
import logging
import os
import re
import shutil
from datetime import date
from pathlib import Path

# 只保留最近这么多天的日期目录（按目录数量，不看绝对日期：长期不用后重启不会一次清空）
LOG_RETENTION_DAYS = 10

_DAY_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def today() -> str:
    """当天日期字符串（日志子目录名）；测试可 monkeypatch 本函数以模拟跨天。"""
    return date.today().isoformat()


def prune_old_day_dirs(log_dir: Path) -> None:
    """只保留最近 `LOG_RETENTION_DAYS` 个日期目录：更旧的 `<YYYY-MM-DD>` 子目录逐个删除。

    删除失败的（文件被其他进程持有等）静默跳过；非日期命名的目录与文件不碰。
    """
    try:
        day_dirs = sorted(p for p in Path(log_dir).iterdir()
                          if p.is_dir() and _DAY_DIR_RE.match(p.name))
    except OSError:
        return
    for old in day_dirs[:-LOG_RETENTION_DAYS]:
        shutil.rmtree(old, ignore_errors=True)


class DailyFileHandler(logging.FileHandler):
    """按天分目录的日志句柄：写到 `<log_dir>/<YYYY-MM-DD>/<log_name>.log`，跨天自动切目录。

    切换在 `emit()` 时按日期比对触发（`Handler.handle()` 已持有句柄锁，线程安全），
    只做 close + open，不做 rename。
    """

    def __init__(self, log_name: str, log_dir: Path) -> None:
        self.log_name = log_name
        self.log_dir = Path(log_dir)
        self._day = today()
        path = self._path_for(self._day)
        path.parent.mkdir(parents=True, exist_ok=True)
        super().__init__(path, encoding="utf-8")

    def _path_for(self, day: str) -> Path:
        return self.log_dir / day / f"{self.log_name}.log"

    def emit(self, record: logging.LogRecord) -> None:
        day = today()
        if day != self._day:
            self._switch_day(day)
        super().emit(record)

    def _switch_day(self, day: str) -> None:
        """跨天：关闭前一天的句柄，改开新日期目录下的同名文件。"""
        path = self._path_for(day)
        path.parent.mkdir(parents=True, exist_ok=True)
        if self.stream:
            self.stream.close()
        self._day = day
        self.baseFilename = os.path.abspath(path)
        self.stream = self._open()
        prune_old_day_dirs(self.log_dir)
