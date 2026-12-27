"""长期记忆：按工作目录隔离（local）或跨工作目录共享（global）。

记忆的 scope 由所在目录决定、不写入 JSON：`.memory/<格式化工作目录>/` 对应 local，
`.memory/global-memories/` 对应 global。
"""
import json
import re
import threading
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal, Optional

from core.config import PATHS
from core.shared.logger import get_logger

_LOGGER = get_logger(__name__)

# 记忆存储作用域：local 仅当前工作目录，global 跨工作目录共享。
MemoryScope = Literal["local", "global"]

# 记忆内容类别：user 用户偏好 / feedback 纠正反馈 / project 项目约定与决策 / reference 外部资料。
MemoryType = Literal["user", "feedback", "project", "reference"]
_MEMORY_TYPES: tuple[MemoryType, ...] = ("user", "feedback", "project", "reference")

# 写入上限：标题与正文的字符数上限，超出拒绝保存——记忆全文进入每轮系统提示词，必须保持有界。
MEMORY_TITLE_MAX_CHARS = 100
MEMORY_CONTENT_MAX_CHARS = 2000

# 记忆 id 只允许安全文件名 token（字母、数字、下划线、连字符）：load / update / delete 直接按 id
# 拼路径，不校验时 `../../.skills` 这类相对路径会逃出记忆目录。
_MEMORY_ID_RE = re.compile(r"[A-Za-z0-9_-]+")


def _now() -> str:
    """当前本地时间戳（与消息 / 会话记录同一格式）。

    Returns:
        形如 ``2026-12-27 23:44:01`` 的时间字符串。
    """
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


@dataclass
class Memory:
    """一条持久化记忆。

    created_at / updated_at 缺省为空串：兼容引入时间戳之前写入的旧文件。
    """

    id: str
    title: str
    content: str
    mem_type: MemoryType
    scope: MemoryScope
    created_at: str = ""
    updated_at: str = ""


