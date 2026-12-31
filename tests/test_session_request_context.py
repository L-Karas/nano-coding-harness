"""请求上下文记录（ADR-0018）：RequestContext 的会话文件首行记录存取 / 未变化不重写 / 全量重写保留 /
fork 不继承；agent_step 在 StepPolicy.record_request_context 开启时（主循环）于 before_llm 之后、调用
模型之前把请求上下文写入当前会话（子代理不记录）；agent_loop 不向 step 传回调参数。"""
import asyncio
import inspect
import json

import pytest

import core.agent_loop as agent_loop_mod
import core.agent_step as step_mod
import core.config as config
from core.agent_step import StepPolicy, StepRenderer, run_agent_step
from core.context.request_context import REQUEST_CONTEXT_RECORD_TYPE, RequestContext
from core.extension.dispatcher import add as add_hook
from core.runtime_context import AgentRunContext, ToolContext
from core.tools import ToolPool
from core.tools.tool_base import BaseTool
from tests.support import MemorySession, StubModelClient

pytestmark = pytest.mark.usefixtures("full_extension_registry")

TOOLS = [{"type": "function", "function": {"name": "t", "parameters": {}}}]


def _context(**overrides) -> RequestContext:
    """请求上下文的测试样本（默认内容 + 覆盖字段）。"""
    fields = {
        "system_prompt": "SYS PROMPT",
        "tools": TOOLS,
        "provider": "p",
        "model": "m",
        "thinking_level": "high",
        "max_tokens": 1234,
    }
    fields.update(overrides)
    return RequestContext(**fields)


class _Echo(BaseTool):
    """测试工具。"""

    def run(self, tctx=None):
        return "echo"


def _session_path(manager):
    return config.PATHS.SESSION_DIR / manager.current_session


def _records(manager):
    """当前会话文件 → 逐行解析出的 JSON 记录列表（不含首行 session_meta 记录）。"""
    records = [json.loads(line) for line in _session_path(manager).read_text(encoding="utf-8").splitlines()]
    return [record for record in records if record.get("type") != "session_meta"]


# ---------- SessionManager：会话文件首行的请求上下文记录 ----------

def test_save_request_context_writes_record_at_file_head(session_manager):
    session_manager.add_message({"role": "user", "content": "hi"})
    assert session_manager.save_request_context(_context()) is True

    records = _records(session_manager)
    assert records[0]["type"] == REQUEST_CONTEXT_RECORD_TYPE
    assert records[0]["system_prompt"] == "SYS PROMPT"
    assert records[0]["tools"] == TOOLS
    assert records[0]["provider"] == "p" and records[0]["model"] == "m"
    assert records[0]["thinking_level"] == "high" and records[0]["max_tokens"] == 1234
    assert records[0]["captured_at"]
    assert [record["role"] for record in records[1:]] == ["user"], "记录行不进 messages"


def test_load_session_returns_request_context(session_manager):
    session_manager.add_message({"role": "user", "content": "hi"})
    session_manager.save_request_context(_context())
    session = session_manager.load_session()
    assert session is not None
    assert session.request_context == _context(captured_at=session.request_context.captured_at)
    assert session.request_context.system_prompt == "SYS PROMPT"
    assert session.request_context.model == "m"
    assert [message.content for message in session.messages] == ["hi"]


def test_request_context_from_record_defaults_missing_fields():
    record = RequestContext.from_record({"type": REQUEST_CONTEXT_RECORD_TYPE, "system_prompt": "S",
                                         "tools": ["not-a-dict"]})
    assert record.system_prompt == "S" and record.tools == []
    assert record.provider == "" and record.model == "" and record.max_tokens == 0


def test_request_context_from_record_tolerates_invalid_max_tokens():
    """坏记录的数值字段按 0 处理：单条记录不得导致整份会话加载失败。"""
    record = RequestContext.from_record({"type": REQUEST_CONTEXT_RECORD_TYPE, "max_tokens": "not-a-number"})
    assert record.max_tokens == 0


