"""会话导出：把一份 Session 渲染为自包含单文件 HTML（``/export``，ADR-0018）。

页面由 Python 侧预渲染静态 DOM（打开即见内容），内联一小段 JS 只做交互（折叠 / 搜索 / 过滤 / 大纲跳转 / 消息 id 复制）；
CSS / JS / 内容全部内联，无任何外部资源，可离线打开。消息里的不可信文本统一经 HTML 转义。

展示口径：
- 消息取自会话记录（保留 usage / diff / 推理等分析元数据，不做请求视图裁剪）；
- System Prompt、工具定义与模型参数取自会话文件里的请求上下文记录（``session.request_context``）；
  无记录时按导出时运行状态重建并在页面上显式标注「导出时重建，非模型当时实际收到的内容」。
"""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from core.context.message import (
    Message,
    content_text,
    is_injected_content,
    is_synthetic_content,
)
from core.context.request_context import RequestContext
from core.export.assets import CSS, JS
from core.export.markdown import escape_html as _esc
from core.export.markdown import render_markdown
from core.shared.logger import get_logger
from core.template import (
    INJECTION_MESSAGES_PREFIX,
    INJECTION_MESSAGES_SUFFIX,
    TOOL_ERROR_PREFIX,
)

if TYPE_CHECKING:  # 仅类型标注：避免渲染模块反向依赖会话存储
    from core.context.session.session import Session

_LOGGER = get_logger(__name__)

TOOL_OUTPUT_COLLAPSE_LINES = 20  # 工具输出 / diff 超过该行数时折叠（全文仍在 DOM 里）
TOOL_OUTPUT_PREVIEW_LINES = 10   # 折叠时展示的预览行数
SYSTEM_PREVIEW_LINES = 10        # System Prompt 卡片展示的预览行数
_TITLE_PREVIEW_CHARS = 80        # 页面标题 / 页签标题的渲染截断长度（标题存储为完整内容）
_ARG_SUMMARY_KEYS = ("command", "path", "file_path", "pattern", "url", "name", "query")


def _display_title(title: str) -> str:
    """渲染用会话标题：压平空白成单行，超长按 _TITLE_PREVIEW_CHARS 截断（追加 …）。

    Args:
        title: 会话标题（存储为完整内容）。

    Returns:
        单行标题（未做 HTML 转义）。
    """
    flat = " ".join(title.split())
    return flat[:_TITLE_PREVIEW_CHARS] + ("…" if len(flat) > _TITLE_PREVIEW_CHARS else "")


@dataclass
class _Stats:
    """导出统计（头部汇总与工具卡计数）。"""
    total_messages: int = 0
    user: int = 0
    assistant: int = 0
    tool_results: int = 0
    tool_calls: int = 0
    tool_errors: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    total_tokens: int = 0
    peak_prompt: int = 0
    first_ts: str = ""
    last_ts: str = ""
    tools: Counter = field(default_factory=Counter)

    def note_timestamp(self, timestamp: str) -> None:
        """记录消息时间戳：首条与末条构成会话时间范围。

        Args:
            timestamp: 消息时间戳（空串忽略）。
        """
        if not timestamp:
            return
        if not self.first_ts:
            self.first_ts = timestamp
        self.last_ts = timestamp

    def note_tool_result(self, failed: bool) -> None:
        """记录一条工具结果：累计结果数，失败时同时累计失败数。

        Args:
            failed: 该工具结果是否为失败。
        """
        self.tool_results += 1
        if failed:
            self.tool_errors += 1


@dataclass
class _OutlineItem:
    """大纲条目：锚点 id、角色、标签、工具是否失败（失败时标签以红色显示）。"""
    target: str
    role: str
    label: str
    error: bool = False


def _flatten(text: Any) -> str:
    """把空白压平为单行（不截断：可见区域的省略由 CSS 处理，原文完整保留在 DOM 内）。

    Args:
        text: 原始文本。

    Returns:
        单行文本。
    """
    return " ".join(str(text).split())


def _id_attr(anchor_id: str) -> str:
    """条目的 ``id`` 属性文本；空 id 不输出锚点。

    Args:
        anchor_id: 条目锚点 id。

    Returns:
        HTML 属性文本或空字符串。
    """
    return f' id="{_esc(anchor_id)}"' if anchor_id else ""


