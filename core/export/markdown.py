"""轻量 Markdown → HTML 渲染（导出页用）：零第三方依赖，先转义再标记。

支持：标题、段落（保留换行）、围栏代码块、行内代码、粗体 / 斜体（仅 *）/ 删除线、链接（scheme 白名单）、
无序 / 有序列表（单层，缩进续行并入前项）、引用、表格、分隔线。原始 HTML 一律按文本显示（只放行
换行标签 ``<br>``，见 ``_inline``）。
"""
from __future__ import annotations

import html
import re
from typing import Any

_SAFE_SCHEMES = ("http://", "https://", "mailto:", "file:")

_FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})\s*([\w+-]*)\s*$")
_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_HR_RE = re.compile(r"^\s{0,3}([-*_])(?:\s*\1){2,}\s*$")
_UL_RE = re.compile(r"^\s{0,3}[-*+]\s+(.*)$")
_OL_RE = re.compile(r"^\s{0,3}\d+[.)]\s+(.*)$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?\s*$")

_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_LINK_RE = re.compile(r"\[([^\]\n]+)\]\(([^()\s]+)\)")
_BOLD_RE = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")
_STRIKE_RE = re.compile(r"~~(?=\S)(.+?)(?<=\S)~~")
_ITALIC_RE = re.compile(r"(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])")
_PLACEHOLDER_RE = re.compile(r"\x00(\d+)\x00")
# 表格单元格里的竖线转义（core.context.prompt._escape_table_cell 产出「奇数个反斜杠 + |」）
_PIPE_ESCAPE_RE = re.compile(r"(\\*)\|")
# 唯一放行的原始标签：换行标签（单个单元格内不能真换行，Markdown 表格用 <br> 断行）
_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)

_ESCAPED_PIPE = "\x00"  # 拆表格行时的字面量竖线占位符


def escape_html(value: Any) -> str:
    """HTML 转义（含引号，可直接放进双引号属性）；非字符串先 ``str()``，None 当空字符串。

    Args:
        value: 原始值。

    Returns:
        转义后的文本。
    """
    return html.escape("" if value is None else str(value), quote=True)


def _restore(text: str, pieces: list[str]) -> str:
    """把占位符（``\\x00N\\x00``）还原成暂存的 HTML 片段（支持嵌套占位；引用只指向更早的片段）。

    Args:
        text: 含占位符的文本。
        pieces: 暂存的 HTML 片段列表。

    Returns:
        还原后的 HTML 文本。
    """
    while "\x00" in text:
        text = _PLACEHOLDER_RE.sub(lambda m: pieces[int(m.group(1))], text)
    return text


def _inline(text: str) -> str:
    """渲染单行内联标记（调用方不用先行转义）。

    只放行换行标签 ``<br>`` / ``<br/>``（表格单元格把换行序列化成 ``<br>``，见
    ``core.context.prompt._escape_table_cell``）；其余原始 HTML 一律按文本转义。

    Args:
        text: 单行原始文本。

    Returns:
        HTML 片段。
    """
    pieces: list[str] = []

    def stash(piece: str) -> str:
        pieces.append(piece)
        return f"\x00{len(pieces) - 1}\x00"

    # 行内代码先占位（代码里的 <br> 保持字面量），再把 <br> 换成可放行的换行标签，最后统一转义
    text = _INLINE_CODE_RE.sub(lambda m: stash(f"<code>{escape_html(m.group(1))}</code>"), text)
    text = _BR_RE.sub(lambda _m: stash("<br>"), text)
    out = escape_html(text)

    def link(match: re.Match) -> str:
        label, url = match.group(1), match.group(2)
        if not url.lower().startswith(_SAFE_SCHEMES):
            return f"{label} ({url})"
        return stash(f'<a href="{url}" rel="noreferrer noopener" target="_blank">{label}</a>')

    out = _LINK_RE.sub(link, out)
    out = _BOLD_RE.sub(r"<strong>\1</strong>", out)
    out = _STRIKE_RE.sub(r"<del>\1</del>", out)
    out = _ITALIC_RE.sub(r"<em>\1</em>", out)
    return _restore(out, pieces)


def _is_table_start(lines: list[str], index: int) -> bool:
    """当前行是否为表格起始（本行含 ``|`` 且下一行是分隔行）。

    Args:
        lines: 全部行。
        index: 当前行下标。

    Returns:
        是否为表格起始。
    """
    return "|" in lines[index] and index + 1 < len(lines) and bool(_TABLE_SEP_RE.match(lines[index + 1]))


def _block_kind(lines: list[str], index: int) -> str:
    """当前行开始的块级结构类型（主分派与段落收集共用同一判定）。

    Args:
        lines: 全部行。
        index: 当前行下标。

    Returns:
        块类型名；普通段落行返回空字符串。
    """
    line = lines[index]
    if _FENCE_RE.match(line):
        return "fence"
    if _HEADING_RE.match(line):
        return "heading"
    if _HR_RE.match(line):
        return "hr"
    if _is_table_start(lines, index):
        return "table"
    if line.lstrip().startswith(">"):
        return "quote"
    if _UL_RE.match(line) or _OL_RE.match(line):
        return "list"
    return ""


