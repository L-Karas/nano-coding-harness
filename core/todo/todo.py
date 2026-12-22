from core.runtime_state import RUNTIME_STATE, TodoEntry
from core.shared.logger import get_logger, preview
from core.template import TODO_ITEM_MESSAGE_TEMPLATE, TODOS_MESSAGE_TEMPLATE

_LOGGER = get_logger(__name__)


def todo_write(todos: list[TodoEntry]) -> str:
    """整体替换当前 todo 清单并回显；参数校验由 ToolPool（TodoWrite 模型）负责。

    Args:
        todos: 新的 todo 条目。

    Returns:
        更新后的 todo 列表文本。
    """
    todo_messages = [
        TODO_ITEM_MESSAGE_TEMPLATE.format(content=todo.content, status=todo.status)
        for todo in todos
    ]
    RUNTIME_STATE.set_todos(list(todos))
    counts = {status: 0 for status in ("pending", "in_progress", "completed")}
    for todo in todos:
        counts[todo.status] = counts.get(todo.status, 0) + 1
    _LOGGER.info(f"[Todo Update] {len(todos)} item(s) (pending={counts['pending']} "
                 f"in_progress={counts['in_progress']} completed={counts['completed']}): "
                 f"{[preview(todo.content) for todo in todos]}")

    return f"Updated todos, current todos:\n {TODOS_MESSAGE_TEMPLATE.format(todos='\n'.join(todo_messages))}"
