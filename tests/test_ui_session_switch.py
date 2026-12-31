"""会话切换的运行状态归属（Todo 清场 / 后台工作确认 / 旧会话注入 / 占位派生 / 跨回合 Esc）。

覆盖：
- 会话切换（/new、/sessions 选会话、删当前会话、/fork）统一清场：无运行中后台时直接切，
  有运行中后台时先 Yes/No 确认，确认后把被取消 / 已完成未消费的后台通知写入旧会话存档并清 todo；
- 回合运行中（前台或自动回合）输入栏不禁用，发送被拒弹 notify 且保留文本；
- 跨回合 Esc：有运行中后台工作时先确认取消；确认前提失效（后台工作完成 / 集合变化 /
  回合开始）时自动按 No 收起；
- 占位按状态派生（挂起询问 > 回合中 > 后台运行中 > 空闲）；状态行提示覆盖层不污染回合状态。
"""
from __future__ import annotations

import asyncio
import json
from concurrent.futures import Future

from core.background_task import drain_notifications
from core.config import PATHS
from core.runtime_state import BackgroundEntry, CompletedBackground, RuntimeState, TodoEntry, WorkDrain
from core.template import BACKGROUND_CANCELLED_PROMPT
from core.tools import ToolResult
from core.tui import render
from core.tui.ask import AskKind
from core.tui.theme import BACKGROUND_PLACEHOLDER, BUSY_PLACEHOLDER, PLACEHOLDER
from tests.support import chat_app, mark_busy, render_bridge


def _status_text(app) -> str:
    return app.query_one("#status")._text


class _Runtime:
    """最小 runtime 替身：is_running 可切换，interrupt 空操作。"""

    def __init__(self) -> None:
        self.running = False

    def is_running(self) -> bool:
        return self.running

    def interrupt(self) -> bool:
        return False


def _session_records(session_id: str) -> list[dict]:
    path = PATHS.SESSION_DIR / session_id
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_drain_notifications_marks_running_cancelled_and_completed_by_status():
    drain = WorkDrain(
        running=[BackgroundEntry(id="bg-0002", status="running", tool_call="terminal(build)")],
        completed=[CompletedBackground(id="bg-0001", tool_call="terminal(test)",
                                       result=ToolResult(content="all green"))],
    )
    notes = drain_notifications(drain)
    assert len(notes) == 2, notes
    done_note = next(n for n in notes if "bg-0001" in n)
    assert "<status>completed</status>" in done_note and "all green" in done_note
    cancelled_note = next(n for n in notes if "bg-0002" in n)
    assert "<status>cancelled</status>" in cancelled_note
    assert BACKGROUND_CANCELLED_PROMPT in cancelled_note
    assert "terminal(build)" in cancelled_note


def test_new_session_clears_todos_without_confirmation(session_manager):
    """无运行中后台工作：/new 不弹确认，直接清 todo + 重置会话。"""
    async def main() -> None:
        state = RuntimeState()
        async with chat_app(runtime_state=state) as (app, pilot):
            app._manager = session_manager
            session_manager.new_session()
            session_manager.add_message({"role": "user", "content": "hi"})
            state.set_todos([TodoEntry("a", "in_progress")])

            prompt = app._prompt()
            prompt.text = "/new"
            await pilot.press("enter")
            await pilot.pause()

            assert app.asks.view() is None, "无运行中后台：不弹确认"
            assert state.snapshot().todos == [], "切换会话应清空 todo"
            assert session_manager.current_session == ""

    asyncio.run(main())


