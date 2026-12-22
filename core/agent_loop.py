"""
Agent Loop
"""
import asyncio
import threading
import time
from typing import Callable

from core import interaction
from core.agent_step import StepPolicy, StepRenderer, run_agent_step
from core.background_task import collect_background_results
from core.bootstrap import bootstrap
from core.client import shared_model_client, model_supports_vision
from core.config import CONFIGMANAGER
from core.context.compact import compact_history, prepare_messages
from core.context.prompt import build_system_prompt
from core.context.session import SESSION_MANAGER
from core.cron_scheduler import consume_cron_queue
from core.recovery.error_recovery import RecoveryState
from core.runtime_context import AgentRunContext, AgentInterrupted, ToolContext
from core.shared.logger import get_logger, preview
from core.template import (
    CONTINUATION_PROMPT,
    INJECTION_MESSAGES_PREFIX,
    INJECTION_MESSAGES_SUFFIX,
    INJECTION_MESSAGES_TEMPLATE,
)
from core.tools import assemble_tool_pool
from core.turn_runtime import TurnRunner

_LOGGER = get_logger(__name__)

MAIN_STEP_POLICY = StepPolicy(
    use_extensions=True,
    background=True,
    diff_preview=True,
    defer_tools_on_length=True,
)


def _main_renderer() -> StepRenderer:
    """从 UI port 组装 step 的渲染槽；headless 时端口默认 no-op（ADR-0005）。

    Returns:
        绑定到交互端口的 StepRenderer。
    """
    return StepRenderer(
        on_text=interaction.stream_assistant_response,
        on_tool_call=interaction.render_tool_call,
        on_tool_result=interaction.render_tool_result,
        thinking_status=interaction.render_thinking_status,
        working_status=interaction.render_working_status,
        scope=interaction.render_scope,
    )


