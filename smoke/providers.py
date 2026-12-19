"""冒烟自检 · /provider：模型 + web search 两组配置状态行 / 掩码 API Key 录入 / 原地确认删除。"""
from __future__ import annotations

from types import SimpleNamespace

from textual.widgets import Input, OptionList, Static

from core.tui.screens import ApiKeyScreen, ProviderScreen
from smoke._util import option_texts, prompt_of, settle

MODEL_ROWS = [("deepseek", False), ("qwen", True)]
SEARCH_ROWS = [("firecrawl", "unconfigured"), ("tavily", "configured"),
               ("exa", "disabled"), ("brave_search", "unconfigured")]
INITIAL_ROWS = [  # 两组齐全时的列表：首组标题无上填充，后面标题上下各留一行空白
    "Model Providers\n",
    "deepseek [○ unconfigured]",
    "qwen [● configured]",
    "\nWeb Search Providers\n",
    "firecrawl [○ unconfigured]",
    "tavily [● configured]",
    "exa [● configured · auto-disabled]",
    "brave_search [○ unconfigured]",
]


def _list_of(app) -> OptionList:
    """当前 /provider 弹窗的列表控件。"""
    return app.screen_stack[-1].query_one("#provider-list", OptionList)


async def _filter(app, pilot, text: str) -> list[str]:
    """在 /provider 搜索栏输入 text，等 UI 稳定后返回当前列表各行纯文本。"""
    app.screen_stack[-1].query_one("#search-input", Input).value = text
    await settle(pilot)
    return option_texts(_list_of(app))


def _install_fakes() -> SimpleNamespace:
    """把两组凭证的读写函数换成不落盘的内存假实现，并记录调用。

    get_provider_list / get_search_provider_list 也改为读内存状态：
    验证 UI 配置变更后重取数据源刷新行，而不是改本地镜像。

    Returns:
        SimpleNamespace：model_calls / model_dels / search_calls / search_dels 为调用记录，
        model_state / search_state 为两组内存状态。
    """
    import core.client as client
    import core.search_providers as search

    fakes = SimpleNamespace(
        model_calls=[], model_dels=[], search_calls=[], search_dels=[],
        model_state=dict(MODEL_ROWS), search_state=dict(SEARCH_ROWS))

    def set_model(provider, key):
        fakes.model_calls.append((provider, key))
        fakes.model_state[provider] = True

    def drop_model(provider):
        fakes.model_dels.append(provider)
        fakes.model_state[provider] = False

    def set_search(provider, key):
        fakes.search_calls.append((provider, key))
        fakes.search_state[provider] = "configured"

    def drop_search(provider):
        fakes.search_dels.append(provider)
        fakes.search_state[provider] = "unconfigured"

    client.get_provider_list = lambda: list(fakes.model_state.items())
    client.configure_provider = set_model
    client.unconfigure_provider = drop_model
    search.get_search_provider_list = lambda: list(fakes.search_state.items())
    search.configure_search_provider = set_search
    search.unconfigure_search_provider = drop_search
    return fakes


