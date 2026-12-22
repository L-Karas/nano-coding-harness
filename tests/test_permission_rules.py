"""权限规则文件：解析、校验与匹配语义。"""
import json
from pathlib import Path
from unittest.mock import MagicMock

from core.extension.builtin import permission
from core.extension.builtin.permission import (
    _relative_path,
    external_directory_action,
    load_rules,
    match_command,
    match_path,
    resolve_matches,
)


def _write(tmp_path, payload):
    path = tmp_path / ".permissions.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_match_command_returns_all_hits_in_file_order(tmp_path):
    rules = load_rules(_write(tmp_path, {"terminal": {"command": {"^git": "allow", "force": "deny", "^git push": "ask"}}}))
    assert match_command(rules, "git push --force") == [("allow", "^git"), ("deny", "force"), ("ask", "^git push")]


def test_missing_file_returns_empty_rules(tmp_path):
    rules = load_rules(tmp_path / "none.json")
    assert rules.terminal == [] and rules.external_directory == {}
    assert match_command(rules, "ls") == []


def test_invalid_json_returns_empty_rules_and_logs_error(tmp_path, monkeypatch):
    logger = MagicMock(); monkeypatch.setattr(permission, "_LOGGER", logger)
    path = tmp_path / ".permissions.json"; path.write_text("{oops", encoding="utf-8")
    assert load_rules(path).terminal == []
    assert logger.exception.called


def test_bad_regex_and_bad_action_drop_only_that_entry(tmp_path, monkeypatch):
    logger = MagicMock(); monkeypatch.setattr(permission, "_LOGGER", logger)
    rules = load_rules(_write(tmp_path, {"terminal": {"command": {"(": "deny", "^ls": "maybe", "^pwd": "allow"}}}))
    assert [pattern.pattern for pattern, _ in rules.terminal] == ["^pwd"]
    assert logger.error.call_count == 2


def test_matching_is_case_insensitive(tmp_path):
    rules = load_rules(_write(tmp_path, {"terminal": {"command": {"SUDO": "deny"}}}))
    assert match_command(rules, "sudo ls") == [("deny", "SUDO")]


def test_external_directory_per_tool(tmp_path):
    rules = load_rules(_write(tmp_path, {
        "read_file": {"external_directory": "allow"},
        "write_file": {"external_directory": "deny"},
        "edit_file": {"external_directory": "ask"},
    }))
    assert external_directory_action(rules, "read_file") == "allow"
    assert external_directory_action(rules, "write_file") == "deny"
    assert external_directory_action(rules, "edit_file") == "ask"
    assert external_directory_action(rules, "grep") is None


def test_unknown_tool_and_unknown_field_ignored_with_warn(tmp_path, monkeypatch):
    logger = MagicMock(); monkeypatch.setattr(permission, "_LOGGER", logger)
    rules = load_rules(_write(tmp_path, {"grep": {"external_directory": "allow"},
                                         "terminal": {"unknown_field": 1, "command": {"^ls": "allow"}}}))
    assert external_directory_action(rules, "grep") is None
    assert [pattern.pattern for pattern, _ in rules.terminal] == ["^ls"]
    assert logger.warning.called


def test_non_dict_top_level_returns_empty_rules_and_logs_error(tmp_path, monkeypatch):
    logger = MagicMock(); monkeypatch.setattr(permission, "_LOGGER", logger)
    rules = load_rules(_write(tmp_path, ["terminal"]))
    assert rules.terminal == [] and rules.external_directory == {}
    assert logger.error.called


def test_empty_known_sections_warn_zero_rules(tmp_path, monkeypatch):
    logger = MagicMock(); monkeypatch.setattr(permission, "_LOGGER", logger)
    rules = load_rules(_write(tmp_path, {"terminal": {}, "read_file": {}}))
    assert rules.terminal == [] and rules.external_directory == {}
    messages = [call.args[0] for call in logger.warning.call_args_list]
    assert any("terminal" in message and "no valid rule" in message for message in messages)
    assert any("read_file" in message and "no valid rule" in message for message in messages)


def test_terminal_without_command_warns(tmp_path, monkeypatch):
    logger = MagicMock(); monkeypatch.setattr(permission, "_LOGGER", logger)
    assert load_rules(_write(tmp_path, {"terminal": {"command": None}})).terminal == []
    messages = [call.args[0] for call in logger.warning.call_args_list]
    assert any("terminal" in message and "no valid rule" in message for message in messages)


def test_read_failure_returns_empty_rules_and_logs_read_error(tmp_path, monkeypatch):
    logger = MagicMock(); monkeypatch.setattr(permission, "_LOGGER", logger)
    path = tmp_path / ".permissions.json"; path.write_text("{}", encoding="utf-8")

    def boom(self, *args, **kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "read_text", boom)
    assert load_rules(path).terminal == []
    assert logger.exception.called
    message = logger.exception.call_args.args[0]
    assert "read failed" in message and "all rules ignored" in message


def test_json_parse_error_message_carries_exception_type(tmp_path, monkeypatch):
    logger = MagicMock(); monkeypatch.setattr(permission, "_LOGGER", logger)
    path = tmp_path / ".permissions.json"; path.write_text("{oops", encoding="utf-8")
    assert load_rules(path).terminal == []
    assert logger.exception.called
    message = logger.exception.call_args.args[0]
    assert "JSON" in message and "all rules ignored" in message


