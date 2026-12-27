"""终端命令的 shell 探测与启动：git-bash > wsl-bash > pwsh7 > windows powershell。

terminal 工具、web_extract 的 defuddle 抓取与 build_guidelines 提示共用，保证「提示用哪个 shell」
与「实际用哪个 shell」一致。
"""
import asyncio
import contextlib
import os
import re
import shlex
import shutil
import signal
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Literal, NamedTuple

from core.shared.logger import get_logger, preview

_LOGGER = get_logger(__name__)

_WSL_BASH_RE = re.compile(r"^[a-z]:\\windows\\(?:system32|sysnative)\\bash\.exe$", re.IGNORECASE)
_PS_UTF8_PREFIX = "try { [Console]::OutputEncoding=[System.Text.Encoding]::UTF8 } catch {}\n"

# shell 退出后仍允许残留输出到达的空闲时长：后台进程继承管道时不能无限等 EOF
OUTPUT_IDLE_GRACE_SECONDS = 0.3
# 终止进程树后等待 shell 退出的上限
EXIT_WAIT_SECONDS = 5.0
# taskkill 自身的执行上限
TASKKILL_TIMEOUT_SECONDS = 5.0


def _is_wsl_bash(path: str) -> bool:
    """System32/Sysnative 下的 bash.exe 是 WSL 启动器：命令实际跑在 Linux 环境里。

    Args:
        path: bash 可执行文件路径。

    Returns:
        是否为 WSL 启动器。
    """
    return bool(_WSL_BASH_RE.match(path.replace("/", "\\")))


ShellKind = Literal["bash", "pwsh", "powershell"]


def shell_kind(shell: str | None) -> ShellKind | None:
    """shell 类别：bash / pwsh / powershell；未知或 None 返回 None，调用方回退系统默认。

    Args:
        shell: shell 可执行文件路径。

    Returns:
        shell 类别；无法识别时返回 None。
    """
    if not shell:
        return None
    name = Path(shell).stem.lower()
    if name.startswith("bash"):
        return "bash"
    if name == "pwsh":
        return "pwsh"
    if name.startswith("powershell"):
        return "powershell"
    return None


@cache
def find_shell() -> str | None:
    """返回优先 shell 的可执行文件路径；None 表示无优先 shell，由 subprocess 走系统默认（cmd / sh）。

    结果进程内缓存：shell 探测是运行期不变量，terminal 与 build_guidelines 共享同一次探测结果。

    Returns:
        优先 shell 路径；无优先 shell 时返回 None。
    """
    bash = shutil.which("bash")
    # PATH 上的非 WSL bash（Git/MSYS2/Cygwin）与 Windows 工具链同环境，最优先
    if bash and not _is_wsl_bash(bash):
        _LOGGER.info(f"[Shell] resolved: {bash} (kind={shell_kind(bash)})")
        return bash

    # bash 不在 PATH 时，按 git 安装位找 git 自带的 msys bash（优先于 WSL：环境一致）
    if git := shutil.which("git"):
        git_bash = Path(git).resolve().parent.parent / "bin" / "bash.exe"
        if git_bash.exists():
            _LOGGER.info(f"[Shell] resolved: {git_bash} (kind={shell_kind(str(git_bash))})")
            return str(git_bash)

    # 兜底顺序：WSL 启动器（也是 bash，只是命令跑在 Linux 侧）> pwsh7 > Windows PowerShell
    resolved = bash or shutil.which("pwsh") or shutil.which("powershell")
    if bash:
        _LOGGER.warning(f"[Shell] only WSL bash found, commands run inside Linux env: {bash}")
    _LOGGER.info(f"[Shell] resolved: {resolved or 'system default'} (kind={shell_kind(resolved)})")
    return resolved


@dataclass
class ShellInvocation:
    """已解析的启动方式；use_shell=True 时 argv 为单元素命令串，交给系统默认 shell 解释。"""
    use_shell: bool
    argv: list[str]
    stdin_script: str | None


def build_command_invocation(command: str) -> ShellInvocation:
    """按 find_shell() 的优先 shell 显式调用；无优先 shell 时交给系统默认（Windows cmd / POSIX sh）。

    Args:
        command: 要执行的命令原文。

    Returns:
        已解析的启动方式。
    """
    return _command_invocation(command, find_shell())


