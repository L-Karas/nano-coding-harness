"""导出页的内联资源：深色主题样式与交互脚本（全部内联，导出文件离线可用）。"""

CSS = """
:root{
  --bg:#21252c; --card:#282c34; --border:#3a3f47; --text:#dee0e1; --muted:#9da5a9; --dim:#7e888e;
  --accent:#a798d7; --blue:#5fa8cc; --green:#68b78d; --red:#ea7f81; --yellow:#cd9a22;
  --orange:#e08c3c;
  --user-bg:#213b49; --tool-bg:#34383a; --tool-err:#5b282a; --injected-bg:#3a3055;
  --mark-bg:#4e2f1b; --code-bg:#1c2025;
  --sidebar-width:300px;
  --mono: ui-monospace,'Cascadia Code','Source Code Pro',Menlo,Consolas,'DejaVu Sans Mono',monospace;
}
*{margin:0;padding:0;box-sizing:border-box}
body{font-family:var(--mono);font-size:13px;line-height:1.55;color:var(--text);background:var(--bg)}
a{color:#69add0;text-decoration:none}
a:hover{text-decoration:underline}
button{font-family:inherit;font-size:12px;color:var(--text);background:#333942;border:1px solid var(--border);
  border-radius:4px;padding:3px 8px;cursor:pointer}
button:hover{background:#3d444e}
button.active{background:#213b49;border-color:var(--blue);color:#cfe8f5}
input[type=search]{font-family:inherit;font-size:13px;color:var(--text);background:var(--code-bg);
  border:1px solid var(--border);border-radius:4px;padding:4px 8px;width:260px}
input[type=search]:focus{outline:1px solid var(--blue)}
pre{font-family:var(--mono);white-space:pre-wrap;word-break:break-word}
details{margin:6px 0}
summary{cursor:pointer;color:var(--muted);font-size:12px;user-select:none}
summary:hover{color:var(--text)}
details[open] > summary{color:var(--text)}
#app{display:flex;min-height:100vh}
/* Sidebar outline */
#sidebar{width:var(--sidebar-width);min-width:var(--sidebar-width);max-width:var(--sidebar-width);
  height:100vh;position:sticky;top:0;overflow-y:auto;background:var(--card);
  border-right:1px solid var(--border)}
body.sidebar-hidden #sidebar{display:none}
body.sidebar-hidden #sidebar-resizer{display:none}
#sidebar-head{display:flex;justify-content:space-between;align-items:center;padding:10px 12px;
  border-bottom:1px solid var(--border);color:var(--muted);font-size:12px;position:sticky;top:0;
  background:var(--card);z-index:1}
#outline{padding:6px 0}
.outline-item{display:flex;gap:6px;align-items:baseline;padding:3px 10px;color:var(--muted);
  font-size:12px;border-left:2px solid transparent}
.outline-item:hover{background:#2f353d;text-decoration:none;color:var(--text)}
.outline-item.active{background:var(--user-bg);color:var(--text);border-left-color:var(--blue)}
.outline-item .role-tag{flex:none;font-size:11px;color:var(--dim)}
.outline-item.role-user .role-tag{color:var(--blue)}
.outline-item.role-assistant .role-tag{color:var(--green)}
.outline-item.role-tool .role-tag{color:var(--accent)}
.outline-item.role-tool.error .role-tag{color:var(--red)}
.outline-item.role-injection .role-tag{color:var(--orange)}
.outline-item .label{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
/* Sidebar resizer */
#sidebar-resizer{width:6px;flex:none;cursor:col-resize;background:transparent;
  border-left:1px solid var(--border);touch-action:none}
#sidebar-resizer:hover,body.sidebar-resizing #sidebar-resizer{background:rgba(95,168,204,.4)}
body.sidebar-resizing{cursor:col-resize;user-select:none}
/* Main column (centered) */
#content{flex:1;min-width:0;max-width:1020px;margin:0 auto;padding:0 24px 80px}
#toolbar{position:sticky;top:0;z-index:10;display:flex;flex-wrap:wrap;gap:6px;align-items:center;
  padding:8px 0;background:var(--bg);border-bottom:1px solid var(--border)}
#toolbar .sep{width:1px;height:18px;background:var(--border);margin:0 4px}
#status{margin-left:auto;color:var(--muted);font-size:12px}
.card{background:var(--card);border:1px solid var(--border);border-radius:6px;padding:12px 14px;margin:14px 0}
#header h1{font-size:16px;margin-bottom:8px;word-break:break-all}
.info-grid,.stats-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:4px 16px}
.info-grid{margin:8px 0}
.stats-grid{margin:8px 0;padding-top:8px;border-top:1px dashed var(--border)}
.item{display:flex;gap:8px;font-size:12px}
.k{color:var(--dim);flex:none;min-width:96px}
.v{color:var(--text);overflow-wrap:anywhere}
.note{margin-top:10px;padding-top:8px;border-top:1px dashed var(--border);color:var(--dim);font-size:11px;line-height:1.6}
.tag{display:inline-block;font-size:11px;padding:1px 6px;border-radius:3px;background:#2f3a44;
  color:var(--muted);border:1px solid var(--border)}
.tag.warn{background:#4e2f1b;color:#f0c674;border-color:#7a4a26}
.card-head{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:6px}
.card-head h2{font-size:13px;color:var(--accent)}
.muted{color:var(--muted)}
.dim{color:var(--dim)}
.warn-line{margin:6px 0;padding:6px 8px;border-radius:4px;background:#4e2f1b;color:#f0c674;font-size:12px}
/* System Prompt / tool definitions */
.system-preview,.system-full .md{background:var(--code-bg);border-radius:4px;padding:8px 10px;
  font-size:12px;color:#cfd6da}
.system-card:has(details[open]) .system-preview{display:none}
.tool-def{border-top:1px dashed var(--border);padding:8px 0}
.tool-def:first-of-type{border-top:0}
.tool-def-name{color:var(--accent);font-weight:bold;font-size:12px}
.tool-def-desc{margin:4px 0;color:var(--muted);font-size:12px}
.tool-schema pre{margin-top:4px;background:var(--code-bg);border-radius:4px;padding:6px 8px;font-size:12px}
/* 消息条目 */
.entry{margin:14px 0;padding:10px 12px;border-radius:6px;background:var(--card);border-left:3px solid #4a515a}
.entry.user{background:var(--user-bg);border-left-color:var(--blue)}
.entry.assistant{border-left-color:var(--accent)}
.entry.tool{border-left-color:var(--yellow)}
/* 锚点跳转时给 sticky 工具栏留出空间，目标内容不被顶出视口 */
.entry,.tool-card{scroll-margin-top:96px}
/* 大纲点击定位后的目标高亮（动画结束后恢复条目自身背景色） */
@keyframes jump-highlight{
  0%{box-shadow:0 0 0 2px var(--blue),0 0 14px rgba(95,168,204,.8);background-color:#2f4a5a}
  100%{box-shadow:0 0 0 0 rgba(95,168,204,0)}
}
.entry.jump-highlight,.tool-card.jump-highlight{animation:jump-highlight 1.6s ease-out}
.entry-head{display:flex;align-items:center;gap:8px;margin-bottom:4px;font-size:11px}
/* 条目 / 工具卡右上角的 id 复制按钮：按钮面只显示 ID，点击复制完整 id */
.copy-id{margin-left:auto;flex:none;padding:0 6px;font-size:10px;line-height:16px;
  color:var(--dim);background:transparent;border:1px solid var(--border);border-radius:3px}
.copy-id:hover{color:var(--text);background:#333942}
.copy-id.copied{color:var(--green);border-color:var(--green)}
.copy-id.copy-failed{color:var(--red);border-color:var(--red)}
.role{font-weight:bold;text-transform:uppercase;letter-spacing:.04em}
.entry.user .role{color:#8fd0f0}
.entry.assistant .role{color:var(--accent)}
.entry.tool .role{color:var(--yellow)}
.ts{color:var(--dim);font-size:11px}
details.thinking{margin:4px 0 8px}
details.thinking summary{color:var(--muted);font-style:italic}
.thinking-text{color:#96a0a4;font-style:italic;background:#24282e;border-radius:4px;padding:8px 10px;font-size:12px}
.usage{margin:6px 0 4px;color:var(--dim);font-size:11px}
details.injected{background:var(--injected-bg);border-radius:5px;padding:6px 10px;margin:4px 0}
details.injected summary{color:#c9b8f0}
/* 工具卡 */
.tool-card{margin:8px 0;border:1px solid var(--border);border-radius:5px;background:var(--tool-bg);overflow:hidden}
.tool-card.ok{border-left:3px solid var(--green)}
.tool-card.error{border-left:3px solid var(--red);background:var(--tool-err)}
.tool-head{display:flex;align-items:baseline;gap:8px;padding:5px 8px;background:#30353b;font-size:12px}
.tool-card.error .tool-head{background:#4d2224}
.tool-name{color:var(--accent);font-weight:bold;flex:none}
.tool-arg{color:var(--text);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1;min-width:0}
.tool-body{padding:6px 8px}
.tool-body pre{background:var(--code-bg);border-radius:4px;padding:6px 8px;font-size:12px;color:#c6ced2}
.tool-params pre,.tool-schema pre{margin-top:4px}
.tool-output-label{color:var(--muted);font-size:11px;margin:2px 0}
.tool-result:has(details[open]) .tool-out-preview,
.tool-result:has(details[open]) .diff-preview{display:none}
.tool-pending{color:var(--dim);font-size:12px;font-style:italic}
pre.diff{background:var(--code-bg);border-radius:4px;padding:6px 8px;font-size:12px;margin-top:4px}
.diff-add{color:#b5bd68;display:block}
.diff-del{color:#f87171;display:block}
.diff-ctx{color:var(--dim);display:block}
/* Markdown 正文 */
.md{margin:4px 0}
.md p{margin:6px 0}
.md h1,.md h2,.md h3,.md h4,.md h5,.md h6{color:var(--yellow);margin:10px 0 4px;line-height:1.3}
.md h1{font-size:16px}
.md h2{font-size:15px}
.md h3{font-size:14px}
.md h4,.md h5,.md h6{font-size:13px}
.md ul,.md ol{margin:6px 0 6px 20px}
.md li{margin:2px 0}
.md code{background:var(--code-bg);color:var(--accent);border-radius:3px;padding:1px 4px;font-size:12px}
.md pre.code{background:var(--code-bg);border-radius:4px;padding:8px 10px;margin:6px 0;overflow-x:auto}
.md pre.code code{background:none;color:#9bc98f;padding:0}
.md blockquote{border-left:3px solid var(--dim);margin:6px 0;padding:2px 10px;color:var(--muted)}
.md hr{border:0;border-top:1px solid var(--border);margin:10px 0}
.md table{border-collapse:collapse;margin:6px 0;font-size:12px}
.md th,.md td{border:1px solid var(--border);padding:3px 6px;text-align:left;vertical-align:top}
.md th{background:#2f353d;color:var(--text)}
.msg-image{max-width:100%;max-height:480px;border-radius:4px;border:1px solid var(--border);
  margin:6px 0;display:block}
/* 搜索与过滤 */
mark{background:var(--mark-bg);color:#ffd9a0;border-radius:2px}
.search-hidden{display:none !important}
/* 消息类型过滤（Assistant / Tool / User 多选；按钮激活 = 展示该类型） */
body.hide-user .entry.user{display:none}
body.hide-tool .tool-card,
body.hide-tool .entry.tool{display:none}
body.hide-assistant .entry.assistant:not(.has-tools){display:none}
body.hide-assistant .entry.assistant.has-tools > :not(.tool-card){display:none}
body.hide-assistant .entry.assistant.has-tools{background:transparent;border-left-color:transparent;
  padding:0;margin:0}
footer{color:var(--dim);font-size:11px;margin-top:20px;text-align:center}
"""

