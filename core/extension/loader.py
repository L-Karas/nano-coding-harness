"""扩展加载器：读取 .nano-harness/extensions 下的扩展包，统一注册并按清单开关派发。

每个扩展是一个含 extension.json 与 __init__.py 的目录；register(api) 通过
ExtensionAPI 缓冲注册，正常返回后由 host 一次性提交到派发器，失败则整体作废（原子性）。
清单合法即加载注册；extension.json.enabled 只控制是否派发，便于 /extensions 即时启停。
"""
import inspect
import json
import sys
from dataclasses import dataclass
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from typing import NamedTuple

import core.extension.dispatcher as dispatcher
import core.extension.registry as registry
from core.config import PATHS
from core.extension.api import ExtensionAPI
from core.extension.host import commit_extension
from core.shared.file_io import atomic_write_text
from core.shared.logger import get_logger

_LOGGER = get_logger(__name__)

_LOADED = False
_LOADING = False
_ENTRIES: dict[str, "_LoadedExtension"] = {}


@dataclass
class _LoadedExtension:
    """一个已扫描扩展的内存记录：派发开关与 /extensions 展示都由它派生。

    enabled 是清单声明 / 启停写盘后的启用状态，None 表示清单不可用（缺失 / 非法）；
    error 非空表示清单非法或加载 / 注册失败（events 为空、不参与派发）；
    description 是加载时清单里声明的描述，启停不改写它。
    """

    folder: Path
    description: str
    enabled: bool | None = None
    error: str = ""
    events: tuple[str, ...] = ()


class _ManifestState(NamedTuple):
    """清单扫描结果：reason 为 None 表示清单合法；data 为解析后的完整清单。"""

    reason: str | None
    description: str
    enabled: bool
    data: dict


def _publish(name: str, entry: _LoadedExtension) -> None:
    """把内存记录投影到 registry：展示状态与失败文案只在这里拼装。

    Args:
        name: 扩展目录名。
        entry: 已扫描扩展的内存记录。
    """
    registry.record(
        name,
        "user",
        enabled=entry.enabled is True and not entry.error,
        detail=_detail(entry.error, entry.enabled),
        events=entry.events,
        description=entry.description,
        error=bool(entry.error),
    )


def _detail(error: str, enabled: bool | None) -> str:
    """失败文案：清单声明禁用时同时保留用户关闭状态；无失败时为空串。

    Args:
        error: 失败原因；空串表示加载成功。
        enabled: 启用状态；None 表示清单不可用。

    Returns:
        展示文案。
    """
    if not error:
        return ""
    return f"disabled · {error}" if enabled is False else error


@dataclass(frozen=True)
class ToggleResult:
    """一次启停操作的结果；状态与展示信息分开，调用方不需要再推导。"""

    ok: bool
    message: str
    warning: bool = False


def load_extensions(directory: Path | None = None) -> None:
    """加载全部扩展；进程内幂等，重复调用直接返回。

    清单合法的扩展无论 enabled 都会 import + register（保持注册顺序稳定），
    enabled 决定模块是否参与派发；清单缺失 / 非法仍按未加载处理。
    目录级异常时允许调用方重试：已处理过的文件夹会跳过，避免重复注册。
    重入（扩展在 import / register 期间再次调用本函数）直接返回：当前目录尚未
    写入 `_ENTRIES`，重入扫描会把它再注册一遍。

    Args:
        directory: 扩展根目录；省略时使用 PATHS.EXTENSION_DIR。
    """
    global _LOADED, _LOADING
    if _LOADED or _LOADING:
        return
    _LOADING = True
    try:
        target = directory or PATHS.EXTENSION_DIR
        if not target.exists():
            _LOGGER.info(f"[Extension Load] extension dir not found, nothing to load: {target}")
            _LOADED = True
            return

        # todo: 回调顺序与扩展文件夹名相关，应由用户控制
        for folder in sorted(target.iterdir()):
            if not folder.is_dir() or folder.name.startswith("_"):
                continue
            if folder.name in _ENTRIES:
                continue
            _load_folder(folder)
        _LOADED = True
    except Exception:
        _LOGGER.exception(
            f"[Extension Load] scan aborted, _LOADED stays False for retry: "
            f"{directory or PATHS.EXTENSION_DIR}")
        raise
    finally:
        _LOADING = False


