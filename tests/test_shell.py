"""core/tools/shell.py 的 shell 优先级探测、命令拼装与启动。"""
import asyncio
import os
import subprocess
from pathlib import Path

import pytest

from core.runtime_context import ToolContext
from core.tools import shell

_WSL_BASH = "C:\\Windows\\System32\\bash.exe"
_GIT_BASH = str(Path("Git") / "bin" / "bash.exe")
_PWSH = str(Path("PowerShell") / "7" / "pwsh.exe")


@pytest.fixture(autouse=True)
def _clear_shell_cache():
    """find_shell 被 @cache 记忆，monkeypatch 的 which 需要每次从零探测。"""
    shell.find_shell.cache_clear()


def test_is_wsl_bash_recognizes_launcher_paths():
    assert shell._is_wsl_bash(_WSL_BASH)
    assert shell._is_wsl_bash("C:/Windows/Sysnative/bash.exe")
    assert not shell._is_wsl_bash(_GIT_BASH)
    assert not shell._is_wsl_bash("/bin/bash")


def test_find_shell_falls_back_to_wsl_launcher(monkeypatch):
    monkeypatch.setattr(shell.shutil, "which", lambda name: _WSL_BASH if name == "bash" else None)
    assert shell.find_shell() == _WSL_BASH


def test_find_shell_uses_git_bash_beside_git(monkeypatch, tmp_path):
    git_bash = tmp_path / "Git" / "bin" / "bash.exe"
    git_bash.parent.mkdir(parents=True)
    git_bash.touch()
    git = tmp_path / "Git" / "cmd" / "git.exe"
    monkeypatch.setattr(shell.shutil, "which", lambda name: str(git) if name == "git" else None)
    assert shell.find_shell() == str(git_bash)


def test_find_shell_prefers_pwsh_over_powershell(monkeypatch):
    tools = {"pwsh": _PWSH, "powershell": str(Path("powershell.exe"))}
    monkeypatch.setattr(shell.shutil, "which", lambda name: tools.get(name))
    assert shell.find_shell() == _PWSH


def test_find_shell_probes_once(monkeypatch):
    calls = []
    monkeypatch.setattr(shell.shutil, "which", lambda name: calls.append(name) or None)
    shell.find_shell()
    probed = len(calls)
    shell.find_shell()
    assert len(calls) == probed


def test_shell_kind_classifies_executables():
    assert shell.shell_kind(_GIT_BASH) == "bash"
    assert shell.shell_kind(_WSL_BASH) == "bash"
    assert shell.shell_kind(_PWSH) == "pwsh"
    assert shell.shell_kind("C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe") == "powershell"
    assert shell.shell_kind(None) is None
    assert shell.shell_kind("C:/tools/cmd.exe") is None


def test_build_command_invocation_bash(monkeypatch):
    monkeypatch.setattr(shell, "find_shell", lambda: _GIT_BASH)
    assert shell.build_command_invocation("ls") == shell.ShellInvocation(False, [_GIT_BASH, "-c", "ls"], None)


def test_build_command_invocation_wsl_bash_pipes_script_via_stdin(monkeypatch):
    monkeypatch.setattr(shell, "find_shell", lambda: _WSL_BASH)
    assert shell.build_command_invocation("ls") == shell.ShellInvocation(False, [_WSL_BASH, "-s"], "ls\n")


def test_build_command_invocation_pwsh_sets_utf8_output(monkeypatch):
    monkeypatch.setattr(shell, "find_shell", lambda: _PWSH)
    assert shell.build_command_invocation("dir") == shell.ShellInvocation(
        False, [_PWSH, "-NoProfile", "-Command", shell._PS_UTF8_PREFIX + "dir"], None)


def test_build_command_invocation_falls_back_to_system_shell(monkeypatch):
    monkeypatch.setattr(shell, "find_shell", lambda: None)
    assert shell.build_command_invocation("dir") == shell.ShellInvocation(True, ["dir"], None)


def test_quote_argument_escapes_posix_shell_metacharacters():
    assert shell._quote_argument("plain", _GIT_BASH) == "plain"
    assert shell._quote_argument("a b&c;$(x)", _GIT_BASH) == "'a b&c;$(x)'"
    assert shell._quote_argument("it's", _GIT_BASH) == "'it'\"'\"'s'"