class MemoryManager:
    """记忆的创建 / 读取 / 更新 / 删除管理器，负责内存缓存与磁盘同步。

    `self.memories` 是共享可变状态，读写都在 `self._lock` 内。`load_memories()` 以两个记忆
    目录的文件签名（作用域 + 文件名 + mtime + 大小）判断缓存是否仍然有效：签名未变时直接
    复用缓存，不重读 JSON（系统提示词每轮即时构建，见 ADR-0018）。创建 / 更新 / 删除会把
    签名作废（置 None），下一次加载重新扫盘。
    """

    def __init__(self) -> None:
        """初始化空的内存记忆缓存与重复 id 告警记录。"""
        self.memories: dict[str, Memory] = {}
        self._warned_duplicate_ids: set[str] = set()
        self._load_signature: Optional[tuple] = None
        self._lock = threading.RLock()

    @staticmethod
    def _get_id() -> str:
        """生成短记忆 id。

        Returns:
            形如 ``memory-<8 位十六进制>`` 的标识。
        """
        return f"memory-{uuid.uuid4().hex[:8]}"

    @staticmethod
    def _dir_for_scope(scope: MemoryScope) -> Path:
        """返回 scope 对应的记忆目录。

        Args:
            scope: local（仅当前工作目录）/ global（跨工作目录共享）。

        Returns:
            记忆目录。

        Raises:
            ValueError: scope 不是 local / global。
        """
        if scope == "local":
            return PATHS.LOCAL_MEMORY_DIR
        if scope == "global":
            return PATHS.GLOBAL_MEMORY_DIR
        raise ValueError(f"unknown scope: {scope!r}")

    @staticmethod
    def _path_for_id(id: str, scope: MemoryScope) -> Path:
        """由记忆 id 与作用域拼出记忆文件路径，拒绝可逃出记忆目录的 id。

        Args:
            id: 记忆 id。
            scope: 记忆作用域。

        Returns:
            scope 目录下的 ``<id>.json`` 路径。

        Raises:
            ValueError: id 含字母、数字、下划线、连字符以外的字符（路径分隔符、点等）。
        """
        if not _MEMORY_ID_RE.fullmatch(id):
            raise ValueError(f"invalid memory id: {id!r}")
        return MemoryManager._dir_for_scope(scope) / f"{id}.json"

    @staticmethod
    def _validate(title: str, content: str, mem_type: MemoryType) -> None:
        """校验写入字段：非空、长度上限、mem_type 合法。

        Args:
            title: 记忆标题。
            content: 记忆正文。
            mem_type: 记忆类型。

        Raises:
            ValueError: 任一字段不合法。
        """
        if not title.strip():
            raise ValueError("memory title must not be empty")
        if not content.strip():
            raise ValueError("memory content must not be empty")
        if len(title) > MEMORY_TITLE_MAX_CHARS:
            raise ValueError(f"memory title too long: {len(title)} > {MEMORY_TITLE_MAX_CHARS} chars")
        if len(content) > MEMORY_CONTENT_MAX_CHARS:
            raise ValueError(f"memory content too long: {len(content)} > {MEMORY_CONTENT_MAX_CHARS} chars")
        if mem_type not in _MEMORY_TYPES:
            raise ValueError(f"unknown mem_type: {mem_type!r}")

    @staticmethod
    def _load_memory_file(path: Path, scope: MemoryScope) -> Memory:
        """读取单个记忆文件，并用所在目录覆盖 scope。

        Args:
            path: 记忆 JSON 文件。
            scope: 文件所在目录对应的作用域。

        Returns:
            记忆对象。
        """
        data = json.loads(path.read_text(encoding="utf-8"))
        data.pop("scope", None)  # 目录是唯一事实来源：旧文件若带 scope 也不采信
        memory = Memory(**data, scope=scope)
        if path.stem != memory.id:
            _LOGGER.warning(f"[Memory Load] file name {path.name} != embedded id {memory.id} (scope={scope})")
        return memory

    def _signature(self) -> tuple:
        """返回两个记忆目录当前的文件签名（按目录与文件名排序，读取顺序与 load_memories 一致）。

        Returns:
            (scope, 文件名, mtime_ns, 大小) 的元组序列；目录不存在时为空。
        """
        entries = []
        for scope in ("global", "local"):
            directory = self._dir_for_scope(scope)
            if not directory.exists():
                continue
            for path in sorted(directory.glob("*.json")):
                try:
                    stat = path.stat()
                except OSError:
                    continue
                entries.append((scope, path.name, stat.st_mtime_ns, stat.st_size))
        return tuple(entries)

    def _ordered(self) -> list[Memory]:
        """按 (global 在前, id) 返回缓存中的记忆：顺序稳定，不依赖 dict 插入序或文件系统顺序。

        Returns:
            排序后的记忆列表。
        """
        return sorted(self.memories.values(), key=lambda memory: (memory.scope != "global", memory.id))

    @staticmethod
    def _normalize_title(title: str) -> str:
        """归一标题用于重复判断：连续空白折叠为单空格、忽略大小写。

        Args:
            title: 原始标题。

        Returns:
            归一后的标题键。
        """
        return " ".join(title.split()).casefold()

    def _duplicate_of(self, title: str, content: str, exclude_id: Optional[str] = None) -> Optional[Memory]:
        """查找与给定记忆重复的既有条目：标题相同（空白折叠、忽略大小写），或正文相同（去首尾空白）。

        观测到的误用是「同一主题每条修订都新建一条」（标题相同、正文大同小异），因此标题
        冲突也按重复拒绝，提示模型用 update_memory 改写原条目。

        Args:
            title: 待比较的标题。
            content: 待比较的正文。
            exclude_id: 不参与比较的记忆 id（更新自身时排除）。

        Returns:
            命中的既有记忆；没有命中时返回 None。
        """
        title_key = self._normalize_title(title)
        content_key = content.strip()
        for existing in self.memories.values():
            if existing.id == exclude_id:
                continue
            if self._normalize_title(existing.title) == title_key or existing.content.strip() == content_key:
                return existing
        return None

    def create_memory(
        self,
        title: str,
        content: str,
        mem_type: MemoryType,
        scope: MemoryScope = "local",
    ) -> tuple[str, str]:
        """创建记忆并落盘；标题或正文与既有记忆重复时拒绝创建。

        Args:
            title: 记忆标题。
            content: 记忆正文。
            mem_type: 记忆类型（user / feedback / project / reference）。
            scope: 存储作用域（local 仅当前工作目录 / global 跨工作目录共享）。

        Returns:
            (创建结果提示, 新记忆 id)。

        Raises:
            ValueError: 字段不合法，或与既有记忆重复（提示改用 update_memory）。
            Exception: 文件写入失败。
        """
        with self._lock:
            self._validate(title, content, mem_type)
            self.load_memories()
            duplicate = self._duplicate_of(title, content)
            if duplicate is not None:
                raise ValueError(f"duplicate of {duplicate.id} (same title or content); "
                                 f"use update_memory to revise it instead")
            now = _now()
            memory = Memory(
                id=self._get_id(),
                title=title,
                content=content,
                mem_type=mem_type,
                scope=scope,
                created_at=now,
                updated_at=now,
            )
            message = self._save_memory(memory)
            self.memories[memory.id] = memory
            self._load_signature = None
            return message, memory.id

    def _save_memory(self, memory: Memory, action: str = "created") -> str:
        """把单条记忆原子写入 scope 对应的目录（先写临时文件，再 os.replace 覆盖目标）。

        Args:
            memory: 待保存的记忆。
            action: 结果提示中的动作词（created / updated）。

        Returns:
            创建 / 更新成功提示（含记忆 id 与 scope）。

        Raises:
            Exception: 文件写入失败。
        """
        directory = self._dir_for_scope(memory.scope)
        path = directory / f"{memory.id}.json"
        tmp_path = directory / f"{memory.id}.json.tmp"
        data = asdict(memory)
        data.pop("scope")  # scope 由所在目录决定，不落盘
        try:
            directory.mkdir(parents=True, exist_ok=True)
            tmp_path.write_text(json.dumps(data, indent=4, ensure_ascii=False), encoding="utf-8")
            tmp_path.replace(path)
            return f"[Memory {action}] id: {memory.id} (scope: {memory.scope})"
        except Exception as e:
            _LOGGER.exception(f"[Memory Save] write failed: {path} "
                              f"(scope={memory.scope}, {len(memory.content)} chars)")
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise Exception(f"Memory save error: {e}")

    def load_memory(self, id: str) -> Optional[Memory]:
        """按 id 加载记忆；优先命中内存缓存，否则依次查 local、global 目录并回填缓存。

        Args:
            id: 记忆 id。

        Returns:
            记忆对象；两处都不存在时返回 None。

        Raises:
            ValueError: id 不是合法文件名 token（见 `_path_for_id`）。
        """
        with self._lock:
            cached = self.memories.get(id)
            if cached is not None:
                return cached
            for scope in ("local", "global"):
                path = self._path_for_id(id, scope)
                if path.exists():
                    memory = self._load_memory_file(path, scope)
                    self.memories.setdefault(id, memory)
                    return memory
            _LOGGER.warning(f"[Memory Load] {id} not found in local/global")
            return None

    def load_memories(self) -> list[Memory]:
        """从 local / global 目录加载全部记忆并刷新内存缓存；目录签名未变时直接复用缓存。

        global 先加载、local 后加载；同 id 出现在两处时 local 覆盖 global，且同一 id 只告警
        一次。返回列表按 (scope: global 在前, id) 排序，记忆表行序因此稳定，不随文件系统
        顺序变化（利于系统提示词前缀缓存）。

        Returns:
            已加载的记忆列表；两个目录都不存在或都没有 JSON 时返回空列表。
        """
        with self._lock:
            signature = self._signature()
            if signature == self._load_signature:
                return self._ordered()
            dropped = len(self.memories)
            self.memories.clear()
            if dropped:
                _LOGGER.info(f"[Memory Load] cache cleared before reload: {dropped} cached entr(y/ies) dropped")
            scope_counts = {"global": 0, "local": 0}
            for scope in ("global", "local"):
                directory = self._dir_for_scope(scope)
                if not directory.exists():
                    continue
                for path in sorted(directory.glob("*.json")):
                    try:
                        memory = self._load_memory_file(path, scope)
                    except Exception:
                        _LOGGER.exception(f"[Memory Load] skipping unreadable file {path} (scope={scope})")
                        continue
                    scope_counts[scope] += 1
                    if memory.id in self.memories:
                        if memory.id not in self._warned_duplicate_ids:
                            _LOGGER.warning(f"[Memory Load] duplicate id {memory.id} in both scopes; "
                                            f"{scope} wins ({path.name})")
                            self._warned_duplicate_ids.add(memory.id)
                    self.memories[memory.id] = memory
            self._load_signature = signature

            _LOGGER.info(f"[Memory Load] loaded {len(self.memories)} memor(y/ies): "
                         f"global={scope_counts['global']} local={scope_counts['local']}")
            return self._ordered()

    def update_memory(
        self,
        id: str,
        title: Optional[str] = None,
        content: Optional[str] = None,
        mem_type: Optional[MemoryType] = None,
    ) -> str:
        """按 id 修改既有记忆的标题 / 正文 / 类型；未给的字段保持原值，scope 不可改。

        Args:
            id: 记忆 id。
            title: 新标题；None 表示不变。
            content: 新正文；None 表示不变。
            mem_type: 新类型；None 表示不变。

        Returns:
            更新成功提示（含记忆 id 与 scope）。

        Raises:
            ValueError: 缺少可更新字段、记忆不存在、id 非法、字段不合法或与另一条记忆重复。
            Exception: 文件写入失败。
        """
        with self._lock:
            if title is None and content is None and mem_type is None:
                raise ValueError("nothing to update: give at least one of title/content/mem_type")
            self.load_memories()
            current = self.load_memory(id)
            if current is None:
                raise ValueError(f"memory not found: {id}")
            new_title = current.title if title is None else title
            new_content = current.content if content is None else content
            new_type = current.mem_type if mem_type is None else mem_type
            self._validate(new_title, new_content, new_type)
            duplicate = self._duplicate_of(new_title, new_content, exclude_id=id)
            if duplicate is not None:
                raise ValueError(f"duplicate of {duplicate.id} (same title or content); "
                                 f"update that memory instead")
            updated = Memory(
                id=current.id,
                title=new_title,
                content=new_content,
                mem_type=new_type,
                scope=current.scope,
                created_at=current.created_at,
                updated_at=_now(),
            )
            message = self._save_memory(updated, action="updated")
            self.memories[id] = updated
            self._load_signature = None
            return message

    def delete_memory(self, id: str) -> bool:
        """删除指定记忆：删除 local / global 两处的同名文件，并清掉内存缓存。

        Args:
            id: 记忆 id。

        Returns:
            是否删除成功；两处都不存在或删除失败时返回 False。

        Raises:
            ValueError: id 不是合法文件名 token（见 `_path_for_id`）。
        """
        with self._lock:
            found = False
            for scope in ("local", "global"):
                path = self._path_for_id(id, scope)
                if not path.exists():
                    continue
                found = True
                try:
                    path.unlink()
                    self._load_signature = None
                    _LOGGER.info(f"[Memory Delete] removed {id}.json from {scope}")
                except Exception:
                    _LOGGER.exception(f"[Memory Delete] unlink failed: {path} (id={id}, scope={scope})")
                    return False

            if not found:
                _LOGGER.warning(f"[Memory Delete] {id} not found in local/global; nothing deleted")
                return False
            self.memories.pop(id, None)
            _LOGGER.info(f"[Memory Delete] {id} deleted (files removed + cache evicted)")
            return True


