from unittest.mock import AsyncMock, MagicMock

import pytest
from telegram import Message, Update
from telegram.ext import CallbackContext

from src.bot.handlers.callbacks import handle_order_callback
from src.bot.handlers.ingest import render_preview_card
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
async def test_retype_amount_shows_preview_and_does_not_save(test_db):
    """ord:ze then '250k': the new amount is shown on a fresh preview and NO order
    is written until the user presses confirm on that preview."""
    context = _ctx(test_db, _draft())
    update, query = _query_update(f"ord:ze:{DRAFT_ID}")

    await handle_order_callback(update, context)

    assert "NHẬP SỐ TIỀN THU" in _sent_text(query)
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
    # Draft kept, nothing written yet
    assert DRAFT_ID in context.user_data["pending_orders"]
    assert await list_orders_by_status(test_db, OrderStatus.CHO_LAM) == []

    args, kwargs = msg_update.message.reply_text.call_args
    body = kwargs["text"]
    assert "TIỀN THU MỚI:" in body and "250.000 đ" in body
    assert "bấm nút bên dưới để xác nhận" in body
    buttons = [b for row in kwargs["reply_markup"].inline_keyboard for b in row]
    confirm = next(b for b in buttons if b.callback_data == f"ord:cf:{DRAFT_ID}")
    assert "Xác nhận lưu" in confirm.text

    # Pressing confirm on that preview is what saves, with the new amount.
    confirm_update, confirm_query = _query_update(f"ord:cf:{DRAFT_ID}")
    await handle_order_callback(confirm_update, context)
    assert "ĐÃ LƯU ĐƠN HÀNG THÀNH CÔNG" in _sent_text(confirm_query)
    orders = await list_orders_by_status(test_db, OrderStatus.CHO_LAM)
    assert len(orders) == 1 and orders[0].cod_amount == 250000


@pytest.mark.asyncio
async def test_retype_amount_of_zero_still_warns(test_db):
    """Retyping 0 must not bypass the warning; nothing is saved."""
    context = _ctx(test_db, _draft())
    update, query = _query_update(f"ord:ze:{DRAFT_ID}")
    await handle_order_callback(update, context)

    msg_update = MagicMock(spec=Update)
    msg_update.message = MagicMock(spec=Message)
    msg_update.message.text = "0"
    msg_update.message.reply_text = AsyncMock()

    await handle_action_state_text(msg_update, context, context.user_data["action_state"])

    body = msg_update.message.reply_text.call_args[1]["text"]
    assert "ĐƠN NÀY THU 0 ĐỒNG" in body
    flat = [
        b.callback_data
        for row in msg_update.message.reply_text.call_args[1]["reply_markup"].inline_keyboard
        for b in row
    ]
    assert f"ord:zc:{DRAFT_ID}" in flat
    assert DRAFT_ID in context.user_data["pending_orders"]
    assert await list_orders_by_status(test_db, OrderStatus.CHO_LAM) == []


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


def test_registered_dispatch_pattern_matches_every_button_we_emit():
    """Regression: app.py registered ^ord:(cf|ca|ad|cs|bk|noop): without zc/ze, so
    the warning buttons were dead in the live bot while the handler tests passed."""
    import re

    from telegram.ext import CallbackQueryHandler

    from src.bot.app import build_application
    from src.config import Settings

    app = build_application(
        Settings(
            telegram_bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
            telegram_super_admin_id=123456789,
            telegram_whitelist_user_ids=[123456789],
            nine_router_base_url="https://test.9router.com/v1",
            nine_router_api_key="test-key",
            nine_router_model_id="test-model",
        )
    )
    ord_handlers = [
        h
        for h in app.handlers.get(0, [])
        if isinstance(h, CallbackQueryHandler) and "ord:" in str(h.pattern)
    ]
    assert len(ord_handlers) == 1, "expected one handler for the ord: namespace"
    pattern = ord_handlers[0].pattern.pattern
    for action in ("cf", "ca", "ad", "cs", "bk", "noop", "zc", "ze"):
        assert re.match(pattern, f"ord:{action}:{DRAFT_ID}"), action
    assert ord_handlers[0].callback is handle_order_callback


