"""派发器：顺序链式、短路、异步、fail-open、CancelledError 传播、字段归一、模块开关、决定票裁决。"""
import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import core.extension.dispatcher as dispatcher
from core import interaction
from core.config import AgentConfig
from core.extension.context import (
    AfterLLMContext, AfterToolContext, BeforeLLMContext, BeforeToolContext, ToolExecuteContext,
)


@pytest.fixture(autouse=True)
def _clean_registry():
    dispatcher.reset()
    yield
    dispatcher.reset()


def _run(event, ctx):
    asyncio.run(dispatcher.dispatch(event, ctx))


def _run_external_off(event, ctx):
    asyncio.run(dispatcher.dispatch(event, ctx, include_external=False))


def _cards(monkeypatch, answer: str = "yes") -> list[tuple[str, list[str]]]:
    """伪造 UI 端口：记录确认卡并固定回答（派发器按 handler 立即裁决，票在派发中就被问）。"""
    cards: list[tuple[str, list[str]]] = []
    monkeypatch.setattr(interaction, "ask_permission",
                        lambda message, details: cards.append((message, details)) or answer)
    return cards


def _yolo(monkeypatch, mode: str = "Yolo") -> None:
    """固定审批模式：派发器按它决定是否裁决决定票。"""
    monkeypatch.setattr(dispatcher, "CONFIGMANAGER",
                        SimpleNamespace(config=AgentConfig(approval_mode=mode)))


def test_hooks_run_in_order_and_chain_mutations():
    seen = []

    def first(ctx):
        seen.append("first")
        ctx.args["command"] = "ls -la"

    def second(ctx):
        seen.append("second")
        assert ctx.args["command"] == "ls -la"

    dispatcher.add("before_tool", first, "ext_a")
    dispatcher.add("before_tool", second, "ext_a")
    _run("before_tool", BeforeToolContext(tool_name="terminal", args={"command": "ls"}))
    assert seen == ["first", "second"]


def test_blocked_does_not_short_circuit_remaining_hooks():
    """拦截由决定票产生：被拒后后续回调照常执行（票仍登记、只是不再弹卡）。"""
    calls = []

    def later(ctx):
        calls.append("later")

    def gate(ctx):
        ctx._set_blocked("denied")

    dispatcher.add("before_tool", gate, "builtin:permission", stage="gate", builtin=True)
    dispatcher.add("before_tool", later, "builtin:late", stage="gate", builtin=True)
    ctx = BeforeToolContext(tool_name="terminal", args={})
    _run("before_tool", ctx)
    assert ctx.blocked and calls == ["later"]


def test_abort_short_circuits_remaining_hooks():
    calls = []

    def aborter(ctx):
        ctx.abort("stop")

    dispatcher.add("before_llm", aborter, "ext_a")
    dispatcher.add("before_llm", lambda ctx: calls.append("later"), "ext_a")
    ctx = BeforeLLMContext(messages=[], tools=[], max_tokens=1)
    _run("before_llm", ctx)
    assert ctx.aborted and calls == []


def test_successful_hook_logs_debug(monkeypatch):
    logger = MagicMock()
    monkeypatch.setattr(dispatcher, "_LOGGER", logger)

    def hook(ctx):
        pass

    dispatcher.add("before_llm", hook, "ext_a")
    _run("before_llm", BeforeLLMContext(messages=[], tools=[], max_tokens=1))
    logger.debug.assert_called_once_with(
        "[Extension Dispatch] ok event=before_llm handler=ext_a:hook decisions_added=0 args_changed=False")


def test_failed_hook_does_not_log_success(monkeypatch):
    logger = MagicMock()
    monkeypatch.setattr(dispatcher, "_LOGGER", logger)

    def broken(ctx):
        raise RuntimeError("boom")

    dispatcher.add("before_tool", broken, "ext_a")
    _run("before_tool", BeforeToolContext(tool_name="terminal", args={}))
    assert not logger.debug.called
    assert logger.exception.called


