"""会话导出（/export，ADR-0018）：Markdown 渲染、HTML 转义、工具配对、折叠阈值、token 汇总、
请求上下文记录 / 回退重建的标注、导出文件命名与冲突处理。"""
import json
import re
from datetime import datetime

import core.config as config
from core.context.message import Message
from core.context.request_context import RequestContext
from core.context.session.session import Session
from core.export import build_export, export_session, write_export
from core.export.markdown import render_markdown
from core.export.writer import _session_short_id
from core.template import INJECTION_MESSAGES_TEMPLATE

SESSION_ID = "session-2026-12-27_10-00-00-2746272e719545d78342a7fb5fe48234.jsonl"
TS = "2026-12-27 10:00:00"


def _user(mid, content, timestamp=TS):
    return Message(role="user", id=mid, content=content, timestamp=timestamp)


def _assistant(mid, content="", *, reasoning="", tool_calls=None, usage=None, timestamp=TS):
    return Message(role="assistant", id=mid, content=content, reasoning_content=reasoning,
                   tool_calls=tool_calls or [], usage=usage or {}, timestamp=timestamp)


def _tool(mid, call_id, content, *, payload="", timestamp=TS):
    return Message(role="tool", id=mid, content=content, tool_call_id=call_id,
                   payload=payload, timestamp=timestamp)


def _tc(call_id, name, arguments):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}


def _context(system_prompt="SYS", tools=None, **overrides):
    """会话文件里的请求上下文记录（``RequestContext``）的测试样本。"""
    fields = {
        "captured_at": "2026-12-27 10:00:00",
        "provider": "test",
        "model": "m1",
        "thinking_level": "high",
        "max_tokens": 1000,
        "system_prompt": system_prompt,
        "tools": list(tools or []),
    }
    fields.update(overrides)
    return RequestContext(**fields)


def _session(messages, title="测试会话", session_id=SESSION_ID, request_context=None):
    return Session(id=session_id, title=title, messages=list(messages), request_context=request_context)


def _outline(html):
    """导出页侧边栏大纲的 HTML 片段。"""
    return html.split('<nav id="outline">')[1].split("</nav>")[0]


# ---------- Markdown 渲染 ----------

def test_markdown_renders_common_blocks():
    out = render_markdown(
        "# 标题\n\n- a\n- b\n\n1. one\n2. two\n\n> quote\n\n```python\nx = '<b>'\n```\n\n"
        "| a | b |\n| --- | --- |\n| 1 | 2 |\n\n---\n\n**粗** *斜* ~~删~~ `code` [l](https://e.com)"
    )
    assert "<h1>标题</h1>" in out
    assert "<ul><li>a</li><li>b</li></ul>" in out
    assert "<ol><li>one</li><li>two</li></ol>" in out
    assert "<blockquote>" in out and "quote" in out
    assert '<pre class="code"><code>x = &#x27;&lt;b&gt;&#x27;</code></pre>' in out
    assert "<th>a</th>" in out and "<td>1</td>" in out
    assert "<hr>" in out
    assert "<strong>粗</strong>" in out and "<em>斜</em>" in out and "<del>删</del>" in out
    assert "<code>code</code>" in out and '<a href="https://e.com"' in out


def test_markdown_keeps_snake_case_and_breaks_lines():
    assert render_markdown("foo_bar_baz") == "<p>foo_bar_baz</p>"
    assert render_markdown("a * b") == "<p>a * b</p>"
    assert render_markdown("line1\nline2") == "<p>line1<br>line2</p>"


def test_markdown_only_links_safe_schemes():
    out = render_markdown("[x](javascript:alert) [p](javascript:alert(1)) [y](https://ok.example/?a=1&b=2)")
    assert 'href="javascript:' not in out  # 未生成 javascript: 链接
    assert "x (javascript:alert)" in out
    assert "[p](javascript:alert(1))" in out  # 含括号的 URL 不解析为链接，原样作文本
    assert 'href="https://ok.example/?a=1&amp;b=2"' in out


def test_markdown_unclosed_fence_renders_rest_as_code():
    out = render_markdown("```\nline1\nline2")
    assert '<pre class="code"><code>line1\nline2</code></pre>' in out


