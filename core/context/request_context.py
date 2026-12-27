"""请求上下文记录（ADR-0018）：会话文件首行 ``{"type": "request_context", ...}`` 的类型与序列化。

记录内容：最近一次模型请求的 system prompt / 工具 schema / 模型与调用参数。生产方是
``core/agent_step.py``，存储方是 ``core/context/session/session.py``，消费方是 ``core/export/exporter.py``
（``/export``）；记录不进 messages 历史。
"""
from dataclasses import dataclass, field

REQUEST_CONTEXT_RECORD_TYPE = "request_context"  # 会话文件里请求上下文记录行的 type


@dataclass(frozen=True)
class RequestContext:
    """最近一次模型请求的上下文：system prompt / 工具 schema / 模型与调用参数。"""
    system_prompt: str = ""
    tools: list[dict] = field(default_factory=list)
    provider: str = ""
    model: str = ""
    thinking_level: str = ""
    max_tokens: int = 0
    captured_at: str = ""  # 内容变化时的本地时间；空串表示尚未落盘（save_request_context 补齐）

    def to_record(self) -> dict:
        """会话文件首行记录 dict（含 ``type`` 与 ``captured_at``）。

        Returns:
            JSON 可序列化的记录 dict。
        """
        return {
            "type": REQUEST_CONTEXT_RECORD_TYPE,
            "captured_at": self.captured_at,
            "system_prompt": self.system_prompt,
            "tools": list(self.tools),
            "provider": self.provider,
            "model": self.model,
            "thinking_level": self.thinking_level,
            "max_tokens": self.max_tokens,
        }

    @classmethod
    def from_record(cls, record: dict) -> "RequestContext":
        """从会话文件的记录行还原（缺字段取默认值，字段无法解析时按空值处理，不抛异常）。

        Args:
            record: 已解析的 JSON 记录行。

        Returns:
            请求上下文。
        """
        try:
            max_tokens = int(record.get("max_tokens") or 0)
        except (TypeError, ValueError):
            max_tokens = 0  # 单条坏记录不得让整份会话加载失败
        return cls(
            system_prompt=str(record.get("system_prompt") or ""),
            tools=[tool for tool in (record.get("tools") or []) if isinstance(tool, dict)],
            provider=str(record.get("provider") or ""),
            model=str(record.get("model") or ""),
            thinking_level=str(record.get("thinking_level") or ""),
            max_tokens=max_tokens,
            captured_at=str(record.get("captured_at") or ""),
        )