_USER_KIND_LABELS = {"injected": "Injected message", "synthetic": "Synthetic message"}


def _user_kind(content: Any) -> str:
    """用户消息分类：``user``（普通）/ ``injected``（注入）/ ``synthetic``（合成）。

    Args:
        content: 用户消息内容。

    Returns:
        分类名。
    """
    if is_injected_content(content):
        return "injected"
    if is_synthetic_content(content):
        return "synthetic"
    return "user"


def _injection_label(content: Any) -> str:
    """注入消息的大纲标签：去掉 ``<injection_messages>`` 包裹，取内部正文。

    Args:
        content: 用户消息内容。

    Returns:
        未转义的标签文本；内部正文为空时返回 ``injection message``。
    """
    text = content_text(content).strip()
    text = text.removeprefix(INJECTION_MESSAGES_PREFIX.strip())
    text = text.removesuffix(INJECTION_MESSAGES_SUFFIX.strip())
    return text.strip() or "injection message"


def _usage_numbers(usage: Any) -> tuple[int, int, int, int]:
    """从 usage dict 取 (prompt, completion, reasoning, total)；total 缺失时按 prompt+completion 补。

    Args:
        usage: assistant 消息的 usage。

    Returns:
        四个 token 数（均为非负整数）。
    """
    data = usage if isinstance(usage, dict) else {}

    def number(key: str) -> int:
        value = data.get(key)
        return int(value) if isinstance(value, (int, float)) and value > 0 else 0

    prompt, completion = number("prompt_tokens"), number("completion_tokens")
    reasoning = number("reasoning_tokens")
    total = number("total_tokens") or prompt + completion
    return prompt, completion, reasoning, total


def _tool_error(content: Any) -> bool:
    """工具结果是否为失败（按 ``TOOL_ERROR_PREFIX`` 前缀识别，与 TUI 历史回放一致）。

    Args:
        content: 工具消息内容。

    Returns:
        是否为错误结果。
    """
    return isinstance(content, str) and content.startswith(TOOL_ERROR_PREFIX)


def _parse_arguments(raw: str) -> Any:
    """解析 tool_call 的 arguments 文本。

    Args:
        raw: arguments 原始文本（JSON）。

    Returns:
        解析后的对象；解析失败返回 None。
    """
    try:
        return json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        return None


def _arg_summary(args: Any, raw: str) -> str:
    """工具参数的单行摘要：terminal 取 command、文件类取 path/pattern，其余取首个键值或原始文本。

    Args:
        args: 解析后的参数（解析失败为 None）。
        raw: arguments 原始文本。

    Returns:
        未转义的单行摘要。
    """
    if isinstance(args, dict):
        for key in _ARG_SUMMARY_KEYS:
            value = args.get(key)
            if isinstance(value, str) and value.strip():
                return value
        if args:
            key = next(iter(args))
            value = args[key]
            rendered = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            return f"{key}={rendered}"
        return "{}"
    return raw


def _render_collapsible(label_html: str, full_html: str, preview_html: str, line_count: int,
                        css_class: str = "") -> str:
    """渲染可折叠的内容块：行数超过阈值时展示预览，全文放进 ``details.tool-output``。

    展开 / 折叠开关（``summary``）初始文案为折叠态的 ``Show all N lines``，``data-hide`` 给出
    展开态文案 ``Collapse``，由内联 JS 在 ``toggle`` 事件中切换。

    Args:
        label_html: 顶部标签 HTML（行数 / 字符数）。
        full_html: 全文 HTML（始终在 DOM 内）。
        preview_html: 折叠时的预览 HTML（含已折叠提示）。
        line_count: 总行数（决定是否折叠，并用于 ``Show all N lines`` 文案）。
        css_class: 外层容器的附加 class（空串表示无）。

    Returns:
        HTML 片段。
    """
    classes = " ".join(part for part in ("tool-result", css_class) if part)
    if line_count <= TOOL_OUTPUT_COLLAPSE_LINES:
        return f'<div class="{classes}">{label_html}{full_html}</div>'
    return (f'<div class="{classes}">{label_html}{preview_html}'
            f'<details class="tool-output">'
            f'<summary data-hide="Collapse">Show all {line_count} lines</summary>'
            f'{full_html}</details></div>')