def test_markdown_table_handles_escaped_pipes_and_br_tags():
    md = ("| col1 | col2 | col3 |\n"
          "| --- | --- | --- |\n"
          "| a | b\\|c | d |\n"
          "| 1 | x<br>y<br/>z | 2 |")
    out = render_markdown(md)
    assert out.count("<th>") == 3 and out.count("<td>") == 6
    row = [part for part in out.split("<tr>") if "b|c" in part][0]
    assert "<td>b|c</td>" in row
    assert "<td>x<br>y<br>z</td>" in out
    assert "&lt;br&gt;" not in out


def test_markdown_only_whitelists_br_tag():
    assert render_markdown("a<br>b<br />c<BR/>d") == "<p>a<br>b<br>c<br>d</p>"
    danger = render_markdown('<br onclick="alert(1)">x')
    assert "<br onclick" not in danger and "&lt;br onclick=" in danger
    assert render_markdown("`<br>`") == "<p><code>&lt;br&gt;</code></p>"


# ---------- 头部与统计 ----------

def test_build_export_header_and_stats():
    messages = [
        _user("message-u1", "你好", "2026-12-27 10:00:00"),
        _assistant("message-a1", "回答", usage={"prompt_tokens": 100, "completion_tokens": 20,
                                               "reasoning_tokens": 5, "total_tokens": 120},
                   timestamp="2026-12-27 10:00:01"),
        _assistant("message-a2", "再答", usage={"prompt_tokens": 300, "completion_tokens": 30,
                                               "total_tokens": 330}, timestamp="2026-12-27 10:00:05"),
    ]
    html = build_export(_session(messages, request_context=_context()), exported_at="2026-12-27 19:00:00")
    assert "<title>测试会话 — Session Export</title>" in html
    assert SESSION_ID in html
    assert "3 (user 1 / assistant 2 / tool 0)" in html
    assert "2026-12-27 10:00:00 — 2026-12-27 10:00:05" in html
    assert "test:m1" in html and "high" in html and "1,000" in html
    assert "Request context" in html and "2026-12-27 10:00:00" in html
    assert "2026-12-27 19:00:00" in html  # Exported at
    assert "400 (peak context 300)" in html  # prompt 合计与峰值
    assert "50" in html and "5" in html and "450" in html  # completion / reasoning / total 合计
    assert "duration" not in html.lower() and "耗时" not in html


def test_build_export_truncates_long_title_at_render():
    """存储的会话标题是完整内容：导出页 <h1> 与 <title> 渲染时压平空白并按固定长度截断。"""
    long_title = "first line\n" + "x" * 200
    html = build_export(_session([_user("message-u1", "hi")], title=long_title))
    shown = ("first line " + "x" * 200)[:80] + "…"
    assert f"<h1>{shown}</h1>" in html
    assert f"<title>{shown} — Session Export</title>" in html
    assert "x" * 200 not in html, "完整标题不得直出页面标题"


def test_assistant_usage_shown_per_message():
    usage = {"prompt_tokens": 1234, "completion_tokens": 56, "reasoning_tokens": 7, "total_tokens": 1297}
    html = build_export(_session([_assistant("message-a1", "hi", usage=usage)],
                                 request_context=_context()))
    assert "prompt 1,234 · completion 56 · reasoning 7 · total 1,297" in html


def test_assistant_usage_row_rendered_even_without_usage():
    html = build_export(_session([_assistant("message-a1", "hi")], request_context=_context()))
    assert "prompt 0 · completion 0 · reasoning 0 · total 0" in html


# ---------- 转义与自包含 ----------

def test_build_export_escapes_untrusted_content():
    evil = "<script>alert(1)</script><img src=x onerror=alert(2)>"
    messages = [
        _user("message-u1", evil),
        _assistant("message-a1", "see [x](javascript:alert(1)) and [ok](https://example.com/a?b=1&c=2)"),
        _assistant("message-a2", "", tool_calls=[_tc("call-1", "terminal",
                                                     json.dumps({"command": "<b>echo</b>"}))]),
        _tool("message-t1", "call-1", "<script>bad()</script>"),
    ]
    html = build_export(_session(messages, title="<script>t</script>", request_context=_context()))
    assert "<script>alert(1)" not in html and "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "<img src=x" not in html and "&lt;img src=x onerror=alert(2)&gt;" in html
    assert 'href="javascript:' not in html
    assert 'href="https://example.com/a?b=1&amp;c=2"' in html
    assert "<script>bad()" not in html and "&lt;script&gt;bad()&lt;/script&gt;" in html
    assert "<script>t</script>" not in html and "&lt;script&gt;t&lt;/script&gt;" in html


