"""输入占位单行可容纳 + 次级文字可读性。"""
import asyncio

from rich.cells import cell_len
from textual.widgets import Static

from core.tui.footer import token_bar_text
from core.tui.theme import BUSY_PLACEHOLDER, PLACEHOLDER, SECONDARY_TEXT
from tests.support import chat_app


def test_placeholder_fits_input_line():
    for text in (PLACEHOLDER, BUSY_PLACEHOLDER):
        assert "\n" not in text

    async def main() -> None:
        async with chat_app() as (app, _):
            prompt = app._prompt()
            for text in (PLACEHOLDER, BUSY_PLACEHOLDER):
                assert cell_len(text) <= prompt.content_region.width

    asyncio.run(main())


def test_secondary_text_color_raised():
    assert token_bar_text(0, 0).spans[0].style == SECONDARY_TEXT

    async def main() -> None:
        async with chat_app() as (app, _):
            assert app.query_one("#footer", Static).styles.color.hex.lower() == SECONDARY_TEXT
            assert app.query_one("#info-hint", Static).styles.color.hex.lower() == SECONDARY_TEXT
            empty = app.query_one("#todos-list .info-row", Static)
            assert empty.styles.color.hex.lower() == SECONDARY_TEXT

    asyncio.run(main())
