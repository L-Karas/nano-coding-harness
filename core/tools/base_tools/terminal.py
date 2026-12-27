import asyncio

from pydantic import Field

from core.config import WORKDIR
from core.runtime_context import ToolContext
from core.shared.logger import get_logger, preview
from core.tools.shell import (
    build_command_invocation,
    collect_process_output,
    kill_process_tree,
    start_process,
)
from core.tools.tool_base import BaseTool
from core.tools.utils import _to_text

_LOGGER = get_logger(__name__)

# 单次命令超时上限（秒）：24 小时。模型可传 timeout 显式限定，默认不限时。
MAX_TIMEOUT_SECONDS = 86_400

DESCRIPTION = (
    "Run a shell command and return its combined stdout/stderr. "
    "Use it for terminal operations (git, builds, tests, scripts); do NOT use it for file work — "
    "`read_file` to read, `write_file` to create, `edit_file` to edit, `glob` to find files, "
    "`grep` to search contents. "
    "Each call runs in a **fresh shell** in the working directory: `cd`/env changes do not persist, so chain "
    "steps in one command (`cd sub && pytest`). stdin is not connected, so interactive commands "
    "(editors, prompts, `git commit` without `-m`) will not work — pass non-interactive flags. "
    "Commands that never exit block the turn until cancelled; pass `timeout` (seconds) to bound a command "
    "(on expiry the command is stopped and the output produced so far is returned), or set "
    "`should_run_in_background` for long-running processes."
)


def _normalize_returncode(returncode: int) -> int:
    """把负返回码（POSIX 上 -N 表示被信号 N 终止）换算为 shell 惯例的 128+N。

    Args:
        returncode: 子进程返回码。

    Returns:
        非负的退出码。
    """
    return 128 - returncode if returncode < 0 else returncode


def _status_detail(status: str, output: str) -> str:
    """状态行 + 已产生的输出；无输出时只有状态行。

    Args:
        status: 状态行，如 "exit code 1" 或 "Command timed out after 0.5 seconds"。
        output: 合并后的输出。

    Returns:
        错误详情文本。
    """
    return f"{status}\n{output}" if output else status


def _exit_code_error(returncode: int, output: str) -> str | None:
    """非零退出码对应的错误详情；退出码为 0 时返回 None。

    Args:
        returncode: 子进程退出码。
        output: 合并后的输出。

    Returns:
        "exit code N"（有输出时另起一行附上输出）；退出码为 0 时为 None。
    """
    exit_code = _normalize_returncode(returncode)
    if exit_code == 0:
        return None
    return _status_detail(f"exit code {exit_code}", output)


def _timeout_error(timeout: float, output: str) -> str:
    """超时错误详情：状态行在前（截断保留开头），其后附已产生的输出。

    Args:
        timeout: 超时秒数。
        output: 超时前已产生的合并输出。

    Returns:
        错误详情文本。
    """
    return _status_detail(f"Command timed out after {timeout:g} seconds", output)


class Terminal(BaseTool):
    __doc__ = DESCRIPTION
    command: str = Field(description="The shell command to execute.")
    timeout: float | None = Field(
        default=None, gt=0, le=MAX_TIMEOUT_SECONDS,
        description="Timeout in seconds for the command (optional, no default timeout). On expiry the command is "
                    "stopped and the output produced so far is returned.")
    should_run_in_background: bool = Field(default=False,
                                           description="Run the command without blocking the turn: returns a "
                                                       "`[Background task]` placeholder immediately, and the "
                                                       "real output arrives later as a "
                                                       "`<background-task-notification>`. Use for long-running "
                                                       "processes (dev server, watch mode, slow build/test) whose "
                                                       "output is not needed for the next step; leave false when the "
                                                       "next step depends on the output.")
    agent_type: set = {"main", "sub-agent"}

    async def arun(self, tctx: ToolContext | None = None) -> str:
        """异步执行 shell 命令并返回合并输出；超时或取消时终止进程树。

        Args:
            tctx: 运行时上下文；提供工作目录与取消检查。

        Returns:
            合并 stdout/stderr 的文本；无输出时返回 "(Tool no output)"。

        Raises:
            RuntimeError: 退出码非零或超时；消息含退出码 / 超时状态与已产生的输出。
        """
        process = await start_process(build_command_invocation(self.command),
                                      cwd=tctx.cwd if tctx and tctx.cwd else WORKDIR)
        try:
            result = await collect_process_output(process, timeout=self.timeout)
            output = (_to_text(result.stdout) + _to_text(result.stderr)).strip()
            if result.timed_out:
                await kill_process_tree(process)
                _LOGGER.warning(f"[Terminal] timeout after {self.timeout:g}s: {preview(self.command)}")
                raise RuntimeError(_timeout_error(self.timeout, output))
            if tctx:
                tctx.raise_if_cancelled()
            returncode = process.returncode
            if returncode is None:  # 未超时时 collect_process_output 只在 shell 退出后返回
                raise RuntimeError("exit code unavailable: shell has not exited")
            detail = _exit_code_error(returncode, output)
            if detail:
                _LOGGER.warning(f"[Terminal] command failed rc={returncode}: "
                                f"{preview(self.command)}")
                raise RuntimeError(detail)
            return output or "(Tool no output)"
        except asyncio.CancelledError:
            _LOGGER.info(f"[Terminal] cancelled, terminating process tree: {preview(self.command)}")
            await kill_process_tree(process)
            raise
        finally:
            if process.returncode is None:
                await kill_process_tree(process)
