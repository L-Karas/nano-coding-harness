"""导出文件的命名与写盘：``PATHS.EXPORT_DIR`` 下的 ``session-export-<时间>-<会话短 id>.html``。"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from core.config import PATHS
from core.export.exporter import build_export
from core.shared.file_io import atomic_write_text

if TYPE_CHECKING:  # 仅类型标注：写盘不依赖会话存储
    from core.context.session.session import Session


def _session_short_id(session_id: str) -> str:
    """从会话文件名取短 id（末段的 uuid 前 8 位）；不可用时回退 ``session``。

    Args:
        session_id: 会话文件名（``session-<ts>-<uuid>.jsonl``）。

    Returns:
        8 位短 id。
    """
    stem = Path(str(session_id)).stem
    tail = stem.rsplit("-", 1)[-1]
    return tail[:8] or "session"


def write_export(html_text: str, session_id: str, *, now: datetime | None = None) -> Path:
    """把导出 HTML 写入导出目录（``PATHS.EXPORT_DIR``），返回文件路径。

    文件名 ``session-export-<YYYY-MM-DD_HH-MM-SS>-<会话 uuid 前 8 位>.html``；同名已存在时追加
    ``-2`` / ``-3`` …，不覆盖既有导出文件。

    Args:
        html_text: ``build_export`` 的输出。
        session_id: 会话文件名。
        now: 导出时刻（决定文件名时间戳）；省略时取当前本地时间。

    Returns:
        写入后的导出文件路径。

    Raises:
        OSError: 写入失败。
    """
    export_dir = PATHS.EXPORT_DIR
    export_dir.mkdir(parents=True, exist_ok=True)
    stamp = (now or datetime.now()).strftime("%Y-%m-%d_%H-%M-%S")
    base = f"session-export-{stamp}-{_session_short_id(session_id)}"
    path = export_dir / f"{base}.html"
    suffix = 2
    while path.exists():
        path = export_dir / f"{base}-{suffix}.html"
        suffix += 1
    atomic_write_text(path, html_text)
    return path


def export_session(session: Session) -> Path:
    """构建并写入导出 HTML，返回导出文件路径（``/export`` 的完整动作）。

    Args:
        session: 会话对象（``load_session`` 的返回值，已带 ``request_context``）。

    Returns:
        导出文件路径。
    """
    return write_export(build_export(session), session.id)