async def _model_flow(app, pilot, fakes) -> None:
    """模型组流程：掩码录入 → 落盘刷新；过滤后 Delete 目标仍对；原地确认 / 撤销；Esc 取消录入。"""
    await pilot.press("enter")  # 高亮在 deepseek 行
    await settle(pilot)
    assert isinstance(app.screen_stack[-1], ApiKeyScreen), "选中行 Enter 未弹出 API Key 录入窗"
    api_in = app.screen_stack[-1].query_one("#api-key-input", Input)
    assert api_in.has_focus, "API Key 输入框应自动聚焦"
    # 搜索栏式字段行：❯ 标记 + 仅下边框（边框画在行容器上）
    api_row = api_in.parent
    assert not api_row.styles.border_top[0] and api_row.styles.border_bottom[0] == "solid", \
        f"API Key 字段行应为搜索栏式下边框: {(api_row.styles.border_top, api_row.styles.border_bottom)}"
    assert str(app.screen_stack[-1].query_one(".field-mark", Static).render()) == "❯"
    api_in.value = "sk-test-12345"
    await settle(pilot)
    shown = api_in._value.plain  # 直接进入渲染 Strip 的掩码文本
    assert shown == "•" * len("sk-test-12345"), f"输入应以掩码显示: {shown!r}"
    assert "sk-test" not in shown, "API Key 明文泄露"
    await pilot.press("enter")  # 提交
    await settle(pilot)
    assert fakes.model_calls == [("deepseek", "sk-test-12345")], fakes.model_calls
    assert fakes.search_calls == [], "模型行不应写 web search 凭证"
    assert not isinstance(app.screen_stack[-1], ApiKeyScreen), "提交后录入窗应关闭"
    pv = _list_of(app)
    spans = pv.get_option_at_index(1).prompt.spans  # 分组标题占第 0 行，deepseek 在第 1 行
    assert "#16a34a" in str(spans[-1].style), f"行状态未就地刷新为已配置: {spans[-1].style}"
    print("[smoke] /provider Enter OK: masked API Key input configures provider")

    # 过滤后 Delete：目标仍按行 id 回查（列表位置已不对应行快照，旧实现会删错 provider）
    assert await _filter(app, pilot, "QWE") == ["Model Providers\n", "qwen [● configured]"]
    await pilot.press("delete")
    await settle(pilot)
    filter_hint = str(app.screen_stack[-1].query_one("#confirm-hint", Static).render())
    assert "Remove key for qwen?" in filter_hint, f"过滤后 Delete 目标错误: {filter_hint!r}"
    await pilot.press("escape")
    await settle(pilot)
    restored = await _filter(app, pilot, "")
    assert len(restored) == 8 and restored[0] == "Model Providers\n", \
        f"清空搜索应恢复两组全部 provider: {restored}"
    print("[smoke] /provider filtered Delete OK: targets the row behind the option id")

    # Delete 删除选中行配置：窗内底部红字原地确认（无确认弹窗；Esc 撤销不删），
    # 确认后 unconfigure_provider 落盘 + 行状态回未配置（灰）；
    # 已未配置行再按 Delete 为空操作（幂等，不落盘不报错）
    assert pv.highlighted == 1, f"重建后高亮应落在首个可选行（deepseek）: {pv.highlighted}"
    await pilot.press("delete")
    await settle(pilot)
    assert isinstance(app.screen_stack[-1], ProviderScreen), "Delete 不应再弹确认窗"
    phint = app.screen_stack[-1].query_one("#confirm-hint", Static)
    pmsg = phint.render()
    assert "Remove key for deepseek?" in str(pmsg) \
        and "rgb(248,113,113)" in str(pmsg.spans[0].style), \
        f"Delete 未就地显示红色确认: {pmsg!r}"
    await pilot.press("escape")  # 撤销确认：提示复原、不落盘
    await settle(pilot)
    assert fakes.model_dels == [] and app._exception is None, \
        f"取消确认不应删除: {fakes.model_dels}"
    assert str(phint.render()) == \
        "  ↑/↓ browse    Enter/click set API Key    Delete remove config    Esc close", \
        "撤销确认后应恢复原提示行"
    await pilot.press("delete")
    await settle(pilot)
    await pilot.press("enter")  # 确认删除
    await settle(pilot)
    assert fakes.model_dels == ["deepseek"], f"Delete 未删除选中 provider: {fakes.model_dels}"
    pv = _list_of(app)
    spans = pv.get_option_at_index(1).prompt.spans
    assert "#94a3b8" in str(spans[-1].style), f"Delete 后行状态未刷新为未配置: {spans[-1].style}"
    await pilot.press("delete")  # 行已未配置：再按 Delete 应空操作
    await settle(pilot)
    assert fakes.model_dels == ["deepseek"] and app._exception is None, \
        f"重复 Delete 不应落盘: {fakes.model_dels}"
    print("[smoke] /provider Delete OK: unconfigures selected provider in place")

    await pilot.press("enter")  # 再开一行：Esc 应取消且不落盘
    await settle(pilot)
    assert isinstance(app.screen_stack[-1], ApiKeyScreen)
    await pilot.press("escape")
    await settle(pilot)
    assert not isinstance(app.screen_stack[-1], ApiKeyScreen) and fakes.model_calls == [
        ("deepseek", "sk-test-12345")], f"Esc 取消不应触发配置: {fakes.model_calls}"
    print("[smoke] /provider Esc cancels API Key entry without persisting")