def test_build_export_is_self_contained():
    html = build_export(_session([_user("message-u1", "hi")], request_context=_context()))
    assert "<link" not in html
    assert re.search(r'<script[^>]+src=', html) is None
    assert re.search(r'<(?:script|link|img)[^>]+(?:src|href)="(?!data:)', html) is None
    assert html.count("<script>") == 1 and html.rstrip().endswith("</html>")


def test_page_layout_centers_content_and_sidebar_is_resizable():
    html = build_export(_session([_user("message-u1", "hi")], request_context=_context()))
    assert 'id="sidebar-resizer"' in html
    assert "--sidebar-width:300px" in html and "margin:0 auto" in html
    assert "MAX_SIDEBAR = 840" in html and "pointerdown" in html
    assert "localStorage" in html  # 宽度记忆（file:// 下不可用时静默忽略）
    assert "sidebar-open" not in html  # 无移动端抽屉分支（只有收起 / 展开）
    assert "body.hide-tool .entry.tool{display:none}" in html  # 孤儿工具条目的外壳同样隐藏
    assert "body.hide-user .entry.user{display:none}" in html
    assert "body.hide-assistant .entry.assistant:not(.has-tools){display:none}" in html
    assert "body.hide-assistant .entry.assistant.has-tools > :not(.tool-card){display:none}" in html
    assert "entry.assistant:has(" not in html  # 过滤不依赖 :has()，助手条目的工具卡由 has-tools 类标记


def test_toolbar_filters_and_expand_labels():
    html = build_export(_session([_user("message-u1", "hi")], request_context=_context()))
    assert "Hide thinking" not in html and "hide-thinking" not in html  # 已移除
    assert "Hide tools" not in html and "User only" not in html
    for role, label in (("assistant", "Assistant"), ("tool", "Tool"), ("user", "User")):
        assert (f'<button class="toggle active" data-role="{role}" '
                f'title="Show/hide {role} messages">{label}</button>') in html
    assert 'id="expand-thinking" title="Expand/collapse all thinking blocks">Expand Thinking</button>' in html
    assert 'id="expand-tools" title="Expand/collapse all tool outputs">Expand Tools</button>' in html
    # 类型过滤可多选：三个按钮各自切换 body 上的 hide-<role> 类
    assert 'body.classList.toggle("hide-" + btn.getAttribute("data-role"))' in html


def test_outline_click_highlights_target():
    html = build_export(_session([_user("message-u1", "hi")], request_context=_context()))
    assert ".entry.jump-highlight,.tool-card.jump-highlight" in html
    assert "@keyframes jump-highlight" in html
    assert 'pair.el.classList.add("jump-highlight")' in html
    assert 'pair.el.addEventListener("animationend"' in html  # 动画结束后清除高亮类


# ---------- 消息条目 ----------

def test_thinking_collapsed_by_default():
    html = build_export(_session([_assistant("message-a1", "回复", reasoning="想一想")],
                                 request_context=_context()))
    assert '<details class="thinking"><summary>Thinking · 3 chars</summary>' in html
    assert '<details class="thinking" open' not in html
    assert "想一想" in html  # 内容仍在 DOM，展开即可见


def test_assistant_entry_marks_has_tools_class():
    messages = [
        _assistant("message-a1", "纯文本回答"),
        _assistant("message-a2", "", tool_calls=[_tc("call-1", "terminal", '{"command": "ls"}')]),
    ]
    html = build_export(_session(messages, request_context=_context()))
    assert '<article class="entry assistant" id="message-a1">' in html
    # 带工具卡的助手条目单独标记，供隐藏 Assistant 时保留工具卡
    assert '<article class="entry assistant has-tools" id="message-a2">' in html


def test_status_counts_only_visible_entries():
    html = build_export(_session([_user("message-u1", "hi")], request_context=_context()))
    assert "el.offsetParent !== null && el.offsetHeight > 0" in html  # 空壳条目不计数


