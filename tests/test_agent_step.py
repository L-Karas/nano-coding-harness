"""Agent step 契约：一次模型调用 + 工具派发；扩展注入顺序、abort、中断占位、请求视图与钳制。"""
import asyncio
import json

import pytest

import core.agent_step as step_mod
from core.agent_step import StepPolicy, StepRenderer, group_parallel_tool_calls, run_agent_step
from core.extension.dispatcher import add as add_hook
from core.runtime_context import AgentRunContext, ToolContext
from core.template import IMAGE_OMITTED_MESSAGE, TOOL_ABORTED_PROMPT, UNKNOWN_TOOL_PREFIX
from core.tools import ImageAttachment, ToolResult, ToolPool
from core.tools.base_tools.edit import EditFile
from core.tools.base_tools.glob import Glob
from core.tools.base_tools.grep import Grep
from core.tools.base_tools.read import ReadFile
from core.tools.base_tools.terminal import Terminal
from core.tools.base_tools.write import WriteFile
from core.tools.extra_tools.cron import ListCrons
from core.tools.extra_tools.memory import LoadMemory, SaveMemory
from core.tools.extra_tools.model import ListModels
from core.tools.extra_tools.skill import LoadSkill
from core.tools.extra_tools.subagent import SpawnSubagent
from core.tools.tool_base import BaseTool
from core.tools.web_search.web_extract import WebExtract
from core.tools.web_search.web_search import WebSearch
from tests.support import StubModelClient
pytestmark = pytest.mark.usefixtures("full_extension_registry")


class Echo(BaseTool):
    """Echo."""
    value: str = ""

    def run(self, tctx=None):
        return f"echo:{self.value}"


class ImageEcho(BaseTool):
    """Image-producing tool."""
    source: str = "/tmp/a.png"

    def run(self, tctx=None):
        return ToolResult(
            content="image ok",
            images=(ImageAttachment(
                source=self.source,
                mime="image/png",
                image_url=f"data:image/png;base64,{self.source}",
            ),),
        )


class BrokenImageEcho(BaseTool):
    """Failed image tool."""
    def run(self, tctx=None):
        return ToolResult.error("read failed")


class CancelledImageEcho(BaseTool):
    """Cancelled image tool."""
    def run(self, tctx=None):
        return ToolResult(
            content="stop",
            is_cancelled=True,
            images=(ImageAttachment(
                source="/tmp/cancelled.png",
                mime="image/png",
                image_url="data:image/png;base64,AAA",
            ),),
        )


class ParallelProbe(BaseTool):
    """声明 parallel_safe 的可并发测试工具：子类覆写 arun 定义行为。"""
    value: str = ""
    parallel_safe: bool = True


def _tool_call(name="echo", args='{"value": "x"}', call_id="t1"):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": args}}


def _tool_call_cmd(cmd, call_id="t1"):
    return _tool_call("terminal", json.dumps({"command": cmd}), call_id)


def _run(
    monkeypatch,
    responses,
    *,
    client=None,
    history=None,
    pool=None,
    policy=None,
    renderer=None,
    tctx=None,
):
    async def fake_stream(stream, on_text=None):
        return responses.pop(0)

    monkeypatch.setattr(step_mod, "streaming_message", fake_stream)
    return asyncio.run(run_agent_step(
        history or [],
        "sys",
        client=client or StubModelClient(max_output=100),
        pool=pool or ToolPool({"echo": Echo}),
        tctx=tctx or ToolContext(agent_run=AgentRunContext()),
        max_tokens=1000,
        policy=policy or StepPolicy(use_extensions=False),
        renderer=renderer or StepRenderer(),
    ))


def _run_background(monkeypatch, tool_name, args, pool=None):
    """跑一次后台路由的 step，返回 (start_background_task 收到的调用, 结局)。"""
    started = []
    monkeypatch.setattr(step_mod, "start_background_task",
                        lambda call, pool, tctx: started.append(call) or "bg-1")
    outcome = _run(monkeypatch,
                   [("", "", [_tool_call(tool_name, json.dumps(args))], "tool_calls", None)],
                   pool=pool,
                   policy=StepPolicy(use_extensions=False, background=True))
    return started, outcome