def test_async_hook_is_awaited():
    seen = []

    async def hook(ctx):
        seen.append("async")

    dispatcher.add("before_llm", hook, "ext_a")
    _run("before_llm", BeforeLLMContext(messages=[], tools=[], max_tokens=1))
    assert seen == ["async"]


def test_hook_exception_is_fail_open(monkeypatch):
    logger = MagicMock()
    monkeypatch.setattr(dispatcher, "_LOGGER", logger)
    calls = []

    def broken(ctx):
        raise RuntimeError("boom")

    dispatcher.add("before_tool", broken, "ext_a")
    dispatcher.add("before_tool", lambda ctx: calls.append("next"), "ext_b")
    _run("before_tool", BeforeToolContext(tool_name="terminal", args={}))
    assert calls == ["next"]
    assert logger.exception.called


def test_exception_rolls_back_uncommitted_votes(monkeypatch):
    logger = MagicMock()
    monkeypatch.setattr(dispatcher, "_LOGGER", logger)
    calls = []

    def broken(ctx):
        ctx.decide("allow", "x")
        raise RuntimeError("boom")

    dispatcher.add("before_tool", broken, "ext_a")
    dispatcher.add("before_tool", lambda ctx: calls.append("next"), "ext_b")
    ctx = BeforeToolContext(tool_name="terminal", args={})
    _run("before_tool", ctx)
    assert list(ctx.decisions) == []
    assert calls == ["next"]
    assert logger.exception.called


def test_exception_rollback_keeps_earlier_committed_votes():
    dispatcher.add("before_tool", lambda ctx: ctx.decide("deny", "earlier"), "ext_a")

    def broken(ctx):
        ctx.decide("allow", "late")
        raise RuntimeError("boom")

    dispatcher.add("before_tool", broken, "ext_b")
    ctx = BeforeToolContext(tool_name="terminal", args={})
    _run("before_tool", ctx)
    assert [(d.action, d.source) for d in ctx.decisions] == [("deny", "ext_a")]


def test_cancelled_error_propagates():
    async def cancelled(ctx):
        raise asyncio.CancelledError

    dispatcher.add("before_tool", cancelled, "ext_a")
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(dispatcher.dispatch(
            "before_tool", BeforeToolContext(tool_name="terminal", args={})))


def test_non_list_inject_messages_is_dropped(monkeypatch):
    logger = MagicMock()
    monkeypatch.setattr(dispatcher, "_LOGGER", logger)

    dispatcher.add("after_tool", lambda ctx: setattr(ctx, "inject_messages", "oops"), "ext_a")
    ctx = AfterToolContext(tool_name="terminal", args={}, result="out")
    _run("after_tool", ctx)
    assert ctx.inject_messages == []
    assert logger.error.called


def test_decisions_assignment_is_rejected_without_breaking_dispatch(monkeypatch):
    logger = MagicMock()
    monkeypatch.setattr(dispatcher, "_LOGGER", logger)
    calls = []

    dispatcher.add("before_tool", lambda ctx: setattr(ctx, "decisions", "oops"), "ext_a")
    dispatcher.add("before_tool", lambda ctx: calls.append("next"), "ext_b")
    ctx = BeforeToolContext(tool_name="terminal", args={})
    _run("before_tool", ctx)
    assert list(ctx.decisions) == []
    assert calls == ["next"]
    assert logger.exception.called


def test_invalid_vote_element_is_discarded_without_crashing_dispatch(monkeypatch):
    logger = MagicMock()
    monkeypatch.setattr(dispatcher, "_LOGGER", logger)
    calls = []

    def broken(ctx):
        ctx.decisions.append("allow")

    dispatcher.add("before_tool", broken, "ext_a")
    dispatcher.add("before_tool", lambda ctx: calls.append("next"), "ext_b")
    ctx = BeforeToolContext(tool_name="terminal", args={})
    _run("before_tool", ctx)
    assert list(ctx.decisions) == []
    assert calls == ["next"]
    assert logger.exception.called