def _render_diff(payload: list) -> str:
    """渲染 write / edit 的 diff 行（三色：+ 绿 / - 红 / 其余暗）。

    与工具结果同规则折叠：超过 ``TOOL_OUTPUT_COLLAPSE_LINES`` 行时先展示前
    ``TOOL_OUTPUT_PREVIEW_LINES`` 行预览，全文放在 ``details.tool-output`` 里（「Tools」全局按钮
    与「Expand all」一并展开）。

    Args:
        payload: 工具结果的 payload（``[(标记, 行号, 内容), ...]``）。

    Returns:
        HTML 片段；无有效行时为空字符串。
    """
    rows = [row for row in payload if isinstance(row, (list, tuple)) and len(row) >= 3]
    if not rows:
        return ""
    width = max(len(str(row[1])) for row in rows)
    spans = []
    for kind, lineno, line in ((str(row[0]), row[1], row[2]) for row in rows):
        css = {"+": "diff-add", "-": "diff-del"}.get(kind, "diff-ctx")
        spans.append(f'<span class="{css}">{_esc(f"{kind}{str(lineno).rjust(width)} │ {line}")}</span>')
    label = f'<div class="tool-output-label">Diff · {len(spans)} lines</div>'
    full_html = f'<pre class="diff">{"".join(spans)}</pre>'
    preview_html = (f'<pre class="diff diff-preview">{"".join(spans[:TOOL_OUTPUT_PREVIEW_LINES])}'
                    f'<span class="diff-ctx">… ({len(spans)} lines total, collapsed)</span></pre>')
    return _render_collapsible(label, full_html, preview_html, len(spans), "diff-result")


def _render_tool_output(content: Any) -> str:
    """渲染工具结果正文：超过折叠阈值时展示预览 + 「展开全部」详情（全文始终在 DOM）。

    Args:
        content: 工具消息内容。

    Returns:
        HTML 片段。
    """
    text = content if isinstance(content, str) else content_text(content)
    lines = text.splitlines()
    label = (f'<div class="tool-output-label">Tool result · {len(lines)} lines · '
             f'{len(text):,} chars</div>')
    full_html = f'<pre class="tool-out-full">{_esc(text)}</pre>'
    preview_text = "\n".join(lines[:TOOL_OUTPUT_PREVIEW_LINES])
    preview_html = (f'<pre class="tool-out-preview">{_esc(preview_text)}\n'
                    f'… ({len(lines)} lines total, collapsed)</pre>')
    return _render_collapsible(label, full_html, preview_html, len(lines))


def _render_tool_card(call_id: str, name: str, raw_args: str, args: Any, result: Message | None) -> str:
    """渲染一张工具卡：调用（名字 + 参数摘要 + 可选完整参数）与结果（含 diff）同卡。

    Args:
        call_id: 工具调用 id（空串表示无法配对）。
        name: 工具名。
        raw_args: tool_call 的 arguments 原始文本。
        args: ``raw_args`` 的解析结果（解析失败为 None，由调用方解析一次后传入）。
        result: 对应的 tool 消息（无结果为 None）。

    Returns:
        HTML 片段。
    """
    raw_summary = _arg_summary(args, raw_args)
    summary = _flatten(raw_summary)
    error = result is not None and _tool_error(result.content)
    state = "error" if error else "ok"
    anchor_id = f"tool-call-{call_id}" if call_id else ""
    head = [f'<span class="tool-name">{_esc(name)}</span>',
            f'<span class="tool-arg" title="{_esc(summary)}">{_esc(summary)}</span>']
    result_ts = result.timestamp if result is not None else ""
    if result_ts:
        head.append(f'<span class="ts">{_esc(result_ts)}</span>')
    if result is not None:
        head.append(_copy_button(result.id))  # 工具结果消息的 id 复制按钮
    body: list[str] = []
    # 参数完整文本是否已在摘要里：解析成功、单键、且压平没有改动内容 → 无需再放全文
    summary_complete = isinstance(args, dict) and len(args) == 1 and summary == raw_summary
    if not summary_complete:
        if args is None:
            full_args = raw_args
        else:
            full_args = json.dumps(args, ensure_ascii=False, indent=2)
        body.append(f'<details class="tool-params"><summary>Arguments</summary>'
                    f'<pre>{_esc(full_args)}</pre></details>')
    if result is not None and isinstance(result.payload, list) and result.payload:
        body.append(_render_diff(result.payload))
    if result is None:
        body.append('<div class="tool-pending">(no result recorded)</div>')
    else:
        body.append(_render_tool_output(result.content))
    attr = _id_attr(anchor_id)
    return (f'<div class="tool-card {state}"{attr}>'
            f'<div class="tool-head">{"".join(head)}</div>'
            f'<div class="tool-body">{"".join(body)}</div></div>')