def test_injected_user_message_marked_and_collapsed():
    injected = INJECTION_MESSAGES_TEMPLATE.format(content="<background>done</background>")
    html = build_export(_session([_user("message-u1", injected), _user("message-u2", "正常消息")],
                                 request_context=_context()))
    assert '<details class="injected"><summary>Injected message' in html
    assert "&lt;background&gt;done&lt;/background&gt;" in html
    outline = _outline(html)
    assert 'href="#message-u2"' in outline and 'href="#message-u1"' in outline
    assert '<span class="role-tag">[injection]</span>' in outline
    assert "&lt;background&gt;done&lt;/background&gt;" in outline  # 标签取注入包裹内部的正文
    assert ".outline-item.role-injection .role-tag{color:var(--orange)}" in html  # 注入标签为橙色


def test_synthetic_user_message_marked_and_collapsed():
    html = build_export(_session([_user("message-u1", "[系统占位] 续写提示")], request_context=_context()))
    assert '<details class="injected"><summary>Synthetic message' in html
    outline = _outline(html)
    assert 'href="#message-u1"' not in outline  # 合成消息不进大纲


def test_outline_jump_reserves_space_for_sticky_toolbar():
    html = build_export(_session([_user("message-u1", "hi")], request_context=_context()))
    assert ".entry,.tool-card{scroll-margin-top:96px}" in html
    assert "scrollTop" not in html  # 大纲高亮不再自动滚动侧边栏（滚到底后不会跳回顶端）


def test_jump_targets_without_copy_link_button():
    messages = [
        _user("message-u1", "hi"),
        _assistant("message-a1", "", tool_calls=[_tc("call-1", "terminal", '{"command": "ls"}')]),
        _tool("message-t1", "call-1", "ok"),
    ]
    html = build_export(_session(messages, request_context=_context()))
    assert 'class="anchor"' not in html and "data-anchor" not in html
    assert "复制链接" not in html  # 旧的「复制定位链接」按钮不再存在
    # 定位能力保留：条目标识与大纲 href 仍可跳转
    assert 'id="message-u1"' in html and 'id="tool-call-call-1"' in html
    assert 'href="#message-u1"' in html and 'href="#tool-call-call-1"' in html


# ---------- 消息 id 复制 ----------

def test_every_message_entry_has_copy_id_button():
    messages = [
        _user("message-u1", "hi"),
        _assistant("message-a1", "回复"),
        _assistant("message-a2", "", tool_calls=[_tc("call-1", "terminal", '{"command": "ls"}')]),
        _tool("message-t1", "call-1", "ok"),
        _tool("message-t9", "call-9", "orphan output"),
    ]
    html = build_export(_session(messages, request_context=_context()))
    for mid in ("message-u1", "message-a1", "message-a2", "message-t1", "message-t9"):
        assert (f'<button class="copy-id" data-copy="{mid}" title="Copy message id" '
                f'aria-label="Copy message id">ID</button>') in html
    # 按钮在条目头部 / 工具卡头部（卡片右上角）内，按钮面只显示 ID，不展示完整 id
    assert html.count('class="copy-id"') == 5  # 4 个条目 + 1 张工具卡（工具结果消息 message-t1）
    head = html.split('<article class="entry user" id="message-u1">')[1].split("</article>")[0]
    head = head.split('<div class="entry-head">')[1].split("</div>")[0]
    assert 'class="copy-id" data-copy="message-u1"' in head
    assert ">ID</button>" in head
    assert "message-u1" not in head.split('data-copy="message-u1"')[1]  # 不把完整 id 当作可见文本
    # 工具卡：复制按钮在 tool-head 末尾（卡片右上角），复制的是工具结果消息 id
    card_head = html.split('<div class="tool-head">')[1].split("</div>")[0]
    assert card_head.rstrip().endswith('data-copy="message-t1" title="Copy message id" '
                                       'aria-label="Copy message id">ID</button>')


def test_tool_card_without_result_has_no_copy_id_button():
    messages = [_assistant("message-a1", "", tool_calls=[_tc("call-1", "terminal", '{"command": "x"}')])]
    html = build_export(_session(messages, request_context=_context()))
    card = html.split('<div class="tool-card ok"')[1].split("</article>")[0]
    assert 'class="copy-id"' not in card  # 无工具结果消息 → 无 id 可复制
    assert '<div class="tool-pending">(no result recorded)</div>' in card


def test_copy_id_button_skipped_without_message_id():
    message = Message(role="user", id="", content="无 id", timestamp=TS)
    html = build_export(_session([message], request_context=_context()))
    assert 'class="copy-id"' not in html
    assert "Copy message id" not in html


