"""core/context/memory 的记忆作用域、目录行为、写入校验与工具层测试。"""
import json
from pathlib import Path

import pytest

import core.config as config
import core.context.memory.memory as memory_module
from core.context.memory.memory import MemoryManager
from core.tools.extra_tools.memory import DeleteMemory, LoadMemory, SaveMemory, UpdateMemory


@pytest.fixture
def manager(tmp_path, monkeypatch):
    """记忆目录隔离到 tmp_path；local 目录名沿用工作目录格式化结果。"""
    memory_root = tmp_path / ".memory"
    monkeypatch.setattr(config.PATHS, "LOCAL_MEMORY_DIR",
                        memory_root / config.format_workdir_name(config.WORKDIR))
    monkeypatch.setattr(config.PATHS, "GLOBAL_MEMORY_DIR", memory_root / "global-memories")
    return MemoryManager()


def test_load_memories_returns_empty_when_dirs_missing(manager):
    assert manager.load_memories() == []


def test_save_memory_tool_scope_defaults_to_local():
    parameters = SaveMemory.to_openai_tool()["function"]["parameters"]
    assert parameters["properties"]["scope"]["default"] == "local"
    assert "scope" not in parameters.get("required", [])


def test_create_local_memory_writes_to_local_dir(manager, monkeypatch):
    monkeypatch.setattr(memory_module, "_now", lambda: "2026-12-27 10:00:00")
    message, memory_id = manager.create_memory("t", "c", "project")

    path = config.PATHS.LOCAL_MEMORY_DIR / f"{memory_id}.json"
    assert message == f"[Memory created] id: {memory_id} (scope: local)"
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "id": memory_id, "title": "t", "content": "c", "mem_type": "project",
        "created_at": "2026-12-27 10:00:00", "updated_at": "2026-12-27 10:00:00"}
    assert not list(config.PATHS.LOCAL_MEMORY_DIR.glob("*.tmp"))
    assert not (config.PATHS.GLOBAL_MEMORY_DIR / f"{memory_id}.json").exists()


def test_create_global_memory_writes_to_global_dir(manager):
    message, memory_id = manager.create_memory("t", "c", "user", scope="global")

    path = config.PATHS.GLOBAL_MEMORY_DIR / f"{memory_id}.json"
    assert message == f"[Memory created] id: {memory_id} (scope: global)"
    assert path.is_file()
    assert not (config.PATHS.LOCAL_MEMORY_DIR / f"{memory_id}.json").exists()


def test_create_memory_rejects_invalid_fields(manager):
    with pytest.raises(ValueError, match="title must not be empty"):
        manager.create_memory("  ", "c", "project")
    with pytest.raises(ValueError, match="content must not be empty"):
        manager.create_memory("t", " \n", "project")
    with pytest.raises(ValueError, match="title too long"):
        manager.create_memory("x" * (memory_module.MEMORY_TITLE_MAX_CHARS + 1), "c", "project")
    with pytest.raises(ValueError, match="content too long"):
        manager.create_memory("t", "x" * (memory_module.MEMORY_CONTENT_MAX_CHARS + 1), "project")
    with pytest.raises(ValueError, match="unknown mem_type"):
        manager.create_memory("t", "c", "note")
    assert manager.memories == {}


def test_create_memory_rejects_duplicate_title_or_content(manager):
    _, first_id = manager.create_memory("日志约定", "内容 A", "project")

    with pytest.raises(ValueError, match=f"duplicate of {first_id}"):
        manager.create_memory("  日志约定 ", "内容 B", "project")     # 标题冲突（空白归一）
    with pytest.raises(ValueError, match=f"duplicate of {first_id}"):
        manager.create_memory("别的标题", "内容 A\n", "project")      # 正文冲突（去尾换行）


def test_update_memory_patches_fields_and_keeps_created_at(manager, monkeypatch):
    monkeypatch.setattr(memory_module, "_now", lambda: "2026-12-27 10:00:00")
    _, memory_id = manager.create_memory("t", "c", "project")
    monkeypatch.setattr(memory_module, "_now", lambda: "2026-12-28 11:00:00")

    message = manager.update_memory(memory_id, content="new", mem_type="feedback")

    assert message == f"[Memory updated] id: {memory_id} (scope: local)"
    stored = json.loads((config.PATHS.LOCAL_MEMORY_DIR / f"{memory_id}.json").read_text(encoding="utf-8"))
    assert stored == {"id": memory_id, "title": "t", "content": "new", "mem_type": "feedback",
                      "created_at": "2026-12-27 10:00:00", "updated_at": "2026-12-28 11:00:00"}
    assert manager.load_memory(memory_id).title == "t"


