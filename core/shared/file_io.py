"""文件落盘与换行风格：write / edit 共用同一套语义。

`atomic_write` 负责「临时文件 → 保留权限 → fsync → os.replace」与失败 / 中断时的清理；
`normalize_newlines` / `match_eol` 固定「读进来按 \n 处理，写回去按原文件风格」的约定；
`update_json` 是写前先读的 JSON 状态文件更新入口（不加锁，收敛并发丢失更新窗口）。
"""
import asyncio
import json
import os
import stat
from contextlib import suppress
from pathlib import Path
from typing import Any, Callable

import aiofiles

from core.runtime_context import ToolContext
from core.shared.logger import get_logger

_LOGGER = get_logger(__name__)
_POSIX = os.name == "posix"


def normalize_newlines(text: str) -> str:
    """CRLF → LF；单独出现的 \\r 不动（与 read_file 的换行归一保持一致）。

    Args:
        text: 原始文本。

    Returns:
        归一化换行后的文本。
    """
    return text.replace("\r\n", "\n")


def match_eol(text: str, source: str | None) -> str:
    """把 LF 文本改成 source 文件的换行风格；source 为 None（新建 / 读不到）时保持 LF。

    CRLF 行占多数就用 CRLF，平局与纯 LF 都算 LF（与 edit_file 的旧行为一致）。

    Args:
        text: 已按 LF 归一化的文本。
        source: 原文件内容；None 表示新建或读不到。

    Returns:
        适配目标换行风格的文本。
    """
    if source is None:
        return text
    crlf = source.count("\r\n")
    return text.replace("\n", "\r\n") if crlf > source.count("\n") - crlf else text


def _create_temp(path: Path) -> Path:
    """在目标目录内建独占临时文件。

    用 `open(..., "x")` 而不是 `mkstemp`：前者按 0o666&~umask 建文件，后者固定 0600，
    会让新建的产物对同机其他用户不可读。

    Args:
        path: 目标文件路径。

    Returns:
        同目录下新建的临时文件路径。

    Raises:
        FileExistsError: 连续尝试后仍无法创建临时文件。
    """
    for _ in range(100):
        tmp = path.with_name(f".{path.name}.{os.urandom(6).hex()}.tmp")
        try:
            open(tmp, "x").close()
            return tmp
        except FileExistsError:
            continue
    _LOGGER.warning(f"[File IO] temp file name collision exhausted after 100 tries: {path}")
    raise FileExistsError(f"cannot create a temp file next to {path}")


def _preserve_mode(src: Path, tmp: Path) -> None:
    """覆盖已有文件时把临时文件的 mode 改成原文件的（0755 脚本不能悄悄变成 0644/0600）。

    Windows 只有只读位，交给 os.replace 的报错处理即可。

    Args:
        src: 原文件路径。
        tmp: 临时文件路径。
    """
    if not _POSIX:
        return
    try:
        os.chmod(tmp, stat.S_IMODE(src.stat().st_mode))
    except FileNotFoundError:  # 新建文件：权限由 umask 决定
        pass
    except OSError as e:  # SMB / FUSE 上 chmod 常失败：不阻断写入，但要留痕，权限可能被放宽
        _LOGGER.warning(f"[File IO] keep mode failed for {src}: {e}")


async def atomic_write(path: Path, text: str, tctx: ToolContext | None = None) -> None:
    """把 text 原样写进 path（不做换行翻译，换行风格由调用方决定）。

    目标文件要么是旧内容、要么是新内容：进程中途被杀不会留下半截文件。

    Args:
        path: 目标文件路径。
        text: 要写入的文本。
        tctx: 运行时上下文；用于取消检查。

    Raises:
        OSError: 写入或替换失败。
    """
    tmp = None
    try:
        tmp = _create_temp(path)
        if tctx:
            tctx.raise_if_cancelled()
        async with aiofiles.open(tmp, mode="w", encoding="utf-8", newline="") as f:
            await f.write(text)
            await f.flush()
            # 写完才改 mode：原文件若只读（0444），先 chmod 会让这里的 open("w") 被拒
            _preserve_mode(path, tmp)
            await asyncio.to_thread(os.fsync, f.fileno())
        if tctx:
            tctx.raise_if_cancelled()
        os.replace(tmp, path)
    except OSError as e:
        _LOGGER.error(f"[File IO] atomic write failed: {path} ({type(e).__name__}: {e.strerror})")
        # 不把临时文件名漏给模型（Windows 的 PermissionError 会把 tmpXXX 带进 str(e)）
        raise OSError(f"cannot write {path}: {e.strerror or e}") from e
    finally:
        # 成功 replace 后这里已是 no-op；失败 / 中断时清掉残留。
        # 用 suppress 而非 missing_ok：Windows 上 unlink 可能报 PermissionError，不能顶掉正在传播的中断。
        if tmp is not None:
            with suppress(OSError):
                tmp.unlink()


def atomic_write_text(path: Path, text: str) -> None:
    """`atomic_write` 的同步版本，供启动 / UI 配置写回等无事件循环场景使用。

    Args:
        path: 目标文件路径。
        text: 要写入的文本。

    Raises:
        OSError: 写入或替换失败。
    """
    tmp = None
    try:
        tmp = _create_temp(path)
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            _preserve_mode(path, tmp)
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except OSError as e:
        _LOGGER.error(f"[File IO] atomic write (sync) failed: {path} ({type(e).__name__}: {e.strerror})")
        raise OSError(f"cannot write {path}: {e.strerror or e}") from e
    finally:
        if tmp is not None:
            with suppress(OSError):
                tmp.unlink()


def update_json(path: Path, mutate: Callable[[Any], None], default: Any = None) -> Any:
    """写前先读：读盘最新 JSON → 应用本次改动 → 原子写回。

    并发约定（不加锁）：每次写入都基于磁盘最新内容应用本次改动，不会把本进程的旧快照
    整份覆盖下去；读盘到 replace 之间仍有一个毫秒级窗口，不做跨进程互斥。

    Args:
        path: 目标 JSON 文件。
        mutate: 接收磁盘最新数据并原地修改本次改动（顶层为对象时改 dict，为数组时改 list）。
        default: 文件不存在或为空时的初始值；None 表示空对象 {}。

    Returns:
        写入后的完整数据。

    Raises:
        OSError: 读取或写入失败。
        json.JSONDecodeError: 文件内容不是合法 JSON。
    """
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raw = ""
    data = json.loads(raw) if raw.strip() else ({} if default is None else default)
    mutate(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=4))
    return data
