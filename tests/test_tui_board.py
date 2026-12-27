"""聊天画板（Board）Interface：卡片挂载 / 并回 / 流式 / 清板 / 窗口化的不变式。"""
import asyncio
from types import SimpleNamespace

from rich.text import Text

import core.tui.render as render
from core.context.message import Message
from core.context.session.session import Session
from core.tui import blocks
from core.tui.board import PAGE_CARDS, WINDOW_CARDS
from tests.support import chat_app, render_bridge


def _cards(app):
    return list(app.query("#chat .card"))


def _content_cards(app):
    """已挂载的内容卡（不含占位卡）。"""
    return [card for card in _cards(app) if not card.has_class("placeholder")]


def _placeholder_texts(app) -> list:
    """当前占位卡正文列表（窗口化挂载只有顶部「更早」占位卡一张，空列表表示没有）。"""
    return [card.query_one(".card-body").content
            for card in app.query("#chat .card.placeholder")]


def _welcome_shown(app) -> bool:
    return app.parts.left.has_class("-welcome")


def _fill(app, count: int) -> None:
    """追加 `count` 张 user 卡（正文依次为 "msg 0" .. "msg {count-1}"）。"""
    for i in range(count):
        app.board.add(blocks.user_input(f"msg {i}"))


async def _wait_until(predicate, *, label: str = "condition", timeout: float = 2.0) -> None:
    """轮询等待条件成立（代替固定 sleep 时长）；超时抛 AssertionError。"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError(f"timeout waiting for {label}")
        await asyncio.sleep(0.01)


def test_add_mounts_block_and_hides_welcome():
    async def main() -> None:
        async with chat_app(size=(100, 30)) as (app, _pilot):
            assert _welcome_shown(app), "初始为空聊板"
            app.board.add(blocks.Block("user", Text("hello")))
            assert len(_cards(app)) == 1
            assert not _welcome_shown(app), "有内容后收起欢迎态"

    asyncio.run(main())


def test_clear_removes_cards_and_restores_welcome():
    async def main() -> None:
        async with chat_app(size=(100, 30)) as (app, pilot):
            app.board.add(blocks.Block("user", Text("hello")))
            await pilot.pause()  # 等挂载消息完成再清板
            app.board.clear()
            await _wait_until(lambda: _cards(app) == [], label="cards cleared")
            assert _welcome_shown(app)

    asyncio.run(main())


def test_merge_without_registered_call_creates_standalone_card():
    async def main() -> None:
        async with chat_app(size=(100, 30)) as (app, _pilot):
            app.board.merge(blocks.tool_result("ghost", "late"))
            cards = _cards(app)
            assert len(cards) == 1 and cards[0].has_class("result")

    asyncio.run(main())


def test_merge_consumes_registration_once():
    async def main() -> None:
        async with chat_app(size=(100, 30)) as (app, _pilot):
            app.board.add(blocks.tool_call("c1", "terminal", {"command": "ls"}))
            app.board.merge(blocks.tool_result("c1", "first"))
            assert len(_cards(app)) == 1, "同一 id 的结果并回调用卡"
            app.board.merge(blocks.tool_result("c1", "second"))
            assert len(_cards(app)) == 2, "登记项只消费一次"

    asyncio.run(main())


def test_end_stream_is_idempotent_and_empty_stream_adds_nothing():
    async def main() -> None:
        async with chat_app(size=(100, 30)) as (app, _pilot):
            app.board.stream("")
            app.board.end_stream()
            app.board.end_stream()
            assert _cards(app) == [], "空增量不建卡，停流可重复调用"

    asyncio.run(main())


def test_assistant_block_mounts_markdown_widget():
    async def main() -> None:
        async with chat_app(size=(100, 30)) as (app, pilot):
            app.board.add(blocks.assistant_markdown("## title"))
            await pilot.pause()
            card = _cards(app)[0]
            assert card.has_class("assistant")
            assert card.query("Markdown").first() is not None

    asyncio.run(main())


# ---------- 窗口化挂载与翻页 ----------


def test_window_caps_mounted_cards_and_adds_earlier_placeholder():
    async def main() -> None:
        async with chat_app(size=(100, 30)) as (app, pilot):
            _fill(app, WINDOW_CARDS + 3)
            await pilot.pause()
            assert len(_content_cards(app)) == WINDOW_CARDS, "贴底时挂载数封顶在窗口大小"
            assert _placeholder_texts(app) == ["↑ 3 earlier messages · click to load"]

    asyncio.run(main())


def test_load_earlier_appends_older_cards_without_dropping_newer():
    async def main() -> None:
        async with chat_app(size=(100, 30)) as (app, pilot):
            total = WINDOW_CARDS + 2 * PAGE_CARDS  # 两页
            _fill(app, total)
            await pilot.pause()
            scroll = app.query_one("#chat")
            scroll.scroll_to(y=0, animate=False, immediate=True)  # 上滚到顶部（解除钉底）
            await pilot.pause()
            board = app.board
            assert len(_content_cards(app)) == WINDOW_CARDS
            anchor = board._records[board._window_start]  # 翻页前的首卡（视口锚点）
            offset_before = board._content_offset(anchor)
            screen_y_before = anchor.container.region.y
            board.load_earlier()
            await _wait_until(lambda: not board._pending_reveal, label="reveal")
            assert len(_content_cards(app)) == WINDOW_CARDS + PAGE_CARDS, "只向上挂回，不卸新卡片"
            assert _placeholder_texts(app) == [
                f"↑ {total - WINDOW_CARDS - PAGE_CARDS} earlier messages · click to load"]
            assert anchor.container.region.y == screen_y_before, \
                "视口停在原锚点卡上（屏幕行号不变）"
            offset_after = board._content_offset(anchor)
            assert offset_after > offset_before, "更早的卡片插在锚点卡上方"
            assert scroll.scroll_y == offset_after - offset_before, "滚动位置按插入高度补偿"
            board.load_earlier()  # 再点一次：更早的卡片全部挂回，占位卡消失
            await _wait_until(lambda: not board._pending_reveal, label="reveal")
            cards = _content_cards(app)
            assert len(cards) == total
            assert _placeholder_texts(app) == []
            assert str(cards[0].query_one(".card-body").content) == "msg 0", \
                "挂回的卡片保持记录顺序"

    asyncio.run(main())


def test_scrolling_back_to_bottom_after_paging_back_trims_to_window():
    async def main() -> None:
        async with chat_app(size=(100, 30)) as (app, pilot):
            total = WINDOW_CARDS + 2 * PAGE_CARDS
            _fill(app, total)
            await pilot.pause()
            board = app.board
            scroll = app.query_one("#chat")
            scroll.scroll_to(y=0, animate=False, immediate=True)
            await pilot.pause()
            board.load_earlier()
            await _wait_until(lambda: not board._pending_reveal, label="reveal")
            board.load_earlier()
            await _wait_until(lambda: not board._pending_reveal, label="reveal")
            assert len(_content_cards(app)) == total, "翻页期间不卸新卡片"
            assert _placeholder_texts(app) == []
            scroll.scroll_to(y=0, animate=False, immediate=True)
            await pilot.pause()
            scroll.scroll_to(y=scroll.max_scroll_y, animate=False, immediate=True)  # 向下滚回最新
            await _wait_until(lambda: len(_content_cards(app)) == WINDOW_CARDS,
                              label="window trim")
            assert _placeholder_texts(app) == [
                f"↑ {total - WINDOW_CARDS} earlier messages · click to load"]
            assert scroll.is_vertical_scroll_end, "收敛后仍停在最新消息处"

    asyncio.run(main())


def test_load_earlier_defers_reveal_until_new_batch_is_ready():
    async def main() -> None:
        async with chat_app(size=(100, 30)) as (app, pilot):
            total = WINDOW_CARDS + PAGE_CARDS + 5  # 初始窗口 [55, 105)
            for i in range(total):
                # 混入 Markdown 卡：解析与排布完成前高度未知（曾导致视口跳到尚未渲染的区域）
                block = (blocks.assistant_markdown(f"## head {i}\n\nbody {i}\n")
                         if i % 2 else blocks.user_input(f"msg {i}"))
                app.board.add(block)
            await pilot.pause(0.5)
            board = app.board
            scroll = app.query_one("#chat")
            scroll.scroll_to(y=0, animate=False, immediate=True)
            await pilot.pause()
            anchor = board._records[board._window_start]  # 翻页前的首卡（视口锚点）
            offset_before = board._content_offset(anchor)
            scroll_before = scroll.scroll_y
            board.load_earlier()
            assert len(board._pending_reveal) == PAGE_CARDS, "新批次挂载后先设为不显示（挂载与排布未完成）"
            assert all(not card.display for card in board._pending_reveal)
            visible = [card for card in _content_cards(app) if card.display]
            assert len(visible) == WINDOW_CARDS, "待显示的卡片不参与显示，也不卸已有卡片"
            assert board._content_offset(anchor) == offset_before, "待显示的卡片不参与布局，锚点不动"
            assert scroll.scroll_y == scroll_before, "待显示期间滚动位置不动，视口不跳"
            board.load_earlier()  # 待显示未结束：重复点击无效
            assert len(board._pending_reveal) == PAGE_CARDS
            assert len([card for card in _content_cards(app) if card.display]) == WINDOW_CARDS
            await _wait_until(lambda: not board._pending_reveal, label="reveal")
            assert all(card.display for card in _content_cards(app))
            assert len(_content_cards(app)) == WINDOW_CARDS + PAGE_CARDS
            offset_after = board._content_offset(anchor)
            assert offset_after > offset_before
            assert scroll.scroll_y == scroll_before + offset_after - offset_before, \
                "显示后一次补偿到位，视口停在原锚点卡上"

    asyncio.run(main())


def test_pending_reveal_not_broken_by_add_or_bottom_prune():
    async def main() -> None:
        async with chat_app(size=(100, 30)) as (app, pilot):
            total = WINDOW_CARDS + PAGE_CARDS + 5  # 初始窗口 [55, 105)
            _fill(app, total)
            await pilot.pause()
            board = app.board
            scroll = app.query_one("#chat")
            scroll.scroll_to(y=0, animate=False, immediate=True)
            await pilot.pause()
            board.load_earlier()
            assert len(board._pending_reveal) == PAGE_CARDS
            board.add(blocks.user_input("late arrival"))  # 待显示期间到达的新卡片
            board.on_scrolled_to_bottom()  # 待显示期间收到的触底收敛请求
            assert len(board._pending_reveal) == PAGE_CARDS, "待显示未完成时不做窗口修剪"
            await _wait_until(lambda: not board._pending_reveal, label="reveal")
            cards = _content_cards(app)
            assert all(card.display for card in cards)
            start = total - WINDOW_CARDS - PAGE_CARDS  # 隐藏的卡片记录数
            assert len(cards) == total + 1 - start, "待显示批次完整显示，新增卡片保留"
            assert _placeholder_texts(app) == [
                f"↑ {start} earlier messages · click to load"]

    asyncio.run(main())


def test_click_placeholder_routes_to_load_earlier():
    async def main() -> None:
        async with chat_app(size=(100, 30)) as (app, pilot):
            _fill(app, WINDOW_CARDS + 5)
            await pilot.pause()
            assert len(_content_cards(app)) == WINDOW_CARDS
            scroll = app.query_one("#chat")
            scroll.scroll_to(y=0, animate=False, immediate=True)  # 让顶部占位卡进入视口
            await pilot.pause()
            await pilot.click("#chat .card.placeholder")
            await _wait_until(lambda: not app.board._pending_reveal, label="reveal")
            assert len(_content_cards(app)) == WINDOW_CARDS + 5, "点击顶部占位卡挂回更早的卡片"
            assert _placeholder_texts(app) == [], "更早的卡片全部挂回后占位卡消失"

    asyncio.run(main())


def test_merge_into_unmounted_call_record_shows_when_paged_back():
    async def main() -> None:
        async with chat_app(size=(100, 30)) as (app, pilot):
            board = app.board
            users = WINDOW_CARDS + 5
            board.add(blocks.tool_call("c1", "terminal", {"command": "ls"}))
            _fill(app, users)
            await pilot.pause()
            assert len(_content_cards(app)) == WINDOW_CARDS, "调用卡已被卸出窗口"
            earlier = f"↑ {users + 1 - WINDOW_CARDS} earlier messages · click to load"
            assert _placeholder_texts(app) == [earlier]
            board.merge(blocks.tool_result("c1", "done"))
            await pilot.pause()
            assert len(_content_cards(app)) == WINDOW_CARDS, "未挂载记录只更新记录，不新开卡"
            assert _placeholder_texts(app) == [earlier], "占位卡计数不变"
            scroll = app.query_one("#chat")
            scroll.scroll_to(y=0, animate=False, immediate=True)  # 上滚到顶（占位卡在视口内）
            await pilot.pause()
            board.load_earlier()
            await _wait_until(lambda: not board._pending_reveal, label="reveal")
            assert _placeholder_texts(app) == []
            results = [card for card in _content_cards(app) if card.has_class("result")]
            assert len(results) == 1 and not results[0].has_class("tool")
            texts = [str(body.content) for body in results[0].query(".card-body")]
            assert any("done" in text for text in texts), "回看时重建为并回后的结果体"

    asyncio.run(main())


def test_scrolled_up_add_does_not_prune_until_back_at_bottom():
    async def main() -> None:
        async with chat_app(size=(100, 30)) as (app, pilot):
            board = app.board
            _fill(app, WINDOW_CARDS)
            await pilot.pause()
            scroll = app.query_one("#chat")
            scroll.scroll_to(y=0, animate=False, immediate=True)  # 上滚阅读历史
            await pilot.pause()
            for i in range(5):
                board.add(blocks.user_input(f"extra {i}"))
            await pilot.pause()
            assert len(_content_cards(app)) == WINDOW_CARDS + 5, "上滚期间不修剪"
            assert _placeholder_texts(app) == []
            scroll.scroll_to(y=scroll.max_scroll_y, animate=False, immediate=True)  # 滚回底部
            await _wait_until(lambda: len(_content_cards(app)) == WINDOW_CARDS,
                              label="window trim")
            assert _placeholder_texts(app) == ["↑ 5 earlier messages · click to load"]

    asyncio.run(main())


def test_anchor_converges_window_to_latest_cards():
    async def main() -> None:
        async with chat_app(size=(100, 30)) as (app, pilot):
            total = WINDOW_CARDS + 2 * PAGE_CARDS
            _fill(app, total)
            await pilot.pause()
            board = app.board
            scroll = app.query_one("#chat")
            scroll.scroll_to(y=0, animate=False, immediate=True)
            await pilot.pause()
            board.load_earlier()
            await _wait_until(lambda: not board._pending_reveal, label="reveal")
            board.load_earlier()
            await _wait_until(lambda: not board._pending_reveal, label="reveal")
            assert len(_content_cards(app)) == total
            board.anchor()  # 提交新回合：窗口收敛到最近 WINDOW_CARDS 张
            await _wait_until(lambda: len(_content_cards(app)) == WINDOW_CARDS,
                              label="window trim")
            assert _placeholder_texts(app) == [
                f"↑ {total - WINDOW_CARDS} earlier messages · click to load"]
            await pilot.pause()
            assert scroll.is_vertical_scroll_end, "anchor 之后钉底跟随最新消息"

    asyncio.run(main())


def test_anchor_cancels_pending_reveal():
    async def main() -> None:
        async with chat_app(size=(100, 30)) as (app, pilot):
            total = WINDOW_CARDS + PAGE_CARDS + 5  # 初始窗口 [55, 105)
            _fill(app, total)
            await pilot.pause()
            board = app.board
            scroll = app.query_one("#chat")
            scroll.scroll_to(y=0, animate=False, immediate=True)
            await pilot.pause()
            board.load_earlier()
            assert len(board._pending_reveal) == PAGE_CARDS
            board.anchor()  # 待显示未完成时提交新回合：待显示批次作废并收敛
            assert board._pending_reveal == [], "待显示批次随 anchor 作废"
            await _wait_until(lambda: len(_content_cards(app)) == WINDOW_CARDS,
                              label="window trim")
            await pilot.pause()
            assert board._pending_reveal == []
            assert all(card.display for card in _content_cards(app)), \
                "作废的待显示卡片不得残留隐藏状态"
            assert _placeholder_texts(app) == [
                f"↑ {total - WINDOW_CARDS} earlier messages · click to load"]

    asyncio.run(main())


def test_clear_resets_window_records_and_placeholders():
    async def main() -> None:
        async with chat_app(size=(100, 30)) as (app, pilot):
            _fill(app, WINDOW_CARDS + 3)
            await pilot.pause()
            app.board.clear()
            await _wait_until(lambda: _cards(app) == [], label="cards cleared")
            app.board.add(blocks.user_input("fresh"))
            await pilot.pause()
            assert len(_content_cards(app)) == 1
            assert _placeholder_texts(app) == [], "清板后窗口状态复位，不再残留占位卡"

    asyncio.run(main())


def test_bottom_callback_only_on_scroll_down_to_bottom():
    async def main() -> None:
        async with chat_app(size=(100, 30)) as (app, pilot):
            _fill(app, WINDOW_CARDS)
            await pilot.pause()
            scroll = app.query_one("#chat")
            assert scroll.max_scroll_y > 0
            calls = []
            scroll._on_bottom = lambda: calls.append(1)  # 直接观察回调触发条件
            scroll.watch_scroll_y(10.0, 5.0)  # 布局把越界值钳小：不算滚回底部
            assert calls == []
            scroll.watch_scroll_y(5.0, float(scroll.max_scroll_y))  # 向下滚动到（超过）底边
            assert calls == [1]

    asyncio.run(main())


# ---------- 流式回复与翻页 ----------


def test_streaming_renders_live_while_paged_back():
    """翻页后（已上滚、解除钉底）流式回复仍挂载在尾部并实时渲染，且不触发窗口修剪。"""

    async def main() -> None:
        async with chat_app(size=(100, 30)) as (app, pilot):
            board = app.board
            total = WINDOW_CARDS + 5
            _fill(app, total)
            await pilot.pause()
            scroll = app.query_one("#chat")
            scroll.scroll_to(y=0, animate=False, immediate=True)  # 上滚查看更早的消息
            await pilot.pause()
            board.load_earlier()  # 挂回更早的 5 张（不卸新卡片）
            await _wait_until(lambda: not board._pending_reveal, label="reveal")
            assert _placeholder_texts(app) == []
            board.stream("## title\n")
            board.stream("hello ")
            await _wait_until(
                lambda: bool(list(app.query("#chat .card.assistant Markdown"))),
                label="stream card mounted")
            md = app.query_one("#chat .card.assistant Markdown")
            await _wait_until(lambda: md.source == "## title\nhello ", label="streamed text")
            assert len(_content_cards(app)) == total + 1, "流式卡追加不触发修剪（已解除钉底）"
            assert _placeholder_texts(app) == []
            board.stream("world")
            await _wait_until(lambda: md.source == "## title\nhello world", label="streamed text")
            board.end_stream()
            await _wait_until(lambda: md.source == "## title\nhello world", label="stream settled")

    asyncio.run(main())


def test_session_replay_mounts_only_window():
    """会话重放（切换会话 / `/compact` 走同一条 `render_session_history` 路径）：首屏只挂最近 50 张。"""

    async def main() -> None:
        async with chat_app(size=(100, 30)) as (app, pilot):
            with render_bridge(app):
                messages = []
                for i in range(60):
                    messages.append(Message(role="user", content=f"u{i}"))
                    messages.append(Message(role="assistant", content=f"## h{i}"))
                render.render_session_history(Session(messages=messages))
                await pilot.pause(0.3)
                assert len(_content_cards(app)) == WINDOW_CARDS, "重放首屏只挂最近 50 张"
                assert _placeholder_texts(app) == [
                    f"↑ {120 - WINDOW_CARDS} earlier messages · click to load"]

    asyncio.run(main())


def test_rebuilt_card_drops_expand_state():
    """卸出窗口的卡片按记录重建：展开 / 收起状态不保留。"""

    async def main() -> None:
        async with chat_app(size=(100, 30)) as (app, pilot):
            board = app.board
            board.add(blocks.tool_result("c1", "\n".join(f"result {i}" for i in range(20))))
            await pilot.pause()
            body = app.query_one("#chat .card .card-body.-expandable")
            collapsed_height = body.size.height
            body.toggle_expand()  # 展开只是临时界面状态
            await pilot.pause()
            assert body.size.height > collapsed_height, "展开后卡片变高"
            _fill(app, WINDOW_CARDS)  # 把结果卡顶出窗口 → 部件销毁
            await pilot.pause()
            assert len(_content_cards(app)) == WINDOW_CARDS, "结果卡已被卸出窗口"
            scroll = app.query_one("#chat")
            scroll.scroll_to(y=0, animate=False, immediate=True)
            await pilot.pause()
            board.load_earlier()
            await _wait_until(lambda: not board._pending_reveal, label="reveal")
            rebuilt = app.query_one("#chat .card .card-body.-expandable")
            assert rebuilt is not body, "回看时按记录重建了新部件"
            await _wait_until(lambda: rebuilt.size.height > 0, label="rebuilt layout")
            assert rebuilt.size.height == collapsed_height, "重建后回到折叠态"

    asyncio.run(main())


def test_slash_command_keeps_window_new_turn_converges():
    """斜杠指令不跳回最新窗口（不收敛卡片）；提交新回合才 anchor 收敛。"""

    async def main() -> None:
        async with chat_app(size=(100, 30)) as (app, pilot):
            with render_bridge(app):  # 回合提交经 render 端口渲染用户输入卡
                board = app.board
                total = WINDOW_CARDS + 5
                _fill(app, total)
                await pilot.pause()
                scroll = app.query_one("#chat")
                scroll.scroll_to(y=0, animate=False, immediate=True)
                await pilot.pause()
                board.load_earlier()
                await _wait_until(lambda: not board._pending_reveal, label="reveal")
                assert len(_content_cards(app)) == total
                app.on_input_submitted(SimpleNamespace(value="/compact"))  # 未接 runtime：只提示
                await pilot.pause()
                assert len(_content_cards(app)) == total, "斜杠指令不触发窗口收敛"
                assert _placeholder_texts(app) == []
                app.turn.start = lambda *args, **kwargs: True  # 不打起真实回合线程
                app.on_input_submitted(SimpleNamespace(value="hello"))
                await _wait_until(lambda: len(_content_cards(app)) == WINDOW_CARDS,
                                  label="window trim")
                assert _placeholder_texts(app) == [
                    f"↑ {total + 1 - WINDOW_CARDS} earlier messages · click to load"]

    asyncio.run(main())
