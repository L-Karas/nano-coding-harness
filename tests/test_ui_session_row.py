"""会话列表行（_SessionRow）渲染与单行截断 helper（_one_line）：
存储的标题是完整内容，构造时压平空白成单行，渲染时按可用宽度截断。"""
import io

from rich.console import Console
from rich.measure import Measurement

from core.tui.screens.base import _SessionRow, _one_line


def _render(row, width: int) -> str:
    buf = io.StringIO()
    Console(file=buf, width=width, no_color=True).print(row)
    return buf.getvalue().rstrip("\n")


def test_session_row_truncates_long_title_to_available_width():
    row = _SessionRow("x" * 5000, current=False, timestamp="2026-01-02 03:04")
    line = _render(row, 40)
    assert len(line) <= 40
    assert "…" in line
    assert "2026-01-02 03:04" in line, "时间戳保持完整"
    assert "x" * 200 not in line


def test_session_row_flattens_multiline_title_to_single_line():
    row = _SessionRow("first line\nsecond   line", current=False, timestamp="2026-01-02 03:04")
    line = _render(row, 80)
    assert "\n" not in line
    assert "first line second line" in line


def test_session_row_keeps_short_title_and_current_mark():
    row = _SessionRow("short title", current=True, timestamp="2026-01-02 03:04")
    line = _render(row, 80)
    assert "short title  (current session)" in line
    assert line.endswith("2026-01-02 03:04")


def test_session_row_measure_is_rich_protocol_compatible():
    """__rich_measure__ 须符合 Rich 协议 (console, options)，否则 Measurement.get 抛 TypeError。"""
    console = Console(width=80)
    row = _SessionRow("x" * 5000, current=False, timestamp="2026-01-02 03:04")
    natural = row.__rich_measure__(console, console.options)
    assert natural.maximum >= 5000, "自然宽度为完整未截断行宽度，由渲染按可用宽度裁剪"
    assert Measurement.get(console, console.options, row).maximum == 80, "测量值不超过控制台宽度"


def test_one_line_flattens_whitespace_without_limit():
    assert _one_line("  a\n b\t\tc  ") == "a b c"


def test_one_line_truncates_by_cell_width_with_ellipsis():
    assert _one_line("x" * 10, 5) == "xxxx…", "总宽不超过 max_cells（省略号占 1 cell）"
    assert _one_line("x" * 5, 5) == "xxxxx", "恰好等于 max_cells 不截断"
    assert _one_line("中" * 10, 5) == "中中…", "按显示宽度（cell）而不是字符数截断"
    assert _one_line("x" * 10, 0) == ""
