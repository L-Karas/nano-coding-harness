"""扩展登记表：记录启动时扫描 / 注册到的扩展及其来源与加载状态。

loader 登记外部扩展（含未启用原因），builtin 注册入口登记内置扩展；TUI 的 /extensions
只读这张表，不重新解析清单；Ctrl+E 启停由 loader 改写 extension.json 后再回写登记。
进程内单例，reset() 供测试隔离与 reset_extensions() 使用。
"""
from dataclasses import dataclass
from typing import Iterable, Literal

from core.shared.logger import get_logger

# 显式名：__name__ 取末段会得到 "registry"，与 core/client/registry.py 共用 registry.log
_LOGGER = get_logger("extension_registry")

Origin = Literal["user", "builtin"]
ExtensionStatus = Literal["enabled", "disabled", "error"]


@dataclass(frozen=True)
class ExtensionInfo:
    """一条扩展登记：user = .nano-harness/extensions 下的文件夹；builtin = 内置模块。

    enabled 是有效使用状态：清单 enabled 为 true 且加载成功才为 True；禁用但加载成功的
    扩展仍保留 events，供 /extensions 展示 hooks。error 标记加载 / 注册失败；detail 只是
    失败或组合展示文案，不再承担状态判定。description 为清单里的可选展示描述（空 = 不显示）。"""

    name: str
    origin: Origin
    enabled: bool
    detail: str = ""
    events: tuple[str, ...] = ()
    description: str = ""
    error: bool = False

    @property
    def status(self) -> ExtensionStatus:
        """展示状态：已启用 / 用户禁用 / 加载或注册失败。

        Returns:
            enabled / disabled / error。
        """
        if self.error:
            return "error"
        return "enabled" if self.enabled else "disabled"



_ENTRIES: list[ExtensionInfo] = []


def record(
        name: str,
        origin: Origin,
        *,
        enabled: bool,
        detail: str = "",
        events: Iterable[str] = (),
        description: str = "",
        error: bool = False,
) -> None:
    """登记一条扩展；同名同源原地替换，不同来源同名各自保留。

    Args:
        name: 扩展名。
        origin: 来源（user / builtin）。
        enabled: 当前是否参与派发。
        detail: 失败或组合展示文案。
        events: 已注册的事件名。
        description: 清单里的可选展示描述。
        error: 是否加载 / 注册失败。
    """
    info = ExtensionInfo(
        name=name,
        origin=origin,
        enabled=enabled,
        detail=detail,
        events=_unique_events(events),
        description=description,
        error=error,
    )
    for index, existing in enumerate(_ENTRIES):
        if (existing.origin, existing.name) == (origin, name):
            _ENTRIES[index] = info
            return
    _ENTRIES.append(info)


def list_extensions() -> list[ExtensionInfo]:
    """返回排序后的快照：builtin 在前，同来源按名称（忽略大小写）排序。

    Returns:
        当前登记表的排序副本。
    """
    return sorted(_ENTRIES, key=lambda entry: (entry.origin != "builtin", entry.name.casefold()))


def reset() -> None:
    """清空登记表，供测试隔离使用。"""
    _ENTRIES.clear()


def _unique_events(events: Iterable[str]) -> tuple[str, ...]:
    """事件名按首次出现顺序去重（保留注册顺序）。

    Args:
        events: 原始事件名序列。

    Returns:
        去重后的事件名元组。
    """
    seen: set[str] = set()
    unique: list[str] = []
    for event in events:
        if event not in seen:
            seen.add(event)
            unique.append(event)
    return tuple(unique)
