"""测试进程初始化：与生产 core.bootstrap 同源，但不启动 cron 后台线程。

各测试模块在导入期就会调用 get_logger() 写日志、读模型注册表；这里先建 .nano-harness，
再加载内置扩展 / 技能 / 模型注册表，使测试环境与运行进程的默认状态一致。
空规则注册内置扩展：测试不依赖工作目录下的 .permissions.json。
"""
import atexit
import io
import logging
import os
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

import core.config as config
from core.shared.daily_log_handler import DailyFileHandler
from core.shared.logger import rebind_loggers

# 测试日志隔离：必须早于任何 core 模块的导入期 get_logger()。
# core.config 在导入期就为自己建了 FileHandler（按当时的真实 LOG_DIR 绑定），因此先改
# PATHS.LOG_DIR，再用 rebind_loggers() 把既有句柄迁到临时目录；之后导入的 core 模块
# 一律按临时目录首次建句柄。测试进程因此不会在 .nano-harness/log 下留产物（进程退出即删）。
_PYTEST_LOG_DIR = Path(tempfile.mkdtemp(prefix="nano-harness-pytest-logs-"))
config.PATHS.LOG_DIR = _PYTEST_LOG_DIR
rebind_loggers()


def _cleanup_pytest_log_dir() -> None:
    """进程退出时删临时日志目录：先关掉 logging 的句柄，Windows 上才删得掉。

    不能直接 `atexit.register(shutil.rmtree, ...)`：atexit 是 LIFO，这里的回调先于
    `logging.shutdown()` 执行，此时 FileHandler 还开着，rmtree 会被 PermissionError
    静默吞掉（ignore_errors），临时目录就留了下来。
    """
    logging.shutdown()
    shutil.rmtree(_PYTEST_LOG_DIR, ignore_errors=True)


atexit.register(_cleanup_pytest_log_dir)

from core.bootstrap import init_harness  # noqa: E402

init_harness()

from core.client.registry import load_model_registry  # noqa: E402
from core.search_providers import registry as search_registry  # noqa: E402
from core.config import AgentConfig  # noqa: E402
from core.context.session.session import SessionManager  # noqa: E402
from core.extension import reset_extensions  # noqa: E402
from core.extension import dispatcher  # noqa: E402
from core.extension.builtin import permission, register_builtin_extensions  # noqa: E402
from core.extension.builtin.permission import Rules  # noqa: E402
import core.skill.skills as skills_mod  # noqa: E402

register_builtin_extensions(rules=Rules())
# 启动扫描只在一次性临时状态文件上做：不读写开发者真实的 .nano-harness/.skills.json。
# 扫描后立即还原 PATHS 字段，避免污染 test_mode 对派生结果的断言（后续用例自行隔离写入）。
with tempfile.TemporaryDirectory(prefix="nano-harness-skills-") as _skills_tmp:
    _saved_state_file = config.PATHS.SKILL_STATE_FILE
    config.PATHS.SKILL_STATE_FILE = Path(_skills_tmp) / ".skills.json"
    try:
        skills_mod.scan_skills()
    finally:
        config.PATHS.SKILL_STATE_FILE = _saved_state_file
skills_mod._DISABLED = set()
skills_mod._STATE_ERROR = None
load_model_registry()


@pytest.fixture
def session_manager(tmp_path, monkeypatch):
    """SessionManager 及落盘目录全部隔离到 tmp_path（会话测试共用）。"""
    monkeypatch.setattr(config.PATHS, "SESSION_DIR", tmp_path)
    monkeypatch.setattr(config.PATHS, "SESSION_INDEX_FILE", tmp_path / "session_index.jsonl")
    return SessionManager()


@pytest.fixture
def empty_extension_registry():
    """需要自行登记扩展的测试：每个用例从空 registry 开始，结束后清空。"""
    reset_extensions()
    yield
    reset_extensions()


@pytest.fixture
def full_extension_registry():
    """扩展接线测试的干净起点：内置扩展注册后运行，结束时清空。"""
    reset_extensions()
    register_builtin_extensions(rules=Rules())
    yield
    reset_extensions()


@pytest.fixture(autouse=True)
def _manual_approval_mode(monkeypatch):
    """权限门默认层固定为 Manual：测试不依赖本机 .settings.json 的 approval_mode。

    派发器按同一份配置决定是否裁决决定票，两个模块指向同一个单例替身。
    """
    manager = SimpleNamespace(config=AgentConfig(approval_mode="Manual"))
    monkeypatch.setattr(permission, "CONFIGMANAGER", manager)
    monkeypatch.setattr(dispatcher, "CONFIGMANAGER", manager)


@pytest.fixture(autouse=True)
def _isolated_web_search_auth(tmp_path, monkeypatch):
    """web search 凭证隔离到临时文件 + 复位进程内自动禁用位：测试不读写开发者的
    .nano-harness/.web_search_auth.json。"""
    monkeypatch.setattr(config.PATHS, "WEB_SEARCH_AUTH_FILE",
                        tmp_path / ".web_search_auth.json")
    monkeypatch.setattr(search_registry, "_AUTO_DISABLED", set())


@pytest.fixture
def noise_png():
    """噪点 PNG 工厂：噪点压不下去，字节数随像素近似线性增长，用来造真实可解码的「超限」样本。"""

    def make(width: int = 400, height: int = 400) -> bytes:
        buf = io.BytesIO()
        Image.frombytes("RGB", (width, height), os.urandom(width * height * 3)).save(
            buf, format="PNG")
        return buf.getvalue()

    return make


def pytest_collection_finish(session):
    """日志隔离回归：收集完成后，本进程的日志句柄都落在隔离目录内。

    只看 `core.shared.daily_log_handler` 建的 `DailyFileHandler`：pytest 的 LoggingPlugin
    会在收集期把 `_FileHandler(devnull)` 临时挂到每个 propagate=False 的 logger 上
    （`catching_logs`），那是 pytest 自己的临时句柄，不是本项目的日志落点。
    """
    stray = []
    for logger in list(logging.Logger.manager.loggerDict.values()):
        if not isinstance(logger, logging.Logger):
            continue
        for handler in logger.handlers:
            if not isinstance(handler, DailyFileHandler):
                continue
            if Path(handler.baseFilename).is_relative_to(_PYTEST_LOG_DIR):
                continue
            stray.append(f"{logger.name} -> {handler.baseFilename}")
    assert not stray, f"测试进程的日志句柄指向了非隔离目录: {stray}"