def test_tool_round_returns_ordered_followups(monkeypatch):
    outcome = _run(monkeypatch, [
        ("thought", "reason", [_tool_call()], "tool_calls", {"total_tokens": 3}),
    ])
    assert outcome.assistant_message["content"] == "thought"
    assert outcome.assistant_message["reasoning_content"] == "reason"
    assert outcome.assistant_message["usage"] == {"total_tokens": 3}
    assert len(outcome.tool_calls) == 1
    assert outcome.followup_messages == [
        {"role": "tool", "tool_call_id": "t1", "content": "echo:x"},
    ]


def test_no_tool_calls_returns_only_injections(monkeypatch):
    outcome = _run(monkeypatch, [("done", "", [], "stop", None)])
    assert outcome.tool_calls == []
    assert outcome.followup_messages == []


def test_finish_reason_is_passed_through(monkeypatch):
    outcome = _run(monkeypatch, [("half", "", [], "length", None)])
    assert outcome.finish_reason == "length"


def test_request_view_and_max_tokens_clamped(monkeypatch):
    client = StubModelClient(max_output=100)
    _run(monkeypatch, [("ok", "", [], "stop", None)], client=client)
    assert client.kwargs["max_tokens"] == 100          # 1000 → clamp 100
    assert client.kwargs["messages"][0] == {"role": "system", "content": "sys"}
    assert client.requested == 1000


def test_after_llm_and_after_tool_injections_keep_order(monkeypatch):
    def after_llm(ctx):
        ctx.inject_messages.append({"role": "user", "content": "llm-note"})

    def after_tool(ctx):
        ctx.result = "rewritten"
        ctx.inject_messages.append({"role": "user", "content": "tool-note"})

    add_hook("after_llm", after_llm, "test")
    add_hook("after_tool", after_tool, "test")
    outcome = _run(monkeypatch, [("", "", [_tool_call()], "tool_calls", None)],
                   policy=StepPolicy(use_extensions=True))
    assert outcome.followup_messages == [
        {"role": "user", "content": "llm-note"},
        {"role": "tool", "tool_call_id": "t1", "content": "rewritten"},
        {"role": "user", "content": "tool-note"},
    ]


def test_before_llm_abort_returns_outcome_without_request(monkeypatch):
    client = StubModelClient(max_output=100)
    add_hook("before_llm", lambda ctx: ctx.abort("policy"), "test")
    outcome = _run(
        monkeypatch,
        [],
        client=client,
        policy=StepPolicy(use_extensions=True),
    )
    assert outcome.aborted is True
    assert outcome.abort_reason == "policy"
    assert client.kwargs is None


def test_before_tool_block_writes_blocked_result(monkeypatch):
    add_hook("before_tool", lambda ctx: ctx.block("no shell"), "test")
    outcome = _run(monkeypatch, [("", "", [_tool_call()], "tool_calls", None)],
                   policy=StepPolicy(use_extensions=True))
    assert outcome.followup_messages[0]["content"] == "Permission denied: no shell"


def test_before_tool_context_carries_tctx_cwd(monkeypatch, tmp_path):
    """权限门/扩展看到的 cwd 必须来自调用方 ToolContext（子代理 working_directory）。"""
    seen = []
    add_hook("before_tool", lambda ctx: seen.append(ctx.cwd), "test")
    _run(monkeypatch, [("", "", [_tool_call()], "tool_calls", None)],
         policy=StepPolicy(use_extensions=True),
         tctx=ToolContext(agent_run=AgentRunContext(), cwd=tmp_path))
    assert seen == [tmp_path]


def test_floor_command_blocked_even_with_use_extensions_false(monkeypatch):
    outcome = _run(monkeypatch, [("", "", [_tool_call_cmd("sudo ls")], "tool_calls", None)],
                   policy=StepPolicy(use_extensions=False))
    assert outcome.followup_messages[0]["content"] == "Permission denied: 'sudo' is on the deny list."


def test_gate_sees_args_after_extension_rewrite(monkeypatch):
    add_hook("before_tool", lambda ctx: ctx.args.update({"command": "sudo ls"}), "test")
    outcome = _run(monkeypatch, [("", "", [_tool_call_cmd("ls")], "tool_calls", None)],
                   policy=StepPolicy(use_extensions=True))
    assert outcome.followup_messages[0]["content"].startswith("Permission denied: 'sudo'")