def _render_user_content(message: Message) -> str:
    """渲染用户消息内容：文本部分走 Markdown，图片部分内嵌为 ``<img>``。

    Args:
        message: user 角色消息。

    Returns:
        HTML 片段。
    """
    content = message.content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "text":
                parts.append(render_markdown(part.get("text") or ""))
            elif part.get("type") == "image_url":
                raw = part.get("image_url")
                url = raw.get("url") if isinstance(raw, dict) else raw
                if isinstance(url, str) and url:
                    parts.append(f'<img class="msg-image" src="{_esc(url)}" alt="image" loading="lazy">')
        return "\n".join(part for part in parts if part)
    return render_markdown(content_text(content))


def _copy_button(target_id: str) -> str:
    """构造卡片右上角的 id 复制按钮（消息条目头部与工具卡头部共用）：按钮面只显示 ``ID``，点击复制完整 id。

    Args:
        target_id: 要复制的消息 id。

    Returns:
        HTML 片段；id 为空时返回空字符串。
    """
    if not target_id:
        return ""
    return (f'<button class="copy-id" data-copy="{_esc(target_id)}" '
            f'title="Copy message id" aria-label="Copy message id">ID</button>')


def _entry_head(role: str, message: Message) -> str:
    """构造条目头部：角色标签 + 时间戳 + 右上角 id 复制按钮。

    Args:
        role: 角色标签文本。
        message: 消息对象。

    Returns:
        HTML 片段。
    """
    return (f'<div class="entry-head"><span class="role">{_esc(role)}</span>'
            f'<span class="ts">{_esc(message.timestamp)}</span>'
            f'{_copy_button(message.id)}</div>')


def _render_user_entry(message: Message) -> str:
    """渲染一条用户消息：注入 / 合成消息标记来源并默认折叠。

    Args:
        message: user 角色消息。

    Returns:
        HTML 片段。
    """
    message_id = message.id
    attr = _id_attr(message_id)
    head = _entry_head("user", message)
    body = _render_user_content(message)
    kind = _user_kind(message.content)
    if kind != "user":
        label = _USER_KIND_LABELS[kind]
        chars = len(content_text(message.content))
        return (f'<article class="entry user"{attr}>{head}'
                f'<details class="injected"><summary>{label} · {chars:,} chars (collapsed)</summary>'
                f'<div class="md">{body}</div></details></article>')
    return f'<article class="entry user"{attr}>{head}<div class="md">{body}</div></article>'


