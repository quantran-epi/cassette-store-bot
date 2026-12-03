"""Unhandled update exceptions must reach the incident log, not just stdout."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from telegram import Update

from src.bot.app import error_handler


@pytest.mark.asyncio
async def test_unhandled_exception_is_written_to_incident_log(monkeypatch):
    incidents = []

    async def _capture(**kwargs):
        incidents.append(kwargs)

    monkeypatch.setattr("src.services.incident.report_incident", _capture)

    update = MagicMock(spec=Update)
    update.effective_chat.id = 951666623
    update.message.text = "chị Hoa 0987654321"
    update.callback_query = None

    context = MagicMock()
    context.error = RuntimeError("boom")
    context.bot = MagicMock()
    context.bot_data = {"settings": MagicMock(telegram_super_admin_id=5585571794)}

    await error_handler(update, context)

    assert len(incidents) == 1
    assert incidents[0]["stage"] == "unhandled_update"
    assert incidents[0]["chat_id"] == 951666623
    assert "boom" in incidents[0]["title"]


@pytest.mark.asyncio
async def test_unhandled_exception_tells_the_user_in_plain_words(monkeypatch):
    """Owner rule: never leave the user staring at nothing after a failed action."""
    from src.services.incident import USER_RETRY_ACTION

    async def _capture(**kwargs):
        return None

    monkeypatch.setattr("src.services.incident.report_incident", _capture)

    update = MagicMock(spec=Update)
    update.effective_chat.id = 951666623
    update.effective_user.id = 8798829578
    update.message.text = "khách A Vang 0913260179"
    update.message.reply_text = AsyncMock()
    update.callback_query = None

    context = MagicMock()
    context.error = RuntimeError("boom")
    context.bot = MagicMock()
    context.bot_data = {"settings": MagicMock(telegram_super_admin_id=1)}

    await error_handler(update, context)

    update.message.reply_text.assert_awaited_once_with(USER_RETRY_ACTION)


@pytest.mark.parametrize(
    "exc",
    [
        __import__("telegram").error.NetworkError("httpx.ReadError: "),
        __import__("telegram").error.TimedOut(),
        __import__("telegram").error.RetryAfter(3),
        __import__("httpx").ReadError("connection reset"),
        __import__("httpx").ConnectError("refused"),
    ],
)
@pytest.mark.asyncio
async def test_transient_network_errors_do_not_page_the_owner(monkeypatch, exc):
    """A dropped connection is not a user-blocking failure: warn only, no incident."""
    incidents = []

    async def _capture(**kwargs):
        incidents.append(kwargs)

    monkeypatch.setattr("src.services.incident.report_incident", _capture)

    update = MagicMock(spec=Update)
    update.message.reply_text = AsyncMock()
    update.callback_query = None

    context = MagicMock()
    context.error = exc
    context.bot = MagicMock()
    context.bot_data = {"settings": MagicMock(telegram_super_admin_id=1)}

    await error_handler(update, context)

    assert incidents == []
    update.message.reply_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_logic_errors_still_file_an_incident(monkeypatch):
    incidents = []

    async def _capture(**kwargs):
        incidents.append(kwargs)

    monkeypatch.setattr("src.services.incident.report_incident", _capture)

    update = MagicMock(spec=Update)
    update.effective_chat.id = 1
    update.effective_user.id = 2
    update.message.text = "x"
    update.message.reply_text = AsyncMock()
    update.callback_query = None

    context = MagicMock()
    context.error = ValueError("bad draft")
    context.bot = MagicMock()
    context.bot_data = {"settings": MagicMock(telegram_super_admin_id=1)}

    await error_handler(update, context)

    assert len(incidents) == 1
    assert incidents[0]["stage"] == "unhandled_update"