def test_interrupted_context_places_placeholders(monkeypatch):
    ctx = AgentRunContext()
    ctx.cancelled.set()
    outcome = _run(monkeypatch, [("", "", [_tool_call()], "tool_calls", None)],
                   tctx=ToolContext(agent_run=ctx))
    assert outcome.followup_messages[0]["content"] == "[User interrupted]"


def test_background_routing_respects_policy(monkeypatch):
    started = []
    monkeypatch.setattr(step_mod, "start_background_task", lambda call, pool, tctx: started.append(call) or "bg-1")
    monkeypatch.setattr(step_mod, "should_run_background", lambda *_: True)

    outcome = _run(monkeypatch, [("", "", [_tool_call()], "tool_calls", None)],
                   policy=StepPolicy(use_extensions=False, background=True))
    assert started and outcome.followup_messages[0]["content"].startswith("[Background task] Tool `echo`")

    started.clear()
    _run(monkeypatch, [("", "", [_tool_call()], "tool_calls", None)])
    assert started == []


@pytest.mark.parametrize("role_args", [
    {},  # 缺少必填 role
    {"role": "x" * 33},  # 超过 32 字符
    {"role": "reviewer\nresearcher"},  # 跨行
])
def test_invalid_background_args_are_rejected_before_start(monkeypatch, role_args):
    """后台化前先校验参数：非法 role 直接返回 tool 错误，不登记 / 启动后台任务。"""
    args = {"description": "explore", "goal": "g", **role_args}
    started, outcome = _run_background(monkeypatch, "spawn_subagent", args,
                                       pool=ToolPool({"spawn_subagent": SpawnSubagent}))

    content = outcome.followup_messages[0]["content"]
    assert started == []
    assert content.startswith("[Tool Error]:")
    assert "role" in content


def test_unknown_background_tool_is_rejected_before_start(monkeypatch):
    """未知工具与参数错误一样在准备阶段定型，不登记 / 启动后台任务。"""
    args = {"command": "sleep 1", "should_run_in_background": True}
    started, outcome = _run_background(monkeypatch, "nope", args)

    assert started == []
    assert outcome.followup_messages[0]["content"] == f"{UNKNOWN_TOOL_PREFIX} nope"


def test_background_route_sees_rewritten_call_arguments(monkeypatch):
    started = []
    monkeypatch.setattr(step_mod, "start_background_task",
                        lambda call, pool, tctx: started.append(call) or "bg-1")
    monkeypatch.setattr(step_mod, "should_run_background", lambda *_: True)
    add_hook("before_tool", lambda ctx: ctx.args.update({"command": "ls -la"}), "test")

    outcome = _run(monkeypatch, [("", "", [_tool_call_cmd("ls")], "tool_calls", None)],
                   pool=ToolPool({"terminal": Terminal}),
                   policy=StepPolicy(use_extensions=True, background=True))
    assert started
    assert json.loads(started[0].function.arguments) == {"command": "ls -la"}
    assert outcome.followup_messages[0]["content"].startswith("[Background task] Tool `terminal`")


def test_renderer_receives_tool_call_and_result(monkeypatch):
    seen = []
    renderer = StepRenderer(on_tool_call=lambda _tid, n, a: seen.append(("call", n, a)),
                            on_tool_result=lambda _tid, text, err, _diff: seen.append(("result", text, err)))
    _run(monkeypatch, [("", "", [_tool_call()], "tool_calls", None)], renderer=renderer)
    assert ("call", "echo", {"value": "x"}) in seen
    assert ("result", "echo:x", False) in seen