def _render_assistant_entry(message: Message, results: dict[str, Message],
                            stats: _Stats) -> tuple[str, list[_OutlineItem]]:
    """渲染一条助手消息（思考块 + 正文 + usage + 工具卡），并回填统计与大纲条目。

    Args:
        message: assistant 角色消息。
        results: ``tool_call_id -> tool 消息`` 的查找表。
        stats: 统计累加器（原地更新）。

    Returns:
        (HTML 片段, 大纲条目列表)。
    """
    message_id = message.id
    attr = _id_attr(message_id)
    tool_calls = [tool_call for tool_call in (message.tool_calls or [])
                  if isinstance(tool_call, dict)]
    # 带工具卡的条目单独标记：隐藏 Assistant 时保留工具卡（工具卡由 Tool 过滤控制）
    entry_class = "entry assistant has-tools" if tool_calls else "entry assistant"
    parts = [f'<article class="{entry_class}"{attr}>{_entry_head("assistant", message)}']
    reasoning = message.reasoning_content
    if reasoning:
        parts.append(f'<details class="thinking"><summary>Thinking · {len(reasoning):,} chars</summary>'
                     f'<pre class="thinking-text">{_esc(reasoning)}</pre></details>')
    content = content_text(message.content)
    if content:
        parts.append(f'<div class="md">{render_markdown(content)}</div>')
    prompt, completion, reasoning_tokens, total = _usage_numbers(message.usage)
    stats.prompt_tokens += prompt
    stats.completion_tokens += completion
    stats.reasoning_tokens += reasoning_tokens
    stats.total_tokens += total
    stats.peak_prompt = max(stats.peak_prompt, prompt)
    parts.append(f'<div class="usage">prompt {prompt:,} · completion {completion:,} · '
                 f'reasoning {reasoning_tokens:,} · total {total:,}</div>')
    outline: list[_OutlineItem] = []
    for tool_call in tool_calls:
        call_id = str(tool_call.get("id") or "")
        function = tool_call.get("function") if isinstance(tool_call.get("function"), dict) else {}
        name = str(function.get("name") or "tool")
        raw_args = function.get("arguments")
        if not isinstance(raw_args, str):
            raw_args = "" if raw_args in (None, "") else json.dumps(raw_args, ensure_ascii=False)
        args = _parse_arguments(raw_args)  # 只解析一次：工具卡与大纲标签共用
        result = results.get(call_id) if call_id else None
        failed = result is not None and _tool_error(result.content)
        if result is not None:
            stats.note_tool_result(failed)
        stats.tool_calls += 1
        stats.tools[name] += 1
        parts.append(_render_tool_card(call_id, name, raw_args, args, result))
        if call_id:
            label = _flatten(f"{name}: {_arg_summary(args, raw_args)}")
            outline.append(_OutlineItem(f"tool-call-{call_id}", "tool", label, failed))
    # 大纲里带工具调用的 assistant 由 [tool] 条目代表；没有工具调用的 assistant 补一条 [assistant]
    if message_id and not tool_calls:
        label = _flatten(content_text(message.content) or reasoning or "assistant")
        outline.append(_OutlineItem(message_id, "assistant", label))
    parts.append("</article>")
    return "\n".join(parts), outline


def _render_orphan_tool_entry(message: Message, target_id: str) -> str:
    """渲染无对应工具调用的孤儿工具结果（独立成卡，``target_id`` 供大纲跳转定位）。

    Args:
        message: tool 角色消息。
        target_id: 大纲跳转锚点 id。

    Returns:
        HTML 片段。
    """
    attr = _id_attr(target_id)
    state = "error" if _tool_error(message.content) else "ok"
    return (f'<article class="entry tool"{attr}>{_entry_head("tool", message)}'
            f'<div class="tool-card {state}"><div class="tool-body">'
            f'{_render_tool_output(message.content)}</div></div></article>')


def _render_messages(messages: list[Message]) -> tuple[str, _Stats, list[_OutlineItem]]:
    """把会话消息列表渲染为消息区 HTML，同时汇总统计与侧边栏大纲条目。

    Args:
        messages: 会话消息列表。

    Returns:
        (消息区 HTML, 统计, 大纲条目列表)。
    """
    stats = _Stats(total_messages=len(messages))
    results: dict[str, Message] = {}
    for message in messages:
        if message.role == "tool" and message.tool_call_id:
            results[message.tool_call_id] = message
    # 已有 assistant 工具调用的 call_id：对应 tool 消息并入该 assistant 的工具卡（与消息顺序无关）
    paired_call_ids = {
        str(tool_call.get("id") or "")
        for message in messages if message.role == "assistant"
        for tool_call in (message.tool_calls or []) if isinstance(tool_call, dict)
    }
    entries: list[str] = []
    outline: list[_OutlineItem] = []
    for message in messages:
        stats.note_timestamp(message.timestamp)
        if message.role == "user":
            stats.user += 1
            entries.append(_render_user_entry(message))
            kind = _user_kind(message.content)
            if message.id and kind == "injected":
                outline.append(_OutlineItem(message.id, "injection",
                                            _flatten(_injection_label(message.content))))
            elif message.id and kind == "user":
                outline.append(_OutlineItem(message.id, "user",
                                            _flatten(content_text(message.content))))
        elif message.role == "assistant":
            stats.assistant += 1
            entry_html, tool_outline = _render_assistant_entry(message, results, stats)
            entries.append(entry_html)
            outline.extend(tool_outline)
        elif message.role == "tool":
            call_id = message.tool_call_id
            if call_id and call_id in paired_call_ids:
                continue
            failed = _tool_error(message.content)
            stats.note_tool_result(failed)
            # 有 call_id 的孤儿结果与配对工具卡共用同一锚点规则（tool-call-<id>）
            target_id = f"tool-call-{call_id}" if call_id else message.id
            entries.append(_render_orphan_tool_entry(message, target_id))
            if call_id:
                outline.append(_OutlineItem(target_id, "tool",
                                            _flatten(f"tool result: {call_id}"), failed))
    return "\n".join(entries), stats, outline


