"""扩展注册 API：register(api) 内缓冲注册，正常返回后由 host 一次性提交。"""
from collections.abc import Callable

from core.extension.protocol import EVENTS, Registration

__all__ = ["EVENTS", "ExtensionAPI"]


class ExtensionAPI:
    """单个外部扩展模块的参数对象：只做注册缓冲，不直接写入任何注册表。

    外部扩展只能注册 user 阶段、不能声明 fail_closed；这两项参数的入口只存在于
    内置注册用的私有子类 `_BuiltinExtensionAPI`（见 core.extension.builtin）。
    事件名、回调与阶段的校验统一在提交时进行（dispatcher.add_many）。
    """

    _builtin = False

    def __init__(self) -> None:
        """初始化空的注册缓冲。"""
        self._pending: list[Registration] = []

    @property
    def builtin(self) -> bool:
        """是否内置扩展；由 host 选择的子类决定，实例创建后不可改写。

        Returns:
            是否为内置扩展。
        """
        return type(self)._builtin

    def on(self, event: str, callback: Callable) -> None:
        """缓冲一个事件回调；参数合法性在提交时统一校验。

        Args:
            event: 事件名（EVENTS 之一）。
            callback: 同步或异步回调；接收对应事件上下文。
        """
        self._pending.append(Registration(event, callback))

    def _commit(self) -> list[Registration]:
        """host 提交入口：返回全部缓冲的注册并清空缓冲。

        Returns:
            本轮缓冲的注册记录列表。
        """
        pending, self._pending = self._pending, []
        return pending