def _load_folder(folder: Path) -> None:
    """扫描并登记单个扩展目录；清单非法或加载失败只影响本目录。

    Args:
        folder: 扩展目录。
    """
    manifest = _manifest_state(folder)
    if manifest.reason is not None:
        entry = _LoadedExtension(folder, manifest.description, error=manifest.reason)
    else:
        try:
            events = _load_extension(folder)
        except Exception:
            _LOGGER.exception(
                f"[Extension Load] load failed, extension isolated: {folder.name}")
            entry = _LoadedExtension(folder, manifest.description, error="load failed")
        else:
            if events is None:
                entry = _LoadedExtension(
                    folder, manifest.description, error="missing register(api)")
            else:
                entry = _LoadedExtension(
                    folder, manifest.description, events=tuple(events))
                dispatcher._set_module_enabled(_module_name(folder.name), manifest.enabled)
        entry.enabled = manifest.enabled
    _ENTRIES[folder.name] = entry
    _publish(folder.name, entry)


def reset() -> None:
    """清空加载状态，供测试隔离使用；同时移除已加载的扩展模块。"""
    global _LOADED, _LOADING
    _LOADED = False
    _LOADING = False
    for name in [name for name in sys.modules if name.startswith("nano_extension_")]:
        sys.modules.pop(name, None)
    _ENTRIES.clear()


def toggle_extension(name: str) -> ToggleResult:
    """翻转一个扩展的 enabled，并即时切换派发开关。

    Args:
        name: 扩展目录名。

    Returns:
        启停操作结果；扩展未加载时 ok=False。
    """
    entry = _ENTRIES.get(name)
    if entry is None:
        _LOGGER.warning(f"[Extension Toggle] name={name} rejected: not loaded in this session")
        return ToggleResult(
            False,
            f"Extension '{name}' was not loaded in this session; restart to load it",
        )
    state = _manifest_state(entry.folder)
    if state.reason is not None:
        _LOGGER.warning(f"[Extension Toggle] name={name} rejected: manifest invalid, "
                        f"reason={state.reason}")
        return ToggleResult(False, f"Cannot toggle '{name}': {state.reason}")
    return _apply_enabled(name, entry, state, not state.enabled)


def _apply_enabled(
        name: str,
        entry: _LoadedExtension,
        state: _ManifestState,
        enabled: bool,
) -> ToggleResult:
    """写入 enabled 并在写盘成功后切换派发；失败时不改变运行态。

    Args:
        name: 扩展目录名。
        entry: 该扩展的内存记录。
        state: 当前清单状态。
        enabled: 目标启用状态。

    Returns:
        启停操作结果。
    """
    data = {**state.data, "enabled": bool(enabled)}
    try:
        _write_manifest(entry.folder / "extension.json", data)
    except Exception as exc:  # 文件系统 / 编码错误都回滚，不能让 UI 动作抛穿
        _LOGGER.exception(
            f"[Extension Manifest] write failed name={name} "
            f"path={entry.folder / 'extension.json'}")
        return ToggleResult(False, f"Failed to save extension state: {exc}")

    entry.enabled = bool(enabled)
    if not entry.error:
        dispatcher._set_module_enabled(_module_name(name), bool(enabled))
        _publish(name, entry)
        action = "Enabled" if enabled else "Disabled"
        _LOGGER.info(
            f"[Extension Toggle] name={name} enabled={enabled} events={len(entry.events)}")
        return ToggleResult(True, f"{action} extension '{name}'")

    # 加载失败的扩展只写盘与更新登记：仍不参与派发
    _publish(name, entry)
    if enabled:
        _LOGGER.warning(f"[Extension Toggle] name={name} enable requested but module failed to load: "
                        f"{entry.error}")
        return ToggleResult(
            True,
            f"Set extension '{name}' to enabled, but it still fails to load: {entry.error}",
            warning=True,
        )
    return ToggleResult(True, f"Disabled extension '{name}'")


