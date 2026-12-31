"""
Background tasks

# Slow tools return a placeholder tool_result immediately. Their real output is
# later injected as a <background-task-notification> message, so the main loop can
# keep moving.
"""
import asyncio
import json
import re
import threading
import time
from typing import Callable

from openai.types.chat import ChatCompletionMessageToolCallUnion

from core.context.truncate import truncate_tool_output
from core.runtime_context import ToolContext
from core.runtime_state import RUNTIME_STATE, WorkDrain
from core.shared.logger import get_logger, preview
from core.template import (BACKGROUND_CANCELLED_PROMPT, BACKGROUND_MESSAGE_TEMPLATE,
                           USER_INTERRUPT_PROMPT)
from core.tools import ToolPool, ToolResult

_LOGGER = get_logger(__name__)

_SUBAGENT_TOOL = "spawn_subagent"  # 子代理后台任务：自带 Subagents 条目，bg 记录只作结果回流通道


def threadsafe_cancel(task: asyncio.Future) -> Callable[[], None]:
    """指名取消句柄：任何线程可调，把 task.cancel() 转投到 task 所属 loop。

    loop 已关闭时 call_soon_threadsafe 抛 RuntimeError，由 RuntimeState.cancel_work 吞掉。

    Args:
        task: 要取消的异步任务。

    Returns:
        可跨线程调用的取消回调。
    """
    loop = task.get_loop()
    return lambda: loop.call_soon_threadsafe(task.cancel)


# 慢命令判定只看命令位置的词(每条 ; && | 分隔的命令的第一个词)，不看参数/路径/字符串里的词。
_CMD_SEP = re.compile(r"&&|\|\||[;&|\n]")
_WORD = re.compile(r"[A-Za-z0-9_./+@=-]+")
_WRAPPERS = {"sudo", "time", "env", "command", "nohup", "exec"}
_ALWAYS_SLOW = {"make", "pytest", "install", "build", "deploy", "compile"}
_SLOW_SUBCMDS = {  # 这些命令只有跟了慢子命令才算慢：npm test 慢，npm run lint 不慢
    "pip": {"install"}, "pip3": {"install"}, "uv": {"sync"},
    "npm": {"install", "ci", "test"}, "pnpm": {"install", "test"}, "yarn": {"install", "test"},
    "bun": {"install"}, "poetry": {"install", "build"}, "conda": {"install"},
    "cargo": {"build", "test", "run"}, "go": {"build", "test"},
    "docker": {"build"}, "docker-compose": {"build"},
    "gradle": {"build", "test"}, "mvn": {"install", "build", "test", "deploy"},
    "apt": {"install", "upgrade"}, "apt-get": {"install", "upgrade"}, "brew": {"install", "upgrade"},
}


def is_slow_operation(tool_name: str, tool_args: dict) -> bool:
    """粗判 terminal 命令会不会跑很久：只看命令词，宁可漏判也不误判。

    Args:
        tool_name: 工具名。
        tool_args: 工具参数。

    Returns:
        是否判定为慢操作。
    """
    if tool_name != "terminal":
        return False

    for segment in _CMD_SEP.split(tool_args.get("command") or ""):
        words = [w.lower() for w in _WORD.findall(segment)]
        while words and (words[0] in _WRAPPERS or "=" in words[0]):  # 跳过 sudo/time 前缀和 FOO=1 赋值
            words.pop(0)
        if not words:
            continue
        cmd = words[0].rsplit("/", 1)[-1].removesuffix(".sh")  # ./build.sh → build
        sub = words[1] if len(words) > 1 else ""
        if cmd in _ALWAYS_SLOW or sub in _SLOW_SUBCMDS.get(cmd, ()):
            return True
    return False


def should_run_background(tool_name: str, tool_args: dict) -> bool:
    """判断工具调用是否应转入后台执行。

    Args:
        tool_name: 工具名。
        tool_args: 工具参数。

    Returns:
        显式要求、慢操作或子代理调用时为 True。
    """
    if tool_name == _SUBAGENT_TOOL:
        # 子代理固定后台跑：主代理不等待结论，结果稍后经 background notification 注入
        return True
    # 只认真正的 JSON 布尔 true；字符串 "yes" / 数字 1 不算显式后台请求
    return tool_args.get("should_run_in_background") is True or is_slow_operation(tool_name, tool_args)


def _bg_interrupted(tctx: ToolContext | None) -> bool:
    """后台任务是否已收到中断信号。

    Args:
        tctx: 工具执行上下文（ToolContext：取消信号 / cwd / 视觉能力）。

    Returns:
        已中断时为 True。
    """
    return bool(tctx and tctx.interrupted)