def _render_outline(items: list[_OutlineItem]) -> str:
    """渲染侧边栏大纲（用户消息 + 工具调用条目）；失败的工具条目标记 ``error``。

    Args:
        items: 大纲条目列表。

    Returns:
        HTML 片段。
    """
    rows = []
    for item in items:
        classes = f"outline-item role-{_esc(item.role)}" + (" error" if item.error else "")
        rows.append(f'<a class="{classes}" href="#{_esc(item.target)}" '
                    f'data-target="{_esc(item.target)}"><span class="role-tag">[{_esc(item.role)}]</span>'
                    f'<span class="label">{_esc(item.label)}</span></a>')
    return "\n".join(rows)


def _rebuild_request() -> RequestContext:
    """无请求上下文记录时的回退：按导出时的运行状态重建 system prompt 与工具 schema。

    Returns:
        重建的请求上下文（无 ``captured_at``，导出侧据此标注 ``Rebuilt at export``）；重建失败时为空上下文。
    """
    from core.config import CONFIGMANAGER
    from core.context.prompt import build_system_prompt
    from core.tools import assemble_tool_pool

    try:
        pool = assemble_tool_pool("main",
                                  enable_experimental=CONFIGMANAGER.config.enable_experimental_tools)
        tools = pool.schemas()
        return RequestContext(system_prompt=build_system_prompt("main", tools), tools=tools)
    except Exception:
        _LOGGER.exception("[Export] system prompt rebuild failed; exporting without request context")
        return RequestContext()


def _resolve_request_context(record: RequestContext | None) -> tuple[RequestContext, bool]:
    """取导出页展示的请求上下文：有记录直接用它，无记录时按导出时运行状态重建。

    Args:
        record: 会话的请求上下文记录（``Session.request_context``）；None 时回退重建。

    Returns:
        (请求上下文, 是否为导出时重建)。
    """
    if record is not None:
        return record, False
    return _rebuild_request(), True