def _manifest_state(folder: Path) -> _ManifestState:
    """解析清单：reason=None 表示合法；enabled 为严格布尔 true 的使用开关。

    描述与完整 data 在清单解析成功后一并返回；缺清单 / 非法清单返回空串与空 dict。

    Args:
        folder: 扩展目录路径。

    Returns:
        每次调用都返回 _ManifestState；reason 为 None 表示清单可解析，enabled 仅在
        enabled 严格为 true 时为 True；reason 非 None 时 description 为空串、data 为空 dict。
    """
    manifest = folder / "extension.json"
    if not manifest.exists():
        _LOGGER.warning(
            f"[Extension Manifest] extension.json missing, folder skipped: {folder.name}")
        return _ManifestState("missing extension.json", "", False, {})
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except Exception:
        _LOGGER.exception(
            f"[Extension Manifest] extension.json parse failed, folder skipped: {folder.name}")
        return _ManifestState("invalid extension.json", "", False, {})
    if not isinstance(data, dict):
        _LOGGER.error(
            f"[Extension Manifest] extension.json must be object, got {type(data).__name__}, "
            f"folder skipped: {folder.name}")
        return _ManifestState("invalid extension.json", "", False, {})
    description = _manifest_description(data.get("description"), folder.name)
    enabled = data.get("enabled") is True
    if not enabled:
        _LOGGER.debug(
            f"[Extension Load] enabled is not exactly True, registered but not dispatched: "
            f"{folder.name}")
    return _ManifestState(None, description, enabled, data)


def _manifest_description(value: object, folder_name: str) -> str:
    """可选展示描述：仅接受字符串；空串 / 非字符串视为无描述，连续空白折叠成单空格。

    Args:
        value: 清单中的 description 字段。
        folder_name: 扩展目录名，用于日志。

    Returns:
        折叠空白后的描述；无有效描述时为空字符串。
    """
    if value is None:
        return ""
    if not isinstance(value, str):
        _LOGGER.warning(
            f"[Extension Manifest] description is not a string, ignored: {folder_name}")
        return ""
    return " ".join(value.split())


def _module_name(folder_name: str) -> str:
    """扩展目录名 → 进程内模块名。

    Args:
        folder_name: 扩展目录名。

    Returns:
        进程内模块名。
    """
    return f"nano_extension_{folder_name}"


def _write_manifest(path: Path, data: dict) -> None:
    """原子写回 extension.json：保留全部字段与键顺序，规范化 indent=4。

    Args:
        path: 清单文件路径。
        data: 完整清单数据。
    """
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=4) + "\n")


def _load_extension(folder: Path) -> list[str] | None:
    """按包加载单个扩展；register 失败时回滚并上抛，缺 register 返回 None。

    Args:
        folder: 扩展目录路径。

    Returns:
        已注册事件名列表；缺少可调用 register 时返回 None。

    Raises:
        TypeError: register(api) 不是同步函数。
        Exception: 模块导入 / register 调用 / 提交注册失败（原样上抛）。
    """
    module_name = _module_name(folder.name)
    try:
        spec = spec_from_file_location(
            module_name,
            folder / "__init__.py",
            submodule_search_locations=[str(folder)],
        )
        module = module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)

        register = getattr(module, "register", None)
        if not callable(register):
            _LOGGER.warning(f"[Extension Load] no callable register(api), folder skipped: {folder.name}")
            return None
        if inspect.iscoroutinefunction(register):
            raise TypeError("register(api) 必须是同步函数")

        api = ExtensionAPI()
        result = register(api)
        if inspect.isawaitable(result):
            if inspect.iscoroutine(result):
                result.close()
            raise TypeError("register(api) 必须是同步函数")
        registered = commit_extension(api, module_name)
        _LOGGER.info(
            f"[Extension Load] loaded {folder.name} (registered {len(registered)} callback(s))")
        return [registration.event for registration in registered]
    except Exception:
        _purge_modules(module_name)
        raise


def _purge_modules(module_name: str) -> None:
    """移除扩展主模块及其子模块，避免失败 / reset 后残留旧代码。

    Args:
        module_name: 扩展模块名。
    """
    for name in [name for name in sys.modules
                 if name == module_name or name.startswith(f"{module_name}.")]:
        sys.modules.pop(name, None)