def test_quote_argument_escapes_powershell_metacharacters():
    assert shell._quote_argument("plain", _PWSH) == "'plain'"
    assert shell._quote_argument("a b&c;$(x)", _PWSH) == "'a b&c;$(x)'"
    assert shell._quote_argument("it's", _PWSH) == "'it''s'"


def test_build_argv_invocation_quotes_each_arg_for_bash(monkeypatch):
    monkeypatch.setattr(shell, "find_shell", lambda: _GIT_BASH)
    url = "https://x/?a=1&b=it's"
    assert shell.build_argv_invocation(["npx", "defuddle", "parse", url, "--md"]) == shell.ShellInvocation(
        False, [_GIT_BASH, "-c", "npx defuddle parse 'https://x/?a=1&b=it'\"'\"'s' --md"], None)


def test_build_argv_invocation_quotes_each_arg_for_powershell(monkeypatch):
    monkeypatch.setattr(shell, "find_shell", lambda: _PWSH)
    url = "https://x/?a=1&b=it's"
    assert shell.build_argv_invocation(["npx", "defuddle", "parse", url, "--md"]) == shell.ShellInvocation(
        False, [_PWSH, "-NoProfile", "-Command",
                shell._PS_UTF8_PREFIX + "& 'npx' 'defuddle' 'parse' 'https://x/?a=1&b=it''s' '--md'"], None)


def test_build_argv_invocation_without_preferred_shell_keeps_argv_separated(monkeypatch):
    monkeypatch.setattr(shell, "find_shell", lambda: None)
    assert shell.build_argv_invocation(["npx", "defuddle", "parse", "https://x/?a=1&b=2", "--md"],
                                       executable_path="E:/nodejs/npx.CMD") == shell.ShellInvocation(
        False, ["E:/nodejs/npx.CMD", "defuddle", "parse", "https://x/?a=1&b=2", "--md"], None)


class _FakeWriteStream:
    def __init__(self):
        self.data = b""
        self.closed = False

    def write(self, data):
        self.data += data

    async def drain(self):
        pass

    def close(self):
        self.closed = True


class _FakeProcess:
    def __init__(self):
        self.stdin = _FakeWriteStream()
        self.returncode = 0


