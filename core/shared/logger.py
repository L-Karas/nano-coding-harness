"""日志门面：`get_logger()` 取按模块名命名的 logger（按天分目录落盘）、`log_once()`、`preview()`。

按天分目录的句柄与旧目录清理在 `core.shared.daily_log_handler`。
"""
import logging
import threading
from collections.abc import Mapping
from pathlib import Path

from core.shared.daily_log_handler import DailyFileHandler, prune_old_day_dirs

# 普通格式器（文件用，无颜色）
file_formatter = logging.Formatter(
    fmt='%(levelname)-8s  %(asctime)s  %(pathname)s:%(lineno)d  %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)

# log_once 的已记 key 集合：轮询 / 热路径用，进程内同一 key 只落一条
_ONCE_KEYS: set[str] = set()

# preview 的脱敏键名片段：dict 里命中这些片段的键，值一律换成 <redacted>
_SENSITIVE_KEY_PARTS = ("api_key", "apikey", "token", "secret", "password", "authorization", "auth")

# 已由本模块建过 handler 的 logger 名（文件名去扩展名），供 rebind_loggers() 遍历
_BOUND_NAMES: set[str] = set()
_BIND_LOCK = threading.Lock()
_PREVIEW_LIMIT = 120  # preview 正文保留的字符数


def get_logger(module_name: str) -> logging.Logger:
    """按模块名返回 logger；同名调用幂等（不会重复挂 handler、重复写日志），并跟随 `PATHS.LOG_DIR`。

    PATHS 在函数体内延迟导入：core.config 是消息状态的唯一入口，而各模块（含
    core.config 自身）都可能在模块顶层拿 logger——把 import 放在这里，
    logger 才不反过来把 config 拖进导入链。

    日志落到当天的日期目录：`PATHS.LOG_DIR / <YYYY-MM-DD> / <name>.log`（跨天由
    DailyFileHandler 在 emit 时切换）。每次调用校验已挂 handler 的根目录是否等于当前
    `PATHS.LOG_DIR`：不一致（测试 monkeypatch `LOG_DIR`、`configure_mode()` 换 mode）就
    释放旧句柄并在新目录重建。建句柄时顺带清理超过保留天数的旧日期目录。

    Args:
        module_name: 模块名，取最后一段作为日志文件名；同名模块（不同包下重名）
            请显式传一个不重复的名字，否则会共用同一个日志文件与 logger。

    Returns:
        已配置文件 handler 的 logger。
    """
    from core.config import PATHS

    name = module_name.split(".")[-1]
    logger = logging.getLogger(f"{name}_log")
    log_dir = Path(PATHS.LOG_DIR)
    with _BIND_LOCK:
        _BOUND_NAMES.add(name)
        handler = next((h for h in logger.handlers if isinstance(h, DailyFileHandler)), None)
        if handler is not None and handler.log_dir == log_dir:
            return logger
        # 根目录变更：只换掉本模块建的句柄（pytest 等外部临时挂上的 handler 不动）
        for old in [h for h in logger.handlers if isinstance(h, DailyFileHandler)]:
            logger.removeHandler(old)
            old.close()
        log_dir.mkdir(parents=True, exist_ok=True)  # 目录由 bootstrap 创建；防御直接使用本模块的场景
        file_handler = DailyFileHandler(name, log_dir)
        file_handler.setFormatter(file_formatter)
        logger.addHandler(file_handler)
        logger.setLevel(logging.DEBUG)
        logger.propagate = False
        prune_old_day_dirs(log_dir)  # 当天目录已建好：保留的 N 个日期目录包含当天
    return logger


def rebind_loggers() -> None:
    """按当前 `PATHS.LOG_DIR` 重建本模块已创建过的全部 logger 的文件句柄。

    改了 `PATHS.LOG_DIR` 之后调用：模块导入期已 get_logger 的 logger（如 core.config 自身）
    立即迁到新目录，不必等它的下一个 get_logger 调用才纠正。
    """
    for name in sorted(_BOUND_NAMES):
        get_logger(name)


def log_once(logger: logging.Logger, level: int, key: str, message: str) -> None:
    """同一 key 每个进程只记一条日志（轮询 / 热路径限流用，避免故障态刷屏）。

    Args:
        logger: 目标 logger。
        level: 标准 logging 级别（logging.WARNING 等）。
        key: 去重键，调用方自行拼成全局唯一（如 "tui.utils.cwd_failed"）。
        message: 日志正文。
    """
    if key in _ONCE_KEYS:
        return
    _ONCE_KEYS.add(key)
    logger.log(level, message)


def _is_sensitive_key(key: object) -> bool:
    """判断 dict 键名是否像凭证字段（api_key / token / authorization / secret ...）。

    Args:
        key: dict 的键。

    Returns:
        命中敏感片段时为 True。
    """
    lowered = str(key).lower()
    return any(part in lowered for part in _SENSITIVE_KEY_PARTS)


def _redact(value: object, depth: int = 0) -> object:
    """递归把 dict 里敏感键的值换成 <redacted>（最多下潜 4 层，防自引用）。

    Args:
        value: 任意值。
        depth: 当前递归深度。

    Returns:
        脱敏后的值；无法处理时原样返回。
    """
    if depth > 4:
        return value
    if isinstance(value, Mapping):
        return {key: ("<redacted>" if _is_sensitive_key(key) else _redact(item, depth + 1))
                for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(_redact(item, depth + 1) for item in value)
    return value


def preview(value: object) -> str:
    """把任意值压成「类型[长度] 内容前 ``_PREVIEW_LIMIT`` 字符」的单行摘要，供日志使用。

    永不抛异常：任何值都能安全打日志（含 __repr__ 自己会炸的对象）。dict 的敏感键
    （api_key / token / authorization / secret / password）值一律脱敏成 <redacted>，
    且脱敏先于截断。

    Args:
        value: 任意值。

    Returns:
        形如 ``str[5] hello`` / ``dict[1] {'api_key': '<redacted>'}`` / ``int[3] 123`` 的单行摘要。
    """
    try:
        safe = _redact(value)
        if isinstance(safe, (bytes, bytearray)):
            body = bytes(safe).decode("utf-8", "replace")
        elif isinstance(safe, str):
            body = safe
        else:
            body = repr(safe)
    except Exception:  # noqa: BLE001 - 打日志不能因为格式化失败而抛
        return f"<unpreviewable {type(value).__name__}>"

    flat = " ".join(str(body).split())  # 折行成单行，避免一条日志被拆成多行
    suffix = f"...(+{len(flat) - _PREVIEW_LIMIT})" if len(flat) > _PREVIEW_LIMIT else ""
    return (f"{type(value).__name__}[{len(value) if hasattr(value, '__len__') else len(flat)}] "
            f"{flat[:_PREVIEW_LIMIT]}{suffix}")
