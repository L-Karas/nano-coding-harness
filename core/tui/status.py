"""状态行部件：文本 + 可选 Rich Spinner 轮播（Textual auto_refresh 驱动，非动画态停表）。

显示分两层：基础状态（回合 / 状态上下文写入）与挂起询问提示（AskPanel 写入的 overlay）。
询问提示只覆盖显示、不改基础状态，因此不会进入状态上下文的快照；询问收起后自动回到当前
基础状态，上下文退出时也只需按其写入的文本恢复基础状态。
"""

from typing import Any

from rich.spinner import Spinner
from rich.text import Text
from textual.widgets import Static


class _StatusLine(Static):
    """状态行：文本 + 可选 Rich Spinner 轮播（Textual auto_refresh 驱动，非动画态停表）。"""

    def __init__(self, **kwargs: Any) -> None:
        """初始化状态行。

        Args:
            kwargs: 透传给 Static 的参数。
        """
        super().__init__("", **kwargs)
        self._text = ""  # 当前显示的文本
        self._spinner: Spinner | None = None
        self._base: tuple[str, bool] = ("", False)
        self._overlay: tuple[str, bool] | None = None

    def set_text(self, text: str, spin: bool = False) -> None:
        """设置基础状态文本（纯文本渲染）；spin 为真时用 Rich Spinner 轮播并自动重绘。

        Args:
            text: 状态文本。
            spin: 是否显示 spinner 动画。

        挂起询问提示显示期间只更新基础状态，提示收起后生效。
        """
        self._base = (text, spin)
        self._apply()

    def swap(self, text: str, spin: bool = True) -> tuple[str, bool]:
        """切换基础状态文本。

        Args:
            text: 新状态文本。
            spin: 是否显示 spinner 动画。

        Returns:
            旧基础状态 (文本, 是否动画)，供调用方恢复。
        """
        previous = self._base
        self._base = (text, spin)
        self._apply()
        return previous

    def restore(self, shown: str, previous: tuple[str, bool]) -> None:
        """恢复状态上下文进入前的基础状态；仅当基础状态仍为该上下文写入的文本时恢复。

        Args:
            shown: 状态上下文写入的文本。
            previous: 进入前保存的旧状态 (文本, 是否动画)。

        上下文运行期间基础状态可能被「Interrupting…」等改写；此时保持现状。
        """
        if self._base[0] != shown:
            return
        self._base = previous
        self._apply()

    def set_overlay(self, text: str, spin: bool) -> None:
        """显示挂起询问提示（覆盖基础状态，不改基础状态）。

        Args:
            text: 提示文本。
            spin: 是否显示 spinner 动画。
        """
        self._overlay = (text, spin)
        self._apply()

    def clear_overlay(self) -> None:
        """清除挂起询问提示，恢复显示基础状态。"""
        if self._overlay is None:
            return
        self._overlay = None
        self._apply()

    def _apply(self) -> None:
        """把当前应显示的文本（提示优先于基础状态）落到部件，内容未变时跳过。"""
        text, spin = self._overlay if self._overlay is not None else self._base
        if text == self._text and spin == (self._spinner is not None):
            return  # 同一状态重复设置：不重建 Spinner（避免动画相位抖动）
        self._text = text
        self._spinner = Spinner("dots", text=Text(text)) if spin else None
        if self._spinner is not None:
            if self.auto_refresh is None:
                self.auto_refresh = self._spinner.interval / 1000
            self.update(self._spinner)
        else:
            self.auto_refresh = None
            self.update(Text(text))