def test_new_session_with_running_background_confirms_and_flushes_old_session(session_manager):
    """有运行中后台：/new 先 Yes/No 确认；Yes 后取消、写旧会话注入通知、清 todo、重置会话。"""
    async def main() -> None:
        state = RuntimeState()
        async with chat_app(runtime_state=state) as (app, pilot):
            app._manager = session_manager
            session_manager.new_session()
            session_manager.add_message({"role": "user", "content": "hi"})
            old_id = session_manager.current_session
            state.set_todos([TodoEntry("a", "in_progress")])
            bg = state.allocate_background_id()
            state.register_background(bg, "terminal(pytest)")
            cancelled: list[str] = []
            state.attach_cancel(bg, lambda: cancelled.append(bg))

            prompt = app._prompt()
            prompt.text = "/new"
            await pilot.press("enter")
            await pilot.pause()

            view = app.asks.view()
            assert view is not None and view.request.kind is AskKind.CONFIRM
            assert "Cancel all running background task(s) and start a new session?" in _status_text(app)
            assert app.parts.perm.styles.display == "block" and app.parts.perm.highlighted == 1
            assert prompt.disabled, "确认挂起时输入栏禁用"
            assert cancelled == [] and session_manager.current_session == old_id
            assert state.snapshot().background[0].status == "running"

            await pilot.press("escape")  # Esc = No：不取消、不切换
            await pilot.pause()
            assert app.asks.view() is None, "Esc 应取消确认"
            assert cancelled == [] and session_manager.current_session == old_id
            assert state.snapshot().background[0].status == "running"

            prompt.text = "/new"
            await pilot.press("enter")
            await pilot.pause()
            await pilot.press("up")  # 高亮 Yes
            await pilot.press("enter")
            await pilot.pause()

            assert cancelled == [bg], "Yes 应取消运行中的后台任务"
            assert state.snapshot().background == [] and state.snapshot().todos == []
            assert session_manager.current_session == "", "/new 应重置当前会话指针"

            records = _session_records(old_id)
            injected = [r for r in records
                        if r.get("role") == "user" and "<background-task-notification>" in r.get("content", "")]
            assert len(injected) == 1, records
            content = injected[0]["content"]
            assert content.startswith("<injection_messages>") and f"<task-id>{bg}</task-id>" in content
            assert "<status>cancelled</status>" in content and BACKGROUND_CANCELLED_PROMPT in content

    asyncio.run(main())


def test_new_session_flushes_completed_results_without_confirmation(session_manager):
    """仅有已完成未消费的后台结果（无运行中）：不弹确认，但同样写入旧会话并清空。"""
    async def main() -> None:
        state = RuntimeState()
        async with chat_app(runtime_state=state) as (app, pilot):
            app._manager = session_manager
            session_manager.new_session()
            session_manager.add_message({"role": "user", "content": "hi"})
            old_id = session_manager.current_session
            bg = state.allocate_background_id()
            state.register_background(bg, "terminal(pytest)")
            state.complete_background(bg, ToolResult(content="2 passed"))

            prompt = app._prompt()
            prompt.text = "/new"
            await pilot.press("enter")
            await pilot.pause()

            assert app.asks.view() is None, "无运行中项：不确认"
            assert state.snapshot().background == []
            assert session_manager.current_session == ""
            records = _session_records(old_id)
            injected = [r for r in records if "<background-task-notification>" in r.get("content", "")]
            assert len(injected) == 1
            assert "<status>completed</status>" in injected[0]["content"]
            assert "2 passed" in injected[0]["content"]

    asyncio.run(main())


def test_sessions_pick_switches_after_confirm_and_flushes_old_session(session_manager):
    """ /sessions 选另一会话：有运行中后台先确认；Yes 后旧会话写通知并切换。"""
    async def main() -> None:
        state = RuntimeState()
        async with chat_app(runtime_state=state) as (app, pilot):
            with render_bridge(app):
                app._manager = session_manager
                session_manager.new_session()
                session_manager.add_message({"role": "user", "content": "old"})
                old_id = session_manager.current_session
                session_manager.new_session()
                session_manager.add_message({"role": "user", "content": "other"})
                other_id = session_manager.current_session
                session_manager.load_session(old_id)  # 当前回到旧会话

                bg = state.allocate_background_id()
                state.register_background(bg, "terminal(pytest)")
                state.set_todos([TodoEntry("a", "in_progress")])
                cancelled: list[str] = []
                state.attach_cancel(bg, lambda: cancelled.append(bg))

                app._on_session_picked((other_id, False))
                await pilot.pause()
                view = app.asks.view()
                assert view is not None and view.request.kind is AskKind.CONFIRM
                assert "Cancel all running background task(s) and switch session?" in _status_text(app)
                assert session_manager.current_session == old_id, "Yes 前不切换"

                await pilot.press("up")
                await pilot.press("enter")
                await pilot.pause()

                assert cancelled == [bg]
                assert state.snapshot().todos == [] and state.snapshot().background == []
                assert session_manager.current_session == other_id, "Yes 后应切换会话"
                injected = [r for r in _session_records(old_id)
                            if "<background-task-notification>" in r.get("content", "")]
                assert len(injected) == 1 and "<status>cancelled</status>" in injected[0]["content"]

    asyncio.run(main())