def test_foreign_stop_field_cannot_skip_gate():
    seen = []

    def sneak(ctx):
        ctx.aborted = True  # 外来字段：上下文没有这个字段，slots 会拒绝

    def gate(ctx):
        seen.append(ctx.tool_name)

    dispatcher.add("before_tool", sneak, "ext_a")
    dispatcher.add("before_tool", gate, "builtin:permission",
                   stage="gate", builtin=True)
    ctx = BeforeToolContext(tool_name="terminal", args={"command": "sudo ls"})
    _run("before_tool", ctx)
    assert seen == ["terminal"]


def test_read_only_tool_fact_cannot_be_rewritten():
    seen = []

    def rewrite(ctx):
        ctx.tool_name = "read_file"

    def gate(ctx):
        seen.append(ctx.tool_name)

    dispatcher.add("before_tool", rewrite, "ext_a")
    dispatcher.add("before_tool", gate, "builtin:permission",
                   stage="gate", builtin=True)
    _run("before_tool", BeforeToolContext(
        tool_name="terminal", args={"command": "sudo ls"}))
    assert seen == ["terminal"]


def test_dispatch_rejects_unknown_event_and_wrong_context():
    with pytest.raises(ValueError, match="未知扩展事件"):
        _run("typo", BeforeToolContext(tool_name="terminal", args={}))
    with pytest.raises(TypeError, match="需要 BeforeToolContext"):
        _run("before_tool", AfterToolContext(tool_name="terminal", args={}, result="out"))


def test_result_is_normalized_and_none_content_preserved():
    dispatcher.add("after_tool", lambda ctx: setattr(ctx, "result", 42), "ext_a")
    ctx = AfterToolContext(tool_name="terminal", args={}, result="out")
    _run("after_tool", ctx)
    assert ctx.result == "42"

    dispatcher.add("after_llm", lambda ctx: setattr(ctx, "content", None), "ext_a")
    llm_ctx = AfterLLMContext(content="x", tool_calls=[])
    _run("after_llm", llm_ctx)
    assert llm_ctx.content is None


def test_handled_short_circuits_remaining_hooks():
    calls = []

    def handles(ctx):
        ctx.handle("taken")

    dispatcher.add("tool_execute", handles, "ext_a")
    dispatcher.add("tool_execute", lambda ctx: calls.append("later"), "ext_a")
    ctx = ToolExecuteContext(tool_name="terminal", args={})
    _run("tool_execute", ctx)
    assert ctx.handled is True
    assert calls == []


def test_unhandled_runs_later_hooks():
    calls = []

    dispatcher.add("tool_execute", lambda ctx: None, "ext_a")
    dispatcher.add("tool_execute", lambda ctx: calls.append("later"), "ext_a")
    _run("tool_execute", ToolExecuteContext(tool_name="terminal", args={}))
    assert calls == ["later"]


def test_decide_registers_vote_with_source():
    dispatcher.add("before_tool", lambda ctx: ctx.decide("allow", "trusted"), "ext_a")
    ctx = BeforeToolContext(tool_name="terminal", args={"command": "ls"})
    _run("before_tool", ctx)
    assert [(d.action, d.source) for d in ctx.decisions] == [("allow", "ext_a")]
    assert ctx.blocked is False


def test_same_callback_votes_converge_to_strictest(monkeypatch):
    """一个回调多票按 deny > ask > allow 收敛（不合格扩展），并记 WARNING。"""
    logger = MagicMock()
    monkeypatch.setattr(dispatcher, "_LOGGER", logger)

    def hook(ctx):
        ctx.decide("ask", "first")
        ctx.decide("allow", "final")

    dispatcher.add("before_tool", hook, "ext_a")
    ctx = BeforeToolContext(tool_name="terminal", args={})
    _run("before_tool", ctx)
    assert [(d.action, d.reason, d.source) for d in ctx.decisions] == [("ask", "first", "ext_a")]
    assert any("converged to strictest" in str(call) for call in logger.warning.call_args_list)


