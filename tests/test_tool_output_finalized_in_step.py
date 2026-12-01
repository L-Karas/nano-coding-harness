"""工具结果在 step 收尾段定型：渲染、会话与模型输入是同一份文本（超限时同一份 persisted 包裹）。"""
import asyncio
from types import SimpleNamespace

import pytest

import core.agent_step as step_mod
import core.config as config
import core.context.compact.context_compact as compact_mod
from core.agent_step import StepPolicy, StepRenderer, run_agent_step
from core.context.compact import prepare_messages
from core.runtime_context import AgentRunContext, ToolContext
from core.template import PERSIST_TOOL_MESSAGE_PREFIX
from core.tools import ToolPool
from core.tools.tool_base import BaseTool
from tests.support import StubModelClient

_TOOL_NAME = "big_echo"
_TOOL_CALL = {"id": "t1", "type": "function",
              "function": {"name": _TOOL_NAME, "arguments": "{}"}}


class BigEcho(BaseTool):
    """输出超过 2000 行 / 50KB 双上限的工具。"""

    def run(self, tctx=None):
        return "\n".join(f"row-{i:04d}-{'x' * 40}" for i in range(2500))


@pytest.fixture
def tool_results_dir(tmp_path, monkeypatch):
    """把落盘目录指向 tmp_path，避免污染真实 .nano-harness。"""
    monkeypatch.setattr(config.PATHS, "TOOL_RESULTS_DIR", tmp_path)
    return tmp_path


@pytest.fixture
def no_model_window(monkeypatch):
    """prepare_messages 不因 token 阈值进入摘要分支：本文件只验证第一层。"""
    fake = SimpleNamespace(compact_trigger_tokens=lambda: 0, compact_reserve_tokens=lambda: 0)
    monkeypatch.setattr(compact_mod, "shared_model_client", lambda: fake)
    return fake


def _run_step(monkeypatch, renderer):
    async def fake_stream(stream, on_text=None):
        return "", "", [_TOOL_CALL], "tool_calls", None

    monkeypatch.setattr(step_mod, "streaming_message", fake_stream)
    return asyncio.run(run_agent_step(
        [],
        "sys",
        client=StubModelClient(max_output=100),
        pool=ToolPool({_TOOL_NAME: BigEcho}),
        tctx=ToolContext(agent_run=AgentRunContext()),
        max_tokens=1000,
        policy=StepPolicy(use_extensions=False),
        renderer=renderer,
    ))


def test_step_renders_exactly_the_text_it_stores(monkeypatch, tool_results_dir):
    rendered = []
    renderer = StepRenderer(on_tool_result=lambda _tid, text, _err, _diff: rendered.append(text))

    outcome = _run_step(monkeypatch, renderer)

    stored = outcome.followup_messages[0]["content"]
    assert rendered == [stored], "渲染槽拿到的必须是最终写库的正文"
    assert stored.startswith(PERSIST_TOOL_MESSAGE_PREFIX) and "<saved-path>" in stored
    assert "row-2499" not in stored, "内联正文已截断，尾部只留在落盘文件里"
    saved = list(tool_results_dir.iterdir())
    assert len(saved) == 1
    assert saved[0].read_text(encoding="utf-8") == BigEcho().run()


def test_prepare_messages_keeps_finalized_message_and_bounds_legacy_one(
        monkeypatch, tool_results_dir, no_model_window):
    rendered = []
    renderer = StepRenderer(on_tool_result=lambda _tid, text, _err, _diff: rendered.append(text))
    outcome = _run_step(monkeypatch, renderer)
    stored = outcome.followup_messages[0]["content"]

    legacy = "\n".join(f"legacy-{i}" for i in range(2500))
    messages = [
        outcome.assistant_message,
        outcome.followup_messages[0],
        {"role": "tool", "tool_call_id": "legacy1", "content": legacy},
    ]
    assert asyncio.run(prepare_messages(messages)) is messages

    assert messages[1]["content"] == stored, "已定型的消息不得被二次包裹"
    assert messages[2]["content"].startswith(PERSIST_TOOL_MESSAGE_PREFIX), "旧消息仍由 prepare 兜底"
    assert len(list(tool_results_dir.iterdir())) == 2