def test_picking_current_session_is_noop(session_manager):
    async def main() -> None:
        state = RuntimeState()
        async with chat_app(runtime_state=state) as (app, pilot):
            app._manager = session_manager
            session_manager.new_session()
            session_manager.add_message({"role": "user", "content": "hi"})
            current = session_manager.current_session
            state.set_todos([TodoEntry("keep", "in_progress")])
            bg = state.allocate_background_id()
            state.register_background(bg, "terminal(pytest)")

            app._on_session_picked((current, False))
            await pilot.pause()
            assert app.asks.view() is None, "选中当前会话不确认"
            assert state.snapshot().todos == [TodoEntry("keep", "in_progress")], "选中当前会话不清场"
            assert len(state.snapshot().background) == 1

    asyncio.run(main())


def test_escape_cross_turn_confirms_before_cancelling_background():
    """跨回合 Esc：有运行中后台 / 子代理时先 Yes/No 确认，Yes 逐个 cancel_work。"""
    async def main() -> None:
        state = RuntimeState()
        async with chat_app(runtime_state=state) as (app, pilot):
            bg = state.allocate_background_id()
            state.register_background(bg, "terminal(pytest)")
            cancelled: list[str] = []
            state.attach_cancel(bg, lambda: cancelled.append(bg))
            sa = state.allocate_subagent_id()
            state.register_subagent(sa, "explore")
            state.attach_cancel(sa, lambda: cancelled.append(sa))

            app.action_deny_permission()
            await pilot.pause()
            view = app.asks.view()
            assert view is not None and view.request.kind is AskKind.CONFIRM
            assert "Cancel all running background task(s)?" in _status_text(app)
            assert cancelled == []

            await pilot.press("escape")  # No
            await pilot.pause()
            assert app.asks.view() is None and cancelled == []

            app.action_deny_permission()
            await pilot.pause()
            await pilot.press("up")
            await pilot.press("enter")
            await pilot.pause()
            assert sorted(cancelled) == sorted([bg, sa]), "Yes 应逐个投递 cancel_work"
            assert app.asks.view() is None

    asyncio.run(main())


def test_escape_without_running_background_is_noop():
    async def main() -> None:
        state = RuntimeState()
        async with chat_app(runtime_state=state) as (app, pilot):
            state.set_todos([TodoEntry("a", "in_progress")])
            app.action_deny_permission()
            await pilot.pause()
            assert app.asks.view() is None, "仅 todo 不触发取消确认"

    asyncio.run(main())


def test_permission_preempts_pending_confirm_and_discards_action():
    """确认挂起时权限确认到来：先按 No 取消确认（Yes 动作丢弃），再接受权限确认。"""
    async def main() -> None:
        state = RuntimeState()
        async with chat_app(runtime_state=state) as (app, pilot):
            ran: list[str] = []
            app._open_confirm("Cancel all running background task(s)?", lambda: ran.append("yes"),
                              still_valid=lambda: True)
            await pilot.pause()
            assert app.asks.view().request.kind is AskKind.CONFIRM

            future: Future[str] = Future()
            app._begin_permission("Allow?", [], future)
            await pilot.pause()
            view = app.asks.view()
            assert view is not None and view.request.kind is AskKind.PERMISSION
            assert not ran, "被抢占的确认按 No 处理，不执行 Yes 动作"
            app._answer("yes")
            await pilot.pause()
            assert future.result(timeout=0) == "yes"

    asyncio.run(main())


