"""
Session 模块

用于 session 保存，加载：
session_index.jsonl 每行一个会话元数据：
{"id": "...", "title": "...", "timestamp": "...", "messages": []}
每个 session 以 session-{...}.jsonl 保存，每行一条消息（Message 的 JSON）。

SessionManager 是消息状态的唯一 owner：load/update/add 以 Message 为货币，JSON 只出现在
_read/_write 文件边界；current_session 只读，reset() 是唯一的「清空当前会话」入口（ADR-0006）。

请求上下文记录（ADR-0018）：会话文件首行可有一条 ``{"type": "request_context", ...}`` 记录，保存
最近一次模型请求的 system prompt / 工具 schema / 模型参数（``save_request_context``），供 ``/export``
展示「模型实际收到的内容」；内容未变化时不重写文件。加载时没有 ``role`` 键的记录行不进 messages。
"""
import json
import uuid
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from typing import Any

from core.config import PATHS
from core.context.message import Message, as_message, content_text, is_synthetic_content
from core.context.request_context import REQUEST_CONTEXT_RECORD_TYPE, RequestContext
from core.context.token import estimate_size
from core.shared.logger import get_logger

_LOGGER = get_logger(__name__)

_TITLE_CHARS = 30  # 会话标题 / fork 标题的截断长度（fork 列表的预览宽度由 TUI 自持）


def _get_timestamp() -> str:
    """生成会话时间戳（本地时间，秒级）。

    Returns:
        格式为 ``YYYY-MM-DD HH:MM:SS`` 的时间字符串。
    """
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _get_session_id() -> str:
    """生成基于当前时间与随机串的会话文件名。

    Returns:
        形如 ``session-<时间>-<uuid>.jsonl`` 的文件名。
    """
    return f"session-{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}-{uuid.uuid4().hex}.jsonl"


def _title_truncate(text: str) -> str:
    """按 _TITLE_CHARS 截断，超长加省略号。

    Args:
        text: 原始标题文本。

    Returns:
        截断后的标题。
    """
    return text[:_TITLE_CHARS] + ("…" if len(text) > _TITLE_CHARS else "")


def _fork_title(content: Any) -> str:
    """fork 新会话标题："[Fork] " + 选中消息内容（content 数组取文本，压平空白后截断）。

    Args:
        content: 选中消息的内容。

    Returns:
        新会话标题。
    """
    return "[Fork] " + _title_truncate(" ".join(content_text(content).split()))


@dataclass
class Session:
    """
    Session 类，记录会话消息列表，会话标题，会话保存路径
    """
    id: str = field(default_factory=_get_session_id)
    messages: list[Message] = field(default_factory=list)
    title: str = ""
    timestamp: str = field(default_factory=_get_timestamp)
    request_context: RequestContext | None = None  # 最近一次模型请求的上下文记录（None = 无记录）