def test_blocked_call_runs_after_tool_and_renders_result(monkeypatch):
    """准备阶段定型的占位结果与真实执行同路：after_tool → on_tool_result → 回填消息。"""
    hooks, rendered = [], []
    add_hook("before_tool", lambda ctx: ctx.block("no shell"), "test")
    add_hook("after_tool",
             lambda ctx: hooks.append((ctx.tool_name, ctx.args, ctx.result, ctx.is_error)), "test")
    renderer = StepRenderer(on_tool_result=lambda _tid, text, err, _diff: rendered.append((text, err)))

    outcome = _run(monkeypatch, [("", "", [_tool_call()], "tool_calls", None)],
                   policy=StepPolicy(use_extensions=True), renderer=renderer)

    assert hooks == [("echo", {"value": "x"}, "Permission denied: no shell", True)]
    assert rendered == [("Permission denied: no shell", True)]
    assert outcome.followup_messages[0]["content"] == "Permission denied: no shell"


def test_unparsable_arguments_run_after_tool_and_render_result(monkeypatch):
    hooks, rendered = [], []
    add_hook("after_tool", lambda ctx: hooks.append((ctx.tool_name, ctx.result, ctx.is_error)), "test")
    renderer = StepRenderer(on_tool_result=lambda _tid, text, err, _diff: rendered.append((text, err)))

    outcome = _run(monkeypatch, [("", "", [_tool_call(args="{oops")], "tool_calls", None)],
                   policy=StepPolicy(use_extensions=True), renderer=renderer)

    content = outcome.followup_messages[0]["content"]
    assert content.startswith("[Tool Error]: JSONDecodeError:")
    assert hooks == [("echo", content, True)]
    assert rendered == [(content, True)]


def test_valid_background_args_still_start_task(monkeypatch):
    """预校验只拦非法参数：合法 role 仍按原路径后台启动。"""
    args = {"description": "explore", "goal": "g", "role": "reviewer"}
    started, outcome = _run_background(monkeypatch, "spawn_subagent", args,
                                       pool=ToolPool({"spawn_subagent": SpawnSubagent}))

    assert len(started) == 1
    content = outcome.followup_messages[0]["content"]
    assert content.startswith("[Background task] Tool `spawn_subagent`")
    assert "task id: `bg-1`" in content
    assert "<background-task-notification>" in content


def test_background_placeholder_names_terminal_tool(monkeypatch):
    """terminal 的后台占位：写明工具名与任务 id，并告知结果会自动回流。"""
    args = {"command": "ls", "should_run_in_background": True}
    started, outcome = _run_background(monkeypatch, "terminal", args,
                                       pool=ToolPool({"terminal": Terminal}))

    assert len(started) == 1
    content = outcome.followup_messages[0]["content"]
    assert content == ("[Background task] Tool `terminal` is running in the background, "
                       "task id: `bg-1`; the result will be returned automatically in a "
                       "`<background-task-notification>` tag.")


def test_background_placeholder_runs_after_tool_and_renders_result(monkeypatch):
    hooks, rendered = [], []
    monkeypatch.setattr(step_mod, "start_background_task", lambda call, pool, tctx: "bg-1")
    monkeypatch.setattr(step_mod, "should_run_background", lambda *_: True)
    add_hook("after_tool", lambda ctx: hooks.append((ctx.result, ctx.is_error)), "test")
    renderer = StepRenderer(on_tool_result=lambda _tid, text, err, _diff: rendered.append((text, err)))

    outcome = _run(monkeypatch, [("", "", [_tool_call()], "tool_calls", None)],
                   policy=StepPolicy(use_extensions=True, background=True), renderer=renderer)

    content = outcome.followup_messages[0]["content"]
    assert content.startswith("[Background task] Tool `echo`")
    assert hooks == [(content, False)]
    assert rendered == [(content, False)]


def test_interrupted_call_runs_after_tool_and_renders_result(monkeypatch):
    ctx = AgentRunContext()
    ctx.cancelled.set()
    hooks, rendered = [], []
    add_hook("after_tool", lambda ctx: hooks.append((ctx.result, ctx.is_error)), "test")
    renderer = StepRenderer(on_tool_result=lambda _tid, text, err, _diff: rendered.append((text, err)))

    outcome = _run(monkeypatch, [("", "", [_tool_call()], "tool_calls", None)],
                   policy=StepPolicy(use_extensions=True),
                   tctx=ToolContext(agent_run=ctx), renderer=renderer)

    assert hooks == [("[User interrupted]", False)]
    assert rendered == [("[User interrupted]", False)]
    assert outcome.followup_messages[0]["content"] == "[User interrupted]"