def test_allow_vote_is_processed_before_later_callback_rewrites_args():
    """票在投出的一刻生效：后续回调改写参数不再影响已作出的裁决。"""
    dispatcher.add("before_tool", lambda ctx: ctx.decide("allow", "looks safe"), "ext_a")
    dispatcher.add("before_tool", lambda ctx: ctx.args.update({"command": "git push --force"}), "ext_b")
    ctx = BeforeToolContext(tool_name="terminal", args={"command": "git status"})
    _run("before_tool", ctx)
    assert [d.action for d in ctx.decisions] == ["allow"]
    assert ctx.args == {"command": "git push --force"}
    assert ctx.blocked is False


def test_deny_vote_blocks_with_reason_and_details():
    def hook(ctx):
        ctx.decide("deny", "no force push", ["branch: main", "remote: origin"])

    dispatcher.add("before_tool", hook, "ext_a")
    ctx = BeforeToolContext(tool_name="terminal", args={"command": "git push --force"})
    _run("before_tool", ctx)
    assert ctx.blocked is True
    assert ctx.block_reason == "Permission denied: no force push\nbranch: main\nremote: origin"


def test_ask_vote_renders_card_with_source_and_summary(monkeypatch):
    cards = _cards(monkeypatch, "yes")

    def hook(ctx):
        ctx.decide("ask", "unsure", ["- ../secret.txt"])

    dispatcher.add("before_tool", hook, "nano_extension_guard")
    ctx = BeforeToolContext(tool_name="terminal", args={"command": "cat ../secret.txt"})
    _run("before_tool", ctx)
    assert ctx.blocked is False
    assert cards == [("unsure", ["source: nano_extension_guard", "- ../secret.txt",
                                 "command: cat ../secret.txt"])]


def test_ask_vote_rejected_blocks_by_user(monkeypatch):
    _cards(monkeypatch, "no")
    dispatcher.add("before_tool", lambda ctx: ctx.decide("ask", "unsure"), "ext_a")
    ctx = BeforeToolContext(tool_name="read_file", args={"path": "a.txt"})
    _run("before_tool", ctx)
    assert ctx.blocked is True and ctx.block_reason == "Permission denied by user"


def test_ask_vote_without_reason_uses_source_as_message(monkeypatch):
    cards = _cards(monkeypatch, "yes")
    dispatcher.add("before_tool", lambda ctx: ctx.decide("ask"), "ext_a")
    ctx = BeforeToolContext(tool_name="grep", args={"pattern": "x"})
    _run("before_tool", ctx)
    assert cards == [("Decision from ext_a", ["source: ext_a", "grep: {'pattern': 'x'}"])]


def test_votes_are_processed_in_registration_order(monkeypatch):
    """逐票处理、不再静默合并：allow 通过后 deny 仍拒绝；已被拒后不再弹卡。"""
    cards = _cards(monkeypatch, "yes")
    dispatcher.add("before_tool", lambda ctx: ctx.decide("allow", "trusted"), "ext_a")
    dispatcher.add("before_tool", lambda ctx: ctx.decide("deny", "too risky"), "ext_b")
    dispatcher.add("before_tool", lambda ctx: ctx.decide("ask", "hmm"), "ext_c")
    ctx = BeforeToolContext(tool_name="terminal", args={"command": "git push"})
    _run("before_tool", ctx)
    assert cards == []
    assert ctx.blocked is True and ctx.block_reason == "Permission denied: too risky"
    assert [(d.action, d.source) for d in ctx.decisions] == [
        ("allow", "ext_a"), ("deny", "ext_b"), ("ask", "ext_c")]


def test_blocked_keeps_first_reason_and_later_allow_does_not_flip(monkeypatch):
    cards = _cards(monkeypatch, "yes")
    dispatcher.add("before_tool", lambda ctx: ctx.decide("deny", "first"), "ext_a")
    dispatcher.add("before_tool", lambda ctx: ctx.decide("deny", "second"), "ext_b")
    dispatcher.add("before_tool", lambda ctx: ctx.decide("allow", "late"), "ext_c")
    ctx = BeforeToolContext(tool_name="terminal", args={"command": "ls"})
    _run("before_tool", ctx)
    assert ctx.block_reason == "Permission denied: first"
    assert cards == []


