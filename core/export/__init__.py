"""会话导出（``/export``）：会话 → 自包含单文件 HTML（离线可开，无外部资源）。

公共入口：
- ``build_export(session, exported_at=None) -> str``：纯渲染（``exporter.py``；请求上下文取
  ``session.request_context``，没有记录时重建并标注）
- ``write_export(html_text, session_id, *, now=None) -> Path``：写入 ``PATHS.EXPORT_DIR``（``writer.py``）
- ``export_session(session) -> Path``：构建 + 写入（TUI ``/export`` 调用）

页面结构：头部元信息与 token 汇总 → System Prompt 卡片（前 10 行预览 + 展开）→ 可折叠工具定义 →
消息流（工具调用与结果合并成一张卡，diff 三色，长输出折叠，注入消息标记并折叠）。
"""
from core.export.exporter import build_export
from core.export.writer import export_session, write_export

__all__ = ["build_export", "export_session", "write_export"]