def test_invalid_section_types_drop_section_with_error(tmp_path, monkeypatch):
    logger = MagicMock(); monkeypatch.setattr(permission, "_LOGGER", logger)
    rules = load_rules(_write(tmp_path, {
        "terminal": {"command": "not-a-dict"},
        "read_file": "allow",
        "write_file": {"external_directory": "deny"},
    }))
    assert rules.terminal == []
    assert external_directory_action(rules, "read_file") is None
    assert external_directory_action(rules, "write_file") == "deny"
    assert logger.error.call_count == 2


def test_terminal_external_directory_parsed(tmp_path):
    rules = load_rules(_write(tmp_path, {"terminal": {"external_directory": "allow"}}))
    assert external_directory_action(rules, "terminal") == "allow"


def test_terminal_with_only_external_directory_does_not_warn(tmp_path, monkeypatch):
    logger = MagicMock(); monkeypatch.setattr(permission, "_LOGGER", logger)
    load_rules(_write(tmp_path, {"terminal": {"external_directory": "allow"}}))
    assert not logger.warning.called


def test_file_tool_path_rules_parsed_in_order(tmp_path):
    rules = load_rules(_write(tmp_path, {"read_file": {"path": {"^\\.env$": "deny", "secret": "allow"}}}))
    assert [(pattern.pattern, action) for pattern, action in rules.paths["read_file"]] == [
        ("^\\.env$", "deny"), ("secret", "allow")]


def test_bad_path_entry_drops_only_that_entry(tmp_path, monkeypatch):
    logger = MagicMock(); monkeypatch.setattr(permission, "_LOGGER", logger)
    rules = load_rules(_write(tmp_path, {"read_file": {"path": {"(": "deny", "^\\.env$": "maybe", "secret": "allow"}}}))
    assert [(pattern.pattern, action) for pattern, action in rules.paths["read_file"]] == [("secret", "allow")]
    assert logger.error.call_count == 2


def test_path_non_dict_drops_table_keeps_external_directory(tmp_path, monkeypatch):
    logger = MagicMock(); monkeypatch.setattr(permission, "_LOGGER", logger)
    rules = load_rules(_write(tmp_path, {"read_file": {"external_directory": "ask", "path": "nope"}}))
    assert external_directory_action(rules, "read_file") == "ask"
    assert not rules.paths.get("read_file")
    assert logger.error.called


def test_file_tool_unknown_field_warns_rule_still_applies(tmp_path, monkeypatch):
    logger = MagicMock(); monkeypatch.setattr(permission, "_LOGGER", logger)
    rules = load_rules(_write(tmp_path, {"read_file": {"unknown": 1, "path": {"^a": "allow"}}}))
    assert rules.paths["read_file"][0][0].pattern == "^a"
    assert logger.warning.called


def test_match_path_returns_all_hits_in_file_order(tmp_path):
    rules = load_rules(_write(tmp_path, {"read_file": {"path": {"\\.env": "deny", "^src/": "allow"}}}))
    assert match_path(rules, "read_file", "src/.env") == [("deny", "\\.env"), ("allow", "^src/")]


def test_match_path_is_case_insensitive(tmp_path):
    rules = load_rules(_write(tmp_path, {"read_file": {"path": {"SECRET": "deny"}}}))
    assert match_path(rules, "read_file", "Secret.txt") == [("deny", "SECRET")]


def test_resolve_matches_severity_and_last_of_same_action():
    assert resolve_matches([]) is None
    assert resolve_matches([("allow", "a"), ("deny", "d")]) == ("deny", "d")
    assert resolve_matches([("deny", "d"), ("allow", "a")]) == ("deny", "d")
    assert resolve_matches([("allow", "a"), ("ask", "k")]) == ("ask", "k")
    assert resolve_matches([("allow", "a"), ("ask", "k"), ("deny", "d")]) == ("deny", "d")
    assert resolve_matches([("ask", "k1"), ("ask", "k2")]) == ("ask", "k2")


def test_resolve_matches_returns_the_list_element_itself():
    """权限门用对象身份判断「越界命中胜出」，因此必须返回列表中的同一元素。"""
    hit = ("ask", "Access outside working directory:")
    assert resolve_matches([("allow", "a"), hit]) is hit


def test_relative_path_inside_outside_and_dot(tmp_path):
    workdir = tmp_path / "proj"
    workdir.mkdir()
    workdir = workdir.resolve()
    assert _relative_path((workdir / "src" / "a.py").resolve(), workdir) == "src/a.py"
    assert _relative_path((workdir.parent / "x.txt").resolve(), workdir) == "../x.txt"
    assert _relative_path(workdir, workdir) == "."


def test_relative_path_cross_drive_falls_back_to_absolute(tmp_path, monkeypatch):
    workdir = tmp_path / "proj"
    workdir.mkdir()
    resolved = (tmp_path / "other" / "x.txt").resolve()

    def boom(path, start):
        raise ValueError("path is on mount 'D:', start on mount 'E:'")

    monkeypatch.setattr(permission.os.path, "relpath", boom)
    assert _relative_path(resolved, workdir) == resolved.as_posix()


def test_pattern_table_non_dict_message_says_table(tmp_path, monkeypatch):
    logger = MagicMock(); monkeypatch.setattr(permission, "_LOGGER", logger)
    load_rules(_write(tmp_path, {"read_file": {"path": "nope"}}))
    assert any("table ignored" in call.args[0] for call in logger.error.call_args_list)