class AgentRuntime:

    def __init__(self) -> None:
        """初始化回合驱动器。"""
        self._turns = TurnRunner()

    @property
    def current_context(self) -> AgentRunContext | None:
        """当前回合的上下文（无回合时 None）；只读，供测试 / UI 观察回合生命周期。

        Returns:
            当前回合上下文或 None。
        """
        return self._turns.current_context

    def interrupt(self) -> bool:
        """中断当前回合。

        Returns:
            是否成功投递中断；无进行中的回合时返回 False。
        """
        return self._turns.interrupt()

    def is_running(self) -> bool:
        """是否有回合（run / compact，含 auto_loop 的 cron / 后台自动回合）已登记且未结束；
        UI 的 Esc 据此判断可否中断：auto_loop 直接跑 runtime，不经过 UI 的 _busy。

        Returns:
            有回合已登记且未结束时为 True。
        """
        return self._turns.is_running()

    def run_turn(self, prepare: Callable[[], bool] | None = None) -> bool | None:
        """跑一次完整 agent 回合（阻塞至结束）。

        Args:
            prepare: 锁内、提交前执行的准备回调；返回 False 时跳过。

        Returns:
            prepare 返回 False 而跳过时为 False；回合实际执行时返回 run() 的 None。
        """
        return self._turns.run(self.run, prepare=prepare)

    def run_compact(self) -> bool:
        """手动压缩当前会话（阻塞至结束，与 agent 回合串行）。

        Returns:
            是否实际执行压缩。
        """
        return self._turns.run(self.compact)

    async def compact(self, ctx: AgentRunContext) -> bool:
        """压缩当前会话上下文（UI 的 /compact）：ctx 由 TurnRunner 提供，压缩期间 Esc 可中断。

        中断不落会话；未选模型（无法压缩）时不回写会话。

        Args:
            ctx: 当前回合上下文。

        Returns:
            是否实际压缩。

        Raises:
            AgentInterrupted: 压缩期间被用户中断。
        """
        try:
            messages, compacted = await compact_history(SESSION_MANAGER.load_messages(), ctx=ctx,
                                                        auto_compact=False)
            if compacted:
                SESSION_MANAGER.update_messages(messages)
            return compacted
        except asyncio.CancelledError:
            ctx.raise_if_cancelled()
            raise

    async def run(self, ctx: AgentRunContext) -> None:
        """跑完整 agent 回合：消费 cron / 后台结果，循环执行 step，直到无工具调用或提前结束。

        提前结束包括模型报错、扩展中止、续写重试耗尽。

        Args:
            ctx: 当前回合上下文。

        Raises:
            AgentInterrupted: 回合被用户中断。
        """
        state = RecoveryState()
        max_tokens = CONFIGMANAGER.config.default_max_tokens
        steps = 0
        _LOGGER.info(f"[Turn] start max_tokens={max_tokens}")

        try:
            while True:
                ctx.raise_if_cancelled()

                fired_crons = consume_cron_queue()
                for cron in fired_crons:
                    SESSION_MANAGER.add_message({
                        "role": "user",
                        "content": INJECTION_MESSAGES_TEMPLATE.format(content=f"[Scheduled cron] {cron.prompt}")
                    })
                    interaction.notify(f"Cron prompt: {cron.prompt}", title="⏰ Cron Injected")
                    _LOGGER.info(f"[Cron] injected {cron.id} prompt={preview(cron.prompt)}")

                ctx.raise_if_cancelled()
                inject_background_notifications()

                client = shared_model_client()
                messages = await prepare_messages(SESSION_MANAGER.load_messages(), ctx, client=client)
                SESSION_MANAGER.update_messages(messages)
                pool = assemble_tool_pool("main",
                                          enable_experimental=CONFIGMANAGER.config.enable_experimental_tools)
                tctx = ToolContext(agent_run=ctx, vision=model_supports_vision(client))

                steps += 1
                try:
                    outcome = await run_agent_step(
                        messages,
                        build_system_prompt("main", pool.schemas()),
                        client=client,
                        pool=pool,
                        tctx=tctx,
                        max_tokens=max_tokens,
                        policy=MAIN_STEP_POLICY,
                        renderer=_main_renderer(),
                    )
                except Exception as e:
                    # 模型调用错误信息与任务执行无关，不写入会话历史，只在 TUI 上渲染错误卡
                    _LOGGER.exception(f"[Turn Error] {type(e).__name__}: {e}")
                    error_text = f"[Error] {type(e).__name__}: {e}"
                    interaction.render_error(error_text)
                    return

                if outcome.aborted:
                    _LOGGER.warning(f"[Extension Abort] reason={preview(outcome.abort_reason)}")
                    abort_text = f"[Extension aborted] {outcome.abort_reason}"
                    SESSION_MANAGER.add_message({"role": "assistant", "content": abort_text})
                    interaction.notify(abort_text, title="⛔ Extension Abort")
                    return

                if outcome.finish_reason == "length":
                    _LOGGER.warning(f"[Length] finish_reason=length escalated={state.has_escalated} "
                                    f"recovery_count={state.recovery_count}")
                    # todo: 半截 tool_calls 情况
                    if not state.has_escalated:
                        old_max_tokens = max_tokens
                        max_tokens = CONFIGMANAGER.config.escalated_max_tokens
                        state.has_escalated = True
                        _LOGGER.info(f"[Max tokens] escalate {old_max_tokens} -> {max_tokens}")
                        continue

                    SESSION_MANAGER.add_message(outcome.assistant_message)
                    for message in outcome.followup_messages:
                        SESSION_MANAGER.add_message(message)

                    if state.recovery_count < CONFIGMANAGER.config.max_recovery_retries:
                        SESSION_MANAGER.add_message({
                            "role": "user",
                            "content": CONTINUATION_PROMPT
                        })
                        state.recovery_count += 1
                        _LOGGER.info(f"[Continuation] retry {state.recovery_count}/"
                                     f"{CONFIGMANAGER.config.max_recovery_retries} after length limit")
                        continue
                    _LOGGER.error(f"[Continuation] exhausted after {state.recovery_count} retry(ies)")
                    interaction.render_error("Agent exceeded maximum retry limits")
                    return

                max_tokens = CONFIGMANAGER.config.default_max_tokens
                state.has_escalated = False

                SESSION_MANAGER.add_message(outcome.assistant_message)
                for message in outcome.followup_messages:
                    SESSION_MANAGER.add_message(message)
                if not outcome.tool_calls:
                    return
        except AgentInterrupted:
            raise
        except asyncio.CancelledError:
            ctx.raise_if_cancelled()
            raise
        finally:
            _LOGGER.info(f"[Turn] end steps={steps} interrupted={ctx.interrupted}")
            # 不等待收尾 interrupt() 的 ctx.cancel() 已取消过一轮，这里只兜底取消中断后新登记的任务
            pending = [t for t in list(ctx.tasks) if not t.done()]  # 后台 Future 的 done 回调在 worker 线程跑
            if ctx.interrupted:
                for t in pending:
                    t.cancel()
                _LOGGER.warning(f"[Interrupt] cancelled {len(pending)} pending task(s): "
                                f"{[type(t).__name__ for t in pending]}")


