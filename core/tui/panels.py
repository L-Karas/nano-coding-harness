"""主界面左栏分区部件：欢迎标题 / 聊天画板 / 底部停靠区（App 只组装，样式按 id 在 app.css）。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pyfiglet import figlet_format
from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from core.tui.footer import _FooterBar
from core.tui.status import _StatusLine
from core.tui.theme import SECONDARY_TEXT, PLACEHOLDER
from core.tui.widgets import _ClarifyList, _CommandInput


def _welcome_text(title: str, subtitle: str) -> Text:
    """构造欢迎标题。

    Args:
        title: 标题；非 ASCII 字符会被滤除。
        subtitle: 副标题；为空时不追加。

    Returns:
        块状大字标题（绿色）与次级灰副标题。
    """
    ascii_title = "".join(ch for ch in title.upper() if ch.isascii())
    art = ""
    if ascii_title:
        art = "\n".join(line.rstrip() for line in figlet_format(ascii_title).splitlines())
    text = Text(art, style="#4ade80", justify="center")
    if subtitle:
        text.append(("\n" if art else "") + subtitle, style=SECONDARY_TEXT)
    return text


class _Welcome(Static):
    """空聊板时的居中欢迎标题（显隐由 App._set_welcome 切换，#welcome 样式见 app.css）。"""

    def __init__(self, title: str, subtitle: str) -> None:
        """初始化欢迎标题部件。

        Args:
            title: 标题。
            subtitle: 副标题。
        """
        super().__init__(_welcome_text(title, subtitle), id="welcome", markup=False)


class _ChatBoard(VerticalScroll):
    """聊天画板：不满一屏时消息从顶部向下填充，溢出后钉底（anchor）。

    向下滚动到达底边时调用构造参数 `on_bottom`（ChatApp 挂接 Board.on_scrolled_to_bottom，
    收敛窗口化挂载在上滚期间放宽的卡片数）。"""

    def __init__(
        self,
        *children: Any,
        on_bottom: Callable[[], None] | None = None,
        **kwargs: Any,
    ) -> None:
        """初始化画板。

        Args:
            children: 透传给 VerticalScroll 的子部件。
            on_bottom: 滚动位置到达（或越过）底边时的回调；None 表示不通知。
            kwargs: 透传给 VerticalScroll 的其余参数。
        """
        super().__init__(*children, **kwargs)
        self._on_bottom = on_bottom

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        """滚动位置变化：向下滚动到达（或越过）底边时通知宿主。

        Args:
            old_value: 变化前的滚动位置。
            new_value: 变化后的滚动位置。

        只认向下滚动：布局内容收缩时 `_scroll_update` 会把越界的 scroll_y 钳回底部
        （new_value < old_value），那不是用户滚回底部，不能触发窗口收敛。
        """
        super().watch_scroll_y(old_value, new_value)
        if self._on_bottom is not None and new_value >= self.max_scroll_y > old_value:
            self._on_bottom()

    def set_reactive(self, reactive: Any, value: Any) -> None:
        """钳制滚动响应式值，避免未溢出时被钉到底边。

        钉底经 set_reactive 直写负滚动值（绕过 validate_scroll_y）：未溢出时钳为 0，
        避免内容被钉在底边、上方留白；溢出后的 native anchor 行为不变。

        Args:
            reactive: Textual 响应式描述符。
            value: 待写入的值。
        """
        if reactive.name in ("scroll_y", "scroll_target_y") and value < 0:
            value = 0
        super().set_reactive(reactive, value)


class _ChatDock(Vertical):
    """底部固定区：状态行 + / 与 @ 候选列表 + 权限 / clarify 列表 + 输入条 + 页脚三行。

    候选 OptionList 默认隐藏，由 _CommandInput 按 id 整批重建；同刻至多一组可见。
    token 来源由 App 注入页脚，页脚不反向访问 App。"""

    def __init__(self, *, session_tokens: Any = None, **kwargs: Any) -> None:
        """初始化停靠区。

        Args:
            session_tokens: 当前会话 token 来源（传给页脚）；None 表示恒 0。
            kwargs: 透传给 Vertical 的参数。
        """
        super().__init__(**kwargs)
        self._session_tokens = session_tokens or (lambda: 0)

    def compose(self) -> ComposeResult:
        """组装状态行、候选列表、交互列表、输入条与页脚。

        Yields:
            按显示顺序排列的部件。
        """
        yield _StatusLine(id="status")
        yield OptionList(id="cmd-suggest")  # / 指令候选（id = 指令串）
        yield OptionList(id="file-suggest")  # @ 文件补全列表（仅 @ 提及编辑时可见）
        yield OptionList(Option("✓ Yes", id="yes"), Option("✗ No", id="no"), id="perm-list")
        yield _ClarifyList(id="clarify-list")
        with Horizontal(id="inputbar"):  # 上下粗实线输入条：>> 前缀 + 输入框
            yield Static(">> ", id="prompt-mark")
            yield _CommandInput(placeholder=PLACEHOLDER, id="prompt")
        yield _FooterBar(id="footer-bar", session_tokens=self._session_tokens)