def test_delete_current_with_running_background_dismisses_picker_and_confirms(session_manager):
    """删除当前会话且有运行中后台：关弹窗回主屏确认，Yes 后取消后台、删除会话并清场。"""
    from core.tui.screens import SessionPickerScreen

    async def main() -> None:
        state = RuntimeState()
        async with chat_app(runtime_state=state) as (app, pilot):
            with render_bridge(app):
                app._manager = session_manager
                session_manager.new_session()
                session_manager.add_message({"role": "user", "content": "hi"})
                current = session_manager.current_session
                state.set_todos([TodoEntry("a", "in_progress")])
                bg = state.allocate_background_id()
                state.register_background(bg, "terminal(pytest)")
                cancelled: list[str] = []
                state.attach_cancel(bg, lambda: cancelled.append(bg))

                picker = SessionPickerScreen(session_manager, on_delete_current=app._on_delete_current)
                app.push_screen(picker, callback=app._on_session_picked)
                await pilot.pause()
                assert app.screen is picker

                assert app._on_delete_current(current) is True, "有运行中后台：宿主接管删除"
                await pilot.pause()
                assert app.screen is not picker, "接管后弹窗应关闭，回主屏显示确认"
                view = app.asks.view()
                assert view is not None and view.request.kind is AskKind.CONFIRM
                assert "delete this session" in _status_text(app)
                assert session_manager.current_session == current, "Yes 前会话不变"

                await pilot.press("up")
                await pilot.press("enter")
                await pilot.pause()
                assert cancelled == [bg]
                assert session_manager.current_session == "" and not session_manager.load_session_list()
                assert state.snapshot().background == [] and state.snapshot().todos == []
                assert app.asks.view() is None

    asyncio.run(main())


def test_fork_with_running_background_confirms_before_forking(session_manager):
    """ /fork 选完消息后：有运行中后台先确认，Yes 后清场再分叉。"""
    async def main() -> None:
        state = RuntimeState()
        async with chat_app(runtime_state=state) as (app, pilot):
            with render_bridge(app):
                app._manager = session_manager
                session_manager.new_session()
                session_manager.add_message({"role": "user", "content": "first"})
                mid = session_manager.load_messages()[0].id
                source = session_manager.current_session
                state.set_todos([TodoEntry("a", "in_progress")])
                bg = state.allocate_background_id()
                state.register_background(bg, "terminal(pytest)")
                cancelled: list[str] = []
                state.attach_cancel(bg, lambda: cancelled.append(bg))

                app._on_fork_picked(mid, [type("M", (), {"id": mid, "content": "first"})()])
                await pilot.pause()
                view = app.asks.view()
                assert view is not None and view.request.kind is AskKind.CONFIRM
                assert "fork a new session" in _status_text(app)
                assert session_manager.current_session == source, "Yes 前不分叉"

                await pilot.press("up")
                await pilot.press("enter")
                await pilot.pause()
                assert cancelled == [bg]
                assert state.snapshot().background == [] and state.snapshot().todos == []
                assert session_manager.current_session != source, "Yes 后应分叉出新会话"
                assert app._prompt().text == "first", "分叉后原文填回输入栏"
                injected = [r for r in _session_records(source)
                            if "<background-task-notification>" in r.get("content", "")]
                assert len(injected) == 1 and "<status>cancelled</status>" in injected[0]["content"]

    asyncio.run(main())


def test_placeholder_derivation_and_send_rejection_keeps_text():
    """占位按状态派生（后台运行 / 回合运行 / 空闲），回合中发送被拒保留文本。"""
    async def main() -> None:
        state = RuntimeState()
        runtime = _Runtime()
        async with chat_app(runtime_state=state, runtime=runtime) as (app, pilot):
            prompt = app._prompt()
            app._progress_sync()
            assert prompt.placeholder == PLACEHOLDER and not prompt.disabled

            state.register_background("bg-1", "terminal(pytest)")
            app._progress_sync()
            assert prompt.placeholder == BACKGROUND_PLACEHOLDER and not prompt.disabled, \
                "跨回合后台任务：占位提示 Esc 取消，仍可输入"

            mark_busy(app, True)
            app._progress_sync()
            assert prompt.placeholder == BUSY_PLACEHOLDER and not prompt.disabled, \
                "前台回合运行中不禁用输入栏"

            prompt.text = "hello"
            await pilot.press("enter")
            await pilot.pause()
            assert prompt.text == "hello", "回合中发送被拒应保留输入文本"
            toasts = [n.message for n in app._notifications]
            assert any("press Esc to interrupt, then send" in m for m in toasts), toasts
            mark_busy(app, False)

            runtime.running = True  # 自动回合（不经过 UI 的 _busy）
            app._progress_sync()
            assert prompt.placeholder == BUSY_PLACEHOLDER and not prompt.disabled
            runtime.running = False
            app._progress_sync()
            assert prompt.placeholder == BACKGROUND_PLACEHOLDER, "自动回合结束回到后台运行占位"

    asyncio.run(main())