async def _search_flow(app, pilot, fakes) -> None:
    """web search 组流程：录入走 core.search_providers（不碰模型凭证）；Delete 只删搜索凭证。"""
    assert await _filter(app, pilot, "firecrawl") == [
        "Web Search Providers\n", "firecrawl [○ unconfigured]"]
    await pilot.press("enter")
    await settle(pilot)
    assert isinstance(app.screen_stack[-1], ApiKeyScreen), "web search 行 Enter 未弹出录入窗"
    api_in = app.screen_stack[-1].query_one("#api-key-input", Input)
    api_in.value = "fc-test-key"
    await settle(pilot)
    await pilot.press("enter")
    await settle(pilot)
    assert fakes.search_calls == [("firecrawl", "fc-test-key")], fakes.search_calls
    assert fakes.model_calls == [("deepseek", "sk-test-12345")], \
        f"搜索行不应写模型凭证: {fakes.model_calls}"
    pv = _list_of(app)
    spans = pv.get_option_at_index(1).prompt.spans  # 标题占第 0 行，firecrawl 在第 1 行
    assert "#16a34a" in str(spans[-1].style), \
        f"web search 行状态未刷新为已配置: {spans[-1].style}"
    print("[smoke] /provider Search Enter OK: masked API Key configures web search provider")

    await pilot.press("delete")
    await settle(pilot)
    sp_hint = str(app.screen_stack[-1].query_one("#confirm-hint", Static).render())
    assert "Remove key for firecrawl?" in sp_hint, f"搜索行 Delete 目标错误: {sp_hint!r}"
    await pilot.press("enter")  # 确认删除
    await settle(pilot)
    assert fakes.search_dels == ["firecrawl"] and fakes.model_dels == ["deepseek"], \
        f"搜索行 Delete 应只删搜索凭证: {fakes.search_dels} / {fakes.model_dels}"
    spans = _list_of(app).get_option_at_index(1).prompt.spans
    assert "#94a3b8" in str(spans[-1].style), \
        f"web search 行 Delete 后未刷新为未配置: {spans[-1].style}"
    print("[smoke] /provider Search Delete OK: unconfigures web search provider only")

    # 自动禁用态（本次会话鉴权失败）单独一色，且仍可 Delete
    assert await _filter(app, pilot, "exa") == [
        "Web Search Providers\n", "exa [● configured · auto-disabled]"]
    spans = _list_of(app).get_option_at_index(1).prompt.spans
    assert "#f59e0b" in str(spans[-1].style), f"自动禁用态色错误: {spans[-1].style}"
    await pilot.press("delete")
    await settle(pilot)
    await pilot.press("enter")
    await settle(pilot)
    assert fakes.search_dels == ["firecrawl", "exa"], fakes.search_dels
    await _filter(app, pilot, "")
    print("[smoke] /provider Search auto-disabled OK: amber state row is removable")