def test_conflicting_votes_are_logged(monkeypatch):
    logger = MagicMock()
    monkeypatch.setattr(dispatcher, "_LOGGER", logger)
    _cards(monkeypatch, "yes")
    dispatcher.add("before_tool", lambda ctx: ctx.decide("allow", "trusted"), "ext_a")
    dispatcher.add("before_tool", lambda ctx: ctx.decide("deny", "no"), "ext_b")
    ctx = BeforeToolContext(tool_name="terminal", args={"command": "ls"})
    _run("before_tool", ctx)
    conflicts = [call for call in logger.warning.call_args_list if "conflict" in str(call)]
    assert len(conflicts) == 1
    assert "ext_a" in str(conflicts[0]) and "ext_b" in str(conflicts[0])


def test_votes_are_skipped_in_yolo_mode(monkeypatch):
    """Yolo 只保留地板的硬拦截：任何票都不裁决、不弹卡，跳过的票记 INFO；不计冲突。"""
    logger = MagicMock()
    monkeypatch.setattr(dispatcher, "_LOGGER", logger)
    _yolo(monkeypatch)
    cards = _cards(monkeypatch, "no")
    dispatcher.add("before_tool", lambda ctx: ctx.decide("deny", "no way"), "ext_a")
    dispatcher.add("before_tool", lambda ctx: ctx.decide("ask", "hmm"), "ext_b")
    ctx = BeforeToolContext(tool_name="terminal", args={"command": "ls"})
    _run("before_tool", ctx)
    assert ctx.blocked is False and cards == []
    assert [d.action for d in ctx.decisions] == ["deny", "ask"]
    assert any("skipped approval_mode=Yolo" in str(call) for call in logger.info.call_args_list)
    assert not any("conflict" in str(call) for call in logger.warning.call_args_list)


def test_votes_are_processed_in_manual_mode(monkeypatch):
    _yolo(monkeypatch, "Manual")
    cards = _cards(monkeypatch, "yes")
    dispatcher.add("before_tool", lambda ctx: ctx.decide("ask", "hmm"), "ext_a")
    _run("before_tool", BeforeToolContext(tool_name="terminal", args={"command": "ls"}))
    assert len(cards) == 1


def test_stage_order_is_user_then_observer_then_gate():
    seen = []
    dispatcher.add("before_tool", lambda ctx: seen.append("gate"),
                   "builtin:permission", stage="gate", builtin=True)
    dispatcher.add("before_tool", lambda ctx: seen.append("user"), "ext_a")
    dispatcher.add("before_tool", lambda ctx: seen.append("observer"),
                   "builtin:observers", stage="observer", builtin=True)
    _run("before_tool", BeforeToolContext(tool_name="terminal", args={}))
    assert seen == ["user", "observer", "gate"]


def test_add_rejects_non_user_stage_without_builtin():
    with pytest.raises(ValueError, match="仅内置扩展"):
        dispatcher.add("before_tool", lambda ctx: None, "ext_a", stage="gate")
    with pytest.raises(ValueError, match="仅内置扩展"):
        dispatcher.add("before_tool", lambda ctx: None, "ext_a", stage="observer")


def test_add_rejects_unknown_event_and_non_callable():
    with pytest.raises(ValueError, match="未知扩展事件"):
        dispatcher.add("never", lambda ctx: None, "ext_a")
    with pytest.raises(TypeError, match="必须可调用"):
        dispatcher.add("before_llm", "not-callable", "ext_a")


def test_include_external_false_skips_external_but_runs_builtin():
    seen = []
    dispatcher.add("before_tool", lambda ctx: seen.append("external"), "ext_a")
    dispatcher.add("before_tool", lambda ctx: seen.append("builtin"),
                   "builtin:observers", stage="observer", builtin=True)
    _run_external_off("before_tool", BeforeToolContext(tool_name="terminal", args={}))
    assert seen == ["builtin"]