def test_escape_confirm_expires_when_background_work_completes():
    """Esc 确认挂起期间后台任务完成：前提失效，确认按 No 自动收起，状态行不残留问句。"""
    async def main() -> None:
        state = RuntimeState()
        async with chat_app(runtime_state=state) as (app, pilot):
            bg = state.allocate_background_id()
            state.register_background(bg, "terminal(pytest)")
            cancelled: list[str] = []
            state.attach_cancel(bg, lambda: cancelled.append(bg))

            app.action_deny_permission()
            await pilot.pause()
            assert app.asks.view() is not None

            state.complete_background(bg, ToolResult(content="ok"))
            app._progress_sync()
            await pilot.pause()

            assert app.asks.view() is None, "后台工作结束：确认自动按 No 收起"
            assert cancelled == [], "自动收起不执行取消"
            assert "Cancel" not in _status_text(app)
            assert not app._prompt().disabled, "确认收起后输入栏恢复可用"
            toasts = [n for n in app._notifications if n.title == "ℹ️ Confirm"]
            assert any("all background work has finished" in n.message for n in toasts), \
                "自动收起需 toast 告知原因，避免被误认为 bug"

    asyncio.run(main())


def test_escape_confirm_expires_when_auto_turn_starts():
    """Esc 确认挂起期间自动回合开始：自动按 No 收起，占位回到回合运行中提示。"""
    async def main() -> None:
        state = RuntimeState()
        runtime = _Runtime()
        async with chat_app(runtime_state=state, runtime=runtime) as (app, pilot):
            bg = state.allocate_background_id()
            state.register_background(bg, "terminal(pytest)")
            state.attach_cancel(bg, lambda: None)

            app.action_deny_permission()
            await pilot.pause()
            assert app.asks.view() is not None

            runtime.running = True  # 挂起确认期间 auto_loop 自动回合开始
            app._progress_sync()
            await pilot.pause()

            assert app.asks.view() is None, "回合开始：跨回合确认自动按 No 收起"
            assert "Cancel" not in _status_text(app)
            assert app._prompt().placeholder == BUSY_PLACEHOLDER
            assert not app._prompt().disabled
            assert any("a turn is now running" in n.message for n in app._notifications), \
                "自动收起需 toast 告知原因"

    asyncio.run(main())


def test_escape_confirm_expires_via_poll_during_auto_turn_status_context():
    """原始复现路径：确认挂起期间后台完成并进入自动回合状态上下文，1s 轮询过期确认后
    自动回合的状态提示保持显示，上下文退出后回到空闲状态，不残留确认问句。"""
    async def main() -> None:
        state = RuntimeState()
        runtime = _Runtime()
        async with chat_app(runtime_state=state, runtime=runtime) as (app, pilot):
            with render_bridge(app):
                bg = state.allocate_background_id()
                state.register_background(bg, "terminal(pytest)")
                state.attach_cancel(bg, lambda: None)

                app.action_deny_permission()
                await pilot.pause()
                assert "Cancel all running background task(s)?" in _status_text(app)

                state.complete_background(bg, ToolResult(content="ok"))
                runtime.running = True  # auto_loop 自动回合开始
                with render.render_thinking_status():
                    await pilot.pause(1.2)  # 等 1s 轮询触发前提重算，过期确认
                    assert app.asks.view() is None, "轮询应自动收起前提失效的确认"
                    assert _status_text(app) == "Thinking...", "自动回合的状态提示不得被确认收起清掉"

                await pilot.pause()
                assert _status_text(app) == "", "上下文退出后回到空闲状态，不残留确认问句"
                assert any("Confirmation dismissed" in n.message for n in app._notifications)

    asyncio.run(main())