MEMORY_MANAGER = MemoryManager()


def run_save_memory(title: str, content: str,
                    mem_type: MemoryType,
                    scope: MemoryScope = "local") -> str:
    """创建记忆并落盘（工具层入口）。

    Args:
        title: 记忆标题。
        content: 记忆正文。
        mem_type: 记忆类型（user / feedback / project / reference）。
        scope: 存储作用域（local 仅当前工作目录 / global 跨工作目录共享）。

    Returns:
        创建成功提示（含记忆 id 与 scope）。
    """
    message, _ = MEMORY_MANAGER.create_memory(title, content, mem_type, scope=scope)
    return message


def run_update_memory(id: str, title: Optional[str] = None, content: Optional[str] = None,
                      mem_type: Optional[MemoryType] = None) -> str:
    """修改既有记忆（工具层入口）。

    Args:
        id: 记忆 id。
        title: 新标题；None 表示不变。
        content: 新正文；None 表示不变。
        mem_type: 新类型；None 表示不变。

    Returns:
        更新成功提示（含记忆 id 与 scope）。

    Raises:
        ValueError: 缺少可更新字段、记忆不存在、id 非法、字段不合法或与另一条记忆重复。
    """
    return MEMORY_MANAGER.update_memory(id, title=title, content=content, mem_type=mem_type)


def run_delete_memory(id: str) -> str:
    """删除指定记忆（工具层入口）。

    Args:
        id: 记忆 id。

    Returns:
        删除成功提示。

    Raises:
        ValueError: 记忆不存在或 id 非法。
    """
    if not MEMORY_MANAGER.delete_memory(id):
        raise ValueError(f"memory not found: {id}")
    return f"[Memory deleted] id: {id}"


def run_load_memory(id: str) -> str:
    """读取单条记忆的完整内容（工具层入口；系统提示词里的记忆表只含截断预览）。

    Args:
        id: 记忆 id。

    Returns:
        元信息行（id / scope / type / created / updated）+ 标题 + 完整正文。

    Raises:
        ValueError: 记忆不存在或 id 非法。
    """
    memory = MEMORY_MANAGER.load_memory(id)
    if memory is None:
        raise ValueError(f"memory not found: {id}")
    return (f"[Memory] id: {memory.id} (scope: {memory.scope}, type: {memory.mem_type}, "
            f"created: {memory.created_at or 'unknown'}, updated: {memory.updated_at or 'unknown'})\n"
            f"Title: {memory.title}\n\n{memory.content}")
