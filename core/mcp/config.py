"""MCP 配置文件：读取、结构校验，以及三个 UI 入口（配置 / 启用 / 删除）。

这里只处理 `.mcp.json` 的 dict 形态；连接本身归 `client_manager` 与 `runtime`。落盘后只发一次
「重读」通知就返回，断开 / 重连在 MCP loop 后台完成。
"""
import json

from core.config import PATHS
from core.shared.file_io import atomic_write_text
from core.shared.logger import get_logger
from . import transport

# 显式命名：`__name__` 的末段是 `config`，会与 core/config.py 共用 config.log
_LOGGER = get_logger("mcp_config")


def read_config() -> dict:
    """读取 MCP 配置文件。

    Returns:
        解析后的配置对象。

    Raises:
        FileNotFoundError: 配置文件不存在。
    """
    if not PATHS.MCP_CONFIG_FILE.exists():
        raise FileNotFoundError(f"MCP server config file not found at {PATHS.MCP_CONFIG_FILE}")
    try:
        return json.loads(PATHS.MCP_CONFIG_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        _LOGGER.exception(f"[MCP Config] invalid JSON: {PATHS.MCP_CONFIG_FILE}")
        raise


def validate_config(configs: dict) -> None:
    """校验 mcpServers 配置格式。

    Args:
        configs: 完整配置对象。

    Raises:
        ValueError: 配置为空、结构非法或某个 server 字段不合规。
    """
    if not configs:
        raise ValueError("MCP server config empty")
    if not isinstance(configs, dict):
        _LOGGER.warning(f"[MCP Config] invalid config object type={type(configs).__name__}")
        raise ValueError("MCP server config invalid")
    servers = configs.get("mcpServers")
    if not isinstance(servers, dict):
        _LOGGER.warning(f"[MCP Config] invalid mcpServers type={type(servers).__name__}")
        raise ValueError("MCP server config invalid")
    for server_name, server_config in servers.items():
        # 与 transport.build_server_params 同源：必填键齐全、可选键 / enabled 之外无多余键才算合法
        transport_type = transport.get_transport_type(server_config)
        required, optional = transport.TRANSPORT_CONFIG_KEYS.get(transport_type, (set(), set()))
        keys = set(server_config) if isinstance(server_config, dict) else set()
        valid = bool(required) and required <= keys <= required | optional | {"enabled"}
        if valid and "enabled" in server_config and not isinstance(server_config["enabled"], bool):
            valid = False
        if not valid:
            _LOGGER.warning(
                f"[MCP Config] invalid server entry name={server_name} "
                f"keys={sorted(keys)} transport={transport_type}")
            raise ValueError("MCP server config invalid")


def is_enabled(config: object) -> bool:
    """server 是否启用：缺省 True；只有显式 False 才视为禁用。

    Args:
        config: 单个 server 配置。

    Returns:
        是否启用。
    """
    return not isinstance(config, dict) or config.get("enabled", True) is not False


def configure_mcp_server(mcp_configs: str) -> tuple[bool, str]:
    """合并写入 MCP server 配置。

    Args:
        mcp_configs: JSON 字符串，形如 {"mcpServers": {...}}。

    Returns:
        (是否成功, 可直接展示的信息)。
    """
    try:
        new_servers = json.loads(mcp_configs)
        validate_config(new_servers)
        configs = read_config()
        servers = configs.get("mcpServers", {})
        for server_name, server_config in new_servers["mcpServers"].items():
            old_config = servers.get(server_name)
            # 表单纯改连接参数时不应悄悄把禁用的 server 打开：新负载没带 enabled 就保留旧状态
            if (isinstance(old_config, dict) and "enabled" not in server_config
                and "enabled" in old_config):
                server_config = {**server_config, "enabled": old_config["enabled"]}
            servers[server_name] = server_config
        configs["mcpServers"] = servers
        _save_config(configs)
        _LOGGER.info(f"[MCP Config] configured servers={sorted(new_servers['mcpServers'])} "
                     f"total={len(servers)}")
        return True, "Configured MCP Servers"
    except (ValueError, json.JSONDecodeError) as e:
        _LOGGER.warning(f"[MCP Config] configure rejected: {e}")
        return False, str(e)
    except Exception as e:
        _LOGGER.exception("[MCP Config] configure failed")
        return False, str(e)


def set_mcp_server_enabled(mcp_server_name: str, enabled: bool) -> tuple[bool, str]:
    """切换一个已有 server 的启用状态；配置条目保留，连接迁移交给 MCP loop。

    Args:
        mcp_server_name: server 名。
        enabled: 目标启用状态。

    Returns:
        (是否成功, 可直接展示的信息)。
    """
    try:
        configs = read_config()
        servers = configs.get("mcpServers", {})
        if mcp_server_name not in servers:
            _LOGGER.warning(
                f"[MCP Config] enable/disable rejected, unknown server={mcp_server_name}")
            return False, f"MCP server {mcp_server_name} not found"
        server_config = dict(servers[mcp_server_name])
        if enabled:
            server_config.pop("enabled", None)  # 缺省即启用，不把 true 写进配置
            action = "Enabled"
        else:
            server_config["enabled"] = False
            action = "Disabled"
        servers[mcp_server_name] = server_config
        _save_config(configs)
        _LOGGER.info(f"[MCP Config] server={mcp_server_name} enabled={enabled}")
        return True, f"{action} MCP server '{mcp_server_name}'"
    except Exception as e:
        _LOGGER.warning(
            f"[MCP Config] set enabled failed server={mcp_server_name} "
            f"err={type(e).__name__}: {e}", exc_info=True)
        return False, f"Set mcp server state error: {e}"


def unconfigure_mcp_server(mcp_server_name: str) -> tuple[bool, str]:
    """从配置中删除一个 MCP server。

    Args:
        mcp_server_name: 要删除的 server 名。

    Returns:
        (是否成功, 可直接展示的信息)。
    """
    try:
        configs = read_config()
        servers = configs.get("mcpServers", {})
        if mcp_server_name not in servers:
            _LOGGER.warning(f"[MCP Config] unconfigure rejected, unknown server={mcp_server_name}")
            return False, f"MCP server {mcp_server_name} not found"
        servers.pop(mcp_server_name)
        _save_config(configs)
        _LOGGER.info(f"[MCP Config] server={mcp_server_name} removed")
        return True, "Unconfigured MCP Servers"
    except Exception as e:
        _LOGGER.warning(
            f"[MCP Config] unconfigure failed server={mcp_server_name} "
            f"err={type(e).__name__}: {e}", exc_info=True)
        return False, f"Unconfigure mcp server error: {e}"


def _save_config(configs: dict) -> None:
    """三个入口共用的落盘 + 通知：写完即返回，不在写盘路径上等建连。

    原子写保证不会留下半截配置（写到临时文件再 replace）。

    Args:
        configs: 要写入的完整配置对象。
    """
    atomic_write_text(PATHS.MCP_CONFIG_FILE, json.dumps(configs, ensure_ascii=False, indent=4))
    from .runtime import reload_live_config_in_background  # 延迟导入：避免 config ⇄ runtime 模块级环
    reload_live_config_in_background()
    _LOGGER.info(f"[MCP Config] saved {PATHS.MCP_CONFIG_FILE} "
                 f"servers={len(configs.get('mcpServers', {}))}, reload requested")