def test_unchanged_context_does_not_rewrite_file(session_manager):
    session_manager.add_message({"role": "user", "content": "hi"})
    session_manager.save_request_context(_context())
    before = _session_path(session_manager).read_text(encoding="utf-8")

    assert session_manager.save_request_context(_context()) is True
    assert _session_path(session_manager).read_text(encoding="utf-8") == before

    assert session_manager.save_request_context(_context(system_prompt="SYS 2")) is True
    records = _records(session_manager)
    assert records[0]["system_prompt"] == "SYS 2"


def test_update_messages_keeps_request_context(session_manager):
    session_manager.add_message({"role": "user", "content": "hi"})
    session_manager.save_request_context(_context())
    session_manager.update_messages(session_manager.load_messages())  # /compact 等全量重写路径

    records = _records(session_manager)
    assert records[0]["type"] == REQUEST_CONTEXT_RECORD_TYPE
    assert session_manager.load_session().request_context.system_prompt == "SYS PROMPT"


def test_session_meta_line_omits_request_context(session_manager):
    """首行 session_meta 只放元数据：请求上下文记录独立成行，不混进 meta。"""
    session_manager.add_message({"role": "user", "content": "hi"})
    session_manager.save_request_context(_context())
    session_manager.add_message({"role": "assistant", "content": "ok"})  # 追加消息（内存里有记录）
    meta_line = _session_path(session_manager).read_text(encoding="utf-8").splitlines()[0]
    meta = json.loads(meta_line)
    assert meta["type"] == "session_meta" and "request_context" not in meta
    assert meta["title"] == "hi"


def test_save_request_context_without_current_session_returns_false(session_manager):
    assert session_manager.save_request_context(_context()) is False


def test_load_session_skips_unknown_record_lines(session_manager):
    session_manager.add_message({"role": "user", "content": "hi"})
    path = _session_path(session_manager)
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join(['{"type": "something_else"}', *lines]) + "\n", encoding="utf-8")

    session = session_manager.load_session()
    assert session is not None and [message.content for message in session.messages] == ["hi"]
    assert session.request_context is None


def test_fork_does_not_inherit_request_context(session_manager):
    session_manager.add_message({"role": "user", "content": "first"})
    session_manager.add_message({"role": "assistant", "content": "reply"})
    session_manager.save_request_context(_context())
    source_id = session_manager.current_session
    second_id = session_manager.load_messages()[1].id

    forked = session_manager.fork_session(second_id)
    assert forked is not None and forked.id != source_id
    assert forked.request_context is None
    forked_session = session_manager.load_session()
    assert forked_session is not None and forked_session.request_context is None
    assert session_manager.load_session(source_id).request_context.model == "m"  # 原会话记录保留


# ---------- agent_step：policy.record_request_context 开启时写请求上下文记录 ----------

class _RecordingSession(MemorySession):
    """记录 ``save_request_context`` 调用的会话替身。"""

    def __init__(self):
        super().__init__()
        self.saved: list[RequestContext] = []

    def save_request_context(self, context):
        self.saved.append(context)
        return True


def _run_step(monkeypatch, *, renderer=None, history=None, system_prompt="ORIGINAL SYSTEM",
              max_tokens=1000, record_request_context=True, manager=None):
    async def fake_stream(stream, on_text=None):
        return ("done", "", [], "stop", None)

    monkeypatch.setattr(step_mod, "streaming_message", fake_stream)
    manager = manager if manager is not None else _RecordingSession()
    monkeypatch.setattr(step_mod, "SESSION_MANAGER", manager)
    pool = ToolPool({"_echo": _Echo})
    client = StubModelClient(max_output=100)
    outcome = asyncio.run(run_agent_step(
        history if history is not None else [{"role": "user", "content": "hi"}],
        system_prompt,
        client=client,
        pool=pool,
        tctx=ToolContext(agent_run=AgentRunContext()),
        max_tokens=max_tokens,
        policy=StepPolicy(use_extensions=True, record_request_context=record_request_context),
        renderer=renderer or StepRenderer(),
    ))
    return outcome, pool, manager


