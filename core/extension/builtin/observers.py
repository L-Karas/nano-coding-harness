"""内置观察者扩展：记录工具调用，只读上下文、不参与裁决。

迁移自旧 hook 的 tool_call_log_hook；以 observer 阶段注册，先于权限门执行，
因此被拦下的调用同样有日志。
"""
from typing import TYPE_CHECKING

from core.extension.context import BeforeToolContext
from core.shared.logger import get_logger, preview

if TYPE_CHECKING:
    from core.extension.builtin import _BuiltinExtensionAPI

_LOGGER = get_logger(__name__)


def tool_call_log_hook(ctx: BeforeToolContext) -> None:
    """记录一次工具调用的名称与参数（preview 摘要，敏感键脱敏）。

    Args:
        ctx: before_tool 事件上下文。
    """
    _LOGGER.info(f"[HOOK] call tool {ctx.tool_name} args={preview(ctx.args)}")


def register(api: "_BuiltinExtensionAPI") -> None:
    """注册调用日志观察者：observer 阶段对裁决无副作用。

    Args:
        api: 内置扩展注册缓冲对象。
    """
    api.on("before_tool", tool_call_log_hook, stage="observer")
