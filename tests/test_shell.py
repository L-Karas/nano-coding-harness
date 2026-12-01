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


def test_run_terminal_async_uses_shared_shell_invocation(monkeypatch):
    import core.tools.base_tools.terminal as terminal

    captured = {}

    class _Process:
        returncode = 0

        async def communicate(self):
            return b"ok", b""

    async def fake_start_process(invocation, cwd=None):
        captured["invocation"] = invocation
        return _Process()

    monkeypatch.setattr(shell, "find_shell", lambda: _GIT_BASH)
    monkeypatch.setattr(terminal, "start_process", fake_start_process)

    assert asyncio.run(terminal.Terminal(command="echo ok").arun()) == "ok"
    assert captured["invocation"] == shell.build_command_invocation("echo ok")


def test_run_terminal_async_returns_full_output(monkeypatch):
    """工具不截断输出：超限结果由 step 收尾段统一截断落盘（prepare_messages 只兜底旧历史）。"""
    import core.tools.base_tools.terminal as terminal

    class _Process:
        returncode = 0

        async def communicate(self):
            return b"x" * 60_000, b""

    async def fake_start_process(invocation, cwd=None):
        return _Process()

    monkeypatch.setattr(terminal, "start_process", fake_start_process)

    assert asyncio.run(terminal.Terminal(command="echo big").arun()) == "x" * 60_000


def test_run_terminal_async_nonzero_exit_raises_with_output(monkeypatch):
    """非零退出码必须抛异常（ADR-0001）：ToolPool 才能标记 is_error，TUI 才会渲染 error 卡。"""
    import core.tools.base_tools.terminal as terminal

    class _Process:
        returncode = 7

        async def communicate(self):
            return b"out\n", b"err"

    async def fake_start_process(invocation, cwd=None):
        return _Process()

    monkeypatch.setattr(terminal, "start_process", fake_start_process)

    with pytest.raises(RuntimeError) as excinfo:
        asyncio.run(terminal.Terminal(command="false").arun())
    assert str(excinfo.value) == "exit code 7\nout\nerr"


def test_run_terminal_sync_returns_full_output(monkeypatch):
    """工具不截断输出：超限结果由 step 收尾段统一截断落盘（prepare_messages 只兜底旧历史）。"""
    import core.tools.base_tools.terminal as terminal

    class _Completed:
        returncode = 0
        stdout = b"x" * 60_000
        stderr = b""

    monkeypatch.setattr(terminal.subprocess, "run", lambda argv, **kwargs: _Completed())

    assert terminal.Terminal(command="echo big").run() == "x" * 60_000


def test_run_terminal_sync_nonzero_exit_raises_with_output(monkeypatch):
    """非零退出码必须抛异常，且错误详情保留 stdout/stderr。"""
    import core.tools.base_tools.terminal as terminal

    class _Completed:
        returncode = 2
        stdout = b"partial"
        stderr = b"boom"

    monkeypatch.setattr(terminal.subprocess, "run", lambda argv, **kwargs: _Completed())

    with pytest.raises(RuntimeError) as excinfo:
        terminal.Terminal(command="false").run()
    detail = str(excinfo.value)
    assert detail.startswith("exit code 2")
    assert "partial" in detail and "boom" in detail


def test_run_terminal_sync_nonzero_exit_without_output(monkeypatch):
    import core.tools.base_tools.terminal as terminal

    class _Completed:
        returncode = 3
        stdout = b""
        stderr = b""

    monkeypatch.setattr(terminal.subprocess, "run", lambda argv, **kwargs: _Completed())

    with pytest.raises(RuntimeError) as excinfo:
        terminal.Terminal(command="exit 3").run()
    assert str(excinfo.value) == "exit code 3"


def test_terminal_nonzero_exit_becomes_error_result_and_error_card(monkeypatch):
    """端到端：非零退出 → ToolPool is_error=True → TUI error 卡（实时与回放两路）。"""
    import core.tools.base_tools.terminal as terminal
    from core.template import TOOL_ERROR_PREFIX
    from core.tools.tool_pool import ToolPool
    from core.tui import blocks

    class _Completed:
        returncode = 1
        stdout = b""
        stderr = b"fatal: not a git repository"

    monkeypatch.setattr(terminal.subprocess, "run", lambda argv, **kwargs: _Completed())

    result = ToolPool({"terminal": terminal.Terminal}).execute_sync(
        "terminal", {"command": "git status"})

    assert result.is_error is True
    assert result.content.startswith(TOOL_ERROR_PREFIX)
    assert "exit code 1" in result.content
    assert "fatal: not a git repository" in result.content
    assert blocks.tool_result("call-1", result.content, is_error=result.is_error).kind == "error"
    assert blocks.tool_result("call-1", result.content).kind == "error", \
        "回放按错误前缀识别，未显式传 is_error 时也必须渲染 error 卡"


# ---------- 子进程控制台隔离（防止子进程 SetConsoleTitle 覆盖 TUI 终端标题） ----------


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


def test_run_terminal_isolates_child_console_on_windows(monkeypatch, tmp_path):
    """同步 terminal 路径与异步路径同样隔离子进程控制台。"""
    import core.tools.base_tools.terminal as terminal

    captured = {}

    class _Completed:
        returncode = 0
        stdout = b"ok"
        stderr = b""

    def fake_run(argv, **kwargs):
        captured["kwargs"] = kwargs
        return _Completed()

    monkeypatch.setattr(shell, "find_shell", lambda: _GIT_BASH)
    monkeypatch.setattr(terminal.subprocess, "run", fake_run)

    assert terminal.Terminal(command="echo ok").run(ToolContext(cwd=tmp_path)) == "ok"
    if os.name == "nt":
        assert captured["kwargs"]["creationflags"] == subprocess.CREATE_NO_WINDOW
    else:
        assert "creationflags" not in captured["kwargs"]