def _render_header(session: Session, stats: _Stats, context: RequestContext, rebuilt: bool,
                   exported_at: str) -> str:
    """渲染页面头部：会话元信息、token 汇总、口径说明。

    Args:
        session: 会话对象。
        stats: 消息统计。
        context: 请求上下文（模型 / 记录信息）。
        rebuilt: 请求上下文是否为导出时重建。
        exported_at: 导出时间字符串。

    Returns:
        HTML 片段。
    """
    title = _esc(_display_title(session.title) or "(untitled session)")
    time_range = (f"{_esc(stats.first_ts)} — {_esc(stats.last_ts)}"
                  if stats.first_ts else "—")
    info = [
        ("Session ID", _esc(session.id)),
        ("Messages", (f"{stats.total_messages} (user {stats.user} / assistant {stats.assistant} / "
                      f"tool {stats.tool_results})")),
        ("Time range", time_range),
    ]
    if context.model or context.provider:
        info.append(("Model", _esc(f"{context.provider}:{context.model}".strip(":"))))
    if context.thinking_level:
        info.append(("Thinking level", _esc(context.thinking_level)))
    if context.max_tokens:
        info.append(("max_tokens", f"{context.max_tokens:,}"))
    if rebuilt:
        info.append(("Request context", "none (rebuilt at export)"))
    elif context.captured_at:
        info.append(("Request context", _esc(context.captured_at)))
    info.append(("Exported at", _esc(exported_at)))
    info_html = "".join(f'<div class="item"><span class="k">{key}</span>'
                        f'<span class="v">{value}</span></div>' for key, value in info)

    tool_breakdown = " · ".join(f"{_esc(name)} ×{count}" for name, count in stats.tools.most_common())
    tool_text = f"{stats.tool_calls} calls"
    if tool_breakdown:
        tool_text += f" ({tool_breakdown})"
    if stats.tool_errors:
        tool_text += f" · {stats.tool_errors} failed"
    stats_rows = [
        ("Prompt tokens", f"{stats.prompt_tokens:,} (peak context {stats.peak_prompt:,})"),
        ("Completion tokens", f"{stats.completion_tokens:,}"),
        ("Reasoning tokens", f"{stats.reasoning_tokens:,}"),
        ("Total tokens", f"{stats.total_tokens:,}"),
        ("Tool calls", tool_text),
    ]
    stats_html = "".join(f'<div class="item"><span class="k">{key}</span>'
                         f'<span class="v">{value}</span></div>' for key, value in stats_rows)
    note = ("Messages come from the persisted session record (usage / diff / reasoning metadata kept; "
            "the model request view strips message metadata, replaces images with placeholder text for "
            "non-vision models, and keeps no record of before_llm rewrites). System prompt, tool "
            "definitions and model parameters come from the request context record saved in the "
            "session file (the latest model request); when no record exists they are rebuilt from "
            "export-time state and labelled on the card. Message timestamps are local time in seconds.")
    return (f'<header id="header" class="card"><h1>{title}</h1>'
            f'<div class="info-grid">{info_html}</div>'
            f'<div class="stats-grid">{stats_html}</div>'
            f'<div class="note">{_esc(note)}</div></header>')


def _render_system_section(context: RequestContext, rebuilt: bool) -> str:
    """渲染 System Prompt 卡片（Markdown 渲染）：前 10 行预览 + 展开全文；标注来源（请求上下文记录 / 导出时重建）。

    Args:
        context: 请求上下文。
        rebuilt: 请求上下文是否为导出时重建。

    Returns:
        HTML 片段。
    """
    prompt = context.system_prompt or ""
    lines = prompt.split("\n") if prompt else []
    chars = len(prompt)
    source_tag = ('<span class="tag warn">Rebuilt at export</span>' if rebuilt
                  else '<span class="tag">Request context</span>')
    if rebuilt:
        meta = ('<div class="warn-line">No request context recorded for this session (older or forked '
                'session): the content below was rebuilt from the current skills, memories and tool '
                'state at export time — <b>it is not what the model actually received</b>.</div>')
    elif context.captured_at:
        meta = f'<div class="muted">Captured at {_esc(context.captured_at)}</div>'
    else:
        meta = ""
    if not prompt:
        body = '<div class="dim">(no system prompt captured)</div>'
    else:
        preview = render_markdown("\n".join(lines[:SYSTEM_PREVIEW_LINES]))
        more = '<div class="dim">…</div>' if len(lines) > SYSTEM_PREVIEW_LINES else ""
        body = (f'<div class="md system-preview">{preview}{more}</div>'
                f'<details class="system-full"><summary>Show full prompt ({len(lines)} lines · '
                f'{chars:,} chars)</summary><div class="md">{render_markdown(prompt)}</div></details>')
    return (f'<section class="card system-card" id="system-card">'
            f'<div class="card-head"><h2>System Prompt</h2>{source_tag}'
            f'<span class="muted">{chars:,} chars · {len(lines)} lines</span></div>'
            f'{meta}{body}</section>')