def test_copy_id_script_and_feedback_styles():
    html = build_export(_session([_user("message-u1", "hi")], request_context=_context()))
    assert "navigator.clipboard" in html  # 优先 Clipboard API
    assert "execCommand" in html  # file:// 下剪贴板 API 不可用时的回退
    assert 'btn.getAttribute("data-copy")' in html
    assert 'btn.textContent = cls === "copied" ? "✓" : "✗";' in html  # 按钮面反馈成功 / 失败
    assert 'btn.textContent = "ID";' in html  # 反馈结束后恢复 ID


def test_copy_button_text_is_not_searchable():
    html = build_export(_session([_user("message-u1", "hi")], request_context=_context()))
    assert "var haystack = entryText(entry);" in html  # 检索串排除按钮文案
    assert 'tag === "SCRIPT" || tag === "STYLE" || tag === "BUTTON"' in html
    assert '|| tag === "BUTTON"' in html  # 搜索高亮不进入按钮内部


def test_user_image_content_embedded():
    content = [{"type": "text", "text": "看图"},
               {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]
    html = build_export(_session([_user("message-u1", content)], request_context=_context()))
    assert 'class="msg-image" src="data:image/png;base64,AAAA"' in html
    assert "看图" in html


# ---------- 工具卡 ----------

def test_tool_call_and_result_paired_into_one_card():
    messages = [
        _user("message-u1", "跑一下"),
        _assistant("message-a1", "", tool_calls=[_tc("call-1", "terminal", '{"command": "ls -la"}'),
                                                 _tc("call-2", "read_file", '{"path": "docs/a.md"}')]),
        _tool("message-t1", "call-1", "a.txt\nb.txt"),
        _tool("message-t2", "call-2", "file body"),
    ]
    html = build_export(_session(messages, request_context=_context()))
    assert html.count('id="tool-call-call-1"') == 1
    assert html.count('id="tool-call-call-2"') == 1
    assert html.count("a.txt") == 1  # 结果并回工具卡，不再独立成条目
    assert 'class="entry tool"' not in html
    assert "Tool result · 2 lines" in html and "Tool result · 1 lines" in html
    assert "2 calls (terminal ×1 · read_file ×1)" in html
    assert 'title="ls -la"' in html  # terminal 的 command 摘要（完整、未截断）


def test_single_key_single_line_args_summary_is_complete():
    messages = [_assistant("message-a1", "", tool_calls=[
        _tc("call-1", "terminal", '{"command": "ls -la"}')])]
    html = build_export(_session(messages, request_context=_context()))
    assert '<summary>Arguments</summary>' not in html  # 摘要已是完整参数，无需重复展开
    assert 'title="ls -la"' in html


def test_multiline_single_key_args_keep_full_text_in_details():
    command = "echo a\necho b"
    messages = [_assistant("message-a1", "", tool_calls=[
        _tc("call-1", "terminal", json.dumps({"command": command}))])]
    html = build_export(_session(messages, request_context=_context()))
    assert '<details class="tool-params"><summary>Arguments</summary>' in html
    assert "echo a\\necho b" in html  # 原始 JSON 文本未失真（压平会丢换行）


def test_orphan_tool_result_rendered_separately():
    html = build_export(_session([_tool("message-t9", "call-9", "orphan output")], request_context=_context()))
    assert 'class="entry tool"' in html
    assert "orphan output" in html
    assert 'id="tool-call-call-9"' in html  # 与大纲目标一致：点击可定位
    outline = _outline(html)
    assert 'href="#tool-call-call-9"' in outline


def test_long_tool_output_collapsed_with_full_text_in_dom():
    body = "\n".join(f"line-{i}" for i in range(1, 26))  # 25 行 > 20 行阈值
    messages = [_assistant("message-a1", "", tool_calls=[_tc("call-1", "terminal", '{"command": "seq"}')]),
                _tool("message-t1", "call-1", body)]
    html = build_export(_session(messages, request_context=_context()))
    assert '<details class="tool-output">' in html
    assert "Show all 25 lines" in html and "collapsed" in html
    preview = html.split('<pre class="tool-out-preview">')[1].split("</pre>")[0]
    assert "line-10" in preview and "line-11" not in preview
    full = html.split('<pre class="tool-out-full">')[1].split("</pre>")[0]
    assert "line-25" in full


def test_show_all_toggle_swaps_text_on_open():
    body = "\n".join(f"line-{i}" for i in range(1, 26))  # 25 行 > 20 行阈值
    messages = [_assistant("message-a1", "", tool_calls=[_tc("call-1", "terminal", '{"command": "seq"}')]),
                _tool("message-t1", "call-1", body)]
    html = build_export(_session(messages, request_context=_context()))
    # 初始文本即折叠态文案，展开态文案由 data-hide 给出
    assert '<summary data-hide="Collapse">Show all 25 lines</summary>' in html
    assert "var showText = summary.textContent;" in html
    assert "summary.textContent = detail.open ? hideText : showText;" in html
    assert 'detail.addEventListener("toggle"' in html
    assert "scheduleSearchRefresh();" in html  # 改写文案后保持搜索高亮一致


def test_short_tool_output_not_collapsed():
    body = "\n".join(f"l{i}" for i in range(20))  # 恰好 20 行 = 阈值，不折叠
    messages = [_assistant("message-a1", "", tool_calls=[_tc("call-1", "terminal", '{"command": "x"}')]),
                _tool("message-t1", "call-1", body)]
    html = build_export(_session(messages, request_context=_context()))
    assert '<details class="tool-output">' not in html
    assert f'<pre class="tool-out-full">{body}</pre>' in html


def test_trailing_newline_does_not_count_as_extra_line():
    body = "\n".join(f"l{i}" for i in range(20)) + "\n"  # 20 行 + 结尾换行：仍为 20 行
    messages = [_assistant("message-a1", "", tool_calls=[_tc("call-1", "terminal", '{"command": "x"}')]),
                _tool("message-t1", "call-1", body)]
    html = build_export(_session(messages, request_context=_context()))
    assert "Tool result · 20 lines" in html
    assert '<details class="tool-output">' not in html


def test_tool_message_before_assistant_is_paired_once():
    """tool 消息排在对应 assistant 之前时仍并入该 assistant 的工具卡，不重复渲染孤儿卡。"""
    body = "paired output"
    messages = [_tool("message-t1", "call-1", body),
                _assistant("message-a1", "", tool_calls=[_tc("call-1", "terminal", '{"command": "x"}')])]
    html = build_export(_session(messages, request_context=_context()))
    assert html.count(f'id="tool-call-call-1"') == 1
    assert html.count(body) == 1


def test_tool_error_marked():
    messages = [_assistant("message-a1", "", tool_calls=[_tc("call-1", "terminal", '{"command": "x"}')]),
                _tool("message-t1", "call-1", "[Tool Error]: boom")]
    html = build_export(_session(messages, request_context=_context()))
    assert 'class="tool-card error"' in html
    assert "1 failed" in html


def test_diff_payload_rendered_three_colors():
    payload = [["+", 3, "new line"], ["-", 4, "old line"], [" ", 5, "ctx line"]]
    messages = [_assistant("message-a1", "", tool_calls=[_tc("call-1", "edit_file", '{"path": "a.py"}')]),
                _tool("message-t1", "call-1", "Edited a.py.", payload=payload)]
    html = build_export(_session(messages, request_context=_context()))
    assert "Diff · 3 lines" in html
    assert '<pre class="diff">' in html
    assert 'class="diff-add"' in html and 'class="diff-del"' in html and 'class="diff-ctx"' in html
    assert "+3 │ new line" in html and "-4 │ old line" in html and " 5 │ ctx line" in html


def test_long_diff_collapsed_with_preview_and_full_text():
    payload = [["+", i, f"added line {i}"] for i in range(1, 26)]  # 25 行 > 20 行阈值
    messages = [_assistant("message-a1", "", tool_calls=[_tc("call-1", "edit_file", '{"path": "a.py"}')]),
                _tool("message-t1", "call-1", "Edited a.py.", payload=payload)]
    html = build_export(_session(messages, request_context=_context()))
    assert "Diff · 25 lines" in html
    assert '<pre class="diff diff-preview">' in html
    assert ('<details class="tool-output">'
            '<summary data-hide="Collapse">Show all 25 lines</summary>') in html
    preview = html.split('<pre class="diff diff-preview">')[1].split("</pre>")[0]
    assert "added line 10" in preview and "added line 11" not in preview
    assert "25 lines total, collapsed" in preview
    full = html.split('<pre class="diff">')[1].split("</pre>")[0]
    assert "added line 25" in full


def test_multi_key_tool_args_shown_in_details():
    messages = [_assistant("message-a1", "", tool_calls=[
        _tc("call-1", "grep", json.dumps({"pattern": "TODO", "path": "core"}))])]
    html = build_export(_session(messages, request_context=_context()))
    assert '<details class="tool-params"><summary>Arguments</summary>' in html
    assert "&quot;path&quot;: &quot;core&quot;" in html


# ---------- 侧边栏大纲 ----------

def test_outline_lists_user_messages_and_tool_calls():
    messages = [
        _user("message-u1", "第一条用户消息"),
        _assistant("message-a1", "", tool_calls=[_tc("call-1", "terminal", '{"command": "ls"}')]),
        _tool("message-t1", "call-1", "ok"),
        _user("message-u2", "第二条用户消息"),
    ]
    html = build_export(_session(messages, request_context=_context()))
    outline = _outline(html)
    assert 'href="#message-u1"' in outline and 'href="#message-u2"' in outline
    assert 'href="#tool-call-call-1"' in outline
    assert "第一条用户消息" in outline and "第二条用户消息" in outline
    assert "terminal: ls" in outline
    assert '<span class="role-tag">[user]</span>' in outline
    assert '<span class="role-tag">[tool]</span>' in outline
    assert 'id="message-u1"' in html and 'id="message-u2"' in html


def test_outline_marks_assistant_without_tool_calls():
    messages = [
        _user("message-u1", "问题"),
        _assistant("message-a1", "纯文本回答，没有工具调用"),
        _assistant("message-a2", "", tool_calls=[_tc("call-1", "terminal", '{"command": "ls"}')]),
        _tool("message-t1", "call-1", "ok"),
    ]
    html = build_export(_session(messages, request_context=_context()))
    outline = _outline(html)
    assert 'href="#message-a1"' in outline
    assert '<span class="role-tag">[assistant]</span>' in outline
    assert "纯文本回答，没有工具调用" in outline
    assert 'href="#message-a2"' not in outline  # 带工具调用的 assistant 由 [tool] 条目代表
    assert 'href="#tool-call-call-1"' in outline
    assert 'class="outline-item role-tool" href="#tool-call-call-1"' in outline  # 成功：无 error 类


def test_outline_marks_failed_tool_entry_red():
    messages = [
        _assistant("message-a1", "", tool_calls=[
            _tc("call-1", "terminal", '{"command": "ok"}'),
            _tc("call-2", "terminal", '{"command": "boom"}'),
        ]),
        _tool("message-t1", "call-1", "fine"),
        _tool("message-t2", "call-2", "[Tool Error]: boom"),
    ]
    html = build_export(_session(messages, request_context=_context()))
    outline = _outline(html)
    assert 'class="outline-item role-tool" href="#tool-call-call-1"' in outline
    assert 'class="outline-item role-tool error" href="#tool-call-call-2"' in outline
    assert '<span class="role-tag">[tool]</span>' in outline  # 标签文本不变，只加 error 类
    assert ".outline-item.role-tool.error .role-tag{color:var(--red)}" in html


def test_outline_orphan_failed_tool_entry_marked():
    html = build_export(_session([_tool("message-t9", "call-9", "[Tool Error]: boom")],
                                 request_context=_context()))
    outline = _outline(html)
    assert 'class="outline-item role-tool error" href="#tool-call-call-9"' in outline


# ---------- 请求上下文记录 / 回退重建 ----------

def test_request_context_system_prompt_and_tools_rendered():
    prompt = "\n".join(f"sys-line-{i}" for i in range(1, 16))
    tools = [
        {"type": "function", "function": {"name": "terminal", "description": "Run a command",
                                          "parameters": {"type": "object"}}},
        {"type": "function", "function": {"name": "grep", "description": "Search files",
                                          "parameters": {}}},
    ]
    html = build_export(_session([_user("message-u1", "hi")],
                                 request_context=_context(system_prompt=prompt, tools=tools)))
    assert '<span class="tag">Request context</span>' in html
    assert "Captured at 2026-12-27 10:00:00" in html
    assert "sys-line-10" in html and "sys-line-11" in html
    preview = html.split('<div class="md system-preview">')[1].split('<details class="system-full">')[0]
    assert "sys-line-10" in preview and "sys-line-11" not in preview
    assert "Show full prompt (15 lines · " in html
    assert "Tool definitions · 2" in html
    assert "terminal" in html and "Run a command" in html and "Parameter schema" in html
    assert "it is not what the model actually received" not in html


def test_system_prompt_is_rendered_as_markdown():
    prompt = "# System\n\n- item one\n- **bold** item\n\n```py\nx = 1\n```"
    html = build_export(_session([_user("message-u1", "hi")],
                                 request_context=_context(system_prompt=prompt)))
    card = html.split('<section class="card system-card" id="system-card">')[1].split("</section>")[0]
    assert "<h1>System</h1>" in card
    assert "<li>item one</li>" in card and "<strong>bold</strong>" in card
    assert '<pre class="code"><code>x = 1</code></pre>' in card
    assert "&lt;h1&gt;" not in card


def test_system_prompt_table_cells_with_br_and_escaped_pipes():
    # 记忆表单元格由 core.context.prompt._escape_table_cell 产出：竖线转义为 \|，换行转成 <br>
    content_cell = "line1<br><br>\\| 通道 \\| 结果 \\|<br>\\|---\\|---\\|"
    prompt = ("|Memory title|Memory content|Memory type|Scope|\n"
              "|---|---|---|---|\n"
              f"|arena|{content_cell}|local|global|\n")
    html = build_export(_session([_user("message-u1", "hi")],
                                 request_context=_context(system_prompt=prompt)))
    card = html.split('<section class="card system-card" id="system-card">')[1].split("</section>")[0]
    full = card.split('<details class="system-full">')[1]  # 预览与全文各渲染一次，只看全文
    assert full.count("<th>") == 4
    arena_row = [row for row in re.findall(r"<tr>(.*?)</tr>", full, re.S) if "arena" in row][0]
    assert arena_row.count("<td>") == 4
    assert "line1<br><br>| 通道 | 结果 |" in arena_row
    assert "&lt;br&gt;" not in card


def test_missing_request_context_rebuilds_and_labels(monkeypatch):
    monkeypatch.setattr("core.export.exporter._rebuild_request",
                        lambda: RequestContext(system_prompt="REBUILT-PROMPT-TEXT"))
    html = build_export(_session([_user("message-u1", "hi")]))
    assert "REBUILT-PROMPT-TEXT" in html
    assert '<span class="tag warn">Rebuilt at export</span>' in html
    assert "it is not what the model actually received" in html
    assert "none (rebuilt at export)" in html
    assert "No tool definitions recorded" in html


def test_rebuild_failure_exports_without_request_context(monkeypatch):
    import core.export.exporter as exporter

    monkeypatch.setattr("core.context.prompt.build_system_prompt",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    html = exporter.build_export(_session([_user("message-u1", "hi")]))
    assert "(no system prompt captured)" in html
    assert "Rebuilt at export" in html


# ---------- 导出文件 ----------

def test_write_export_filename_and_collision(tmp_path, monkeypatch):
    monkeypatch.setattr(config.PATHS, "EXPORT_DIR", tmp_path / "exports")
    now = datetime(2026, 12, 27, 19, 0, 0)
    first = write_export("<html>1</html>", SESSION_ID, now=now)
    second = write_export("<html>2</html>", SESSION_ID, now=now)
    assert first.name == "session-export-2026-12-27_19-00-00-2746272e.html"
    assert second.name == "session-export-2026-12-27_19-00-00-2746272e-2.html"
    assert first.parent == tmp_path / "exports"
    assert first.read_text(encoding="utf-8") == "<html>1</html>"
    assert second.read_text(encoding="utf-8") == "<html>2</html>"


def test_build_export_uses_session_request_context():
    session = _session([_user("message-u1", "hi")],
                       request_context=_context(system_prompt="FROM-SESSION-RECORD"))
    html = build_export(session)
    assert "FROM-SESSION-RECORD" in html
    assert '<span class="tag">Request context</span>' in html
    assert "it is not what the model actually received" not in html


def test_export_session_writes_buildable_html(tmp_path, monkeypatch):
    monkeypatch.setattr(config.PATHS, "EXPORT_DIR", tmp_path)
    session = _session([_user("message-u1", "hello export")], request_context=_context())
    path = export_session(session)
    assert path.exists() and path.suffix == ".html"
    text = path.read_text(encoding="utf-8")
    assert "hello export" in text and "<!DOCTYPE html>" in text and "SYS" in text


def test_session_short_id():
    assert _session_short_id(SESSION_ID) == "2746272e"
    assert _session_short_id("") == "session"
    assert _session_short_id("abc.jsonl") == "abc"
