"""弹窗指令 / 会话历史 / 用户回合 / 压缩——ChatApp 的指令流 mixin。

/ 指令的打开方法表（_OPENERS）与分派（_dispatch_query）都在本模块；ui_textual.on_input_submitted
只做输入清理后转调。会话切换路径（/new、/sessions 选会话 / 删当前会话、/fork）统一经
_request_session_switch：有运行中后台工作先 Yes/No 确认，确认后把取消 / 已完成未消费的后台
通知写进旧会话存档、清空运行时状态（含 todos），再执行切换动作。
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from typing import Any, Optional

from core.background_task import drain_notifications
from core.context.message import content_text
from core.extension import list_extensions as _list_extensions
from core.runtime_context import AgentInterrupted
from core.shared.logger import get_logger, preview
from core.skill import skills as _skills
from core.template import INJECTION_MESSAGES_TEMPLATE, SKILL_INVOCATION_TEMPLATE
from core.tui.render import (
    render_session_history,
    render_sessions,
    render_user_input,
)
from core.tui.screens import (
    EffortScreen,
    ExtensionsScreen,
    ForkScreen,
    LoginScreen,
    MCPServersScreen,
    ModelPickerScreen,
    ProviderScreen,
    SessionPickerScreen,
    SettingsScreen,
    SkillsScreen,
)

_LOGGER = get_logger(__name__)

_EXPORT_TITLE = "📤 Export"
_EXPORT_ERROR_TITLE = "⚠️ Export"


class _CommandFlow:
    """ChatApp 的 / 指令、会话历史与用户消息分派 mixin（无自有状态）。

    宿主契约（ChatApp 提供）：_handle、_manager、_runtime、_runtime_state、turn（Turn：回合 runner）、
    board（Board）、_open_confirm() / _turn_active()（_DockInteractions）、_notify()、_refresh_footer()。
    """

    _OPENERS = {  # / 指令 → 打开方法名（方法见下）
        "/sessions": "_open_sessions", "/fork": "_open_fork", "/export": "_export_session",
        "/skills": "_open_skills",
        "/extensions": "_open_extensions",
        "/mcp": "_open_mcp", "/provider": "_open_providers", "/model": "_open_models",
        "/effort": "_open_effort", "/login": "_open_login", "/logout": "_open_login",
        "/settings": "_open_settings",
    }

    # ---------- / 弹窗指令 ----------

    def _client_call(self, getter: str, title: str, module: str = "core.client") -> Any:
        """懒加载调用注册表模块的 getter。

        Args:
            getter: 模块中的函数名。
            title: 失败提示的标题。
            module: 模块路径；缺省 ``core.client``（模型注册表），web search 用 ``core.search_providers``。

        Returns:
            getter 的返回值；导入或调用抛异常（含演示/冒烟环境缺依赖）时
            以 error 级 toast 提示并返回 None。
        """
        try:
            registry = importlib.import_module(module)
            return getattr(registry, getter)()
        except Exception as exc:
            _LOGGER.exception(f"[Command] registry call failed: {module}.{getter}()")
            self._notify(str(exc), title=title, severity="error")
            return None

    def _open_sessions(self) -> None:
        """/sessions：打开会话选择器；无会话时显示空列表提示卡片。"""
        if self._manager is None:
            self._notify("SessionManager not connected — /sessions unavailable",
                         title="⚠️ Sessions")
            return
        if not self._manager.load_session_list():
            render_sessions()  # 空列表提示卡片
            return
        self.push_screen(SessionPickerScreen(self._manager, on_delete_current=self._on_delete_current),
                         callback=self._on_session_picked)

    def _on_delete_current(self, session_id: str) -> bool:
        """SessionPickerScreen 删除当前会话的接管回调。

        Args:
            session_id: 被删除的当前会话 id。

        Returns:
            True 表示 App 已接管（弹窗不再继续删除）；False 表示让弹窗按原流程继续删除。

        无运行中后台工作时立即清场（旧会话写注入通知、清 todo）并清板，弹窗继续 delete_session；
        有运行中后台工作时关闭弹窗，回到主屏用 Yes/No 确认后再清场、删除并清板。
        """
        count = self._runtime_state.snapshot().running_work_count()
        if not count:
            self._flush_runtime_work()
            self.board.clear()
            return False
        self.screen.dismiss((None, False))  # 关掉 /sessions 弹窗，主屏弹确认
        self._open_confirm(
            f"Cancel {count} running background task(s) and delete this session?",
            lambda: self._delete_current_session(session_id),
            still_valid=lambda: self._runtime_state.snapshot().running_work_count() == count)
        return True

    def _delete_current_session(self, session_id: str) -> None:
        """清场后删除当前会话并清板（删除当前会话确认后的动作）。

        Args:
            session_id: 被删除的当前会话 id。
        """
        self._flush_runtime_work()
        if self._manager is not None:
            self._manager.delete_session(session_id)
        self.board.clear()

    def _open_fork(self) -> None:
        """/fork：列出非合成用户消息，选中后从该消息前分叉新会话，原文填回输入栏。"""
        if self._manager is None:
            self._notify("SessionManager not connected — /fork unavailable", title="⚠️ Fork")
            return
        if self.turn.busy:  # 分叉会换当前会话，进行中的回合必须拒绝
            self._reject_busy()
            return
        messages = self._manager.load_user_messages()
        if not messages:
            self._notify("No user messages to fork from", title="⚠️ Fork")
            return
        self.push_screen(ForkScreen(messages),
                         callback=lambda message_id: self._on_fork_picked(message_id, messages))

    def _on_fork_picked(self, message_id: Optional[str], messages: list[Any]) -> None:
        """处理 ForkScreen 回调。

        Args:
            message_id: 选中的用户消息 id；None 表示 Esc 取消。
            messages: 可选用户消息列表。

        有运行中后台工作时先 Yes/No 确认，确认后清场再分叉并重放新会话历史（不含选中消息），
        原文填入输入条；分叉失败只提示。
        """
        if not message_id or self._manager is None:
            return
        self._request_session_switch(
            lambda: self._fork_from_message(message_id, messages),
            "Cancel {n} running background task(s) and fork a new session?")

    def _fork_from_message(self, message_id: str, messages: list[Any]) -> None:
        """分叉新会话并重放历史、原文填回输入条（确认后的切换动作）。

        Args:
            message_id: 选中的用户消息 id。
            messages: 可选用户消息列表。
        """
        if self._manager is None:
            return
        forked = self._manager.fork_session(message_id)
        if forked is None:
            self._notify("Fork failed: message not found", title="⚠️ Fork", severity="error")
            return
        if forked.messages:
            self._reload_history()
        else:
            self.board.clear()  # 分叉到起点：新会话尚无历史
        content = content_text(next((m.content for m in messages if m.id == message_id), ""))
        prompt = self._prompt()
        prompt.text = content
        prompt.cursor_location = prompt.document.end  # text setter 把光标归位开头，置于末尾
        prompt.focus()

    def _export_session(self) -> None:
        """/export：把当前会话导出为自包含单文件 HTML（``PATHS.EXPORT_DIR``），toast 显示导出文件路径。

        不修改会话内容；回合进行中拒绝（与会话类指令一致）。无当前会话 / 空会话只提示；
        加载失败与写盘失败按 error 级 toast 提示。
        """
        if self.turn.busy:  # 导出的是当前会话落盘记录，与进行中的回合互斥
            self._reject_busy()
            return
        if self._manager is None:
            self._notify("SessionManager not connected — /export unavailable", title=_EXPORT_TITLE)
            return
        if not self._manager.current_session:
            self._notify("No current session — nothing to export", title=_EXPORT_TITLE)
            return
        session = self._manager.load_session()
        if session is None:
            self._notify("Failed to load current session — /export aborted",
                         title=_EXPORT_ERROR_TITLE, severity="error")
            return
        if not session.messages:
            self._notify("Current session is empty — nothing to export", title=_EXPORT_TITLE)
            return
        from core.export import export_session  # 函数级导入：启动期不加载导出渲染模块

        try:
            path = export_session(session)
        except Exception as exc:
            _LOGGER.exception("[Command] /export failed")
            self._notify(f"Export failed: {exc}", title=_EXPORT_ERROR_TITLE, severity="error")
            return
        self._notify(f"Session exported to {path}", title=_EXPORT_TITLE)

    def _open_skills(self) -> None:
        """/skills：core.skill 扫描到的技能列表。"""
        rows = list(_skills.SKILL_REGISTRY.values())
        if not rows:
            self._notify(
                "No skills found: add SKILL.md manifests under the global (~/.agents/skills), "
                "user (.nano-harness/skills) or project (.agents/skills) skills directory",
                title="⚠️ Skills")
            return
        self.push_screen(SkillsScreen(rows), callback=self._on_skill_picked)

    def _on_skill_picked(self, picked: Optional[tuple[str, bool]]) -> None:
        """处理 SkillsScreen 回调。

        Args:
            picked: (技能名, 是否附带补充消息)；None 表示 Esc 取消。

        False → 立即作为用户消息发出；True → 只填入输入栏并聚焦，用户可继续写补充消息；
        busy 时拒绝。
        """
        if picked is None:
            return
        skill_name, with_message = picked
        if not skill_name:
            return
        if self.turn.busy:
            self._reject_busy()
            return
        query = SKILL_INVOCATION_TEMPLATE.format(name=skill_name)
        prompt = self._prompt()
        if with_message:
            prompt.text = query + " "
            prompt.cursor_location = prompt.document.end  # text setter 把光标归位开头，置于末尾
            prompt.focus()
            return
        prompt.text = query  # 填入后随发送清空（效果同手打回车）
        self._send_user_query(query)

    def _open_extensions(self) -> None:
        """/extensions：全部扩展（含未启用）与来源标签；Ctrl+E 启停，Esc 关闭。"""
        rows = _list_extensions()
        if not rows:
            self._notify("No extensions found", title="⚠️ Extensions")
            return
        self.push_screen(ExtensionsScreen(rows))

    def _open_mcp(self) -> None:
        """/mcp：MCP server 列表（懒导入 + 异常兜底；servers 为空也打开，窗内可 Insert 配置）。"""
        try:
            from core.mcp import get_mcp_server_list
            servers = get_mcp_server_list()
        except Exception as exc:
            _LOGGER.exception("[Command] /mcp server list unavailable")
            self._notify(str(exc), title="⚠️ MCP Servers", severity="error")
            return
        self.push_screen(MCPServersScreen(servers))

    def _open_providers(self) -> None:
        """/provider：模型 + web search 两组 provider 配置列表；关闭后即时刷新页脚（2s 轮询兜底）。"""
        rows = self._client_call("get_provider_list", "⚠️ Provider List")
        if rows is None:
            return
        search_rows = self._client_call("get_search_provider_list", "⚠️ Search Provider List",
                                        module="core.search_providers")
        if search_rows is None:
            return  # 弹窗刷新时两组都要读，缺一组就不开半屏
        self.push_screen(ProviderScreen(rows, search_rows),
                         callback=lambda _: self._refresh_footer())

    def _open_models(self) -> None:
        """/model：可用模型列表，Enter 经 shared_model_client().set_model_client 切换。"""
        rows = self._client_call("get_model_list", "⚠️ Model List")
        if rows is None:
            return
        if not rows:
            self._notify("No models available: configure a provider via /provider first",
                         title="⚠️ Model List")
            return
        self.push_screen(ModelPickerScreen(rows), callback=lambda _: self._refresh_footer())

    def _open_effort(self) -> None:
        """/effort：思考深度五档（minimal→max），Enter 经 set_thinking_level 生效。"""
        client = self._client_call("shared_model_client", "⚠️ Effort List")
        if client is None:
            return
        current = getattr(client, "current_thinking_level", "") or ""
        self.push_screen(EffortScreen(current), callback=lambda _: self._refresh_footer())

    def _open_login(self) -> None:
        """/login（别名 /logout）：自定义提供方 / 模型注册（注销）菜单。"""
        self.push_screen(LoginScreen(), callback=lambda _: self._refresh_footer())

    def _open_settings(self) -> None:
        """/settings：AgentConfig 参数表单；Enter 两段式（先编辑后保存），Esc 关闭。"""
        self.push_screen(SettingsScreen())

    # ---------- 会话历史 ----------

    def _reload_history(self, session_id: str = "") -> None:
        """按会话最新消息重放聊板。

        Args:
            session_id: 会话 id；省略或为空时取当前会话。

        切换会话 / 压缩完成共用。
        """
        if self._manager is None:
            return
        session = self._manager.load_session(session_id)
        if session is not None:
            self.board.clear()
            render_session_history(session)
        else:
            _LOGGER.warning(
                f"[Session Switch] reload aborted, board left unchanged: sid={session_id or 'current'}")

    def _on_session_picked(self, result: tuple[Optional[str], bool]) -> None:
        """处理 SessionPickerScreen 回调。

        Args:
            result: (会话 id, 列表是否原本为空)；id 为空时不切换。

        选中的就是当前会话时无切换；否则经会话切换统一流程（确认 / 清场）后重放历史。
        """
        session_id, was_empty = result
        if not session_id:
            if was_empty:
                render_sessions()
            return
        if self._manager is not None and session_id == self._manager.current_session:
            return
        self._request_session_switch(
            lambda: self._reload_history(session_id),
            "Cancel {n} running background task(s) and switch session?")

    # ---------- 会话切换统一流程 ----------

    def _request_session_switch(self, action: Callable[[], None], question: str) -> None:
        """会话切换 / 新建前的统一流程：有运行中后台工作时先 Yes/No 确认，确认后清场并执行切换。

        Args:
            action: 真正的切换动作（reset + 清板 / 载入历史 / 删除当前会话 / 分叉）。
            question: 确认问句模板；`{n}` 替换为运行中的后台任务与子代理数量。

        无运行中后台工作时直接清场并切换（不确认）。
        """
        count = self._runtime_state.snapshot().running_work_count()
        if not count:
            self._commit_session_switch(action)
            return
        self._open_confirm(question.format(n=count),
                           lambda: self._commit_session_switch(action),
                           still_valid=lambda: self._runtime_state.snapshot().running_work_count() == count)

    def _commit_session_switch(self, action: Callable[[], None]) -> None:
        """执行切换：先清场（旧会话写注入通知、清空运行时状态与 todos），再执行 action。

        Args:
            action: 切换动作。
        """
        self._flush_runtime_work()
        action()

    def _flush_runtime_work(self) -> None:
        """清场：把取走的后台工作通知写入旧会话存档，并清空运行时状态（含 todos）。

        旧会话（current_session）没有消息 / 未落盘时跳过写入。
        """
        drain = self._runtime_state.drain_work()
        notes = drain_notifications(drain)
        manager = self._manager
        if not notes or manager is None or not manager.load_messages():
            return
        manager.add_message({
            "role": "user",
            "content": INJECTION_MESSAGES_TEMPLATE.format(content="\n".join(notes)),
        })

    def _new_session(self) -> None:
        """新建会话（延迟建会话：只清 current 指针，下条消息到达时自动创建）。"""
        if self._manager is not None:
            self._manager.reset()
        self.board.clear()

    # ---------- 用户回合 ----------

    def _dispatch_query(self, query: str) -> bool:
        """分派 / 指令与普通消息。

        Args:
            query: 输入文本。

        Returns:
            文本已被消费（输入栏应清空）为 True；因回合运行中发送被拒时为 False（保留输入栏文本）。

        顺序：exit → opener → 忙时拒绝 → compact → new → 发送。
        入口忙门禁（turn.busy or _agent_running()）是 UX 策略（不进入任何命令分支）；
        Turn.start 的状态门禁仍在（直接调用时兜底）。
        """
        cmd = query.lower()
        if cmd in ("/exit", "/quit"):
            self.exit()
        elif opener := self._OPENERS.get(cmd):
            getattr(self, opener)()
        elif self._turn_active():
            # 回合进行中拒绝 /compact /new 与普通消息：/new 清空会话指针后，本轮后续 add_message
            # 会把回话写进新建会话（见 session.py：current_session 为空时自动 new_session）
            self._reject_send_busy()
            return False
        elif cmd == "/compact":
            self._run_compact()
        elif cmd == "/new":
            self._request_session_switch(
                self._new_session,
                "Cancel {n} running background task(s) and start a new session?")
        else:
            return self._send_user_query(query)
        return True

    def _reject_busy(self) -> None:
        """提示上一回合仍在运行并拒绝当前操作。"""
        self._notify("Previous turn is still running, please wait…", title="⏳ Busy")

    def _reject_send_busy(self) -> None:
        """回合运行中按 Enter 发送被拒：提示先 Esc 中断（输入栏文本保留）。"""
        self._notify("Agent is still running — press Esc to interrupt, then send", title="⏳ Busy")

    def _send_user_query(self, query: str) -> bool:
        """把一条文本作为用户消息发出。

        Args:
            query: 用户消息文本。

        Returns:
            回合已启动为 True；已有回合在跑被拒为 False。

        输入条回车与 /skills 选中技能共用。
        """
        if not self.turn.start(lambda: self._turn_worker(query),
                               status_text="Working…", thread_name="agent-turn",
                               error_title="⚠️ Agent Error"):
            self._reject_busy()
            return False
        self.board.anchor()  # 新回合开始：跳回最新窗口（若曾向上翻页）并重新钉底
        render_user_input(query)
        return True

    def _turn_worker(self, query: str) -> None:
        """回合线程主体：保存用户消息后交给 agent 处理。

        Args:
            query: 用户消息文本。
        """
        if self._manager is not None:
            try:
                self._manager.add_message({"role": "user", "content": query})
            except Exception as exc:
                _LOGGER.exception(
                    "[Session Write] user message not persisted, turn continues: "
                    f"len={len(query)} preview={preview(query)!r}")
                self._notify(f"保存会话消息失败：{exc}", title="⚠️ Session Error", severity="error")
        self._handle(query)

    # ---------- 手动压缩（/compact） ----------

    def _run_compact(self) -> None:
        """后台线程调 AgentRuntime.run_compact（与 agent 回合串行）。"""
        if self._runtime is None:
            self._notify("AgentRuntime not connected — /compact unavailable",
                         title="⚠️ Compact")
            return
        if self._manager and not self._manager.current_session:
            self._notify("Current session is empty — /compact unavailable",
                         title="⚠️ Compact")
            return
        if not self.turn.start(lambda: self._compact_worker(self._runtime),
                               status_text="Compacting…", thread_name="agent-compact",
                               error_title="⚠️ Compact Error"):
            self._reject_busy()

    def _compact_worker(self, runtime: Any) -> None:
        """压缩线程主体。

        Args:
            runtime: agent 运行时。

        run_compact() 在锁内提交并在 runtime 事件循环上跑完（阻塞）。
        Esc 可中断：中断则不落会话，历史保持原样。
        compact 返回 False（未选模型）时只提示未压缩，不重放历史。
        """
        try:
            compacted = runtime.run_compact()
        except AgentInterrupted:  # 取消统一成 AgentInterrupted
            _LOGGER.info("[Compact] interrupted by user, history unchanged")
            self._notify("Compaction interrupted — history unchanged.", title="⏹ Compact")
            return
        if not compacted:
            self._notify("Nothing to compact — no model is selected.", title="🗜 Compact")
            return
        self.call_from_thread(self._reload_history)
        self._notify("Context compacted — history re-rendered.", title="🗜 Compact")