def test_update_memory_requires_argument(manager):
    _, memory_id = manager.create_memory("t", "c", "project")

    with pytest.raises(ValueError, match="nothing to update"):
        manager.update_memory(memory_id)


def test_update_memory_unknown_id_raises(manager):
    with pytest.raises(ValueError, match="memory not found"):
        manager.update_memory("memory-missing", content="c")


def test_update_memory_rejects_duplicate_of_other(manager):
    _, first_id = manager.create_memory("a", "same content", "project")
    _, second_id = manager.create_memory("b", "other content", "project")

    with pytest.raises(ValueError, match=f"duplicate of {first_id}"):
        manager.update_memory(second_id, title="a")
    with pytest.raises(ValueError, match=f"duplicate of {first_id}"):
        manager.update_memory(second_id, content="same content")
    # 更新自身不算重复
    assert manager.update_memory(first_id, content="再次修订").startswith("[Memory updated]")


def test_memory_tools_are_main_only():
    classes = {cls.to_openai_tool()["function"]["name"]: cls
               for cls in (SaveMemory, UpdateMemory, DeleteMemory, LoadMemory)}
    assert set(classes) == {"save_memory", "update_memory", "delete_memory", "load_memory"}
    for cls in classes.values():
        assert cls.model_construct().agent_type == {"main"}


def test_memory_tools_round_trip(manager, monkeypatch):
    monkeypatch.setattr(memory_module, "MEMORY_MANAGER", manager)

    saved = SaveMemory(title="t", content="c", mem_type="project").run()
    assert isinstance(saved, str)
    assert saved.startswith("[Memory created] id: ") and saved.endswith("(scope: local)")
    memory_id = saved.removeprefix("[Memory created] id: ").split(" ")[0]

    updated = UpdateMemory(id=memory_id, content="c2", mem_type="feedback").run()
    assert updated == f"[Memory updated] id: {memory_id} (scope: local)"

    loaded = LoadMemory(id=memory_id).run()
    assert loaded.startswith(f"[Memory] id: {memory_id} (scope: local, type: feedback, ")
    assert "Title: t" in loaded
    assert loaded.endswith("\n\nc2")

    assert DeleteMemory(id=memory_id).run() == f"[Memory deleted] id: {memory_id}"
    assert manager.load_memory(memory_id) is None
    with pytest.raises(ValueError, match="memory not found"):
        LoadMemory(id=memory_id).run()


def test_load_memories_merges_global_before_local(manager):
    manager.create_memory("l", "lc", "project")
    manager.create_memory("g", "gc", "user", scope="global")

    memories = manager.load_memories()

    assert [(m.title, m.scope) for m in memories] == [("g", "global"), ("l", "local")]


def test_load_memories_orders_by_scope_then_id(manager):
    _, local_a = manager.create_memory("la", "a", "project")
    _, global_id = manager.create_memory("g", "g", "user", scope="global")
    _, local_b = manager.create_memory("lb", "b", "project")

    memories = manager.load_memories()

    assert [m.id for m in memories] == [global_id] + sorted([local_a, local_b])


def test_load_memories_reuses_cache_until_files_change(manager, monkeypatch):
    manager.create_memory("t", "c", "project")
    loads = []
    original = MemoryManager._load_memory_file
    monkeypatch.setattr(MemoryManager, "_load_memory_file",
                        staticmethod(lambda path, scope: loads.append(path.name) or original(path, scope)))

    manager.load_memories()
    manager.load_memories()
    assert len(loads) == 1

    (config.PATHS.LOCAL_MEMORY_DIR / "memory-extra.json").write_text(
        json.dumps({"id": "memory-extra", "title": "extra", "content": "c2", "mem_type": "project"}),
        encoding="utf-8")
    memories = manager.load_memories()
    assert len(loads) == 3          # 重载重读两个文件（原条目 + 新增条目）
    assert "memory-extra" in {m.id for m in memories}


def test_load_memories_prefers_local_on_duplicate_id(manager):
    for directory, content in ((config.PATHS.GLOBAL_MEMORY_DIR, "global"),
                               (config.PATHS.LOCAL_MEMORY_DIR, "local")):
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "memory-dup.json").write_text(
            json.dumps({"id": "memory-dup", "title": "t", "content": content,
                        "mem_type": "project"}),
            encoding="utf-8")

    memories = manager.load_memories()

    assert len(memories) == 1
    assert (memories[0].content, memories[0].scope) == ("local", "local")