def inject_background_notifications() -> list[str]:
    """把已完成的后台任务结果写成注入消息（UI 回放会跳过它，只喂模型）。

    Returns:
        本次注入的通知文本列表。
    """
    notes = collect_background_results()
    if notes:
        SESSION_MANAGER.add_message({
            "role": "user",
            "content": INJECTION_MESSAGES_PREFIX + "\n".join(notes) + INJECTION_MESSAGES_SUFFIX,
        })
    return notes


def auto_loop(agent: AgentRuntime) -> None:
    """每秒轮询：定时任务到期 / 后台任务完成 → 注入消息并自动开一轮。

    prepare 在 TurnRunner 的锁内执行：等锁期间运行中的回合可能已自行消费（run() 循环顶部
    会消费 cron 队列并注入后台结果），故拿到锁后再取一次，避免重复注入 / 空跑。

    Args:
        agent: 目标 runtime。
    """
    while True:
        time.sleep(1)

        def _prepare() -> bool:
            """锁内检查是否有到期 cron 或已完成后台任务。

            Returns:
                有需要处理的工作时为 True。
            """
            fired = consume_cron_queue()
            for job in fired:
                SESSION_MANAGER.add_message({
                    "role": "user",
                    "content": INJECTION_MESSAGES_TEMPLATE.format(content=f"[Scheduled Cron]\n{job.prompt}")
                })
                interaction.notify(f"Cron Auto Prompt: {job.prompt}", title="⏰ Cron Triggered")

            notes = inject_background_notifications()
            if not fired and not notes:  # 等锁期间已被运行中的回合消费
                return False
            for note in notes:
                interaction.render_background_notification(note)
            return True

        try:
            agent.run_turn(prepare=_prepare)
        except AgentInterrupted:
            _LOGGER.info("[Auto Loop] turn interrupted by user")
        except Exception as e:
            _LOGGER.exception(f"[Auto Loop] turn failed: {type(e).__name__}: {e}")


def start_agent_runtime() -> AgentRuntime:
    """先 bootstrap 初始化，再建 runtime 并起 MCP 预热 / 自动回合轮询线程（各一次）；调用方拿它做中断收口。

    Returns:
        已启动的 AgentRuntime。
    """
    bootstrap()
    runtime = AgentRuntime()

    def _warmup() -> None:
        """后台预热 MCP 连接。"""
        from core.mcp import warmup
        warmup()

    # 后台线程预热 MCP 连接（阻塞至就绪或失败），避免首个 agent 轮次被慢建连卡住
    threading.Thread(target=_warmup, name="mcp-warmup", daemon=True).start()
    threading.Thread(
        target=auto_loop,
        args=(runtime,),
        name="auto-loop",
        daemon=True,
    ).start()
    _LOGGER.info("[Runtime] agent runtime started: mcp-warmup + auto-loop threads")
    return runtime


def make_agent_turn(runtime: AgentRuntime) -> Callable[[str], None]:
    """构造 UI 每轮用户消息的处理函数：与 cron 串行跑完整个 agent 回合（阻塞）。

    由 Textual UI 在后台线程调用；query 已由 UI 写入会话管理器，此处不使用。
    阻塞是契约：UI 的 _turn_worker 靠它判断忙碌态，并把逃逸异常上屏。
    runtime.interrupt() 可在回合中途取消（UI 的 Esc，权限确认优先，见 ui_textual）。

    Args:
        runtime: 目标 runtime。

    Returns:
        接收用户 query 的回合处理函数。
    """

    def agent_turn(_query: str) -> None:
        """跑一轮完整 agent 回合（阻塞）。

        Args:
            _query: 用户输入；已由 UI 写入会话，此处不使用。
        """
        try:
            runtime.run_turn()  # 阻塞至回合结束（TurnRunner 内部取锁串行）
        except AgentInterrupted:
            _LOGGER.info("[Turn] user turn interrupted")  # 用户中断，不是错误

    return agent_turn
