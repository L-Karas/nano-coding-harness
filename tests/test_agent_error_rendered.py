"""AgentRuntime LLM 调用失败必须在 TUI 上渲染错误卡：曾只把 [Error] 落进会话不渲染，
UI 表现为「输入信息后无响应」（如 API Key 401 被静默吞掉）。
错误信息与任务执行无关，不写入会话历史，只在聊天板上渲染一条 error 卡。"""
from types import SimpleNamespace

import core.agent_loop as lwi
import core.context.compact.context_compact as compact_mod
from core import interaction
from core.agent_step import StepOutcome

from tests.support import MemorySession, StubModelClient


def test_llm_failure_renders_error_card_without_session_write(monkeypatch):
    rendered = []
    notified = []
    mgr = MemorySession()

    async def _boom(*_args, **_kwargs):
        raise ValueError("bad api key")

    monkeypatch.setattr(lwi, "consume_cron_queue", lambda: [])
    monkeypatch.setattr(lwi, "inject_background_notifications", lambda: None)
    monkeypatch.setattr(lwi, "assemble_tool_pool", lambda *a, **k: SimpleNamespace(schemas=lambda: []))
    monkeypatch.setattr(lwi, "shared_model_client", StubModelClient)
    monkeypatch.setattr(lwi, "SESSION_MANAGER", mgr)
    monkeypatch.setattr(interaction, "render_error", lambda msg: rendered.append(msg))
    monkeypatch.setattr(interaction, "notify",
                        lambda msg, title, severity: notified.append((msg, title, severity)))

    runtime = lwi.AgentRuntime()  # 真 runtime：走 submit / 事件循环线程，与 UI 调用路径一致
    monkeypatch.setattr(lwi, "run_agent_step", _boom)

    runtime.run_turn()  # submit 内部阻塞至回合结束

    error_text = "[Error] ValueError: bad api key"
    assert mgr.messages == [], "错误信息不进消息历史"
    assert rendered == [error_text]
    assert notified == [], "错误改走聊天板错误卡，不再只是一闪而过的 toast"


def test_retry_limit_renders_error_card(monkeypatch):
    """截断恢复超过 max_recovery_retries：同样渲染 error 卡，不静默退出。"""
    rendered = []
    mgr = MemorySession()

    async def _length(*_args, **_kwargs):
        return StepOutcome(
            assistant_message={"role": "assistant", "content": "half"},
            followup_messages=[],
            tool_calls=[],
            finish_reason="length",
            usage={},
        )

    monkeypatch.setattr(lwi, "consume_cron_queue", lambda: [])
    monkeypatch.setattr(lwi, "inject_background_notifications", lambda: None)
    monkeypatch.setattr(lwi, "assemble_tool_pool", lambda *a, **k: SimpleNamespace(schemas=lambda: []))
    monkeypatch.setattr(lwi, "shared_model_client", StubModelClient)
    monkeypatch.setattr(lwi, "SESSION_MANAGER", mgr)
    monkeypatch.setattr(lwi, "run_agent_step", _length)
    config = SimpleNamespace(
        default_max_tokens=100,
        escalated_max_tokens=200,
        max_recovery_retries=1,
        enable_experimental_tools=False,
        auto_compact=False,  # 本用例只验证截断续写上限；关掉压缩避免读取真实模型
    )
    monkeypatch.setattr(lwi, "CONFIGMANAGER", SimpleNamespace(config=config))
    monkeypatch.setattr(compact_mod, "CONFIGMANAGER", SimpleNamespace(config=config))
    monkeypatch.setattr(interaction, "render_error", lambda msg: rendered.append(msg))

    lwi.AgentRuntime().run_turn()

    assert rendered == ["Agent exceeded maximum retry limits"]
    assert [m["content"] for m in mgr.messages].count(lwi.CONTINUATION_PROMPT) == 1, \
        "max_recovery_retries=1 应只续写一次"
    assert all("Agent exceeded" not in str(m.get("content", "")) for m in mgr.messages), \
        "错误卡不写入会话历史"