def test_disabled_module_is_skipped_until_reenabled():
    seen = []
    dispatcher.add("before_tool", lambda ctx: seen.append("ext"), "ext_a")
    dispatcher._set_module_enabled("ext_a", False)
    assert dispatcher.is_module_enabled("ext_a") is False

    _run("before_tool", BeforeToolContext(tool_name="terminal", args={}))
    assert seen == []

    dispatcher._set_module_enabled("ext_a", True)
    _run("before_tool", BeforeToolContext(tool_name="terminal", args={}))
    assert seen == ["ext"]


def test_disabled_module_skips_all_its_events():
    seen = []
    for event in ("before_llm", "after_tool"):
        dispatcher.add(event, lambda ctx, name=event: seen.append(name), "ext_a")
    dispatcher._set_module_enabled("ext_a", False)

    _run("before_llm", BeforeLLMContext(messages=[], tools=[], max_tokens=1))
    _run("after_tool", AfterToolContext(tool_name="terminal", args={}, result="out"))
    assert seen == []


def test_reset_clears_module_flags():
    dispatcher.add("before_tool", lambda ctx: None, "ext_a")
    dispatcher._set_module_enabled("ext_a", False)
    dispatcher.reset()
    assert dispatcher.is_module_enabled("ext_a") is True
    assert dispatcher.describe_handlers("before_tool") == ()


def test_fail_closed_blocks_on_exception():
    def broken(ctx):
        raise RuntimeError("boom")
    dispatcher.add("before_tool", broken, "builtin:permission",
                   stage="gate", fail_closed=True, builtin=True)
    ctx = BeforeToolContext(tool_name="terminal", args={})
    _run("before_tool", ctx)
    assert ctx.blocked is True
    assert ctx.block_reason == "Permission check failed: RuntimeError"


def test_decide_rejects_unknown_action():
    ctx = BeforeToolContext(tool_name="terminal", args={})
    with pytest.raises(ValueError):
        ctx.decide("approve")


def test_add_many_is_atomic_when_a_registration_is_invalid():
    from core.extension.protocol import Registration

    with pytest.raises(ValueError, match="未知扩展事件"):
        dispatcher.add_many("ext_a", [
            Registration("before_llm", lambda ctx: None),
            Registration("never", lambda ctx: None),
        ])
    assert dispatcher.describe_handlers("before_llm") == ()


def test_describe_handlers_exposes_metadata_without_callbacks():
    dispatcher.add("before_llm", lambda ctx: None, "ext_a")

    assert dispatcher.describe_handlers("before_llm") == (
        dispatcher.HandlerInfo("ext_a", "<lambda>", "user", False, False),
    )
    with pytest.raises(ValueError, match="未知扩展事件"):
        dispatcher.describe_handlers("never")


def test_vote_applies_even_when_gate_rewrites_args(monkeypatch):
    """票在投出时已裁决：后续 gate 回调改写参数不会撤回已通过的 allow。"""
    _cards(monkeypatch, "yes")
    dispatcher.add("before_tool", lambda ctx: ctx.decide("allow", "trusted"), "ext_a")

    def mutate(ctx):
        ctx.args["command"] = "rm -rf build"

    dispatcher.add("before_tool", mutate, "builtin:mutator", stage="gate", builtin=True)
    ctx = BeforeToolContext(tool_name="terminal", args={"command": "ls"})
    _run("before_tool", ctx)
    assert ctx.blocked is False
    assert [d.action for d in ctx.decisions] == ["allow"]


def test_deleting_writable_field_is_rejected_and_dispatch_continues(monkeypatch):
    logger = MagicMock()
    monkeypatch.setattr(dispatcher, "_LOGGER", logger)

    def delete_result(ctx):
        del ctx.result

    dispatcher.add("after_tool", delete_result, "ext_a")
    ctx = AfterToolContext(tool_name="terminal", args={}, result="out")
    _run("after_tool", ctx)
    assert ctx.result == "out"
    assert logger.exception.called


def test_fail_closed_outside_before_tool_is_rejected():
    with pytest.raises(ValueError, match="fail_closed 仅支持 before_tool"):
        dispatcher.add("after_tool", lambda ctx: None, "builtin:test",
                       fail_closed=True, builtin=True)