def test_load_ignores_scope_written_in_json(manager):
    config.PATHS.LOCAL_MEMORY_DIR.mkdir(parents=True, exist_ok=True)
    path = config.PATHS.LOCAL_MEMORY_DIR / "memory-stale.json"
    path.write_text(json.dumps({"id": "memory-stale", "title": "t", "content": "c",
                                "mem_type": "project", "scope": "global"}),
                    encoding="utf-8")

    assert manager.load_memory("memory-stale").scope == "local"


def test_load_memory_searches_both_scopes(manager):
    _, global_id = manager.create_memory("g", "gc", "user", scope="global")
    _, local_id = manager.create_memory("l", "lc", "project")

    fresh = MemoryManager()
    assert fresh.load_memory(global_id).scope == "global"
    assert fresh.load_memory(local_id).scope == "local"
    assert fresh.load_memory("memory-missing") is None


def test_delete_memory_searches_both_scopes(manager):
    _, global_id = manager.create_memory("g", "gc", "user", scope="global")
    _, local_id = manager.create_memory("l", "lc", "project")

    assert manager.delete_memory(local_id) is True
    assert not (config.PATHS.LOCAL_MEMORY_DIR / f"{local_id}.json").exists()
    assert manager.delete_memory(global_id) is True
    assert not (config.PATHS.GLOBAL_MEMORY_DIR / f"{global_id}.json").exists()
    assert manager.delete_memory("memory-missing") is False


def test_delete_memory_removes_duplicate_copies(manager):
    for directory in (config.PATHS.GLOBAL_MEMORY_DIR, config.PATHS.LOCAL_MEMORY_DIR):
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "memory-dup.json").write_text(
            json.dumps({"id": "memory-dup", "title": "t", "content": "c",
                        "mem_type": "project"}),
            encoding="utf-8")

    assert manager.delete_memory("memory-dup") is True
    assert not (config.PATHS.LOCAL_MEMORY_DIR / "memory-dup.json").exists()
    assert not (config.PATHS.GLOBAL_MEMORY_DIR / "memory-dup.json").exists()


def test_memory_tools_reject_path_traversal_ids(manager, monkeypatch, tmp_path):
    monkeypatch.setattr(memory_module, "MEMORY_MANAGER", manager)
    sentinel = tmp_path / ".skills.json"
    sentinel.write_text("{}", encoding="utf-8")

    with pytest.raises(ValueError, match="invalid memory id"):
        manager.load_memory("../../.skills")
    with pytest.raises(ValueError, match="invalid memory id"):
        manager.update_memory("../../.skills", content="c")
    with pytest.raises(ValueError, match="invalid memory id"):
        manager.delete_memory("../../.skills")
    with pytest.raises(ValueError, match="invalid memory id"):
        LoadMemory(id="../../.skills").run()
    assert sentinel.exists()


def test_update_memory_duplicate_check_loads_uncached_entries(manager):
    directory = config.PATHS.LOCAL_MEMORY_DIR
    directory.mkdir(parents=True, exist_ok=True)
    for mid, title in (("memory-aaaaaaaa", "标题甲"), ("memory-bbbbbbbb", "标题乙")):
        (directory / f"{mid}.json").write_text(
            json.dumps({"id": mid, "title": title, "content": f"内容 {title}", "mem_type": "project"}),
            encoding="utf-8")

    with pytest.raises(ValueError, match="duplicate of memory-aaaaaaaa"):
        manager.update_memory("memory-bbbbbbbb", title="标题甲")


def test_create_memory_write_failure_leaves_no_cache_entry(manager, monkeypatch):
    def fail_write_text(self, *args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_text", fail_write_text)
    with pytest.raises(Exception, match="Memory save error: disk full"):
        manager.create_memory("t", "c", "project")
    assert manager.memories == {}


def test_load_memory_backfills_cache_from_disk(manager):
    directory = config.PATHS.LOCAL_MEMORY_DIR
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "memory-cccccccc.json").write_text(
        json.dumps({"id": "memory-cccccccc", "title": "t", "content": "c", "mem_type": "project"}),
        encoding="utf-8")

    assert "memory-cccccccc" not in manager.memories
    assert manager.load_memory("memory-cccccccc").content == "c"
    assert "memory-cccccccc" in manager.memories
