"""Every LLM call must carry the current Vietnam wall-clock time.

Relative dates ("mai giao", "chiều nay", "thứ 5") only resolve if the model knows
today. One guard on the shared client covers every call site, current and future.
"""

import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from openai import AsyncOpenAI

from src.bot.app import _vn_clock_now, guard_llm_clock
from src.services.extractor import extract_order_from_text

STAMP = "2026-12-14 21:55 (Thứ 2) giờ Việt Nam (UTC+7)"


@pytest.fixture
def recorded(monkeypatch):
    """A guarded client whose two SDK entry points only record what they were sent."""
    monkeypatch.setattr("src.bot.app._vn_clock_now", lambda: STAMP)
    client = AsyncOpenAI(api_key="test")
    sent: dict[str, dict] = {}

    async def fake_create(*args, **kwargs):
        sent["create"] = kwargs
        return sent.get(
            "reply", MagicMock(choices=[MagicMock(message=MagicMock(parsed=None, content="{}"))])
        )

    async def fake_parse(*args, **kwargs):
        sent["parse"] = kwargs
        return sent.get(
            "reply", MagicMock(choices=[MagicMock(message=MagicMock(parsed=None, content="{}"))])
        )

    client.chat.completions.create = fake_create
    client.beta.chat.completions.parse = fake_parse
    guard_llm_clock(client)
    return client, sent


async def test_chat_call_without_a_system_message_gains_the_clock(recorded):
    client, sent = recorded

    await client.chat.completions.create(model="m", messages=[{"role": "user", "content": "hi"}])

    assert sent["create"]["messages"][-1] == {
        "role": "system",
        "content": f"Thời điểm hiện tại: {STAMP}",
    }


async def test_existing_system_message_is_extended_not_replaced(recorded):
    client, sent = recorded
    original = [{"role": "system", "content": "Bạn là trợ lý."}]

    await client.beta.chat.completions.parse(model="m", messages=original)

    system = sent["parse"]["messages"][0]
    assert system["content"].startswith("Bạn là trợ lý.")
    assert STAMP in system["content"]
    assert original == [{"role": "system", "content": "Bạn là trợ lý."}]  # caller's list intact


async def test_a_real_extraction_sends_the_clock(recorded):
    client, sent = recorded
    payload = (
        '{"customer_name":"Chị Lan","customer_phone":"0901234567",'
        '"shipping_address":"Hà Nội","items_text":"2 băng Tuấn Vũ","total_amount":250000}'
    )
    sent["reply"] = MagicMock(
        choices=[MagicMock(message=MagicMock(parsed=None, content=payload))]
    )

    await extract_order_from_text(client, "cc-high", "mai giao chị Lan 0901234567")

    sent_calls = [v for k, v in sent.items() if k in ("create", "parse")]
    assert sent_calls
    for kwargs in sent_calls:
        system = kwargs["messages"][0]
        assert system["role"] == "system"
        assert STAMP in system["content"]


def test_no_llm_client_is_built_outside_the_guarded_factory():
    """A new client built elsewhere would silently bypass the clock guard."""
    offenders = [
        f"{p}:{i}"
        for p in Path("src").rglob("*.py")
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if re.search(r"\bAsyncOpenAI\(", line)
    ]
    assert len(offenders) == 1 and offenders[0].startswith("src/bot/app.py:"), offenders


def test_clock_line_names_vietnam_and_the_real_time():
    line = _vn_clock_now()
    assert "giờ Việt Nam (UTC+7)" in line
    assert re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2} \(Thứ [2-7]|Chủ Nhật\)", line)
