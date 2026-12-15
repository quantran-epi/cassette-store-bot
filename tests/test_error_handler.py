"""Unhandled update exceptions must reach the incident log, not just stdout."""

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from telegram import Update
from telegram.error import NetworkError, RetryAfter, TimedOut

from src.bot.app import error_handler
from src.services import error_storm


@pytest.fixture(autouse=True)
def fresh_storms(monkeypatch, tmp_path):
    """Isolate storm state and the incident file so tests never touch the real log."""
    from src.services import incident as incident_mod

    monkeypatch.setattr(incident_mod, "INCIDENT_LOG", tmp_path / "incidents.jsonl")
    monkeypatch.setattr(
        error_storm, "LOGIC_STORM", error_storm.ErrorStorm("unhandled_update", open_on_first=True)
    )
    monkeypatch.setattr(error_storm, "TRANSIENT_STORM", error_storm.ErrorStorm("network_degraded"))


def _context(exc, admin_id=1):
    context = MagicMock()
    context.error = exc
    context.bot = MagicMock()
    context.bot_data = {"settings": MagicMock(telegram_super_admin_id=admin_id)}
    return context


def _message_update(**attrs):
    update = MagicMock(spec=Update)
    update.effective_chat.id = attrs.get("chat_id", 1)
    update.effective_user.id = attrs.get("user_id", 2)
    update.message.text = attrs.get("text", "x")
    update.message.reply_text = AsyncMock()
    update.callback_query = None
    return update


@pytest.mark.asyncio
async def test_unhandled_exception_is_written_to_incident_log(monkeypatch):
    filed = []
    monkeypatch.setattr(
        "src.services.incident.append_incident_entry", lambda entry: filed.append(entry)
    )

    await error_handler(
        _message_update(chat_id=951666623, text="khách A Vang 0913260179"),
        _context(RuntimeError("boom")),
    )

    assert len(filed) == 1
    assert filed[0]["stage"] == "unhandled_update"
    assert filed[0]["chat_id"] == 951666623
    assert "boom" in filed[0]["title"]


@pytest.mark.asyncio
async def test_unhandled_exception_tells_the_user_in_plain_words(monkeypatch):
    """Owner rule: never leave the user staring at nothing after a failed action."""
    from src.services.incident import USER_RETRY_ACTION

    monkeypatch.setattr("src.services.incident.append_incident_entry", lambda entry: None)

    update = _message_update()
    await error_handler(update, _context(RuntimeError("boom")))

    update.message.reply_text.assert_awaited_once_with(USER_RETRY_ACTION)


@pytest.mark.parametrize(
    "exc",
    [
        NetworkError("httpx.ReadError: "),
        TimedOut(),
        RetryAfter(3),
        httpx.ReadError("connection reset"),
        httpx.ConnectError("refused"),
    ],
)
@pytest.mark.asyncio
async def test_a_single_transient_error_is_only_a_warning(monkeypatch, exc):
    """A lone dropped connection is not an outage: no incident, no user message."""
    filed = []
    monkeypatch.setattr(
        "src.services.incident.append_incident_entry", lambda entry: filed.append(entry)
    )

    update = _message_update()
    await error_handler(update, _context(exc))

    assert filed == []
    update.message.reply_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_transient_storm_files_exactly_one_incident(monkeypatch):
    """≥5 transients in the window => one incident; the rest only bump the counter."""
    filed = []
    bumps = []
    monkeypatch.setattr(
        "src.services.incident.append_incident_entry", lambda entry: filed.append(entry)
    )
    monkeypatch.setattr(
        "src.services.incident.bump_open_incident", lambda stage, n: bumps.append(n)
    )

    update = _message_update()
    for _ in range(10):
        await error_handler(update, _context(NetworkError("read error")))

    assert [e["stage"] for e in filed] == ["network_degraded"]
    assert bumps and bumps[-1] == 10


@pytest.mark.asyncio
async def test_logic_errors_still_file_an_incident(monkeypatch):
    filed = []
    monkeypatch.setattr(
        "src.services.incident.append_incident_entry", lambda entry: filed.append(entry)
    )

    await error_handler(_message_update(), _context(ValueError("bad draft")))

    assert len(filed) == 1
    assert filed[0]["stage"] == "unhandled_update"


@pytest.mark.asyncio
async def test_repeated_logic_errors_do_not_add_lines(monkeypatch):
    filed = []
    bumps = []
    monkeypatch.setattr(
        "src.services.incident.append_incident_entry", lambda entry: filed.append(entry)
    )
    monkeypatch.setattr(
        "src.services.incident.bump_open_incident", lambda stage, n: bumps.append(n)
    )

    update = _message_update()
    for _ in range(5):
        await error_handler(update, _context(ValueError("bad draft")))

    assert len(filed) == 1
    assert bumps and bumps[-1] == 5


def test_every_written_entry_gets_a_timestamp(tmp_path, monkeypatch):
    """A production incident without `ts` cannot be sorted or windowed."""
    from src.services import incident as incident_mod

    path = tmp_path / "incidents.jsonl"
    monkeypatch.setattr(incident_mod, "INCIDENT_LOG", path)

    incident_mod.append_incident_entry({"stage": "network_degraded", "ts": None, "repeats": 5})

    entry = __import__("json").loads(path.read_text(encoding="utf-8").splitlines()[0])
    assert entry["ts"]


@pytest.mark.asyncio
async def test_expired_callback_query_is_not_an_incident(monkeypatch):
    """Old-message taps make Telegram reject answerCallbackQuery; that is noise.

    Owner ruled 2026-12-15 21:04 incident on "vnp:all" was just a stale button.
    """
    from telegram.error import BadRequest

    filed = []
    monkeypatch.setattr(
        "src.services.incident.append_incident_entry", lambda entry: filed.append(entry)
    )
    update = MagicMock(spec=Update)
    update.effective_chat.id = 5585571794
    update.effective_user.id = 5585571794
    update.message = None
    update.callback_query.data = "vnp:all"
    update.callback_query.answer = AsyncMock()

    await error_handler(
        update,
        _context(BadRequest("Query is too old and response timeout expired or query id is invalid")),
    )

    assert filed == []
    update.callback_query.answer.assert_not_awaited()