def _command_invocation(command: str, shell: str | None) -> ShellInvocation:
    """按指定 shell 构造命令启动方式。

    Args:
        command: 要执行的命令原文。
        shell: shell 可执行文件路径；None 表示系统默认。

    Returns:
        已解析的启动方式。
    """
    kind = shell_kind(shell)
    if kind == "bash":
        # WSL 启动器对 `-c` 的参数转发有历史坑，改用 `-s` 从 stdin 传脚本
        if _is_wsl_bash(shell):
            return ShellInvocation(False, [shell, "-s"], command + "\n")
        return ShellInvocation(False, [shell, "-c", command], None)
    if kind in ("pwsh", "powershell"):
        # 前置 UTF-8 输出编码，避免默认代码页把中文/特殊字符输出成乱码
        return ShellInvocation(False, [shell, "-NoProfile", "-Command", _PS_UTF8_PREFIX + command], None)
    return ShellInvocation(True, [command], None)


def _quote_argument(argument: str, shell: str | None) -> str:
    """按目标 shell 的语法引用单个参数：bash/sh 走 shlex.quote（无特殊字符时原样返回），
    PowerShell 单引号内双写。

    Args:
        argument: 原始参数。
        shell: shell 可执行文件路径。

    Returns:
        引用后的参数字符串。
    """
    if shell_kind(shell) in ("pwsh", "powershell"):
        return "'" + argument.replace("'", "''") + "'"
    return shlex.quote(argument)


def build_argv_invocation(argv: Sequence[str], executable_path: str | None = None) -> ShellInvocation:
    """argv 交给优先 shell 执行：逐参数按方言引用，URL 里的 shell 元字符无法注入/截断。

    无优先 shell 时不经 cmd 拼接（cmd 缺少可靠的单参数引用方案），保持 argv 分离直接启动；
    Windows 下 CreateProcess 需要完整路径，executable_path 用于替换 argv[0]。

    Args:
        argv: 参数列表。
        executable_path: 用于替换 argv[0] 的可执行文件路径；仅在无优先 shell
            （走系统默认启动）时生效。

    Returns:
        已解析的启动方式。
    """
    shell = find_shell()
    if shell is None:
        argv = list(argv)
        if executable_path:
            argv[0] = executable_path
        return ShellInvocation(False, argv, None)
    command = " ".join(_quote_argument(argument, shell) for argument in argv)
    if shell_kind(shell) in ("pwsh", "powershell"):
        # PowerShell 中带引号的命令字符串需要 `&` 调用符才会执行
        command = "& " + command
    return _command_invocation(command, shell)


def hidden_console_kwargs() -> dict[str, int]:
    """Windows 下让子进程在独立隐藏控制台启动，防止其 SetConsoleTitle 覆盖 TUI 的 OSC 2 标题。

    npm / npx / node / cmd 等启动时会把控制台标题改成 "npm" / "cmd.exe"（web_extract 经 npx 触发，
    terminal 工具同理），与 _set_terminal_title 写的标题抢同一个窗口；CREATE_NO_WINDOW 让子进程
    持有自己的隐藏控制台，标题互不干扰。stdin / stdout / stderr 已全部重定向，不需要共享父控制台；
    mcp SDK 的 stdio 传输同样以 CREATE_NO_WINDOW 启动 server。

    Returns:
        subprocess 的额外启动参数；非 Windows 返回空 dict。
    """
    if os.name != "nt":
        return {}
    return {"creationflags": subprocess.CREATE_NO_WINDOW}


def _process_group_kwargs() -> dict[str, bool]:
    """POSIX 下让子进程独占一个会话（进程组），终止时可按进程组整组发信号。

    经 start_process 启动的子进程（terminal 与 web_extract）都适用；Windows 无此参数，
    进程树终止走 taskkill /T。

    Returns:
        subprocess 的额外启动参数；Windows 返回空 dict。
    """
    if os.name == "nt":
        return {}
    return {"start_new_session": True}