JS = r"""
(function () {
  "use strict";
  var body = document.body;
  var entries = Array.prototype.slice.call(document.querySelectorAll("#messages .entry"));
  var statusEl = document.getElementById("status");
  var searchInput = document.getElementById("search");
  var outlineLinks = Array.prototype.slice.call(document.querySelectorAll("#outline .outline-item"));
  var MAX_MARKS = 4000;
  var marks = [];
  var matchedEntries = 0;

  function updateStatus() {
    if (!statusEl) return;
    var visible = 0;
    // 助手隐藏但保留工具卡外壳时，外壳无可见内容（高度为 0），不计入可见条目
    entries.forEach(function (el) {
      if (el.offsetParent !== null && el.offsetHeight > 0) visible += 1;
    });
    var text = "Visible " + visible + " / " + entries.length;
    if (searchInput && searchInput.value.trim()) text += " · " + matchedEntries + " matches";
    statusEl.textContent = text;
  }

  // ---- 消息类型过滤（Assistant / Tool / User 可多选；按钮激活 = 展示该类型）----
  Array.prototype.forEach.call(document.querySelectorAll(".toggle[data-role]"), function (btn) {
    btn.addEventListener("click", function () {
      var hidden = body.classList.toggle("hide-" + btn.getAttribute("data-role"));
      btn.classList.toggle("active", !hidden);
      updateStatus();
    });
  });

  // ---- 全局展开 / 折叠 ----
  function toggleDetails(selector, btn) {
    var list = Array.prototype.slice.call(document.querySelectorAll(selector));
    if (!list.length) return;
    var anyClosed = list.some(function (detail) { return !detail.open; });
    list.forEach(function (detail) { detail.open = anyClosed; });
    btn.classList.toggle("active", anyClosed);
  }
  var expandThinking = document.getElementById("expand-thinking");
  var expandTools = document.getElementById("expand-tools");
  var expandAll = document.getElementById("expand-all");
  if (expandThinking) expandThinking.addEventListener("click", function () {
    toggleDetails("details.thinking", expandThinking);
  });
  if (expandTools) expandTools.addEventListener("click", function () {
    toggleDetails("details.tool-output", expandTools);
  });
  if (expandAll) expandAll.addEventListener("click", function () {
    toggleDetails("#messages details, #system-card details, #tools-card details", expandAll);
  });

  // ---- 全文开关文案随展开状态切换（折叠：Show all N lines / 展开：Collapse）----
  Array.prototype.forEach.call(document.querySelectorAll("details.tool-output"), function (detail) {
    var summary = detail.querySelector("summary");
    if (!summary) return;
    var showText = summary.textContent;  // 初始文本即折叠态文案
    var hideText = summary.getAttribute("data-hide");
    if (!hideText) return;
    detail.addEventListener("toggle", function () {
      summary.textContent = detail.open ? hideText : showText;
      scheduleSearchRefresh();
    });
  });

  // ---- 搜索（空格分词 AND，命中高亮）----
  function clearMarks() {
    marks.forEach(function (mark) {
      var parent = mark.parentNode;
      if (!parent) return;
      parent.replaceChild(document.createTextNode(mark.textContent), mark);
      parent.normalize();
    });
    marks = [];
  }

  function highlightTextNode(node, terms) {
    var text = node.nodeValue || "";
    var lower = text.toLowerCase();
    var ranges = [];
    terms.forEach(function (term) {
      var from = 0;
      var at;
      while ((at = lower.indexOf(term, from)) !== -1) {
        ranges.push([at, at + term.length]);
        from = at + term.length;
      }
    });
    if (!ranges.length) return;
    ranges.sort(function (a, b) { return a[0] - b[0]; });
    var merged = [];
    ranges.forEach(function (range) {
      var last = merged[merged.length - 1];
      if (last && range[0] <= last[1]) last[1] = Math.max(last[1], range[1]);
      else merged.push([range[0], range[1]]);
    });
    var frag = document.createDocumentFragment();
    var pos = 0;
    merged.forEach(function (range) {
      if (range[0] > pos) frag.appendChild(document.createTextNode(text.slice(pos, range[0])));
      if (marks.length < MAX_MARKS) {
        var mark = document.createElement("mark");
        mark.textContent = text.slice(range[0], range[1]);
        marks.push(mark);
        frag.appendChild(mark);
      } else {
        frag.appendChild(document.createTextNode(text.slice(range[0], range[1])));
      }
      pos = range[1];
    });
    if (pos < text.length) frag.appendChild(document.createTextNode(text.slice(pos)));
    node.parentNode.replaceChild(frag, node);
  }

  function highlightEntry(entry, terms) {
    var walker = document.createTreeWalker(entry, NodeFilter.SHOW_TEXT, {
      acceptNode: function (node) {
        var tag = node.parentNode && node.parentNode.nodeName;
        if (tag === "SCRIPT" || tag === "STYLE" || tag === "MARK" || tag === "BUTTON") {
          return NodeFilter.FILTER_REJECT;
        }
        return node.nodeValue && node.nodeValue.trim() ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT;
      }
    });
    var nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    nodes.forEach(function (node) {
      if (marks.length < MAX_MARKS) highlightTextNode(node, terms);
    });
  }

  // 条目的检索串：排除按钮文案（如复制按钮的 ID），避免污染搜索命中
  function entryText(entry) {
    var parts = [];
    var walker = document.createTreeWalker(entry, NodeFilter.SHOW_TEXT, {
      acceptNode: function (node) {
        var tag = node.parentNode && node.parentNode.nodeName;
        return tag === "SCRIPT" || tag === "STYLE" || tag === "BUTTON"
          ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT;
      }
    });
    while (walker.nextNode()) parts.push(walker.currentNode.nodeValue);
    return parts.join("").toLowerCase();
  }

  function runSearch() {
    clearMarks();
    var raw = searchInput ? searchInput.value.trim().toLowerCase() : "";
    var terms = raw ? raw.split(/\s+/).filter(Boolean) : [];
    matchedEntries = 0;
    entries.forEach(function (entry) {
      if (!terms.length) {
        entry.classList.remove("search-hidden");
        return;
      }
      var haystack = entryText(entry);
      var hit = terms.every(function (term) { return haystack.indexOf(term) !== -1; });
      entry.classList.toggle("search-hidden", !hit);
      if (hit) {
        matchedEntries += 1;
        highlightEntry(entry, terms);
      }
    });
    updateStatus();
  }

  // 全文开关切换会改写 summary 文案：搜索激活时重跑一次高亮，使命中标记与当前文本一致
  function scheduleSearchRefresh() {
    if (!marks.length) return;
    if (searchTimer) clearTimeout(searchTimer);
    searchTimer = setTimeout(runSearch, 0);
  }

  var searchTimer = null;
  if (searchInput) {
    searchInput.addEventListener("input", function () {
      if (searchTimer) clearTimeout(searchTimer);
      searchTimer = setTimeout(runSearch, 120);
    });
  }

  // ---- 键盘：/ 聚焦搜索，Esc 清空 ----
  document.addEventListener("keydown", function (event) {
    var target = event.target;
    var typing = target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.isContentEditable);
    if (event.key === "/" && !typing) {
      event.preventDefault();
      if (searchInput) searchInput.focus();
    } else if (event.key === "Escape" && target === searchInput) {
      searchInput.value = "";
      runSearch();
      searchInput.blur();
    }
  });

  // ---- 复制消息 id（按钮位于条目 / 工具卡右上角，按钮面只显示 ID）----
  function legacyCopy(text) {
    var area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.top = "-1000px";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    var ok = false;
    try { ok = document.execCommand("copy"); } catch (err) { ok = false; }
    document.body.removeChild(area);
    return ok;
  }

  function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(text).catch(function () {
        if (!legacyCopy(text)) throw new Error("copy failed");
      });
    }
    return legacyCopy(text) ? Promise.resolve() : Promise.reject(new Error("copy failed"));
  }

  function flashCopy(btn, cls) {
    btn.classList.remove("copied", "copy-failed");
    btn.classList.add(cls);
    btn.textContent = cls === "copied" ? "✓" : "✗";
    if (btn._copyTimer) clearTimeout(btn._copyTimer);
    btn._copyTimer = setTimeout(function () {
      btn.classList.remove("copied", "copy-failed");
      btn.textContent = "ID";
    }, 1200);
  }

  Array.prototype.forEach.call(document.querySelectorAll(".copy-id"), function (btn) {
    btn.addEventListener("click", function () {
      var text = btn.getAttribute("data-copy") || "";
      if (!text) return;
      copyText(text).then(function () { flashCopy(btn, "copied"); },
                          function () { flashCopy(btn, "copy-failed"); });
    });
  });

  // ---- 侧边栏收起 / 展开 ----
  var sidebarToggle = document.getElementById("sidebar-toggle");
  var sidebarClose = document.getElementById("sidebar-close");
  if (sidebarToggle) sidebarToggle.addEventListener("click", function () {
    body.classList.toggle("sidebar-hidden");
  });
  if (sidebarClose) sidebarClose.addEventListener("click", function () {
    body.classList.add("sidebar-hidden");
  });

  // ---- 侧边栏宽度拖拽（左右拉伸；双击复位）----
  var resizer = document.getElementById("sidebar-resizer");
  var MIN_SIDEBAR = 240;
  var MAX_SIDEBAR = 840;
  var DEFAULT_SIDEBAR = 300;
  var STORAGE_KEY = "nano-export:sidebar-width";
  var sidebarWidth = DEFAULT_SIDEBAR;

  function applySidebarWidth(px) {
    sidebarWidth = Math.max(MIN_SIDEBAR, Math.min(MAX_SIDEBAR, Math.round(px)));
    document.documentElement.style.setProperty("--sidebar-width", sidebarWidth + "px");
    return sidebarWidth;
  }
  function saveSidebarWidth() {
    try { localStorage.setItem(STORAGE_KEY, String(sidebarWidth)); } catch (err) { /* file:// 下可能禁用 */ }
  }
  if (resizer) {
    resizer.addEventListener("pointerdown", function (event) {
      event.preventDefault();
      body.classList.add("sidebar-resizing");
      try { resizer.setPointerCapture(event.pointerId); } catch (err) { /* 忽略 */ }
    });
    resizer.addEventListener("pointermove", function (event) {
      if (!body.classList.contains("sidebar-resizing")) return;
      applySidebarWidth(event.clientX);
    });
    var stopResize = function (event) {
      if (!body.classList.contains("sidebar-resizing")) return;
      body.classList.remove("sidebar-resizing");
      try { resizer.releasePointerCapture(event.pointerId); } catch (err) { /* 忽略 */ }
      saveSidebarWidth();
    };
    resizer.addEventListener("pointerup", stopResize);
    resizer.addEventListener("pointercancel", stopResize);
    resizer.addEventListener("dblclick", function () {
      applySidebarWidth(DEFAULT_SIDEBAR);
      saveSidebarWidth();
    });
    try {
      var saved = parseInt(localStorage.getItem(STORAGE_KEY), 10);
      if (saved > 0) applySidebarWidth(saved);
    } catch (err) { /* 忽略 */ }
  }

  // ---- 大纲当前项高亮 ----
  var outlineTargets = outlineLinks.map(function (link) {
    return { link: link, el: document.getElementById(link.getAttribute("data-target")) };
  }).filter(function (pair) { return pair.el; });
  var scrollPending = false;

  function updateActiveOutline() {
    scrollPending = false;
    if (!outlineTargets.length) return;
    var active = null;
    for (var i = 0; i < outlineTargets.length; i += 1) {
      if (outlineTargets[i].el.getBoundingClientRect().top <= 110) active = outlineTargets[i];
      else break;
    }
    if (!active) active = outlineTargets[0];
    outlineTargets.forEach(function (pair) { pair.link.classList.toggle("active", pair === active); });
  }
  window.addEventListener("scroll", function () {
    if (!scrollPending) {
      scrollPending = true;
      requestAnimationFrame(updateActiveOutline);
    }
  }, { passive: true });

  // ---- 大纲点击定位：目标消息高亮提示 ----
  outlineTargets.forEach(function (pair) {
    pair.link.addEventListener("click", function () {
      pair.el.classList.remove("jump-highlight");
      void pair.el.offsetWidth;  // 读取布局属性触发重排，重复点击同一条目时重新启动动画
      pair.el.classList.add("jump-highlight");
    });
    pair.el.addEventListener("animationend", function () {
      pair.el.classList.remove("jump-highlight");  // 动画结束后清除高亮类
    });
  });

  updateStatus();
  updateActiveOutline();
})();
"""
