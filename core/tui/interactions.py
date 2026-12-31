"""停靠区交互的事件路由：状态在 AskState（core.tui.ask），部件在 AskPanel（core.tui.ask_panel）。

本模块把 Textual 事件翻译成「改状态 → sync」并处理作答后的回合收尾；不持自有状态：
挂起确认的 Yes 动作与有效性判定存放在宿主（ChatApp._confirm_action / _confirm_still_valid）。

宿主契约（ChatApp 提供）：asks、ask_panel、board、turn（Turn）、_interrupt、_runtime（_agent_running）、
_runtime_state、_confirm_action / _confirm_still_valid、_prompt()、_progress_sync()、_set_status_text()、
_notify()、notify()。
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future

from core.shared.logger import get_logger
from core.tui.ask import ASK_NO, CLARIFY_CANCELLED, AskKind, AskRequest
from core.tui.blocks import permission
from core.tui.widgets import ClarifyConfirmed

_LOGGER = get_logger(__name__)


class _DockInteractions:
    """权限确认、Yes/No 确认与 clarify 的 App 侧事件处理（无自有状态）。"""

    # ---------- 发起 ----------

    def _begin_permission(self, message: str, details: list[str], future: Future[str]) -> bool:
        """发起权限确认。

        Args:
            message: 确认文本。
            details: 触发数据段落。
            future: 等待回答的 Future。

        Returns:
            询问已受理（挂起或立即拒绝）为 True；调用方据此决定是否等待 Future。

        挂起请求 + 确认卡 + 停靠区列表（默认高亮 No，同旧版 [y/N]）。若此前挂起的是 Yes/No 确认，
        先按 No 取消确认再接受本请求；其它已有挂起请求时不排队，直接以拒绝落地 Future，
        等待线程不会悬挂。
        """
        self._preempt_confirm()
        if not self.asks.open(AskRequest(AskKind.PERMISSION), future):
            _LOGGER.warning(
                "[Permission] another ask is pending — new request auto-denied without showing it")
            future.set_result(ASK_NO)
            return True
        self.board.add(permission(message, details))
        self.ask_panel.sync()
        self._progress_sync()
        return True

    def _begin_clarify(self, questions: list[str], multi_select: bool, future: Future[str]) -> bool:
        """发起 clarify 询问。

        Args:
            questions: 问题列表。
            multi_select: 是否多选。
            future: 等待回答的 Future。

        Returns:
            询问已受理（挂起或立即取消）为 True；调用方据此决定是否等待 Future。

        弹出选项列表（末尾 Other）并聚焦：单选 Enter/点击作答，多选 Space 勾选、Enter 提交。
        若此前挂起的是 Yes/No 确认，先按 No 取消确认再接受本请求；其它已有挂起请求时不排队，
        直接以取消落地 Future。
        """
        self._preempt_confirm()
        if not self.asks.open(AskRequest(AskKind.CLARIFY, options=tuple(questions),
                                         multi=multi_select), future):
            _LOGGER.warning("[Clarify] another ask is pending — new request auto-cancelled")
            future.set_result(CLARIFY_CANCELLED)
            return True
        self.ask_panel.sync()
        self._progress_sync()
        return True

    def _open_confirm(
        self,
        question: str,
        on_yes: Callable[[], None],
        *,
        still_valid: Callable[[], bool],
    ) -> None:
        """挂起一个 Yes/No 确认（与权限确认共用停靠区列表与 AskState 槽位）。

        Args:
            question: 状态行显示的确认问句。
            on_yes: 选择 Yes 时执行的动作；No / Esc / 被抢占 / 前提失效时丢弃。
            still_valid: 有效性判定；返回 False 时确认自动按 No 收起（回合开始同样自动收起）。

        已有挂起询问时不排队：记日志并 toast 告知，由用户先处理挂起询问。
        """
        if not self.asks.open(AskRequest(AskKind.CONFIRM, question=question), Future()):
            _LOGGER.warning("[Confirm] rejected: another ask is pending")
            self._notify("Another prompt is pending — action cancelled", title="⚠️ Confirm")
            return
        self._confirm_action = on_yes
        self._confirm_still_valid = still_valid
        self.ask_panel.sync()
        self._progress_sync()

    def _preempt_confirm(self) -> None:
        """权限确认 / clarify 到来时：若挂起的是 Yes/No 确认，先按 No 取消确认再让新询问接管。"""
        if not self._pending_confirm():
            return
        _LOGGER.info("[Confirm] preempted by a permission / clarify prompt; treated as no")
        self._clear_confirm()
        self.ask_panel.cancel()

    def _expire_stale_confirm(self) -> bool:
        """挂起的 Yes/No 确认前提失效时自动按 No 收起（不执行 Yes 动作）。

        确认只在「无回合在跑且存在运行中后台工作」时发起（会话切换 / 跨回合 Esc）。挂起期间
        回合开始（含 auto_loop 自动回合）或 still_valid 判定前提不再成立时，确认自动收起。

        Returns:
            确实收起了挂起确认为 True（调用方已重估界面，无需重复派生）。
        """
        if not self._pending_confirm():
            return False
        premise_valid = self._confirm_still_valid()
        if not self._turn_active() and premise_valid:
            return False
        _LOGGER.info("[Confirm] pending confirmation expired (turn active or premise no longer holds); "
                     "treated as no")
        reason = "all background work has finished" if not premise_valid else "a turn is now running"
        self._clear_confirm()
        expired = self.ask_panel.cancel()
        if expired:
            self._notify(f"Confirmation dismissed — {reason}", title="ℹ️ Confirm")
            self._after_ask(True)
        return expired

    def _pending_confirm(self) -> bool:
        """是否有挂起的 Yes/No 确认。

        Returns:
            AskState 中挂起的是 CONFIRM 时为 True。
        """
        view = self.asks.view()
        return view is not None and view.request.kind is AskKind.CONFIRM

    def _clear_confirm(self) -> None:
        """丢弃挂起的 Yes/No 确认动作与有效性判定。"""
        self._confirm_action = None
        self._confirm_still_valid = None

    # ---------- 作答 ----------

    def _answer(self, value: str) -> None:
        """落地回答（权限 / 确认 "yes"/"no"、单选选项、Other 文本）。

        Args:
            value: 回答值。

        确认的 Yes 动作在询问关闭、界面收尾之后才执行；No / Esc 丢弃动作。前台回合内的询问由
        回合结束的 Turn.finish 收尾；回合外（子代理 / cron）没有收尾回合，就地恢复空闲界面。
        """
        view = self.asks.view()
        confirm = view is not None and view.request.kind is AskKind.CONFIRM
        action = self._confirm_action if confirm else None
        closed = self.ask_panel.answer(value)
        if confirm and closed:
            self._clear_confirm()
        self._after_ask(closed)
        if closed and value == "yes" and action is not None:
            action()

    def _select_clarify(self, index: int) -> None:
        """选中 clarify 选项。

        Args:
            index: 选项下标。

        末行 Other → 输入模式；多选 → 切换勾选；单选 → 直接作答。
        """
        self._after_ask(self.ask_panel.select(index))

    def action_toggle_clarify(self) -> None:
        """Space：多选时切换高亮项勾选；单选 / Other 输入模式空操作。"""
        self.ask_panel.toggle()

    def on_clarify_confirmed(self, event: ClarifyConfirmed) -> None:
        """处理 clarify 列表的 Enter 确认。

        Args:
            event: 确认事件。

        多选提交勾选；单选选中高亮项；高亮停在 Other 行则进入输入模式。
        """
        self._after_ask(self.ask_panel.confirm())

    def action_deny_permission(self) -> None:
        """Esc：挂起询问优先（权限 → 拒绝、确认 → No、clarify → 取消），其次中断进行中的回合，
        最后是跨回合的后台取消确认。"""
        view = self.asks.view()
        if view is not None:
            if view.request.kind is AskKind.CLARIFY:
                self._after_ask(self.ask_panel.cancel())
            else:  # 权限确认拒绝 / 确认请求选 No：同一个 "no" 答案
                self._answer(ASK_NO)
            return
        if self._turn_active():
            if self._interrupt:
                if self.turn.busy:  # 外部回合（auto_loop）无 UI 忙碌态，状态行不该被永久占为 Interrupting…
                    self._set_status_text("Interrupting…", spin=True)
                self._interrupt()
                self.notify("User interrupted")
            return
        self._confirm_cancel_running_work()

    def _confirm_cancel_running_work(self) -> None:
        """跨回合 Esc：有可取消的运行中后台任务 / 子代理时，弹 Yes/No 确认取消全部。"""
        if not self._cancellable_work_ids():
            return
        self._open_confirm(
            "Cancel all running background task(s)?",
            lambda: self._cancel_work_ids(self._cancellable_work_ids()),
            still_valid=lambda: bool(self._cancellable_work_ids()))

    def _cancellable_work_ids(self) -> list[str]:
        """取当前可指名取消的后台任务 / 子代理 id（与右栏 ■ 同一 cancel_work 通道）。

        Returns:
            运行中且挂着取消句柄的条目 id 列表（子代理用 sa id，其余后台任务用 bg id）。
        """
        snap = self._runtime_state.snapshot()
        work_ids = [sa.id for sa in snap.subagents if sa.cancellable]
        work_ids.extend(bg.id for bg in snap.background
                        if bg.status == "running" and not bg.is_subagent and bg.cancellable)
        return work_ids

    def _cancel_work_ids(self, work_ids: list[str]) -> None:
        """Yes 动作：逐个指名取消并 toast 告知数量；cancelled 结果由 auto_loop 注入当前会话。

        Args:
            work_ids: _cancellable_work_ids() 取出的条目 id。
        """
        cancelled = sum(1 for work_id in work_ids if self._runtime_state.cancel_work(work_id))
        if cancelled:
            self._notify(f"Cancelled {cancelled} running background task(s)", title="⏹ Background")

    def _after_ask(self, closed: bool) -> None:
        """询问关闭后的界面收尾：重估进度并把焦点放回输入栏。

        Args:
            closed: 本次动作是否确实关闭了询问。

        前台回合仍在跑：状态行回到 Working…；自动回合仍在跑：状态行由回合的状态上下文管理，
        不得走 Turn.finish（自动回合没有对应的 Turn 收尾）；无回合时才走 Turn.finish 恢复空闲界面。
        """
        if not closed:
            return
        if self.turn.busy:
            self._set_status_text("Working…", spin=True)
            self._progress_sync()
        elif self._agent_running():
            self._progress_sync()
        else:
            self.turn.finish()
        self._prompt().focus()  # 询问挂起期间焦点在列表；收起后放回输入栏

    def _agent_running(self) -> bool:
        """判断 runtime 里是否有回合在跑。

        Returns:
            有回合运行时为 True。Turn.busy 只覆盖 UI 自己发起的回合，
            auto_loop 的 cron / 后台自动回合不经过 UI，Esc 需另经 runtime 判断。
        """
        runtime = self._runtime
        return runtime is not None and runtime.is_running()

    def _turn_active(self) -> bool:
        """是否有回合在跑（前台回合或 runtime 回合，含 auto_loop 的自动回合）。

        Returns:
            turn.busy 或 _agent_running() 为 True 时为 True。
        """
        return self.turn.busy or self._agent_running()