def test_start_process_execs_shell_and_feeds_stdin_script(monkeypatch):
    captured = {}
    process = _FakeProcess()

    async def fake_exec(*argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return process

    monkeypatch.setattr(shell.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(shell, "find_shell", lambda: _WSL_BASH)
    result = asyncio.run(shell.start_process(shell.build_command_invocation("echo hi"), cwd="/tmp"))

    assert result is process
    assert captured["argv"] == (_WSL_BASH, "-s")
    assert captured["kwargs"]["stdin"] == asyncio.subprocess.PIPE
    assert captured["kwargs"]["cwd"] == "/tmp"
    assert process.stdin.data == b"echo hi\n"
    assert process.stdin.closed is True


def test_start_process_uses_system_shell_without_stdin_script(monkeypatch):
    captured = {}
    process = _FakeProcess()

    async def fake_shell(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return process

    monkeypatch.setattr(shell.asyncio, "create_subprocess_shell", fake_shell)
    monkeypatch.setattr(shell, "find_shell", lambda: None)
    result = asyncio.run(shell.start_process(shell.build_command_invocation("dir")))

    assert result is process
    assert captured["command"] == "dir"
    assert captured["kwargs"]["stdin"] == asyncio.subprocess.DEVNULL
    assert process.stdin.data == b""


class _FakeStream:
    """StreamReader 替身：一次返回全部数据，随后 EOF。"""

    def __init__(self, data: bytes = b""):
        self._data = data

    async def read(self, _size: int) -> bytes:
        data, self._data = self._data, b""
        return data


class _BlockedStream:
    """先返回给定数据、之后永不 EOF 的输出流（模拟后台进程仍持有管道）。"""

    def __init__(self, data: bytes = b""):
        self._data = data

    async def read(self, _size: int) -> bytes:
        if self._data:
            data, self._data = self._data, b""
            return data
        await asyncio.Event().wait()


class _TrickleStream:
    """按固定间隔分批返回数据、用尽后永不 EOF 的输出流（模拟仍在写的后台进程）。"""

    def __init__(self, chunks: list[bytes], interval: float):
        self._chunks = chunks
        self._interval = interval

    async def read(self, _size: int) -> bytes:
        await asyncio.sleep(self._interval)
        if self._chunks:
            return self._chunks.pop(0)
        await asyncio.Event().wait()


class _ExitedProcess:
    """已退出子进程替身：输出立即可读，wait() 返回给定退出码。"""

    def __init__(self, stdout: bytes = b"", stderr: bytes = b"", returncode: int = 0, pid: int = 999_999):
        self.stdout = _FakeStream(stdout)
        self.stderr = _FakeStream(stderr)
        self.returncode = returncode
        self.pid = pid

    async def wait(self) -> int:
        return self.returncode


class _BlockedProcess:
    """未退出子进程替身：wait() 需外部置位 exited，输出流永不 EOF。"""

    def __init__(self, stdout: bytes = b"", stderr: bytes = b"", pid: int = 999_999):
        self.stdout = _BlockedStream(stdout)
        self.stderr = _BlockedStream(stderr)
        self.returncode: int | None = None
        self.pid = pid
        self.exited = asyncio.Event()

    async def wait(self) -> int:
        await self.exited.wait()
        return self.returncode if self.returncode is not None else 0


class _OrphanPipeProcess:
    """shell 已退出（退出码 0）但输出管道仍被后台进程持有（永不 EOF）。"""

    returncode = 0
    pid = 999_999

    def __init__(self, stdout: bytes = b""):
        self.stdout = _BlockedStream(stdout)
        self.stderr = _BlockedStream()

    async def wait(self) -> int:
        return 0


def _stub_start(monkeypatch, process) -> None:
    """替换 terminal.start_process：返回固定子进程替身。"""
    import core.tools.base_tools.terminal as terminal

    async def fake_start_process(invocation, cwd=None):
        return process

    monkeypatch.setattr(terminal, "start_process", fake_start_process)


def _stub_kill(monkeypatch, killed: list) -> None:
    """替换 terminal.kill_process_tree：记录调用并让替身进程退出。"""
    import core.tools.base_tools.terminal as terminal

    async def fake_kill(process):
        killed.append(process)
        process.returncode = -9
        process.exited.set()

    monkeypatch.setattr(terminal, "kill_process_tree", fake_kill)


def test_run_terminal_async_uses_shared_shell_invocation(monkeypatch):
    import core.tools.base_tools.terminal as terminal

    captured = {}

    async def fake_start_process(invocation, cwd=None):
        captured["invocation"] = invocation
        return _ExitedProcess(stdout=b"ok")

    monkeypatch.setattr(shell, "find_shell", lambda: _GIT_BASH)
    monkeypatch.setattr(terminal, "start_process", fake_start_process)

    assert asyncio.run(terminal.Terminal(command="echo ok").arun()) == "ok"
    assert captured["invocation"] == shell.build_command_invocation("echo ok")


def test_run_terminal_async_returns_full_output(monkeypatch):
    """工具不截断输出：超限结果由 step 收尾段统一截断落盘（prepare_messages 只兜底旧历史）。"""
    import core.tools.base_tools.terminal as terminal

    _stub_start(monkeypatch, _ExitedProcess(stdout=b"x" * 60_000))
    assert asyncio.run(terminal.Terminal(command="echo big").arun()) == "x" * 60_000


def test_run_terminal_async_nonzero_exit_raises_with_output(monkeypatch):
    """非零退出码必须抛异常（ADR-0001）：ToolPool 才能标记 is_error，TUI 才会渲染 error 卡。"""
    import core.tools.base_tools.terminal as terminal

    _stub_start(monkeypatch, _ExitedProcess(stdout=b"out\n", stderr=b"err", returncode=7))
    with pytest.raises(RuntimeError) as excinfo:
        asyncio.run(terminal.Terminal(command="false").arun())
    assert str(excinfo.value) == "exit code 7\nout\nerr"


def test_terminal_signal_exit_code_uses_shell_convention(monkeypatch):
    """POSIX 上被信号终止的负返回码换算成 128+N（-9 → 137），避免模型误读负退出码。"""
    import core.tools.base_tools.terminal as terminal

    _stub_start(monkeypatch, _ExitedProcess(stderr=b"killed", returncode=-9))
    with pytest.raises(RuntimeError) as excinfo:
        asyncio.run(terminal.Terminal(command="sleep 100").arun())
    assert str(excinfo.value) == "exit code 137\nkilled"


def test_terminal_returns_after_shell_exit_despite_open_pipe(monkeypatch):
    """shell 已退出但管道仍被后台进程持有（永不 EOF）时必须返回，不能永久等待。"""
    import core.tools.base_tools.terminal as terminal

    _stub_start(monkeypatch, _OrphanPipeProcess(stdout=b"partial\n"))

    async def scenario():
        return await asyncio.wait_for(terminal.Terminal(command="cmd &").arun(), timeout=5)

    assert asyncio.run(scenario()) == "partial"


def test_terminal_timeout_terminates_process_tree_and_keeps_output(monkeypatch):
    """timeout 到期：终止进程树，错误详情 = 超时状态行 + 已产生的输出。"""
    import core.tools.base_tools.terminal as terminal

    killed = []
    process = _BlockedProcess(stdout=b"working\n")
    _stub_start(monkeypatch, process)
    _stub_kill(monkeypatch, killed)

    with pytest.raises(RuntimeError) as excinfo:
        asyncio.run(terminal.Terminal(command="sleep 100", timeout=0.05).arun())

    assert str(excinfo.value) == "Command timed out after 0.05 seconds\nworking"
    assert killed == [process]


def test_terminal_timeout_without_output_has_status_only(monkeypatch):
    """timeout 到期且无输出：错误详情只有超时状态行。"""
    import core.tools.base_tools.terminal as terminal

    killed = []
    _stub_start(monkeypatch, _BlockedProcess())
    _stub_kill(monkeypatch, killed)

    with pytest.raises(RuntimeError) as excinfo:
        asyncio.run(terminal.Terminal(command="sleep 100", timeout=0.05).arun())

    assert str(excinfo.value) == "Command timed out after 0.05 seconds"
    assert len(killed) == 1


def test_terminal_cancel_terminates_process_tree(monkeypatch):
    """用户中断（CancelledError）：终止进程树后原样上抛。"""
    import core.tools.base_tools.terminal as terminal

    killed = []
    process = _BlockedProcess()
    _stub_start(monkeypatch, process)
    _stub_kill(monkeypatch, killed)

    async def scenario():
        task = asyncio.create_task(terminal.Terminal(command="sleep 100").arun())
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert killed == [process]


def test_terminal_timeout_field_validation():
    """timeout 必须为正数且不超过 MAX_TIMEOUT_SECONDS。"""
    import core.tools.base_tools.terminal as terminal
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        terminal.Terminal(command="ls", timeout=0)
    with pytest.raises(ValidationError):
        terminal.Terminal(command="ls", timeout=-1)
    with pytest.raises(ValidationError):
        terminal.Terminal(command="ls", timeout=terminal.MAX_TIMEOUT_SECONDS + 1)
    assert terminal.Terminal(command="ls", timeout=1.5).timeout == 1.5


def test_terminal_timeout_is_exposed_in_tool_schema():
    """timeout 作为可选参数出现在工具的 OpenAI schema 里。"""
    import core.tools.base_tools.terminal as terminal

    params = terminal.Terminal.to_openai_tool()["function"]["parameters"]
    assert "timeout" in params["properties"]
    assert params["required"] == ["command"]


def test_run_terminal_sync_returns_full_output(monkeypatch):
    """同步入口（run）复用异步实现：同样不截断输出。"""
    import core.tools.base_tools.terminal as terminal

    _stub_start(monkeypatch, _ExitedProcess(stdout=b"x" * 60_000))
    assert terminal.Terminal(command="echo big").run() == "x" * 60_000


def test_run_terminal_sync_nonzero_exit_raises_with_output(monkeypatch):
    """非零退出码必须抛异常，且错误详情保留 stdout/stderr。"""
    import core.tools.base_tools.terminal as terminal

    _stub_start(monkeypatch, _ExitedProcess(stdout=b"partial", stderr=b"boom", returncode=2))
    with pytest.raises(RuntimeError) as excinfo:
        terminal.Terminal(command="false").run()
    detail = str(excinfo.value)
    assert detail.startswith("exit code 2")
    assert "partial" in detail and "boom" in detail


def test_run_terminal_sync_nonzero_exit_without_output(monkeypatch):
    """无输出的非零退出：错误详情只有退出码行。"""
    import core.tools.base_tools.terminal as terminal

    _stub_start(monkeypatch, _ExitedProcess(returncode=3))
    with pytest.raises(RuntimeError) as excinfo:
        terminal.Terminal(command="exit 3").run()
    assert str(excinfo.value) == "exit code 3"


def test_terminal_nonzero_exit_becomes_error_result_and_error_card(monkeypatch):
    """端到端：非零退出 → ToolPool is_error=True → TUI error 卡（实时与回放两路）。"""
    import core.tools.base_tools.terminal as terminal
    from core.template import TOOL_ERROR_PREFIX
    from core.tools.tool_pool import ToolPool
    from core.tui import blocks

    _stub_start(monkeypatch, _ExitedProcess(stderr=b"fatal: not a git repository", returncode=1))

    result = ToolPool({"terminal": terminal.Terminal}).execute_sync(
        "terminal", {"command": "git status"})

    assert result.is_error is True
    assert result.content.startswith(TOOL_ERROR_PREFIX)
    assert "exit code 1" in result.content
    assert "fatal: not a git repository" in result.content
    assert blocks.tool_result("call-1", result.content, is_error=result.is_error).kind == "error"
    assert blocks.tool_result("call-1", result.content).kind == "error", \
        "回放按错误前缀识别，未显式传 is_error 时也必须渲染 error 卡"


def test_hidden_console_kwargs_matches_platform():
    """Windows 用 CREATE_NO_WINDOW 给子进程独立隐藏控制台；其它平台不加参数。"""
    if os.name == "nt":
        assert shell.hidden_console_kwargs() == {"creationflags": subprocess.CREATE_NO_WINDOW}
    else:
        assert shell.hidden_console_kwargs() == {}


def test_start_process_isolates_child_console_on_windows(monkeypatch):
    """web_extract 经 npx、terminal 经 bash 启动的子进程不得覆盖 TUI 的 OSC 2 标题。"""
    captured = {}
    process = _FakeProcess()

    async def fake_exec(*argv, **kwargs):
        captured["kwargs"] = kwargs
        return process

    monkeypatch.setattr(shell.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(shell, "find_shell", lambda: _GIT_BASH)
    asyncio.run(shell.start_process(shell.build_command_invocation("echo hi")))

    if os.name == "nt":
        assert captured["kwargs"]["creationflags"] == subprocess.CREATE_NO_WINDOW
    else:
        assert "creationflags" not in captured["kwargs"]


def test_start_process_puts_child_in_own_session_on_posix(monkeypatch):
    """POSIX 下子进程独占会话（进程组），kill_process_tree 才能按组 SIGKILL。"""
    captured = {}
    process = _FakeProcess()

    async def fake_exec(*argv, **kwargs):
        captured["kwargs"] = kwargs
        return process

    monkeypatch.setattr(shell.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(shell, "find_shell", lambda: _GIT_BASH)
    asyncio.run(shell.start_process(shell.build_command_invocation("echo hi")))

    if os.name == "nt":
        assert "start_new_session" not in captured["kwargs"]
    else:
        assert captured["kwargs"]["start_new_session"] is True


class _LiveProcess:
    """尚未退出的子进程替身（供 kill_process_tree 使用）。"""

    def __init__(self, pid: int = 4321):
        self.pid = pid
        self.returncode: int | None = None
        self.killed = False

    def kill(self):
        self.killed = True

    async def wait(self) -> int:
        """终止信号到达后 shell 退出。"""
        if self.returncode is None:
            self.returncode = -9
        return self.returncode


def test_kill_process_tree_windows_uses_taskkill(monkeypatch):
    """Windows：TerminateProcess 不波及后代，必须走 taskkill /F /T。"""
    calls = []

    class _Killer:
        async def wait(self):
            return 0

    async def fake_exec(*argv, **kwargs):
        calls.append(argv)
        return _Killer()

    monkeypatch.setattr(shell.os, "name", "nt")
    monkeypatch.setattr(shell.asyncio, "create_subprocess_exec", fake_exec)

    asyncio.run(shell.kill_process_tree(_LiveProcess(4321)))

    assert calls, "Windows 上应调用 taskkill"
    assert calls[0][0].endswith("taskkill.exe")
    assert calls[0][1:] == ("/F", "/T", "/PID", "4321")


def test_kill_process_tree_posix_kills_process_group(monkeypatch):
    """POSIX：kill_process_tree 按进程组发 SIGKILL。"""
    calls = []
    monkeypatch.setattr(shell.os, "name", "posix")
    monkeypatch.setattr(shell.os, "getpgid", lambda pid: pid, raising=False)
    monkeypatch.setattr(shell.os, "killpg", lambda pgid, sig: calls.append((pgid, sig)), raising=False)
    monkeypatch.setattr(shell.signal, "SIGKILL", 9, raising=False)

    asyncio.run(shell.kill_process_tree(_LiveProcess(4321)))

    assert calls == [(4321, 9)]


def test_kill_process_tree_posix_kills_group_of_exited_shell(monkeypatch):
    """POSIX：shell 已退出也按进程组 SIGKILL（后台子进程可能仍活在组内）。"""
    calls = []

    def _no_such_process(pid):
        raise ProcessLookupError(pid)

    monkeypatch.setattr(shell.os, "name", "posix")
    monkeypatch.setattr(shell.os, "getpgid", _no_such_process, raising=False)
    monkeypatch.setattr(shell.os, "killpg", lambda pgid, sig: calls.append((pgid, sig)), raising=False)
    monkeypatch.setattr(shell.signal, "SIGKILL", 9, raising=False)
    process = _LiveProcess(4321)
    process.returncode = 0

    asyncio.run(shell.kill_process_tree(process))

    assert calls == [(4321, 9)]


def test_kill_process_tree_windows_skips_exited_shell(monkeypatch):
    """Windows：shell 退出后父链断裂、taskkill /T 找不到后代，跳过。"""
    calls = []

    async def fake_exec(*argv, **kwargs):
        calls.append(argv)

    monkeypatch.setattr(shell.os, "name", "nt")
    monkeypatch.setattr(shell.asyncio, "create_subprocess_exec", fake_exec)
    process = _LiveProcess(4321)
    process.returncode = 0

    asyncio.run(shell.kill_process_tree(process))

    assert calls == []


def test_collect_process_output_times_out_with_partial_output():
    """collect_process_output：到期即返回，不取消读取，已收集的输出保留。"""
    process = _BlockedProcess(stdout=b"partial-data")

    async def scenario():
        return await shell.collect_process_output(process, timeout=0.05)

    result = asyncio.run(scenario())
    assert result.stdout == b"partial-data"
    assert result.stderr == b""
    assert result.timed_out is True


def test_terminal_idle_grace_resets_on_output_after_shell_exit(monkeypatch):
    """shell 退出后仍在输出的后台进程：每次数据到达重置空闲宽限，输出全部保留后返回。"""
    import core.tools.base_tools.terminal as terminal

    class _TrickleProcess:
        returncode = 0
        pid = 999_999

        def __init__(self):
            self.stdout = _TrickleStream([b"a", b"b", b"c"], interval=0.1)
            self.stderr = _FakeStream()

        async def wait(self) -> int:
            return 0

    _stub_start(monkeypatch, _TrickleProcess())

    async def scenario():
        return await asyncio.wait_for(terminal.Terminal(command="trickle &").arun(), timeout=5)

    assert asyncio.run(scenario()) == "abc"
