"""询问作答后的停靠区复位。

前台回合内的询问作答后回合仍在跑：输入栏保持可输入、焦点回输入栏、状态行回到 Working…；
子代理 / 自动回合的询问没有 Turn.finish 收尾，作答当时必须恢复界面（焦点回输入栏、状态行
清空），否则焦点留在已隐藏的询问列表上、状态行残留。"""
import asyncio
from concurrent.futures import Future

from core.runtime_state import RuntimeState
from core.tui.theme import BUSY_PLACEHOLDER, PLACEHOLDER
from core.tui.ui_textual import ChatApp
from tests.support import chat_app, mark_busy


def _status_text(app: ChatApp) -> str:
    return app.query_one("#status")._text


def test_out_of_turn_permission_answer_restores_idle_ui():
    """子代理 / cron 的权限询问作答后：输入条恢复、状态行清空、可继续键入。"""
    async def main() -> None:
        async with chat_app(size=(100, 32), runtime_state=RuntimeState()) as (app, pilot):
            app._begin_permission("Allow?", [], Future())
            await pilot.pause()
            assert app.query_one("#prompt").disabled, "询问挂起时输入条禁用"

            app._answer("yes")
            await pilot.pause()
            prompt = app.query_one("#prompt")
            assert not prompt.disabled, "回合外作答后输入条必须恢复"
            assert _status_text(app) == "", "回合外作答后状态行不得残留 Working…"
            await pilot.press("h", "i")
            assert prompt.text == "hi", "恢复后应能继续输入"

    asyncio.run(main())


def test_out_of_turn_clarify_answer_restores_idle_ui():
    """子代理的 clarify 作答后：输入条恢复、状态行清空。"""
    async def main() -> None:
        async with chat_app(size=(100, 32), runtime_state=RuntimeState()) as (app, pilot):
            app._begin_clarify(["Which one?"], False, Future())
            await pilot.pause()
            assert app.query_one("#prompt").disabled

            app._answer("Which one?")
            await pilot.pause()
            assert not app.query_one("#prompt").disabled, "回合外作答后输入条必须恢复"
            assert _status_text(app) == "", "回合外作答后状态行不得残留 Working…"

    asyncio.run(main())


def test_in_turn_answer_keeps_prompt_usable_with_busy_placeholder():
    """前台回合内的询问：作答后回合仍在跑，输入栏保持可输入（不禁用），焦回输入栏，占位仍为 Esc 中断提示。"""
    async def main() -> None:
        async with chat_app(size=(100, 32), runtime_state=RuntimeState()) as (app, pilot):
            mark_busy(app, True)
            app._begin_permission("Allow?", [], Future())
            await pilot.pause()
            assert app.query_one("#prompt").disabled, "询问挂起时输入条禁用"

            app._answer("yes")
            await pilot.pause()
            prompt = app.query_one("#prompt")
            assert not prompt.disabled, "回合仍在跑：不得禁用输入栏"
            assert app.focused is prompt, "询问收起后焦点必须回到输入栏"
            assert prompt.placeholder == BUSY_PLACEHOLDER
            assert _status_text(app) == "Working…"

            app.turn.finish()
            await pilot.pause()
            assert not prompt.disabled, "Turn.finish 收尾后恢复输入"
            assert prompt.placeholder == PLACEHOLDER, "收尾后占位回到空闲文案"
            assert _status_text(app) == ""

    asyncio.run(main())


def test_auto_turn_ask_answer_restores_focus_and_clears_status():
    """自动回合（runtime 在跑、turn.busy 为 False）内的询问作答：焦点回输入栏、状态行清空（不残留
    Working…）、占位仍是 Esc 中断提示——自动回合不经 Turn.finish，收尾须由作答当刻完成。"""
    class _Runtime:
        def is_running(self) -> bool:
            return True

        def interrupt(self) -> bool:
            return False

    async def main() -> None:
        async with chat_app(size=(100, 32), runtime_state=RuntimeState(),
                            runtime=_Runtime()) as (app, pilot):
            app._begin_permission("Allow?", [], Future())
            await pilot.pause()
            assert app.query_one("#prompt").disabled

            app._answer("yes")
            await pilot.pause()
            prompt = app.query_one("#prompt")
            assert not prompt.disabled, "自动回合仍在跑：输入栏不禁用"
            assert app.focused is prompt, "询问收起后焦点必须回到输入栏"
            assert prompt.placeholder == BUSY_PLACEHOLDER, "自动回合运行中占位提示 Esc 中断"
            assert _status_text(app) == "", "自动回合没有 Turn.finish，状态行不得残留 Working…"

    asyncio.run(main())


def test_turn_end_resolves_pending_ask_so_asker_is_not_left_blocked():
    """回合结束兜底清理挂起询问时，必须给等待线程一个回答（否则子代理 / 工具线程永久阻塞）。"""
    async def main() -> None:
        async with chat_app(size=(100, 32), runtime_state=RuntimeState()) as (app, _):
            mark_busy(app, True)
            perm_future: Future[str] = Future()
            app._begin_permission("Allow?", [], perm_future)
            app.turn.finish()
            assert perm_future.done(), "回合收尾必须作答（拒绝），否则等待线程永久阻塞"
            assert perm_future.result(timeout=0) == "no"

            clarify_future: Future[str] = Future()
            app._begin_clarify(["Which one?"], False, clarify_future)
            app.turn.finish()
            assert clarify_future.done(), "回合收尾必须取消询问，否则等待线程永久阻塞"
            assert clarify_future.result(timeout=0) == "[User cancelled]"

    asyncio.run(main())
