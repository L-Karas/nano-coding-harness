"""core/shared/file_io.update_json：写前先读的合并语义（对象 / 数组默认值）。"""
import json

from core.shared.file_io import update_json


def test_update_json_merges_with_disk_content(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"a": 1, "b": {"x": 2}}), encoding="utf-8")

    def mutate(data):
        data.setdefault("b", {})["y"] = 3  # 只应用本次改动

    update_json(path, mutate)

    assert json.loads(path.read_text(encoding="utf-8")) == {"a": 1, "b": {"x": 2, "y": 3}}


def test_update_json_treats_empty_file_as_missing(tmp_path):
    """0 字节文件（旧 bootstrap 占位）按缺失处理，不抛 JSONDecodeError。"""
    path = tmp_path / "state.json"
    path.write_text("", encoding="utf-8")

    def mutate(data):
        data["x"] = 1

    update_json(path, mutate)
    assert json.loads(path.read_text(encoding="utf-8")) == {"x": 1}


def test_update_json_defaults_when_missing(tmp_path):
    path = tmp_path / "state.json"

    def mutate(data):
        data["providers"] = {"p": {"api_key": "k"}}

    assert update_json(path, mutate) == {"providers": {"p": {"api_key": "k"}}}
    assert json.loads(path.read_text(encoding="utf-8")) == {"providers": {"p": {"api_key": "k"}}}


def test_update_json_creates_missing_parent_dir(tmp_path):
    path = tmp_path / "missing" / "state.json"

    def mutate(data):
        data["x"] = 1

    update_json(path, mutate)
    assert json.loads(path.read_text(encoding="utf-8")) == {"x": 1}


def test_update_json_supports_list_default(tmp_path):
    path = tmp_path / "jobs.json"

    def add_first(jobs):
        jobs.append({"id": "cron-1"})

    def add_second(jobs):
        jobs.append({"id": "cron-2"})

    assert update_json(path, add_first, default=[]) == [{"id": "cron-1"}]
    assert update_json(path, add_second, default=[]) == [{"id": "cron-1"}, {"id": "cron-2"}], \
        "第二次写入读盘合并，不覆盖第一次的条目"
