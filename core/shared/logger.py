import logging
from collections.abc import Mapping

# 普通格式器（文件用，无颜色）
file_formatter = logging.Formatter(
    fmt='%(levelname)-8s  %(asctime)s  %(pathname)s:%(lineno)d  %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)

# log_once 的已记 key 集合：轮询 / 热路径用，进程内同一 key 只落一条
_ONCE_KEYS: set[str] = set()

# preview 的脱敏键名片段：dict 里命中这些片段的键，值一律换成 <redacted>
_SENSITIVE_KEY_PARTS = ("api_key", "apikey", "token", "secret", "password", "authorization", "auth")


def get_logger(module_name: str = ".log") -> logging.Logger:
    """按模块名返回 logger；同名调用幂等（不会重复挂 handler、重复写日志）。

    PATHS 在函数体内延迟导入：core.config 是消息状态的唯一入口，而各模块（含
    core.config 自身）都可能在模块顶层拿 logger——把 import 放在这里，
    logger 才不反过来把 config 拖进导入链。

    Args:
        module_name: 模块名，取最后一段作为日志文件名；同名模块（不同包下重名）
            请显式传一个不重复的名字，否则会共用同一个日志文件与 logger。

    Returns:
        已配置文件 handler 的 logger。
    """
    from core.config import PATHS

    name = module_name.split(".")[-1]
    logger = logging.getLogger(f"{name}_log")
    if not logger.handlers:
        PATHS.LOG_DIR.mkdir(parents=True, exist_ok=True)  # 目录由 bootstrap 创建；防御直接使用本模块的场景
        file_handler = logging.FileHandler(PATHS.LOG_DIR / f"{name}.log", encoding="utf-8")
        file_handler.setFormatter(file_formatter)
        logger.addHandler(file_handler)
        logger.setLevel(logging.DEBUG)
        logger.propagate = False
    return logger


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


def preview(value: object, limit: int = 120) -> str:
    """把任意值压成「类型[长度] 内容前 limit 字符」的单行摘要，供日志使用。

    永不抛异常：任何值都能安全打日志（含 __repr__ 自己会炸的对象）。dict 的敏感键
    （api_key / token / authorization / secret / password）值一律脱敏成 <redacted>，
    且脱敏先于截断。

    Args:
        value: 任意值。
        limit: 正文最多保留的字符数，超出部分折叠成 ...(+N)。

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
    suffix = f"...(+{len(flat) - limit})" if len(flat) > limit else ""
    return f"{type(value).__name__}[{len(value) if hasattr(value, '__len__') else len(flat)}] {flat[:limit]}{suffix}"
