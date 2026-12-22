"""API 提供方配置弹窗（/provider）：模型 / web search 两组提供方 + API Key 录入窗。

两组数据源各管各的：模型 → ``core.client``（凭证 .auth.json），web search →
``core.search_providers``（凭证 .web_search_auth.json）。option id 是 ``<组>:<name>``
（组 = model / search，见 ``_GROUPS``），Enter / Delete 按前缀分派到对应模块。
"""

from __future__ import annotations

import importlib
from typing import Optional

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, Static
from textual.widgets.option_list import Option

from core.shared.logger import get_logger
from core.tui.theme import SECONDARY_TEXT
from core.tui.screens.base import (
    _InlineConfirm,
    _ListPickerScreen,
    _error_text,
    _field,
)

_LOGGER = get_logger(__name__)

# 分组 -> (凭证模块, 写入函数名, 删除函数名)；option id 的 "<分组>:" 前缀即本表的键
_GROUPS: dict[str, tuple[str, str, str]] = {
    "model": ("core.client", "configure_provider", "unconfigure_provider"),
    "search": ("core.search_providers", "configure_search_provider", "unconfigure_search_provider"),
}
_MODEL_GROUP_TITLE = "Model Providers"
_SEARCH_GROUP_TITLE = "Web Search Providers"


def _split_option_id(option_id: Optional[str]) -> tuple[str, str]:
    """拆 option id → (组, 提供方名)。

    Args:
        option_id: 列表选项 id（``model:<name>`` / ``search:<name>``）；分组标题行无 id。

    Returns:
        (group, provider)；不是合法带前缀 id 时返回 ("", "")。
    """
    group, _, provider = (option_id or "").partition(":")
    if group not in _GROUPS or not provider:
        return "", ""
    return group, provider


def _credential_func(group: str, configure: bool):
    """懒加载取某组的凭证读写函数。

    Args:
        group: 分组（``model`` / ``search``）。
        configure: True 取写入函数，False 取删除函数。

    Returns:
        对应模块里的 ``configure_*`` / ``unconfigure_*`` 函数。
    """
    module_name, configure_name, unconfigure_name = _GROUPS[group]
    module = importlib.import_module(module_name)
    return getattr(module, configure_name if configure else unconfigure_name)


