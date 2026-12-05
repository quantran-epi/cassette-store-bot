from unittest.mock import AsyncMock, MagicMock

import pytest
from telegram import Message, Update
from telegram.ext import CallbackContext

from src.bot.handlers.callbacks import handle_order_callback
from src.bot.handlers.order_actions import handle_action_state_text
from src.db.orders import list_orders_by_status
from src.models.order import OrderStatus

DRAFT_ID = "0c0dc0de"


def _draft(cod_amount=0, total_amount=300000):
    return {
        "draft_id": DRAFT_ID,
        "customer_name": "Bác Năm",
        "customer_phone": "0901112223",
        "shipping_address": "5 Lý Thường Kiệt",
        "items_text": "2 băng",
        "total_amount": total_amount,
        "cod_amount": cod_amount,
        "deposit_amount": 0,
        "payment_method": "COD",
        "notes": "",
        "photo_file_ids": [],
    }


def _ctx(db, pending: dict):
    context = MagicMock(spec=CallbackContext)
    context.user_data = {"pending_orders": {DRAFT_ID: pending}}
    app_context = MagicMock()
    app_context.db = db
    context.application.bot_data = {"app_context": app_context}
    return context


def _sent_text(query) -> str:
    args, kwargs = query.edit_message_text.call_args
    return kwargs.get("text") or args[0]


def _sent_markup(query):
    args, kwargs = query.edit_message_text.call_args
    return kwargs.get("reply_markup") or args[1]


def _query_update(data):
    query = MagicMock()
    query.data = data
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    update = MagicMock(spec=Update)
    update.callback_query = query
    return update, query


@pytest.mark.asyncio
async def test_confirm_with_zero_cod_warns_and_saves_nothing(test_db):
    """ord:cf with cod_amount=0 must ask first, keep the draft, write no order."""
    draft = _draft()
    context = _ctx(test_db, draft)
    update, query = _query_update(f"ord:cf:{DRAFT_ID}")

    await handle_order_callback(update, context)

    text = _sent_text(query)
    assert "ĐƠN NÀY THU 0 ĐỒNG" in text
    assert "thật sự thu 0 đồng" in text
    buttons = _sent_markup(query).inline_keyboard
    flat = [b.callback_data for row in buttons for b in row]
    assert f"ord:zc:{DRAFT_ID}" in flat
    assert f"ord:ze:{DRAFT_ID}" in flat
    assert f"ord:ca:{DRAFT_ID}" in flat
    # Not lost, not saved
    assert DRAFT_ID in context.user_data["pending_orders"]
    assert await list_orders_by_status(test_db, OrderStatus.CHO_LAM) == []


@pytest.mark.asyncio
async def test_confirm_with_nonzero_cod_saves_directly(test_db):
    """Non-zero COD bypasses the warning."""
    context = _ctx(test_db, _draft(cod_amount=250000))
    update, query = _query_update(f"ord:cf:{DRAFT_ID}")

    await handle_order_callback(update, context)

    assert "ĐÃ LƯU ĐƠN HÀNG THÀNH CÔNG" in _sent_text(query)
    assert len(await list_orders_by_status(test_db, OrderStatus.CHO_LAM)) == 1


@pytest.mark.asyncio
async def test_zero_confirmed_saves_order_with_zero_cod(test_db):
    """ord:zc saves the order with cod_amount=0."""
    context = _ctx(test_db, _draft())
    update, query = _query_update(f"ord:zc:{DRAFT_ID}")

    await handle_order_callback(update, context)

    assert "ĐÃ LƯU ĐƠN HÀNG THÀNH CÔNG" in _sent_text(query)
    orders = await list_orders_by_status(test_db, OrderStatus.CHO_LAM)
    assert len(orders) == 1
    assert orders[0].cod_amount == 0
    assert DRAFT_ID not in context.user_data["pending_orders"]


@pytest.mark.asyncio
async def test_retype_amount_prompt_then_text_saves_new_cod(test_db):
    """ord:ze prompts, then typed '250k' saves the order with 250000."""
    context = _ctx(test_db, _draft())
    update, query = _query_update(f"ord:ze:{DRAFT_ID}")

    await handle_order_callback(update, context)

    prompt = _sent_text(query)
    assert "NHẬP SỐ TIỀN THU" in prompt
    assert context.user_data["action_state"]["action"] == "await_zero_cod"
    assert DRAFT_ID in context.user_data["pending_orders"]

    msg_update = MagicMock(spec=Update)
    msg_update.message = MagicMock(spec=Message)
    msg_update.message.text = "250k"
    msg_update.message.reply_text = AsyncMock()

    handled = await handle_action_state_text(
        msg_update, context, context.user_data["action_state"]
    )

    assert handled is True
    assert "action_state" not in context.user_data
    assert DRAFT_ID not in context.user_data["pending_orders"]
    orders = await list_orders_by_status(test_db, OrderStatus.CHO_LAM)
    assert len(orders) == 1
    assert orders[0].cod_amount == 250000


@pytest.mark.asyncio
async def test_retype_amount_rejects_garbage_and_keeps_draft(test_db):
    """Unparseable text re-asks and does not save."""
    context = _ctx(test_db, _draft())
    context.user_data["action_state"] = {
        "action": "await_zero_cod",
        "draft_id": DRAFT_ID,
        "expires_at": 9_999_999_999,
    }

    msg_update = MagicMock(spec=Update)
    msg_update.message = MagicMock(spec=Message)
    msg_update.message.text = "abc"
    msg_update.message.reply_text = AsyncMock()

    handled = await handle_action_state_text(
        msg_update, context, context.user_data["action_state"]
    )

    assert handled is True
    assert "Số tiền chưa đúng" in msg_update.message.reply_text.call_args[0][0]
    assert DRAFT_ID in context.user_data["pending_orders"]
    assert await list_orders_by_status(test_db, OrderStatus.CHO_LAM) == []