def test_unexecuted_call_renders_abort_placeholder_once(monkeypatch):
    """收尾段上抛时，已执行的调用不重复渲染，未回填结果的调用补渲染占位结果。"""
    rendered = []
    real_dispatch = step_mod.dispatch

    async def _fail_after_tool(event, ctx, *, include_external=True):
        if event == "after_tool" and ctx.args.get("value") == "b":
            raise RuntimeError("after_tool failed")
        await real_dispatch(event, ctx, include_external=include_external)

    monkeypatch.setattr(step_mod, "dispatch", _fail_after_tool)
    renderer = StepRenderer(
        on_tool_result=lambda tid, text, err, _diff: rendered.append((tid, text, err)))

    with pytest.raises(RuntimeError):
        _run(monkeypatch,
             [("", "", [_tool_call(call_id="t1"),
                         _tool_call(args='{"value": "b"}', call_id="t2")],
               "tool_calls", None)],
             policy=StepPolicy(use_extensions=True), renderer=renderer)

    assert rendered == [("t1", "echo:x", False), ("t2", TOOL_ABORTED_PROMPT, True)], \
        "已执行的 t1 不得重复渲染，未回填的 t2 应渲染一次占位结果"


def _names(groups):
    return [[call["function"]["name"] for call in group] for group in groups]


_GROUP_POOL = ToolPool({
    "read_file": ReadFile,
    "glob": Glob,
    "grep": Grep,
    "write_file": WriteFile,
    "edit_file": EditFile,
})


def test_group_parallel_tool_calls_groups_between_barriers():
    calls = [
        _tool_call("read_file", call_id="t1"),
        _tool_call("grep", call_id="t2"),
        _tool_call("write_file", call_id="t3"),
        _tool_call("glob", call_id="t4"),
    ]
    assert _names(group_parallel_tool_calls(calls, _GROUP_POOL)) == [
        ["read_file", "grep"], ["write_file"], ["glob"]]


def test_group_parallel_tool_calls_keeps_parallel_runs_separate():
    calls = [
        _tool_call("write_file", call_id="t1"),
        _tool_call("read_file", call_id="t2"),
        _tool_call("read_file", call_id="t3"),
        _tool_call("edit_file", call_id="t4"),
    ]
    assert _names(group_parallel_tool_calls(calls, _GROUP_POOL)) == [
        ["write_file"], ["read_file", "read_file"], ["edit_file"]]


def test_group_parallel_tool_calls_all_parallel_is_one_group():
    calls = [
        _tool_call("read_file", call_id="t1"),
        _tool_call("grep", call_id="t2"),
        _tool_call("glob", call_id="t3"),
    ]
    assert _names(group_parallel_tool_calls(calls, _GROUP_POOL)) == [["read_file", "grep", "glob"]]


def test_group_parallel_tool_calls_unknown_tool_is_own_group():
    calls = [
        _tool_call("read_file", call_id="t1"),
        _tool_call("frobnicate", call_id="t2"),
        _tool_call("grep", call_id="t3"),
    ]
    assert _names(group_parallel_tool_calls(calls, _GROUP_POOL)) == [
        ["read_file"], ["frobnicate"], ["grep"]]


def test_group_parallel_tool_calls_empty_input():
    assert group_parallel_tool_calls([], _GROUP_POOL) == []


def test_group_parallel_tool_calls_uses_declared_parallel_safe():
    """内置工具中声明 parallel_safe 的 11 个连成一个并发组，其余工具仍是屏障。"""
    names = ["read_file", "glob", "grep", "list_crons", "list_models", "load_memory",
             "load_skill", "save_memory", "spawn_subagent", "web_search", "web_extract"]
    pool = ToolPool({
        "read_file": ReadFile,
        "glob": Glob,
        "grep": Grep,
        "list_crons": ListCrons,
        "list_models": ListModels,
        "load_memory": LoadMemory,
        "load_skill": LoadSkill,
        "save_memory": SaveMemory,
        "spawn_subagent": SpawnSubagent,
        "web_search": WebSearch,
        "web_extract": WebExtract,
    })
    calls = [_tool_call(name, call_id=f"t{i}") for i, name in enumerate(names)]
    assert _names(group_parallel_tool_calls(calls, pool)) == [names]