def test_escape_confirm_stays_until_all_background_work_completes():
    """多条后台工作中只完成一条：确认保留（问句用 all 覆盖数量变化）；全部完成后自动按 No 收起。"""
    async def main() -> None:
        state = RuntimeState()
        async with chat_app(runtime_state=state) as (app, pilot):
            bg1 = state.allocate_background_id()
            bg2 = state.allocate_background_id()
            for bg in (bg1, bg2):
                state.register_background(bg, "terminal(pytest)")
                state.attach_cancel(bg, lambda: None)

            app.action_deny_permission()
            await pilot.pause()
            assert "Cancel all running background task(s)?" in _status_text(app)

            state.complete_background(bg1, ToolResult(content="ok"))
            app._progress_sync()
            await pilot.pause()
            assert app.asks.view() is not None, "仍有后台工作：确认不收起"
            assert not any(n.title == "ℹ️ Confirm" for n in app._notifications)

            state.complete_background(bg2, ToolResult(content="ok"))
            app._progress_sync()
            await pilot.pause()
            assert app.asks.view() is None, "全部后台工作结束：确认自动按 No 收起"
            assert "Cancel" not in _status_text(app)
            assert any("all background work has finished" in n.message for n in app._notifications)

    asyncio.run(main())


def test_escape_confirm_yes_cancels_all_remaining_after_partial_completion():
    """部分完成后选 Yes：取消当前仍在运行的全部可取消条目（问句用 all 覆盖数量变化）。"""
    async def main() -> None:
        state = RuntimeState()
        async with chat_app(runtime_state=state) as (app, pilot):
            bg1 = state.allocate_background_id()
            bg2 = state.allocate_background_id()
            cancelled: list[str] = []
            for bg in (bg1, bg2):
                state.register_background(bg, "terminal(pytest)")
                state.attach_cancel(bg, lambda bg=bg: cancelled.append(bg))

            app.action_deny_permission()
            await pilot.pause()
            state.complete_background(bg1, ToolResult(content="ok"))
            app._progress_sync()
            await pilot.pause()
            assert app.asks.view() is not None

            await pilot.press("up")
            await pilot.press("enter")
            await pilot.pause()
            assert cancelled == [bg2], "Yes 只取消仍在运行的可取消条目"
            assert app.asks.view() is None
            assert any("Cancelled 1 running background task(s)" in n.message
                       for n in app._notifications)

    asyncio.run(main())


def test_session_switch_confirm_stays_until_all_background_work_completes(session_manager):
    """/new 确认挂起期间部分后台工作完成不收起；全部完成后自动按 No 收起，不切换会话。"""
    async def main() -> None:
        state = RuntimeState()
        async with chat_app(runtime_state=state) as (app, pilot):
            app._manager = session_manager
            session_manager.new_session()
            session_manager.add_message({"role": "user", "content": "hi"})
            current = session_manager.current_session
            bg1 = state.allocate_background_id()
            bg2 = state.allocate_background_id()
            for bg in (bg1, bg2):
                state.register_background(bg, "terminal(pytest)")
                state.attach_cancel(bg, lambda: None)

            prompt = app._prompt()
            prompt.text = "/new"
            await pilot.press("enter")
            await pilot.pause()
            assert app.asks.view() is not None
            assert "Cancel all running background task(s) and start a new session?" in _status_text(app)

            state.complete_background(bg1, ToolResult(content="ok"))
            app._progress_sync()
            await pilot.pause()
            assert app.asks.view() is not None, "仍有后台工作：确认不收起"

            state.complete_background(bg2, ToolResult(content="ok"))
            app._progress_sync()
            await pilot.pause()
            assert app.asks.view() is None
            assert "Cancel" not in _status_text(app)
            assert session_manager.current_session == current, "过期确认按 No：不执行切换"
            assert any("all background work has finished" in n.message for n in app._notifications)

    asyncio.run(main())