class SessionManager:
    """
    会话管理器，用于创建、更新、删除和保存会话
    """

    def __init__(self) -> None:
        """初始化会话映射表与当前会话指针。"""
        # session file name -> session
        self.session_map: dict[str, Session] = {}
        # current session file name
        self._current_session: str = ""

    @property
    def current_session(self) -> str:
        """当前会话文件名；只读，清空请用 reset()。

        Returns:
            当前会话文件名；未选择会话时为空字符串。
        """
        return self._current_session

    def reset(self) -> None:
        """清空当前会话指针（延迟创建：下一条 add_message 才建会话）。"""
        old = self._current_session
        self._current_session = ""
        _LOGGER.info(f"[Session Reset] current session cleared: {old!r}")

    def load_session_tokens(self) -> int:
        """加载当前会话消息 token 总数。

        Returns:
            当前会话的估算 token 总数；无当前会话时为 0。
        """
        return estimate_size(self.load_messages()) if self._current_session else 0

    def _update_session_title(self, content: Any) -> None:
        """仅在当前会话尚无标题时，用首条非合成用户消息设置标题；标题设置后固定，不再更新。

        新建会话标题为空，由首条非合成用户消息确定标题（合成用户消息先到达时不占用标题）；
        已有标题的会话（标题已由首条用户消息确定，或 fork 会话自带 ``[Fork]`` 标题）保持不变。

        Args:
            content: 用户消息内容。
        """
        if not self._current_session:
            return
        session = self.session_map[self._current_session]
        if session.title:
            return
        text = content_text(content)
        if is_synthetic_content(text):
            return
        session.title = _title_truncate(text)

    def add_message(self, message: Message | dict) -> bool:
        """新增并保存消息（dict 会在入口归一为 Message），若当前会话不存在，则创建新会话。

        Args:
            message: 要追加的消息或消息 dict。

        Returns:
            始终为 True。
        """
        if not self._current_session:
            self.new_session()

        message = as_message(message)
        if message.role == "user":
            self._update_session_title(message.content)

        self.session_map[self._current_session].messages.append(message)
        self._persist(append=True)
        return True

    def load_messages(self) -> list[Message]:
        """加载当前会话消息列表（返回列表副本，元素即 Message）；无当前会话时返回 []，不产生写副作用。

        发给模型前须经 core.context.to_llm_messages() 裁成 API 视图。

        Returns:
            当前会话消息列表副本；无当前会话时为空列表。
        """
        if not self._current_session:
            return []
        return list(self.session_map[self._current_session].messages)

    def load_user_messages(self) -> list[Message] | None:
        """
        仅加载用户消息，为 fork 新会话提供节点；cron / 后台通知 / 图片注入 / 压缩摘要等
        合成消息不参与 fork。

        Returns:
            当前会话的非合成用户消息；无当前会话或无消息时返回 None。
        """
        if not self._current_session or not self.session_map[self._current_session].messages:
            total = len(self.session_map[self._current_session].messages) if self._current_session else 0
            _LOGGER.warning(f"[Session Fork] no fork source: current={self._current_session!r} total_messages={total}")
            return None

        return [message for message in self.session_map[self._current_session].messages
                if message.role == "user" and not is_synthetic_content(message.content)]

    def update_messages(self, messages: list[Message] | list[dict]) -> bool:
        """回写消息列表（dict 入参在入口归一）；这是替换整个列表的唯一入口。

        Args:
            messages: 新的消息列表；为空时直接返回 True。

        Returns:
            始终为 True。
        """
        if not messages:
            old_len = len(self.session_map[self._current_session].messages) if self._current_session in self.session_map else 0
            _LOGGER.warning(f"[Session Update] empty list rejected; current={self._current_session!r} keeps {old_len} message(s)")
            return True

        old_len = len(self.session_map[self._current_session].messages)
        self.session_map[self._current_session].messages = [as_message(message) for message in messages]
        _LOGGER.info(f"[Session Update] messages replaced: {old_len} -> {len(messages)} "
                     f"(current={self._current_session})")
        self._persist(append=False)
        return True

    def _update_session_index(self) -> bool:
        """重写会话索引文件；若删除当前会话后更新，则无需更新当前会话时间戳。

        Returns:
            是否写入成功。
        """
        if self._current_session:
            self.session_map[self._current_session].timestamp = _get_timestamp()

        lines = []
        for session in self.session_map.values():
            session_dict = asdict(session)
            session_dict["messages"] = []
            session_dict.pop("request_context", None)  # 索引只留元数据：请求上下文记录只存在会话文件首行
            lines.append(json.dumps(session_dict, ensure_ascii=False))

        try:
            PATHS.SESSION_INDEX_FILE.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8", newline="\n")
        except Exception:
            _LOGGER.exception(f"[Session Index] write failed: {PATHS.SESSION_INDEX_FILE} ({len(self.session_map)} session(s))")
            return False
        return True

    def _update_session_messages(self, append: bool = False) -> bool:
        """更新会话文件（jsonl：一行一条记录，每条以换行结尾）：rewrite 重写全量，append 只追加最后一条消息。

        rewrite 时若有请求上下文记录，先写记录行（``{"type": "request_context", ...}``）再写消息行。

        Args:
            append: True 只追加最后一条消息；False 重写全量。

        Returns:
            是否写入成功。
        """
        session_path = PATHS.SESSION_DIR / self._current_session
        message_count = 0
        if not session_path.exists():
            session_path.touch()
        try:
            session = self.session_map[self._current_session]
            messages = session.messages
            message_count = len(messages)
            if not append:
                lines = []
                if session.request_context is not None:
                    lines.append(json.dumps(session.request_context.to_record(), ensure_ascii=False))
                lines.extend(json.dumps(asdict(message), ensure_ascii=False) for message in messages)
                session_path.write_text("".join(line + "\n" for line in lines), encoding="utf-8", newline="\n")
            else:
                with open(session_path, "a", encoding="utf-8", newline="\n") as f:
                    f.write(json.dumps(asdict(messages[-1]), ensure_ascii=False) + "\n")
        except Exception:
            _LOGGER.exception(f"[Session Write] write failed: {session_path.name} append={append} "
                              f"messages={message_count}")
            return False

        return True

    def delete_session(self, session_id: str) -> bool:
        """删除会话，若删除当前会话，则将当前会话置空。

        Args:
            session_id: 要删除的会话文件名。

        Returns:
            始终为 True。
        """
        if self._current_session == session_id:
            self._current_session = ""

        session_path = PATHS.SESSION_DIR / session_id
        existed = session_path.exists()
        session_path.unlink(missing_ok=True)
        self.session_map.pop(session_id)
        _LOGGER.info(f"[Session Delete] delete session {session_id} (file_existed={existed})")
        if not self._update_session_index():
            _LOGGER.warning(f"[Session Delete] index rewrite failed after deleting {session_id}")
        return True

    def _persist(self, append: bool = False) -> bool:
        """唯一的落盘路径：写消息文件 + 会话索引；当前会话为空时先建新会话。

        Args:
            append: True 只追加最后一条消息；False 重写全量。

        Returns:
            始终为 True。
        """
        if not self._current_session:
            self.new_session()

        if not self._update_session_messages(append=append):
            pending = len(self.session_map[self._current_session].messages) if self._current_session in self.session_map else 0
            _LOGGER.error(f"[Session Persist] message write FAILED (append={append}), {pending} message(s) not on disk")
        if not self._update_session_index():
            _LOGGER.error(f"[Session Persist] index write FAILED: {PATHS.SESSION_INDEX_FILE}")
        return True

    def new_session(self, messages: list[Message] | None = None, title: str = "") -> Session:
        """创建新会话：置为当前会话并入映射表。

        messages 非空（fork 前缀）时立即落盘并写会话索引（标题随索引落盘）；空会话
        （fork 到起点 / 新会话）不建文件、不写索引，等首条消息经 add_message / _persist 落盘时再补。

        Args:
            messages: fork 前缀消息；省略时创建空会话。
            title: 会话标题。

        Returns:
            新建的 Session。
        """
        try:
            new_session = Session(title=title)
            if messages:
                new_session.messages = messages[:]
            self._current_session = new_session.id
            self.load_session_list()
            self.session_map[self._current_session] = new_session
            _LOGGER.info(f"[Session New] id={new_session.id} title={title!r} "
                         f"prefix_messages={len(messages or [])}")
            if messages:  # 有历史才需要建档：内存与文件一致，否则重读即丢前缀
                path = PATHS.SESSION_DIR / self._current_session
                path.touch()
                self._update_session_messages(append=False)
                self._update_session_index()
        except Exception:
            _LOGGER.exception(f"[Session New] create failed: title={title!r} prefix={len(messages or [])}")
            raise

        return self.session_map[self._current_session]

    def fork_session(self, message_id: str) -> Session | None:
        """从当前会话中信息 id 为 message_id 处分叉出新会话。

        新会话消息 = 该消息之前的前缀，标题 = "[Fork] " + 该消息内容（截断长度见
        _TITLE_CHARS）。选中首条消息（前缀为空）时不建文件、不写索引，等首条消息落盘时再建。

        Args:
            message_id: 作为分叉点的消息 id。

        Returns:
            新会话；无当前会话、message_id 为空或消息不存在时返回 None。
        """
        if not self._current_session or not message_id:
            _LOGGER.warning(f"[Session Fork] rejected: current_session={self._current_session!r} "
                            f"message_id={message_id!r}")
            return None

        for index, message in enumerate(self.session_map[self._current_session].messages):
            if message_id == message.id:
                source_id = self._current_session
                forked = self.new_session(self.session_map[self._current_session].messages[:index],
                                          title=_fork_title(message.content))
                _LOGGER.info(f"[Session Fork] forked {forked.id} from {source_id} at {message_id}, "
                             f"prefix={index}, title={forked.title!r}")
                return forked
        total = len(self.session_map[self._current_session].messages)
        _LOGGER.warning(f"[Session Fork] message {message_id} not found in {self._current_session} "
                        f"({total} message(s))")
        return None

    def load_session_list(self) -> list[Session]:
        """加载会话索引中的全部会话（仅元数据），更新会话映射表。

        内存中只保留正在使用的会话（current_session）：它在映射表里时原样保留（标题 / 时间戳
        在内存中即最新），其余会话一律只留索引的元数据（messages 为空），消息需要时由
        load_session 从文件重读。

        Returns:
            索引中的会话列表；读取失败时返回空列表。
        """
        try:
            with open(PATHS.SESSION_INDEX_FILE, "r", encoding="utf-8") as f:
                content_lines = f.readlines()
            sessions = []
            for line in content_lines:
                metadata = Session(**json.loads(line.strip()))
                metadata.messages = []  # 索引只带元数据：消息不随索引进内存
                if metadata.id == self._current_session and metadata.id in self.session_map:
                    sessions.append(self.session_map[metadata.id])  # 当前会话：内存里的就是最新
                    continue
                self.session_map[metadata.id] = metadata
                sessions.append(metadata)

            for session_id, session in self.session_map.items():
                if session_id != self._current_session:
                    session.messages = []

            return sessions
        except Exception:
            _LOGGER.exception(f"[Session List] read failed: {PATHS.SESSION_INDEX_FILE}")

        return []

    def load_session(self, session_id: str = "") -> Session | None:
        """加载会话消息：提供会话 id 时加载对应会话，否则加载当前会话。

        始终从会话文件重读：内存里只保留正在使用的会话的消息，其余会话的 messages 已被
        load_session_list 清空，不能据此短路返回。

        Args:
            session_id: 要切换到的会话文件名；省略时沿用当前会话。

        Returns:
            加载后的 Session；会话文件不存在或读取失败时返回 None。
        """
        if session_id:
            old = self._current_session
            # 切换会话：清空上一会话内存消息，待需要时重新从文件读取
            if self._current_session and self._current_session != session_id:
                self.session_map[self._current_session].messages = []
            self._current_session = session_id
            _LOGGER.info(f"[Session Switch] {old!r} -> {session_id!r}")

        path = PATHS.SESSION_DIR / self._current_session
        if not path.exists():
            _LOGGER.error(f"[Session Load] session file not found: {path} (session={self._current_session})")
            return None

        try:
            with open(path, "r", encoding="utf-8") as f:
                content_lines = f.readlines()
            messages: list[Message] = []
            request_context: RequestContext | None = None
            for line in content_lines:
                line = line.strip()
                if not line:  # 容错：跳过空行
                    continue
                data = json.loads(line)
                if "role" in data:
                    messages.append(Message(**data))
                elif data.get("type") == REQUEST_CONTEXT_RECORD_TYPE:
                    request_context = RequestContext.from_record(data)
                else:
                    _LOGGER.warning(f"[Session Load] unknown record skipped: {path.name}")
            session = self.session_map[self._current_session]
            session.messages = messages
            session.request_context = request_context
            return session
        except Exception:
            _LOGGER.exception(f"[Session Load] read failed: {path} (session={self._current_session})")
            return None

    # ---------- 请求上下文记录（/export 的 system prompt / 工具定义来源，ADR-0018） ----------

    def save_request_context(self, context: RequestContext) -> bool:
        """把最近一次模型请求的上下文写进当前会话文件首行记录（内容未变时不重写文件）。

        ``captured_at`` 由本方法在内容变化时置为当前本地时间；内容（除 ``captured_at`` 外）与上次记录
        相同时不重写会话文件。

        Args:
            context: 本次请求的请求上下文（其 ``captured_at`` 被忽略）。

        Returns:
            是否写入成功（内容未变视为成功）；无当前会话时返回 False。
        """
        if not self._current_session:
            return False
        session = self.session_map[self._current_session]
        previous = session.request_context
        if previous is not None and replace(previous, captured_at="") == replace(context, captured_at=""):
            return True  # 请求上下文未变化：不重写会话文件
        session.request_context = replace(context, captured_at=_get_timestamp())
        return self._update_session_messages(append=False)


SESSION_MANAGER = SessionManager()