def start_background_task(
    tool_call: ChatCompletionMessageToolCallUnion,
    pool: ToolPool,
    tctx: ToolContext | None = None,
) -> str:
    """把一次工具调用转入后台执行。

    Args:
        tool_call: 模型返回的工具调用。
        pool: 当前工具池。
        tctx: 工具执行上下文（ToolContext：取消信号 / cwd / 视觉能力）。

    Returns:
        后台任务 id。
    """
    bg_id = RUNTIME_STATE.allocate_background_id()
    started = time.monotonic()
    tool_args = json.loads(tool_call.function.arguments)
    tool_call_str = f"{tool_call.function.name}({', '.join(f'{k}={v}' for k, v in tool_args.items())})"
    tool_name = tool_call.function.name
    is_subagent = tool_name == _SUBAGENT_TOOL

    loop = asyncio.get_running_loop()

    RUNTIME_STATE.register_background(bg_id, tool_call_str, is_subagent=is_subagent)

    _LOGGER.info(f"[Background] {bg_id} start tool={tool_name} subagent={is_subagent} "
                 f"args_bytes={len(tool_call_str)} args={preview(tool_call_str)}")

    if pool.has_native_async(tool_name):
        # 原生异步工具直接挂在调用方的 loop 上（Agent step 就跑在 runtime loop 上），
        # 免掉一个只用来 fut.result() 空等的 worker 线程。
        task = loop.create_task(pool.execute(tool_name, tool_args, tctx))
        if not is_subagent:
            # 跨回合取消句柄：回合结束后仍可经 RuntimeState.cancel_work 指名停（ADR-0009）。
            # 子代理不挂 bg 句柄：右栏只在 Subagents 分区按停（sa id 句柄在 spawn_subagent 里挂），
            # 防止误点 Background Tasks 条目把子代理一起停了。
            RUNTIME_STATE.attach_cancel(bg_id, threadsafe_cancel(task))

        def done(t: asyncio.Task) -> None:
            """任务完成回调：把结果或取消状态写回运行状态。

            Args:
                t: 已完成的后台任务。
            """
            if t.cancelled():
                result = ToolResult.cancelled(USER_INTERRUPT_PROMPT if _bg_interrupted(tctx)
                                              else BACKGROUND_CANCELLED_PROMPT)
            else:
                error = t.exception()
                if error:
                    _LOGGER.error(f"[Background] {bg_id} failed: {type(error).__name__}: {error}",
                                  exc_info=error)
                result = ToolResult.error(f"{type(error).__name__}: {error}") if error else t.result()
            _LOGGER.info(f"[Background] {bg_id} done ok={not result.is_error and not result.is_cancelled} "
                         f"in {time.monotonic() - started:.1f}s")
            RUNTIME_STATE.complete_background(bg_id, result)

        task.add_done_callback(done)
        if tctx and tctx.agent_run:
            tctx.agent_run.track(task)  # Esc 时 ctx.cancel() 直接 task.cancel()
        return bg_id

    def worker() -> None:
        """同步工具的后台线程入口。"""
        try:
            if _bg_interrupted(tctx):
                result = ToolResult.cancelled(USER_INTERRUPT_PROMPT)
            else:
                result = pool.execute_sync(tool_name, tool_args, tctx)
        except BaseException as e:
            _LOGGER.error(f"[Background] {bg_id} worker failed: {type(e).__name__}: {e}", exc_info=e)
            result = (ToolResult.cancelled(USER_INTERRUPT_PROMPT) if _bg_interrupted(tctx)
                      else ToolResult.error(f"{type(e).__name__}: {e}"))
        _LOGGER.info(f"[Background] {bg_id} done ok={not result.is_error and not result.is_cancelled} "
                     f"in {time.monotonic() - started:.1f}s")
        RUNTIME_STATE.complete_background(bg_id, result)

    threading.Thread(target=worker, daemon=True).start()
    return bg_id


def _notification_text(item_id: str, tool_call: str, result: ToolResult) -> str:
    """把一条后台结果格式化为通知文本（status 由结果类型推出，正文截断）。

    Args:
        item_id: 后台任务 id。
        tool_call: 发起该任务的工具调用描述。
        result: 任务结果。

    Returns:
        `<background-task-notification>` 通知文本。
    """
    if result.is_error:
        status = "error"
    elif result.is_cancelled:
        status = "cancelled"
    else:
        status = "completed"
    content, _ = truncate_tool_output(result.content)
    if status in ("error", "cancelled"):
        _LOGGER.warning(f"[Background] {item_id} notification status={status} "
                        f"preview={preview(content)}")
    return BACKGROUND_MESSAGE_TEMPLATE.format(
        task_id=item_id,
        status=status,
        tool=tool_call,
        result=content,
    )


def collect_background_results() -> list[str]:
    """取出已完成的后台任务并格式化为通知消息。

    Returns:
        注入会话的通知文本列表。
    """
    done = RUNTIME_STATE.pop_completed_backgrounds()
    if done:
        _LOGGER.debug(f"[Background] collected {[item.id for item in done]}")
    return [_notification_text(item.id, item.tool_call, item.result) for item in done]


def drain_notifications(drain: WorkDrain) -> list[str]:
    """会话切换清场取走的后台工作 → 写入旧会话的通知文本列表。

    已完成未消费的结果按各自真实状态；仍在运行、尚未产生结果的条目记为 cancelled
    （正文为 BACKGROUND_CANCELLED_PROMPT）。

    Args:
        drain: RuntimeState.drain_work() 取走的运行时工作。

    Returns:
        通知文本列表（写入旧会话的注入消息正文）。
    """
    if drain.running or drain.completed:
        _LOGGER.info(f"[Background] drained for session switch: running={len(drain.running)} "
                     f"completed={len(drain.completed)}")
    notes = [_notification_text(item.id, item.tool_call, item.result) for item in drain.completed]
    notes.extend(
        _notification_text(entry.id, entry.tool_call,
                           ToolResult.cancelled(BACKGROUND_CANCELLED_PROMPT))
        for entry in drain.running)
    return notes