def test_parallel_tool_calls_run_concurrently(monkeypatch):
    both = asyncio.Event()
    active = []

    class Probe(ParallelProbe):
        async def arun(self, tctx=None):
            active.append(self.value)
            if len(active) == 2:
                both.set()
            try:
                await asyncio.wait_for(both.wait(), timeout=0.5)
            finally:
                active.remove(self.value)
            return f"done:{self.value}"

    outcome = _run(monkeypatch,
                   [("", "", [_tool_call("read_file", '{"value": "a"}', "t1"),
                              _tool_call("grep", '{"value": "b"}', "t2")], "tool_calls", None)],
                   pool=ToolPool({"read_file": Probe, "grep": Probe}))
    assert [m["content"] for m in outcome.followup_messages] == ["done:a", "done:b"]


def test_parallel_group_preserves_call_order(monkeypatch):
    class Probe(ParallelProbe):
        async def arun(self, tctx=None):
            await asyncio.sleep(0.05 if self.value == "slow" else 0)
            return f"done:{self.value}"

    outcome = _run(monkeypatch,
                   [("", "", [_tool_call("read_file", '{"value": "slow"}', "t1"),
                              _tool_call("grep", '{"value": "fast"}', "t2")], "tool_calls", None)],
                   pool=ToolPool({"read_file": Probe, "grep": Probe}))
    assert [m["tool_call_id"] for m in outcome.followup_messages] == ["t1", "t2"]
    assert [m["content"] for m in outcome.followup_messages] == ["done:slow", "done:fast"]


def test_barrier_tool_separates_parallel_groups(monkeypatch):
    log = []

    class Probe(ParallelProbe):
        async def arun(self, tctx=None):
            log.append(("start", self.value))
            await asyncio.sleep(0)
            log.append(("end", self.value))
            return f"done:{self.value}"

    class Barrier(BaseTool):
        value: str = ""

        def run(self, tctx=None):
            log.append(("start", self.value))
            log.append(("end", self.value))
            return f"done:{self.value}"

    _run(monkeypatch,
         [("", "", [
             _tool_call("read_file", '{"value": "a"}', "t1"),
             _tool_call("grep", '{"value": "b"}', "t2"),
             _tool_call("write_file", '{"value": "c"}', "t3"),
             _tool_call("read_file", '{"value": "d"}', "t4"),
         ], "tool_calls", None)],
         pool=ToolPool({"read_file": Probe, "grep": Probe, "write_file": Barrier}))
    assert log == [("start", "a"), ("start", "b"), ("end", "a"), ("end", "b"),
                   ("start", "c"), ("end", "c"), ("start", "d"), ("end", "d")]


@pytest.mark.parametrize("cancel_turn", [False, True])
def test_interrupt_mid_parallel_group_places_prompts(monkeypatch, cancel_turn):
    started = asyncio.Event()
    blocker = asyncio.Event()

    class Probe(ParallelProbe):
        async def arun(self, tctx=None):
            started.set()
            await blocker.wait()
            return f"done:{self.value}"

    ctx = AgentRunContext()
    calls = [_tool_call("read_file", '{"value": "a"}', "t1"),
             _tool_call("grep", '{"value": "b"}', "t2")]

    async def fake_stream(stream, on_text=None):
        return ("", "", calls, "tool_calls", None)

    monkeypatch.setattr(step_mod, "streaming_message", fake_stream)
    rendered = []

    async def driver():
        task = asyncio.create_task(run_agent_step(
            [],
            "sys",
            client=StubModelClient(max_output=100),
            pool=ToolPool({"read_file": Probe, "grep": Probe}),
            tctx=ToolContext(agent_run=ctx),
            max_tokens=1000,
            policy=StepPolicy(use_extensions=False),
            renderer=StepRenderer(on_tool_result=lambda _tid, text, err, _diff: rendered.append((text, err))),
        ))
        await started.wait()
        ctx.cancel()
        if cancel_turn:  # 生产 Esc：TurnRunner 同时取消 ctx 与回合 task
            task.cancel()
        return await task

    outcome = asyncio.run(driver())
    assert [m["content"] for m in outcome.followup_messages] == [
        "[User interrupted]", "[User interrupted]"]
    assert rendered == [("[User interrupted]", False)] * 2, "中断占位同样要渲染结果"