def _code_block(lines: list[str], index: int, fence: re.Match) -> tuple[int, str]:
    """收集围栏代码块（未闭合时直到文末）。

    Args:
        lines: 全部行。
        index: 起始围栏所在行下标。
        fence: 起始围栏的匹配对象。

    Returns:
        (下一行下标, HTML 片段)。
    """
    marker = fence.group(1)
    close = re.compile(rf"^\s{{0,3}}{re.escape(marker[0])}{{{len(marker)},}}\s*$")
    index += 1
    code: list[str] = []
    while index < len(lines) and not close.match(lines[index]):
        code.append(lines[index])
        index += 1
    if index < len(lines):
        index += 1  # 跳过闭合围栏行
    body = escape_html("\n".join(code))
    return index, f'<pre class="code"><code>{body}</code></pre>'


def _split_row(line: str) -> list[str]:
    """拆表格行：按未转义的 ``|`` 切分；``\\|`` 还原为字面量竖线。

    与 ``core.context.prompt._escape_table_cell`` 的转义规则对应：单元格内的竖线写成「奇数个
    反斜杠 + |」，偶数个反斜杠前的竖线才是列分隔符（偶数个反斜杠本身原样保留）。

    Args:
        line: 表格行原文。

    Returns:
        单元格文本列表。
    """
    def replace(match: re.Match) -> str:
        run = match.group(1)
        if len(run) % 2 == 1:  # 被转义的竖线：去掉一个反斜杠，换成占位符避免被切分
            return run[:-1] + _ESCAPED_PIPE
        return run + "|"

    cells = [
        cell.replace(_ESCAPED_PIPE, "|").strip()
        for cell in _PIPE_ESCAPE_RE.sub(replace, line.strip()).split("|")
    ]
    if cells and cells[0] == "":
        cells = cells[1:]  # 行首分隔符前的空段
    if cells and cells[-1] == "":
        cells = cells[:-1]  # 行尾分隔符后的空段
    return cells


def _table(lines: list[str], index: int) -> tuple[int, str]:
    """渲染表格（表头 + 分隔行 + 数据行）。

    Args:
        lines: 全部行。
        index: 起始行下标。

    Returns:
        (下一行下标, HTML 片段)。
    """
    header = _split_row(lines[index])
    index += 2
    rows: list[list[str]] = []
    while index < len(lines) and "|" in lines[index] and lines[index].strip():
        rows.append(_split_row(lines[index]))
        index += 1
    head_html = "".join(f"<th>{_inline(cell)}</th>" for cell in header)
    body_html = ""
    if rows:
        body_html = "<tbody>" + "".join(
            "<tr>" + "".join(f"<td>{_inline(cell)}</td>" for cell in row) + "</tr>" for row in rows
        ) + "</tbody>"
    return index, f"<table><thead><tr>{head_html}</tr></thead>{body_html}</table>"


def _list_block(lines: list[str], index: int) -> tuple[int, str]:
    """渲染单层无序 / 有序列表（缩进续行并入当前项）。

    Args:
        lines: 全部行。
        index: 起始行下标。

    Returns:
        (下一行下标, HTML 片段)。
    """
    ordered = _OL_RE.match(lines[index]) is not None
    item_re = _OL_RE if ordered else _UL_RE
    items: list[str] = []
    while index < len(lines):
        match = item_re.match(lines[index])
        if match:
            items.append(match.group(1))
            index += 1
        elif items and lines[index].strip() and lines[index][:1] in (" ", "\t"):
            items[-1] += "\n" + lines[index].strip()
            index += 1
        else:
            break
    tag = "ol" if ordered else "ul"
    body = "".join(
        "<li>" + "<br>".join(_inline(part) for part in item.split("\n")) + "</li>" for item in items
    )
    return index, f"<{tag}>{body}</{tag}>"


def render_markdown(text: str) -> str:
    """把 Markdown 文本渲染为 HTML 片段（原始 HTML 转义为文本）。

    Args:
        text: Markdown 文本。

    Returns:
        HTML 片段；空文本返回空字符串。
    """
    if not text:
        return ""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            index += 1
            continue
        kind = _block_kind(lines, index)
        if kind == "fence":
            index, block = _code_block(lines, index, _FENCE_RE.match(line))
            out.append(block)
        elif kind == "heading":
            heading = _HEADING_RE.match(line)
            level = len(heading.group(1))
            out.append(f"<h{level}>{_inline(heading.group(2))}</h{level}>")
            index += 1
        elif kind == "hr":
            out.append("<hr>")
            index += 1
        elif kind == "table":
            index, block = _table(lines, index)
            out.append(block)
        elif kind == "quote":
            quote: list[str] = []
            while index < len(lines) and lines[index].lstrip().startswith(">"):
                quote.append(re.sub(r"^\s*>\s?", "", lines[index], count=1))
                index += 1
            quote_text = "\n".join(quote)
            out.append(f"<blockquote>{render_markdown(quote_text)}</blockquote>")
        elif kind == "list":
            index, block = _list_block(lines, index)
            out.append(block)
        else:
            paragraph: list[str] = []
            while index < len(lines) and lines[index].strip() and not _block_kind(lines, index):
                paragraph.append(lines[index])
                index += 1
            out.append("<p>" + "<br>".join(_inline(part) for part in paragraph) + "</p>")
    return "\n".join(out)