async def start_process(invocation: ShellInvocation, cwd: str | Path | None = None) -> asyncio.subprocess.Process:
    """按 ShellInvocation 启动进程，WSL 的脚本经 stdin 传入。

    Args:
        invocation: 已解析的启动方式。
        cwd: 子进程工作目录。

    Returns:
        已启动的异步子进程。
    """
    # stdin=DEVNULL：子进程不得继承终端 stdin，否则交互命令会提示并抢读控制台，
    # 把鼠标转义序列回显到输入栏、吞掉 Esc（Textual 收不到按键）；WSL bash 用 stdin 传脚本。
    kwargs = dict(
        stdin=asyncio.subprocess.PIPE if invocation.stdin_script is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=cwd,
        **hidden_console_kwargs(),
        **_process_group_kwargs(),
    )
    try:
        if invocation.use_shell:
            process = await asyncio.create_subprocess_shell(invocation.argv[0], **kwargs)
        else:
            process = await asyncio.create_subprocess_exec(*invocation.argv, **kwargs)
    except OSError as e:  # 只记日志，异常原样上抛（可执行文件被删 / 无权限 / argv 过长）
        _LOGGER.error(f"[Shell] spawn failed: {preview(invocation.argv)}: {e}")
        raise
    if invocation.stdin_script is not None:
        process.stdin.write(invocation.stdin_script.encode("utf-8"))
        await process.stdin.drain()
        process.stdin.close()
    return process


async def _taskkill(pid: int) -> None:
    """Windows：用 taskkill /T 终止进程树（TerminateProcess 不会波及后代进程）。

    Args:
        pid: 子进程 pid。
    """
    taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
    try:
        killer = await asyncio.create_subprocess_exec(
            str(taskkill), "/F", "/T", "/PID", str(pid),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            **hidden_console_kwargs(),
        )
    except OSError as e:
        _LOGGER.warning(f"[Shell] taskkill spawn failed: {e}")
        return
    try:
        await asyncio.wait_for(killer.wait(), timeout=TASKKILL_TIMEOUT_SECONDS)
    except TimeoutError:
        _LOGGER.warning(f"[Shell] taskkill timed out for pid={pid}")
        killer.kill()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(killer.wait(), timeout=1)


def _kill_fallback(process: asyncio.subprocess.Process) -> None:
    """单进程兜底终止：仅在 shell 尚未退出时发信号。

    Args:
        process: 已启动的子进程。
    """
    if process.returncode is None:
        process.kill()


def _kill_process_group(process: asyncio.subprocess.Process) -> None:
    """POSIX：按进程组 SIGKILL（start_process 用 start_new_session 让子进程独占进程组）。

    shell 退出后进程组仍可能活着（后台子进程持有管道），因此不因 returncode 已设而跳过。

    Args:
        process: 已启动的子进程。
    """
    try:
        pgid = os.getpgid(process.pid)
    except ProcessLookupError:
        pgid = process.pid  # 进程已回收：start_new_session 下 pgid 等于 pid
    except OSError as e:
        _LOGGER.warning(f"[Shell] getpgid failed: {e}")
        _kill_fallback(process)
        return
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        pass  # 进程组已空
    except OSError as e:
        _LOGGER.warning(f"[Shell] killpg failed: {e}; falling back to process.kill()")
        _kill_fallback(process)


async def _wait_exit(process: asyncio.subprocess.Process) -> None:
    """等待 shell 退出，最长 EXIT_WAIT_SECONDS 秒；超时只记日志。

    Args:
        process: 已启动的子进程。
    """
    if process.returncode is not None:
        return
    try:
        await asyncio.wait_for(process.wait(), timeout=EXIT_WAIT_SECONDS)
    except TimeoutError:
        _LOGGER.warning(f"[Shell] process did not exit within {EXIT_WAIT_SECONDS:g}s after termination")


async def kill_process_tree(process: asyncio.subprocess.Process) -> None:
    """终止子进程及其全部后代进程并等待 shell 退出；失败只记日志，不抛异常。

    只终止 shell 本身会留下它启动的子进程（npm / pytest 的孙进程），所以 Windows 走
    taskkill /T，POSIX 按进程组 SIGKILL。Windows 上 shell 退出后父链断裂、taskkill /T
    找不到后代，此时跳过；POSIX 上进程组仍可能存在，不因 returncode 已设而跳过。

    Args:
        process: 已启动的子进程。
    """
    if os.name == "nt":
        if process.returncode is None:
            await _taskkill(process.pid)
    else:
        _kill_process_group(process)
    await _wait_exit(process)


