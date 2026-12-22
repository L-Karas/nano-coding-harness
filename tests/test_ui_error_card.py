"""render_error 适配：错误在聊天板上渲染成 error 卡（仅界面展示，不写入会话）。"""
import asyncio

from core import interaction
from core.tui.ui_textual import ChatApp
from tests.support import render_bridge


def _card_text(card) -> str:
    """把一张卡的正文按挂载顺序拼成纯文本。"""
    return "\n".join(str(body.render()) for body in card.query(".card-body"))


def test_interaction_render_error_adds_error_card():
    async def main() -> None:
        app = ChatApp(handle_query=lambda query: None)
        with render_bridge(app):
            async with app.run_test() as pilot:
                interaction.render_error("[Error] RuntimeError: Max retries (3) exceeded: Connection error.")
                await pilot.pause()
                cards = list(app.query("#chat .card"))
                assert len(cards) == 1
                card = cards[0]
                assert card.has_class("error")
                assert card.styles.background.hex.lower() == "#3c2828"
                text = _card_text(card)
                assert "⚠️ Agent Error" in text
                assert "[Error] RuntimeError: Max retries (3) exceeded: Connection error." in text
                assert list(app._notifications) == [], "错误卡不是 toast"
    asyncio.run(main())