def test_step_records_request_context_after_before_llm(monkeypatch):
    def rewrite(ctx):
        ctx.messages[0]["content"] = "REWRITTEN SYSTEM"

    add_hook("before_llm", rewrite, "test")
    _outcome, pool, manager = _run_step(monkeypatch)

    assert len(manager.saved) == 1
    request = manager.saved[0]
    assert request.system_prompt == "REWRITTEN SYSTEM", "应在 before_llm 之后记录扩展改写结果"
    assert request.tools == pool.schemas()
    assert request.max_tokens == 100, "max_tokens 应是钳制后实际发送的值"
    assert request.provider == "test"
    assert request.model == "" and request.thinking_level == ""


def test_step_does_not_record_when_before_llm_aborts(monkeypatch):
    add_hook("before_llm", lambda ctx: ctx.abort("stop here"), "test")
    outcome, _pool, manager = _run_step(monkeypatch)
    assert outcome.aborted is True
    assert manager.saved == []


def test_step_does_not_record_without_policy_flag(monkeypatch):
    """子代理的 StepPolicy 不开启 record_request_context：不写记录，不得覆盖主会话的 system prompt / 工具。"""
    _outcome, _pool, manager = _run_step(monkeypatch, record_request_context=False)
    assert manager.saved == []


def test_record_failure_is_ignored(monkeypatch):
    manager = _RecordingSession()

    def boom(_context):
        raise ValueError("save failed")

    manager.save_request_context = boom
    outcome, _pool, _manager = _run_step(monkeypatch, manager=manager)
    assert outcome.aborted is False
    assert outcome.assistant_message["content"] == "done", "记录失败不得影响模型调用"


def test_step_writes_request_context_record_to_session_file(session_manager, monkeypatch):
    session_manager.add_message({"role": "user", "content": "hi"})
    _run_step(monkeypatch, manager=session_manager)
    record = session_manager.load_session().request_context
    assert record.system_prompt == "ORIGINAL SYSTEM" and record.max_tokens == 100


def test_step_and_renderer_have_no_request_callback():
    """请求上下文记录在 step 内部完成：渲染槽与 run_agent_step 都不承载回调参数。"""
    assert not hasattr(StepRenderer(), "on_request")
    assert "on_request" not in inspect.signature(run_agent_step).parameters


# ---------- agent_loop 接线 ----------

def test_agent_loop_step_call_has_no_request_callback(monkeypatch):
    """主循环不向 run_agent_step 传回调参数：记录由 step 按 policy.record_request_context 自己完成。"""
    mgr = MemorySession([{"role": "user", "content": "hi"}])
    captured: dict = {}

    async def fake_step(messages, system_prompt, **kwargs):
        captured.update(kwargs)
        return step_mod.StepOutcome(assistant_message={"role": "assistant", "content": "ok"},
                                    followup_messages=[], tool_calls=[], finish_reason="stop")

    async def identity(messages, ctx, client=None):
        return messages

    monkeypatch.setattr(agent_loop_mod, "consume_cron_queue", lambda: [])
    monkeypatch.setattr(agent_loop_mod, "inject_background_notifications", lambda: None)
    monkeypatch.setattr(agent_loop_mod, "SESSION_MANAGER", mgr)
    monkeypatch.setattr(agent_loop_mod, "assemble_tool_pool", lambda *a, **k: ToolPool({}))
    monkeypatch.setattr(agent_loop_mod, "shared_model_client", lambda: StubModelClient())
    monkeypatch.setattr(agent_loop_mod, "prepare_messages", identity)
    monkeypatch.setattr(agent_loop_mod, "run_agent_step", fake_step)

    asyncio.run(agent_loop_mod.AgentRuntime().run(AgentRunContext()))

    assert "on_request" not in captured, "请求上下文记录由 step 内部完成，主循环不再传回调"
    assert not hasattr(captured["renderer"], "on_request"), "渲染槽不得承载请求上下文回调"
    assert captured["policy"].record_request_context is True, "主循环策略开启请求上下文记录"