def test_preview_of_zero_cod_order_is_the_warning_not_the_normal_card():
    """The user must see the warning when the order is parsed, not only on confirm."""
    text, markup = render_preview_card(_draft())
    assert "ĐƠN NÀY THU 0 ĐỒNG" in text
    assert "thật sự thu 0 đồng" in text
    assert "ĐƠN HÀNG MỚI (Xem trước)" not in text
    flat = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert flat == [f"ord:zc:{DRAFT_ID}", f"ord:ze:{DRAFT_ID}", f"ord:ca:{DRAFT_ID}"]


def test_preview_of_paying_order_is_the_normal_card():
    text, markup = render_preview_card(_draft(cod_amount=300000))
    assert "ĐƠN HÀNG MỚI (Xem trước)" in text
    assert "ĐƠN NÀY THU 0 ĐỒNG" not in text
    flat = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert f"ord:cf:{DRAFT_ID}" in flat


@pytest.mark.asyncio
async def test_warning_button_is_dispatched_end_to_end(test_db):
    """Offline dispatcher: the handler build_application registers, real PTB update,
    real DB. Proves ord:zc reaches handle_order_callback, not a dead button."""
    import json as _json

    from telegram import Update
    from telegram.ext import Application, CallbackQueryHandler
    from telegram.request import BaseRequest

    from src.bot.app import build_application
    from src.config import Settings

    class Offline(BaseRequest):
        calls = []

        @property
        def read_timeout(self):
            return 5

        async def initialize(self):
            pass

        async def shutdown(self):
            pass

        async def do_request(self, url, method, request_data=None, **kwargs):
            params = request_data.parameters if request_data else {}
            Offline.calls.append((url.rsplit("/", 1)[-1], params))
            if url.endswith("getMe"):
                result = {"id": 999, "is_bot": True, "first_name": "Offline"}
            elif url.endswith(("sendMessage", "editMessageText")):
                result = {
                    "message_id": 10,
                    "date": 0,
                    "chat": {"id": 123, "type": "private"},
                    "text": params["text"],
                }
            else:
                result = True
            return 200, _json.dumps({"ok": True, "result": result}).encode()

    built = build_application(
        Settings(
            telegram_bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
            telegram_super_admin_id=123456789,
            telegram_whitelist_user_ids=[123456789],
            nine_router_base_url="https://test.9router.com/v1",
            nine_router_api_key="test-key",
            nine_router_model_id="test-model",
        )
    )
    registered = next(
        h
        for h in built.handlers[0]
        if isinstance(h, CallbackQueryHandler) and "ord:" in str(h.pattern)
    )

    app = Application.builder().token("999:offline").request(Offline()).build()
    app.add_handler(registered)
    async with app:
        # Private copy for this user; bot_data dict is already populated by build_application.
        app._user_data[123] = {"pending_orders": {DRAFT_ID: _draft()}}  # noqa: SLF001
        app.bot_data.update({"db": test_db, "whitelist_user_ids": {123}})
        update = Update.de_json(
            {
                "update_id": 1,
                "callback_query": {
                    "id": "1",
                    "from": {"id": 123, "is_bot": False, "first_name": "Tester"},
                    "chat_instance": "offline",
                    "data": f"ord:zc:{DRAFT_ID}",
                    "message": {
                        "message_id": 1,
                        "date": 0,
                        "chat": {"id": 123, "type": "private"},
                        "text": "fixture",
                    },
                },
            },
            app.bot,
        )
        await app.process_update(update)

    bodies = [p["text"] for e, p in Offline.calls if e in ("sendMessage", "editMessageText")]
    assert any("ĐÃ LƯU ĐƠN HÀNG THÀNH CÔNG" in b for b in bodies), bodies
    orders = await list_orders_by_status(test_db, OrderStatus.CHO_LAM)
    assert len(orders) == 1 and orders[0].cod_amount == 0
