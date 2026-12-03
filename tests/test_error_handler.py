"""Unhandled update exceptions must reach the incident log, not just stdout."""

from unittest.mock import MagicMock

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