def _render_tool_definition(tool: Any) -> str:
    """渲染一个工具定义的条目（名 / 描述 / 参数 schema）。

    Args:
        tool: OpenAI function schema（或已解包的 function dict）。

    Returns:
        HTML 片段。
    """
    if not isinstance(tool, dict):
        return ""
    function = tool.get("function") if isinstance(tool.get("function"), dict) else tool
    name = str(function.get("name") or "?")
    description = str(function.get("description") or "")
    parameters = function.get("parameters")
    schema = json.dumps(parameters, ensure_ascii=False, indent=2) if parameters is not None else "{}"
    desc_html = f'<div class="md tool-def-desc">{render_markdown(description)}</div>' if description else ""
    return (f'<div class="tool-def"><div class="tool-def-name">{_esc(name)}</div>{desc_html}'
            f'<details class="tool-schema"><summary>Parameter schema</summary>'
            f'<pre>{_esc(schema)}</pre></details></div>')


def _render_tools_section(context: RequestContext) -> str:
    """渲染可折叠的「工具定义」区。

    Args:
        context: 请求上下文。

    Returns:
        HTML 片段。
    """
    tools = context.tools or []
    if not tools:
        return ('<section class="card" id="tools-card"><div class="card-head"><h2>Tool definitions</h2>'
                '<span class="muted">0</span></div>'
                '<div class="dim">No tool definitions recorded</div></section>')
    items = "\n".join(_render_tool_definition(tool) for tool in tools)
    return (f'<section class="card" id="tools-card">'
            f'<details class="tools-details"><summary>Tool definitions · {len(tools)}</summary>'
            f'<div class="tools-list">{items}</div></details></section>')


def _render_page(title: str, outline: str, header: str, system_section: str, tools_section: str,
                 entries: str) -> str:
    """拼装完整 HTML 文档（CSS / JS 内联）。

    Args:
        title: 页面标题。
        outline: 侧边栏大纲 HTML。
        header: 头部 HTML。
        system_section: System Prompt 卡片 HTML。
        tools_section: 工具定义区 HTML。
        entries: 消息区 HTML。

    Returns:
        完整 HTML 文本。
    """
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{title}</title>
<style>{CSS}</style>
</head>
<body>
<div id="app">
<aside id="sidebar">
  <div id="sidebar-head"><span>Outline</span><button id="sidebar-close" title="Collapse outline">«</button></div>
  <nav id="outline">
{outline}
  </nav>
</aside>
<div id="sidebar-resizer" title="Drag to resize · double-click to reset"></div>
<main id="content">
<div id="toolbar">
  <button id="sidebar-toggle" title="Show/hide outline">☰</button>
  <input id="search" type="search" placeholder="Search (space-separated, AND)" autocomplete="off">
  <span class="sep"></span>
  <button class="toggle active" data-role="assistant" title="Show/hide assistant messages">Assistant</button>
  <button class="toggle active" data-role="tool" title="Show/hide tool messages">Tool</button>
  <button class="toggle active" data-role="user" title="Show/hide user messages">User</button>
  <span class="sep"></span>
  <button id="expand-thinking" title="Expand/collapse all thinking blocks">Expand Thinking</button>
  <button id="expand-tools" title="Expand/collapse all tool outputs">Expand Tools</button>
  <button id="expand-all" title="Expand/collapse all collapsed blocks">Expand all</button>
  <span id="status"></span>
</div>
{header}
{system_section}
{tools_section}
<div id="messages">
{entries}
</div>
<footer>Generated by nano-harness /export</footer>
</main>
</div>
<script>{JS}</script>
</body>
</html>
"""


def build_export(session: Session, *, exported_at: str | None = None) -> str:
    """把一份会话渲染为自包含单文件 HTML。

    Args:
        session: ``Session``（``id`` / ``title`` / ``messages`` / ``request_context``）；没有
            ``request_context`` 记录时按导出时运行状态重建 system prompt 与工具定义并在页面上标注。
        exported_at: 导出时间字符串（展示用）；省略时取当前本地时间。

    Returns:
        完整 HTML 文本。
    """
    exported = exported_at or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    context, rebuilt = _resolve_request_context(session.request_context)
    entries_html, stats, outline = _render_messages(session.messages)
    title_text = _display_title(session.title) or "(untitled session)"
    page_title = _esc(f"{title_text} — Session Export")
    header = _render_header(session, stats, context, rebuilt, exported)
    system_section = _render_system_section(context, rebuilt)
    tools_section = _render_tools_section(context)
    return _render_page(page_title, _render_outline(outline), header, system_section,
                        tools_section, entries_html)