async def run(app, pilot) -> None:
    prompt = prompt_of(app)

    # /provider：ProviderScreen（OptionList 弹窗，同会话弹窗组件）分两组：
    # 分组标题（亮青蓝加粗 + 空行填充，不可选）：Model Providers / Web Search Providers，
    # 行 = provider 原名 + 配置状态（未配置灰 / 已配置暗绿 / 自动禁用琥珀）。
    app.push_screen(ProviderScreen(MODEL_ROWS, SEARCH_ROWS))
    await settle(pilot)
    assert isinstance(app.screen_stack[-1], ProviderScreen)
    # 遮罩半透明：弹窗打开时主界面（screen 栈底层）仍参与合成，窗外可见主界面内容
    assert app.screen.styles.background.a < 1, "弹窗遮罩应半透明（窗外透出主界面）"
    pv = _list_of(app)
    assert option_texts(pv) == INITIAL_ROWS, option_texts(pv)
    # 分组标题行不可选（进不了高亮，Enter / Delete 不会选中它）、无 option id、亮青蓝加粗
    assert pv.get_option_at_index(0).disabled and pv.get_option_at_index(3).disabled
    assert pv.get_option_at_index(0).id is None and pv.get_option_at_index(3).id is None
    for index in (0, 3):
        title_style = str(pv.get_option_at_index(index).prompt.style)
        assert "bold" in title_style and "#7dd3fc" in title_style, \
            f"分组标题应为加粗青蓝: {title_style!r}"
    # option id 带组前缀：模型 model:<name> / web search search:<name>
    assert pv.get_option_at_index(1).id == "model:deepseek"
    assert pv.get_option_at_index(4).id == "search:firecrawl"
    # 行末 span = 配置状态段（Option prompt 直接持原始 hex 色：
    # 灰 #94a3b8 / 暗绿 #16a34a / 琥珀 #f59e0b）
    for index, marker in ((1, "#94a3b8"), (2, "#16a34a"),
                          (4, "#94a3b8"), (5, "#16a34a"), (6, "#f59e0b")):
        spans = pv.get_option_at_index(index).prompt.spans
        assert marker in str(spans[-1].style), f"状态色错误: {spans[-1].style}"
    # 首屏高亮落在第一个可选行（跳过分组标题）；↑/↓ 首尾循环同样跳过标题行
    assert pv.highlighted == 1, f"初始高亮应为首个 provider 行: {pv.highlighted}"
    await pilot.press("up")
    assert pv.highlighted == 7, f"首行按 ↑ 应跳末个可选行: {pv.highlighted}"
    await pilot.press("down")
    assert pv.highlighted == 1, f"末行按 ↓ 应回首行: {pv.highlighted}"
    # 顶部搜索栏：按 provider 名子串过滤（忽略大小写）同时作用于两组；
    # 无匹配项的分组连标题一起隐藏；清空恢复；仅下边框 + 默认聚焦
    p_search = app.screen_stack[-1].query_one("#search-input", Input)
    assert p_search.placeholder == "Search providers…" and p_search.has_focus, p_search.placeholder
    p_row = app.screen_stack[-1].query_one("#search-row")
    assert not p_row.styles.border_top[0] and p_row.styles.border_bottom[0] == "solid"
    assert await _filter(app, pilot, "QWE") == ["Model Providers\n", "qwen [● configured]"], \
        "搜索应忽略大小写并只留匹配分组"
    assert pv.highlighted == 1, "过滤后高亮应落在唯一匹配行"
    assert await _filter(app, pilot, "FIRE") == \
        ["Web Search Providers\n", "firecrawl [○ unconfigured]"], \
        "搜索应同时过滤 web search 组；只剩一组时它就是首组，标题不带上填充"
    assert await _filter(app, pilot, "") == INITIAL_ROWS, "清空搜索应恢复两组全部 provider"
    assert pv.highlighted == 1, f"重建后高亮应落在首个可选行: {pv.highlighted}"

    # 配置 / 删除走两组各自的凭证模块（懒导入 core.client 失败则跳过深流程，只验证 Esc 关闭）
    try:
        from core.client import configure_provider  # noqa: F401
    except Exception:
        pass
    else:
        fakes = _install_fakes()
        await _model_flow(app, pilot, fakes)
        await _search_flow(app, pilot, fakes)

    await pilot.press("escape")
    await settle(pilot)
    assert not isinstance(app.screen_stack[-1], ProviderScreen), "Esc 未关闭 ProviderScreen"
    prompt.text = "/provider"
    await pilot.press("enter")
    await settle(pilot, 10)
    assert not app.turn.busy, "/provider 不应触发 agent 回合"
    assert app._exception is None, f"渲染异常: {app._exception}"
    if isinstance(app.screen_stack[-1], ProviderScreen):  # 数据源可用：能打开弹窗
        await pilot.press("escape")
        await settle(pilot)
    else:  # 数据源不可用：应给出 Provider List / Search Provider List toast 提示
        titles = [n.title for n in app._notifications]
        assert any(title in ("⚠️ Provider List", "⚠️ Search Provider List") for title in titles), \
            titles
    print("[smoke] /provider OK: model + web search providers with colored config status in OptionList")