class ProviderScreen(_InlineConfirm, _ListPickerScreen):
    """API 提供方配置弹窗（/provider）。

    同一个列表里两组：Model Providers（来自 core.client.get_provider_list()）与
    Web Search Providers（来自 core.search_providers.get_search_provider_list()），
    组标题行不可选、不参与高亮。Enter/点击 → ApiKeyScreen 录入（按组落盘后重取真源刷新）；
    Delete → 原地确认后从对应模块删除凭证。搜索栏同时过滤两组，无匹配项的分组整组隐藏。
    """

    TITLE = "API Providers"
    HINT = "  ↑/↓ browse    Enter/click set API Key    Delete remove config    Esc close"
    LIST_ID = "provider-list"
    SEARCH_PLACEHOLDER = "Search providers…"
    CONFIRM = True
    # priority：搜索栏聚焦时 Delete 仍是窗级删除（Input 默认把 delete 当删字符）
    BINDINGS = [Binding(
        "delete",
        "remove_selected",
        "Delete",
        priority=True,
    )]

    _NAME_STYLE = "#f8fafc"
    _GROUP_STYLE = "bold #7dd3fc"  # 分组标题：亮青蓝加粗，与白色名称 / 灰·绿·琥珀状态明显区分
    # 行状态 -> (状态文本, 颜色)；模型行只用 unconfigured / configured 两态
    _STATUS_TEXT: dict[str, tuple[str, str]] = {
        "unconfigured": ("[○ unconfigured]", SECONDARY_TEXT),  # 灰：未配置
        "configured": ("[● configured]", "#16a34a"),  # 暗绿：已配置
        "disabled": ("[● configured · auto-disabled]", "#f59e0b"),  # 琥珀：本次会话被自动禁用
    }

    def __init__(self, model_rows: list[tuple[str, bool]],
                 search_rows: list[tuple[str, str]]) -> None:
        """初始化提供方配置弹窗。

        Args:
            model_rows: 模型 provider 行 ``(provider, 是否已配置)``。
            search_rows: web search 提供方行 ``(provider, 状态)``，状态为
                ``unconfigured`` / ``configured`` / ``disabled``。
        """
        super().__init__()
        self._model_rows = list(model_rows)  # 快照仅作首屏；配置变更后经 _refresh 重取真源
        self._search_rows = list(search_rows)

    # ---------- 列表构建 ----------

    def _group_option(self, title: str, pad_top: bool = False) -> Option:
        """分组标题行：加粗青蓝，下填充一行空白；非列表首组时上填充一行空白作组间分隔。

        标题行不可选（导航与 Enter/Delete 都跳过它）。

        Args:
            title: 分组标题文本。
            pad_top: 是否在标题上方留一行空白（前面已有内容时为 True）。

        Returns:
            不可选的标题 Option（有上填充时三行高：空行 + 标题 + 空行，否则两行：标题 + 空行）。
        """
        lead = "\n" if pad_top else ""
        return Option(Text(f"{lead}{title}\n", style=self._GROUP_STYLE), disabled=True)

    def _row_text(self, provider: str, status: str) -> Text:
        """构造 provider 行。

        Args:
            provider: provider 原名。
            status: ``unconfigured`` / ``configured`` / ``disabled``。

        Returns:
            provider + 状态文本（颜色随状态）。
        """
        label, style = self._STATUS_TEXT[status]
        return Text.assemble((provider, self._NAME_STYLE), (" " + label, style))

    def _reload(self) -> None:
        """按当前两组快照与搜索词重建列表；无匹配项的分组连标题一起隐藏。"""
        options: list[Option] = []
        models = [(provider, configured) for provider, configured in self._model_rows
                  if self._match(provider)]
        searches = [(provider, status) for provider, status in self._search_rows
                    if self._match(provider)]
        if models:
            options.append(self._group_option(_MODEL_GROUP_TITLE))  # 模型组总在最前：无上填充
            options.extend(
                Option(self._row_text(provider, "configured" if configured else "unconfigured"),
                       id=f"model:{provider}")
                for provider, configured in models)
        if searches:
            options.append(self._group_option(_SEARCH_GROUP_TITLE, pad_top=bool(models)))
            options.extend(Option(self._row_text(provider, status), id=f"search:{provider}")
                           for provider, status in searches)
        olist = self._list()
        olist.set_options(options)
        # 有内容时第 0 行恒为分组标题（不可选），高亮直接落在第 1 行的首个 provider 上
        olist.highlighted = 1 if options else None

    # ---------- 数据刷新 ----------

    def _refresh(self) -> None:
        """配置变更后重取两组真源重建列表（可能新增整行，本地改镜像会漏）。"""
        from core.client import get_provider_list
        from core.search_providers import get_search_provider_list
        self._model_rows = get_provider_list()
        self._search_rows = get_search_provider_list()
        self._reload()

    # ---------- 交互 ----------

    def _selected(self, option_id: Optional[str]) -> None:
        """选中 provider 并打开 API Key 录入窗。

        Args:
            option_id: 带组前缀的 option id；分组标题行（无 id）忽略。
        """
        group, provider = _split_option_id(option_id)
        if not group:
            return
        self.app.push_screen(
            ApiKeyScreen(provider, group),
            callback=lambda api_key: self._on_key_submitted(group, provider, api_key))

    def _on_key_submitted(self, group: str, provider: str, api_key: Optional[str]) -> None:
        """处理 ApiKeyScreen 回调。

        Args:
            group: ``model`` / ``search``。
            provider: provider 名。
            api_key: API Key；None 表示 Esc 取消。

        有 key 则交对应模块落盘并刷新状态。
        """
        if not api_key:
            return
        try:
            _credential_func(group, configure=True)(provider, api_key)
        except Exception as exc:
            _LOGGER.exception(f"[Provider] credential save failed: group={group} provider={provider}")
            self.app.notify(f"Failed to configure {provider}: {_error_text(exc)}",
                            title="⚠️ Provider", severity="error")
            return
        self._refresh()
        self._list().focus()  # 焦点回列表，可继续配置下一家

    def action_remove_selected(self) -> None:
        """Delete：原地确认后删除选中 provider 配置；未配置行无可删内容，提示后返回。"""
        olist = self._list()
        if olist.highlighted is None:
            return
        # 过滤 / 分组标题行后高亮位置不再对应行快照，按选项 id 回查
        group, provider = _split_option_id(olist.get_option_at_index(olist.highlighted).id)
        if not group:
            return
        if group == "search":
            configured = dict(self._search_rows).get(provider, "unconfigured") != "unconfigured"
        else:
            configured = bool(dict(self._model_rows).get(provider, False))
        if not configured:
            self.app.notify(f"{provider} is not configured — nothing to delete", title="ℹ️ Provider")
            return
        self._ask_confirm(f"Remove key for {provider}?",
                          lambda: self._remove_config(group, provider))

    def _remove_config(self, group: str, provider: str) -> None:
        """删除 provider 配置并刷新列表。

        Args:
            group: ``model`` / ``search``。
            provider: provider 名。
        """
        try:
            _credential_func(group, configure=False)(provider)
        except Exception as exc:
            _LOGGER.exception(f"[Provider] credential delete failed: group={group} provider={provider}")
            self.app.notify(f"Failed to delete {provider} config: {_error_text(exc)}",
                            title="⚠️ Provider", severity="error")
            return
        self._refresh()


class ApiKeyScreen(ModalScreen[Optional[str]]):
    """API Key 录入弹窗：掩码输入，Enter 返回 key（空 key 不关闭），Esc 取消返回 None。"""

    BINDINGS = [("escape", "cancel", "Cancel")]

    _GROUP_LABELS = {"model": "Model", "search": "Web Search"}

    def __init__(self, provider: str, group: str) -> None:
        """初始化 API Key 录入窗。

        Args:
            provider: provider 名。
            group: ``model`` / ``search``，只用于标题里写明是哪一组。
        """
        super().__init__()
        self._provider = provider
        self._group = group

    def compose(self) -> ComposeResult:
        """组装掩码输入框与提示行。

        Yields:
            录入窗内容。
        """
        picker = Vertical(
            _field(Input(placeholder="API Key (masked)", password=True, id="api-key-input")),
            Static("  Enter save    Esc cancel", classes="picker-hint"),
            classes="picker",
        )
        picker.border_title = (
            f"Enter the {self._GROUP_LABELS[self._group]} API Key for {self._provider}")
        yield picker

    def on_mount(self) -> None:
        """挂载后聚焦 API Key 输入框。"""
        self.query_one("#api-key-input", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """处理 Enter 提交。

        Args:
            event: 提交事件。

        key 非空才关闭；空输入留窗内重录。
        """
        event.stop()
        key = event.value.strip()
        if key:
            self.dismiss(key)

    def action_cancel(self) -> None:
        """Esc：关闭弹窗并返回 None。"""
        self.dismiss(None)