class ProcessOutput(NamedTuple):
    """collect_process_output 的结果。"""

    stdout: bytes
    stderr: bytes
    timed_out: bool


def _close_pipe_transport(process: asyncio.subprocess.Process) -> None:
    """shell 已退出时显式关闭管道 transport。

    后台进程仍持有管道时 EOF 永不到达，未关闭的 transport 会在 Windows proactor 的
    GC 阶段报 unclosed transport；BaseSubprocessTransport.close() 在 returncode 已设时
    只关闭管道，不杀进程。

    Args:
        process: 已启动的子进程。
    """
    transport = getattr(process, "_transport", None)
    if transport is not None:
        transport.close()


async def collect_process_output(
    process: asyncio.subprocess.Process,
    *,
    timeout: float | None = None,
    idle_grace: float = OUTPUT_IDLE_GRACE_SECONDS,
) -> ProcessOutput:
    """读取子进程的 stdout/stderr，返回 ProcessOutput(stdout, stderr, timed_out)。

    与 Process.communicate() 的两点区别：
    - timeout 到期立即返回已收集的输出（是否终止进程由调用方决定）；
    - shell 退出后不再等管道 EOF：输出空闲 idle_grace 秒即结束读取，避免后台进程
      继承管道时读取永久挂起。

    两个读取任务把数据直接写入缓冲区（不经主循环搬运），主循环只被「有新数据 / shell 退出」
    唤醒并判定是否到期。

    Args:
        process: 已启动的子进程。
        timeout: 总时限（秒）；None 表示不限时。
        idle_grace: shell 退出后允许残留输出到达的空闲时间（秒）。

    Returns:
        ProcessOutput：stdout 字节、stderr 字节、是否超时。
    """
    loop = asyncio.get_running_loop()
    stdout = bytearray()
    stderr = bytearray()
    wakeup = asyncio.Event()
    last_activity = loop.time()

    async def read_stream(stream: asyncio.StreamReader, sink: bytearray) -> None:
        """读取一个流直到 EOF，数据直接写入 sink；到达数据或 EOF 时唤醒主循环。

        Args:
            stream: 待读取的流。
            sink: 目标缓冲区。
        """
        nonlocal last_activity
        while True:
            chunk = await stream.read(65536)
            if not chunk:
                break
            sink.extend(chunk)
            last_activity = loop.time()
            wakeup.set()
        wakeup.set()  # EOF 也要唤醒主循环：据此判定 all(reader.done())

    def on_exit(_task: asyncio.Task) -> None:
        """shell 退出：空闲宽限从退出时刻起算，并唤醒主循环。

        Args:
            _task: 已完成的 wait 任务。
        """
        nonlocal last_activity
        last_activity = loop.time()
        wakeup.set()

    readers = [asyncio.create_task(read_stream(process.stdout, stdout)),
               asyncio.create_task(read_stream(process.stderr, stderr))]
    exit_task = asyncio.create_task(process.wait())
    exit_task.add_done_callback(on_exit)

    deadline = loop.time() + timeout if timeout is not None else None
    timed_out = False
    try:
        while True:
            if exit_task.done() and all(reader.done() for reader in readers):
                break
            now = loop.time()
            if deadline is not None and now >= deadline:
                timed_out = True
                break
            if exit_task.done() and now - last_activity >= idle_grace:
                break  # shell 已退出：不再等仍被后台进程持有的管道
            wake_at = deadline
            if exit_task.done():
                idle_deadline = last_activity + idle_grace
                wake_at = idle_deadline if wake_at is None else min(wake_at, idle_deadline)
            wait_limit = wake_at - now if wake_at is not None else None
            wakeup.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(wakeup.wait(), timeout=wait_limit)
    finally:
        for reader in readers:
            reader.cancel()
        await asyncio.gather(*readers, return_exceptions=True)
        if not exit_task.done():
            exit_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await exit_task
        if process.returncode is not None:
            _close_pipe_transport(process)
    return ProcessOutput(bytes(stdout), bytes(stderr), timed_out)
