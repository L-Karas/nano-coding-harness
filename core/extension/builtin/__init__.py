"""内置扩展：权限门与观察者（由 bootstrap 显式注册，不走外部扩展扫描）。

单次调用契约：`register_builtin_extensions` 由 bootstrap 在启动时调用一次；
测试需先 `reset_extensions()` 清空注册表再调用，避免重复注册产生重复回调与票。
"""
from typing import Callable

from core.config import PATHS
from core.extension.api import ExtensionAPI
from core.extension.host import commit_extension
from core.extension.protocol import Registration
import core.extension.registry as registry
from core.extension.builtin import observers, permission
from core.extension.builtin.permission import Rules, load_rules


class _BuiltinExtensionAPI(ExtensionAPI):
    """内置注册入口私有的身份；外部扩展的公开接口里没有 builtin / stage / fail_closed 入口。"""

    _builtin = True

    def on(
        self,
        event: str,
        callback: Callable,
        *,
        stage: str = "user",
        fail_closed: bool = False,
    ) -> None:
        """缓冲一个内置回调；可指定派发阶段与失败语义。

        Args:
            event: 事件名（EVENTS 之一）。
            callback: 同步或异步回调；接收对应事件上下文。
            stage: 派发阶段（user / observer / gate）。
            fail_closed: 回调异常时是否短路为拒绝。
        """
        self._pending.append(Registration(event, callback, stage, fail_closed))


def register_builtin_extensions(*, rules: Rules | None = None) -> None:
    """注册内置观察者与权限门；rules 为 None 时从 .permissions.json 加载。

    先登记 observers、后登记 permission；实际派发顺序由 stage 决定（observer 先于 gate）。

    Args:
        rules: 权限规则；None 时从 PATHS.PERMISSION_FILE 加载。
    """
    if rules is None:
        rules = load_rules(PATHS.PERMISSION_FILE)
    _register("builtin:observers", observers.register)
    _register("builtin:permission", lambda api: permission.register(api, rules))


def _register(module_name: str, register: Callable[["_BuiltinExtensionAPI"], None]) -> None:
    """用内置模式缓冲注册一个扩展，正常返回后一次性提交到派发器并登记。

    Args:
        module_name: 注册来源模块名。
        register: 接收 ExtensionAPI 的注册函数。
    """
    api = _BuiltinExtensionAPI()
    register(api)
    registered = commit_extension(api, module_name)
    registry.record(
        module_name.removeprefix("builtin:"),
        "builtin",
        enabled=True,
        events=[registration.event for registration in registered],
    )
