"""聊天画板 Adapter：卡片记录 / 窗口化挂载 / 工具卡并回 / 流式 Markdown / 清板。

宿主（ChatApp）契约：滚动容器取件（`#chat`）、欢迎态回调、占位卡点击路由（`placeholder`
类的卡片 → `load_earlier`，见 ui_textual.ChatApp.on_click）、触底回调接线
（`_ChatBoard(on_bottom=Board.on_scrolled_to_bottom)`）；渲染规则（卡片长什么样）在
core.tui.blocks。

不变式：
- 只在 App 线程调用（线程桥接由 core.tui.render 负责）；
- `_records` 是唯一事实：每张卡（调用 + 并回的结果段）一条记录；DOM 挂载窗口
  `_records[_window_start:]`（恒到尾部）内的卡片，外加至多一张顶部占位卡（更早的卡片已卸出）；
- 贴底时（新增卡片、滚回底部 on_scrolled_to_bottom、提交新回合 anchor）把超出
  WINDOW_CARDS 的最旧卡片卸出窗口；用户上滚与向上翻页（load_earlier）期间放宽，只挂回
  更早的卡片、不卸新卡片；流式输出的卡片与待显示的新卡片不卸；
- 卸出窗口的卡片部件即销毁（Textual prune 清空子树并关闭消息泵，部件不可重挂），
  回看时按记录重建，展开 / 收起状态不保留；
- 翻页（load_earlier）按 PAGE_CARDS 在视口上方插入更早的卡片并补偿 scroll_y，让视口
  停在翻页前正在看的卡片上；新卡片先设为不显示（display: none），等下一次屏幕刷新
  （挂载与排布完成）后再显示并补偿；
- `end_stream` 幂等，尾部半截键帽补发；`stream` 首片自建卡、空片 no-op；
- `merge` 对同一 call_id 只生效一次，未登记的 call_id 独立成卡；
- `clear` 先停流再清记录与部件，最后恢复欢迎态。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from textual.containers import Vertical, VerticalScroll
from textual.widget import Widget
from textual.widgets import Markdown, Static
from textual.widgets.markdown import MarkdownStream

from core.shared.logger import get_logger
from core.tui.blocks import Block, split_trailing_keycap, strip_keycaps
from core.tui.cards import _CappedCardBody

_LOGGER = get_logger(__name__)

WINDOW_CARDS = 50  # 贴底收敛后 DOM 中保留的最近卡片数（不含顶部占位卡）
PAGE_CARDS = 50  # 顶部占位卡一次挂回（翻页）的卡片数
_EARLIER_TEXT = "↑ {count} earlier messages · click to load"


@dataclass
class _Card:
    """一张卡的记录：组成同一张卡的 Block 序列与已挂载时的部件引用。

    Attributes:
        blocks: blocks[0] 建卡，其后为并回的结果段（merge 只追加一次）。
        spin: 工具调用卡等待结果期间是否轮播 spinner；并回 / 回放后为 False。
        container: 已挂载的卡片容器；在窗口外为 None。
        body: 调用卡的正文段（merge 时 stop_spin 用）；非工具卡 / 未挂载为 None。
    """

    blocks: list[Block]
    spin: bool = False
    container: Vertical | None = None
    body: Static | None = None


class Board:
    """聊天画板：Block 记成卡片记录，按窗口挂载卡片，并按 call_id 把工具结果并回调用卡。"""

    def __init__(
        self,
        scroll: Callable[[], VerticalScroll],
        *,
        on_welcome: Callable[[bool], None],
    ) -> None:
        """初始化画板。

        Args:
            scroll: 取聊天滚动容器；惰性求值，允许在挂载前构造。
            on_welcome: 欢迎态回调；追加内容时传 False，清板时传 True。
        """
        self._scroll = scroll
        self._on_welcome = on_welcome
        self._records: list[_Card] = []  # 全部卡片记录（唯一事实）
        self._window_start = 0  # 窗口首记录下标（窗口恒到尾部）；>0 时顶部有占位卡
        self._top_placeholder: tuple[Vertical, Static] | None = None  # 顶部占位卡（容器, 正文）
        self._pending_calls: dict[str, _Card] = {}  # 等待结果的调用卡记录（按 call_id）
        self._markdown_stream: MarkdownStream | None = None  # 已挂载流式卡增量句柄
        self._stream_record: _Card | None = None  # 正在流式输出的记录
        # load_earlier 待显示的新卡片；作废必须重新绑定空列表（_reveal 用对象身份判定批次）
        self._pending_reveal: list[Vertical] = []
        self._keycap_carry = ""  # 跨 chunk 的半截键帽前缀（见 stream）

    # ---------- 卡片 ----------

    def add(self, block: Block, *, spin: bool = True) -> None:
        """追加并挂载一张卡片记录（贴底且超出窗口上限时卸出最旧的卡片）。

        Args:
            block: 展示值。
            spin: 工具调用卡在等待结果期间是否轮播 spinner；非工具卡忽略。
        """
        self._on_welcome(False)
        is_tool = block.kind == "tool" and bool(block.tool_call_id)
        record = _Card(blocks=[block], spin=spin and is_tool)
        if is_tool:  # 回放场景 spin=False 也要登记，否则结果无法并回
            self._pending_calls[block.tool_call_id] = record
        self._append(record)

    def merge(self, block: Block) -> None:
        """把结果段并回对应调用卡；无对应卡时独立成卡。

        Args:
            block: 结果展示值；`call_id` 为空或无登记项时按独立卡渲染。
        """
        record = self._pending_calls.pop(block.tool_call_id, None) if block.tool_call_id else None
        if record is None:
            self.add(block)
            return
        record.blocks.append(block)  # 结果到达：不再轮播
        record.spin = False
        if record.container is None:
            return  # 窗口外：只更新记录，重建时按整张卡渲染
        stop_spin = getattr(record.body, "stop_spin", None)
        if stop_spin is not None:
            stop_spin()
        record.container.set_classes(f"card {block.kind}")
        record.container.mount(*self._body_widgets(block, classes="card-body -merged"))

    def _append(self, record: _Card) -> None:
        """把新记录接到记录表尾部并挂载：贴底时修剪超限。

        Args:
            record: 新记录。
        """
        at_bottom = self._at_bottom()  # 改动 DOM 前取：追加后是否修剪由追加前的贴底状态决定
        self._records.append(record)
        self._mount(record)
        if at_bottom:
            self._prune()
        self._sync_placeholder()

    # ---------- 窗口化挂载 ----------

    def anchor(self) -> None:
        """钉底并跳到最新窗口（挂载 / 新回合开始）。"""
        self._jump_to_tail()
        self._scroll().anchor()

    def on_scrolled_to_bottom(self) -> None:
        """滚回底部：收敛窗口——卸掉上滚 / 翻页期间超出上限的最旧卡片。"""
        if len(self._records) - self._window_start <= WINDOW_CARDS:
            return
        self._prune()
        self._sync_placeholder()

    def load_earlier(self) -> None:
        """点击顶部占位卡：挂回上一批更早的卡片（不卸新卡片），视口停在原卡片上。

        只往上扩展窗口：新卡片挂载后先设为不显示（display: none），不参与布局，锚点卡片与
        视口保持不变；下一次屏幕刷新（挂载与排布完成）后再统一显示并补偿滚动位置，避免
        视口跳到尚未渲染的区域。超出上限的最旧卡片等贴底收敛（_prune）时再卸出。
        待显示未结束时再次点击无效。
        """
        if self._window_start <= 0 or self._pending_reveal:
            return
        anchor = self._records[self._window_start]  # 现有首卡：翻页期间的视口锚点
        first = anchor.container
        if first is None:
            return  # 不变式破坏（首卡未挂载）：不做没有锚点的翻页
        self._scroll().release_anchor()  # 先解除钉底：布局中途重排不会把视口拉回底部
        offset = self._content_offset(anchor)
        new_start = max(0, self._window_start - PAGE_CARDS)
        cards = [self._mount(record, before=first)
                 for record in self._records[new_start:self._window_start]]
        for card in cards:
            card.display = False  # 设为不显示：不参与布局，锚点与视口保持不变
        self._window_start = new_start
        self._sync_placeholder()
        self._pending_reveal = cards
        if not self._scroll().call_after_refresh(lambda: self._reveal(cards, anchor, offset)):
            self._pending_reveal = []  # 回调排不进去（部件正在关闭）：待显示批次作废

    def _reveal(self, cards: list[Vertical], anchor: _Card, offset: int | None) -> None:
        """显示 load_earlier 待显示的新卡片，并按锚点卡片的位移补偿滚动位置。

        Args:
            cards: 待显示的新卡片（`self._pending_reveal` 里的那一批）。
            anchor: 翻页前的首卡（视口锚点）。
            offset: 翻页前锚点卡片的内容坐标系行号；None 表示无法测量。
        """
        if self._pending_reveal is not cards:
            return  # 窗口已被重置（清板 / 跳回尾部）：这批待显示作废
        self._pending_reveal = []
        for card in cards:
            if card.is_attached:
                card.display = True
        self._restore_view(anchor, offset)

        def _converge() -> None:
            """显示完成后：若视口已在底部，补做待显示期间被推迟的贴底收敛。"""
            if self._at_bottom():
                self._prune()
                self._sync_placeholder()

        self._scroll().call_after_refresh(_converge)

    def _jump_to_tail(self) -> None:
        """窗口收敛到最近 WINDOW_CARDS 张（提交新回合时调用）。"""
        self._pending_reveal = []  # 待显示批次作废（已排的显示回调身份不符），其卡片随修剪一并卸出
        self._prune()
        self._sync_placeholder()

    def _prune(self) -> None:
        """卸出超出窗口的最旧卡片（贴底收敛时调用）。

        待显示的新卡片（load_earlier 进行中）与正在流式输出的卡片不卸：
        前者等显示完成后由下一次收敛处理，后者还要继续写入增量。
        """
        if self._pending_reveal:
            return
        while len(self._records) - self._window_start > WINDOW_CARDS:
            record = self._records[self._window_start]
            if record is self._stream_record:
                break  # 流式卡不卸：流结束后由 end_stream 的贴底收敛补卸
            self._unmount(record)
            self._window_start += 1

    def _at_bottom(self) -> bool:
        """滚动容器是否贴底（跟随最新）。

        Returns:
            滚动位置在底部（或未排布）时为 True。
        """
        return self._scroll().is_vertical_scroll_end

    def _mount(self, record: _Card, *, before: Vertical | None = None) -> Vertical:
        """按记录构建并挂载一张卡片。

        Args:
            record: 卡片记录。
            before: 插入位置（滚动容器里的子部件）；省略时追加到末尾。

        Returns:
            新挂载的卡片容器。
        """
        scroll = self._scroll()
        first = record.blocks[0]
        if first.kind == "assistant":
            streaming = record is self._stream_record  # 流式卡：空 Markdown + 增量句柄
            markdown = Markdown("" if streaming else first.body, open_links=True)
            card = Vertical(markdown, classes="card assistant")
            scroll.mount(card, before=before)
            record.container = card
            if streaming:
                self._markdown_stream = Markdown.get_stream(markdown)
                self._spawn(self._markdown_stream.write(first.body), "markdown stream update")
            return card
        card = Vertical(classes=f"card {record.blocks[-1].kind}")
        scroll.mount(card, before=before)
        widgets = self._body_widgets(first, spin=record.spin)
        card.mount(*widgets)
        for block in record.blocks[1:]:
            card.mount(*self._body_widgets(block, classes="card-body -merged"))
        record.container = card
        record.body = widgets[0] if first.kind == "tool" and first.tool_call_id else None
        return card

    def _unmount(self, record: _Card) -> None:
        """把已挂载的卡片卸出窗口（部件销毁，记录保留）。

        Args:
            record: 窗口内的卡片记录（流式输出的卡片不会被卸出，见 _prune）。
        """
        container, record.container = record.container, None
        record.body = None
        if container is not None:
            container.remove()

    def _content_offset(self, record: _Card) -> int | None:
        """返回已挂载卡片在滚动内容坐标系中的顶部行号。

        Args:
            record: 卡片记录。

        Returns:
            内容坐标系行号；未挂载或不在滚动容器的排布结果中时为 None。
        """
        container = record.container
        if container is None:
            return None
        scroll = self._scroll()
        arrangement = scroll.arrange(scroll.scrollable_content_region.size)
        for placement in arrangement.placements:
            if placement.widget is container:
                return placement.region.y
        return None

    def _restore_view(self, record: _Card, offset: int | None) -> None:
        """翻页后按锚点卡片的位移补偿滚动位置，视口停在翻页前正在看的卡片上。

        Args:
            record: 视口锚点记录（翻页前正在看的卡片）。
            offset: 翻页前锚点卡片的内容坐标系行号；None 表示无法测量。
        """
        if offset is None:
            return
        after = self._content_offset(record)  # 待显示批次已挂载并排布，按当前内容计算
        if after is None or after == offset:
            return
        self._set_scroll_y(self._scroll().scroll_y + after - offset)

    def _set_scroll_y(self, value: float) -> None:
        """直接写入滚动位置（绕过校验与 watcher）。

        待显示的卡片刚显示时 `max_scroll_y` 仍是显示前的旧值（布局尚未重算）：走 `scroll_to`
        会被钳到旧上限，且触发 anchor 自动恢复把视口拉回底部。这里按锚点位移直接写
        `scroll_y`；下一次布局会用新的 `virtual_size` 重新校验（值在新上限内则保持不变）。

        Args:
            value: 目标滚动位置（负值按 0 处理）。
        """
        value = max(0, value)
        scroll = self._scroll()
        scroll.release_anchor()  # 程序翻页离开底部：解除钉底（同 scroll_to 的语义）
        scroll.set_reactive(Widget.scroll_y, value)
        scroll.set_reactive(Widget.scroll_target_y, value)
        scrollbar = scroll.vertical_scrollbar
        if scrollbar is not None:
            scrollbar.position = value
        scroll.refresh()

    def _sync_placeholder(self) -> None:
        """按窗口位置同步顶部占位卡的显隐与隐藏条数（计数为隐藏的卡片记录数）。"""
        if self._window_start <= 0:
            if self._top_placeholder is not None:
                top, self._top_placeholder = self._top_placeholder, None
                top[0].remove()
            return
        text = _EARLIER_TEXT.format(count=self._window_start)
        if self._top_placeholder is None:
            body = Static(text, classes="card-body", markup=False)
            card = Vertical(body, classes="card placeholder")  # 点击路由见 ChatApp.on_click
            self._scroll().mount(card, before=0)  # 插入滚动容器最前
            self._top_placeholder = (card, body)
        elif self._top_placeholder[1].content != text:
            self._top_placeholder[1].update(text)

    @staticmethod
    def _body_widgets(
        block: Block,
        *,
        classes: str = "card-body",
        spin: bool = False,
    ) -> list[Static]:
        """按「正文段 + 可选固定尾段」组装卡片的子部件。

        Args:
            block: 展示值。
            classes: 正文段的 CSS 类。
            spin: 正文段是否在标题行前轮播 spinner。

        Returns:
            可直接 mount 进卡片容器的部件列表；`widgets[0]` 恒为正文段。
        """
        body = (_CappedCardBody(block.body, block.max_lines, block.head_lines,
                                spin=spin, classes=classes, markup=False)
                if block.max_lines is not None else Static(block.body, classes=classes, markup=False))
        widgets: list[Static] = [body]
        if block.tail is not None:
            widgets.append(Static(block.tail, classes="card-body", markup=False))
        return widgets

    # ---------- 流式回复 ----------

    def stream(self, chunk: str) -> None:
        """追加流式增量。

        Args:
            chunk: 本次新增片段；勿传累计全量，会重复追加。

        首片自建一条 assistant 记录并挂载、建流式句柄（MarkdownStream）；
        尾部半截键帽前缀留到下一片再拼。
        """
        if not chunk:
            return
        piece, self._keycap_carry = split_trailing_keycap(self._keycap_carry + chunk)
        piece = strip_keycaps(piece)
        if not piece:
            return
        record = self._stream_record
        if record is None:
            self._on_welcome(False)
            record = _Card(blocks=[Block("assistant", piece)])
            self._stream_record = record  # 先登记：_mount 据此建流式句柄
            self._append(record)
            return
        record.blocks[0] = Block("assistant", record.blocks[0].body + piece)
        self._spawn(self._markdown_stream.write(piece), "markdown stream update")

    def end_stream(self) -> None:
        """停掉当前 MarkdownStream 后台任务并复位句柄（回合结束 / 清屏）。

        尾部未成形的键帽前缀（如半截 1️⃣）按基字符补发，不丢正文。
        """
        stream, self._markdown_stream = self._markdown_stream, None
        record, self._stream_record = self._stream_record, None
        carry, self._keycap_carry = self._keycap_carry, ""
        if record is None:
            if carry:  # 整条流只有半截键帽前缀（尚未建卡）：补一张卡，不丢正文
                self.add(Block("assistant", carry.removesuffix("\ufe0f")))
            return
        tail = carry.removesuffix("\ufe0f")
        if tail:
            record.blocks[0] = Block("assistant", record.blocks[0].body + tail)

        async def _finish() -> None:
            """补发尾部半截键帽前缀后停止流。"""
            if tail:
                await stream.write(tail)
            await stream.stop()

        self._spawn(_finish(), "markdown stream stop")
        if self._at_bottom():  # 流式期间不卸流式卡：流结束后补一次贴底收敛
            self._prune()
            self._sync_placeholder()

    # ---------- 清板 ----------

    def clear(self) -> None:
        """清空聊天记录与卡片并恢复欢迎态。"""
        self.end_stream()  # 先停流再移除卡片，避免残留写入已移除的卡片
        self._records.clear()
        self._pending_calls.clear()  # 记录已清空，登记项不可再指向旧记录
        self._window_start = 0
        self._pending_reveal = []  # 待显批次作废（已排的显示回调不再生效）
        self._top_placeholder = None  # 占位卡随 remove_children 一并移除
        self._scroll().remove_children()
        self._scroll().anchor()
        self._on_welcome(True)

    # ---------- 后台流任务 ----------

    def _spawn(self, coro: Any, label: str) -> None:
        """后台运行流协程。

        Args:
            coro: 待运行的协程。
            label: 日志中的操作名。

        调用方必在 App 线程；失败仅记日志（卡片可能已被清屏移除）。
        """

        async def _guarded() -> None:
            """执行协程并把异常记入项目日志（不进 Textual dev logger，也不取部件）。"""
            try:
                await coro
            except Exception:
                _LOGGER.exception(f"[Board Stream] {label} failed")

        asyncio.get_running_loop().create_task(_guarded())