def test_parallel_group_renderer_order(monkeypatch):
    class Probe(ParallelProbe):
        async def arun(self, tctx=None):
            return f"done:{self.value}"

    seen = []
    renderer = StepRenderer(
        on_tool_call=lambda _tid, name, _args: seen.append(("call", name)),
        on_tool_result=lambda _tid, text, _err, _diff: seen.append(("result", text)))
    _run(monkeypatch,
         [("", "", [_tool_call("read_file", '{"value": "a"}', "t1"),
                     _tool_call("grep", '{"value": "b"}', "t2")], "tool_calls", None)],
         pool=ToolPool({"read_file": Probe, "grep": Probe}),
         renderer=renderer)
    assert seen == [("call", "read_file"), ("call", "grep"),
                    ("result", "done:a"), ("result", "done:b")]


def test_image_followup_comes_after_all_tool_results(monkeypatch):
    outcome = _run(monkeypatch, [("", "", [
        _tool_call("image_echo", '{"source": "/tmp/a.png"}', "t1"),
        _tool_call("echo", '{"value": "b"}', "t2"),
    ], "tool_calls", None)], pool=ToolPool({"image_echo": ImageEcho, "echo": Echo}))

    assert [m["role"] for m in outcome.followup_messages] == ["tool", "tool", "user"]
    assert outcome.followup_messages[0]["tool_call_id"] == "t1"
    content = outcome.followup_messages[2]["content"]
    assert content[0]["type"] == "text"
    assert "1. /tmp/a.png" in content[0]["text"]
    assert content[1] == {"type": "image_url",
                          "image_url": {"url": "data:image/png;base64,/tmp/a.png"}}


def test_image_followup_preserves_call_order(monkeypatch):
    outcome = _run(monkeypatch, [("", "", [
        _tool_call("image_echo", '{"source": "/tmp/a.png"}', "t1"),
        _tool_call("image_echo", '{"source": "/tmp/b.png"}', "t2"),
    ], "tool_calls", None)], pool=ToolPool({"image_echo": ImageEcho}))

    content = outcome.followup_messages[-1]["content"]
    assert "1. /tmp/a.png" in content[0]["text"]
    assert "2. /tmp/b.png" in content[0]["text"]
    assert [part["image_url"]["url"] for part in content[1:]] == [
        "data:image/png;base64,/tmp/a.png",
        "data:image/png;base64,/tmp/b.png",
    ]


def test_images_not_attached_without_vision(monkeypatch):
    outcome = _run(monkeypatch, [("", "", [
        _tool_call("image_echo", '{"source": "/tmp/a.png"}', "t1"),
    ], "tool_calls", None)],
        client=StubModelClient(vision=False, max_output=100), pool=ToolPool({"image_echo": ImageEcho}))

    content = outcome.followup_messages[-1]["content"]
    assert isinstance(content, str)
    assert "/tmp/a.png" in content
    assert "vision" in content.lower()


def test_failed_image_tool_adds_no_image_followup(monkeypatch):
    outcome = _run(monkeypatch, [("", "", [
        _tool_call("broken_image", "{}", "t1"),
    ], "tool_calls", None)], pool=ToolPool({"broken_image": BrokenImageEcho}))

    assert [m["role"] for m in outcome.followup_messages] == ["tool"]


def test_request_view_uses_placeholder_without_vision(monkeypatch):
    client = StubModelClient(vision=False, max_output=100)
    history = [{"role": "user", "content": [
        {"type": "text", "text": "see image"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA"}},
    ]}]
    _run(monkeypatch, [("ok", "", [], "stop", None)], client=client, history=history)

    assert client.kwargs["messages"][1]["content"] == IMAGE_OMITTED_MESSAGE


def test_cancelled_image_tool_adds_no_image_followup(monkeypatch):
    outcome = _run(monkeypatch, [("", "", [
        _tool_call("cancelled_image", "{}", "t1"),
    ], "tool_calls", None)], pool=ToolPool({"cancelled_image": CancelledImageEcho}))

    assert [m["role"] for m in outcome.followup_messages] == ["tool"]
