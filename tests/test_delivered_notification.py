"""Focused tests for DA_GIAO admin broadcast across every transition path."""

from unittest.mock import AsyncMock, MagicMock

from telegram import CallbackQuery, Update, User

from src.bot.handlers.order_actions import handle_order_status_callback
from src.db.admin import create_or_update_admin_user
from src.db.orders import create_order, get_order_by_id
from src.models.order import Order, OrderStatus
from src.services.notifications import (
    broadcast_order_delivered_notification,
    format_order_delivered_broadcast,
)


def _order(**overrides) -> Order:
    defaults = dict(
        id=42,
        customer_name="Bà Lan",
        customer_phone="0912345678",
        shipping_address="12 Huế",
        items_text="2 băng Tuấn Vũ",
        total_amount=350000,
        cod_amount=350000,
        tracking_code="VN123",
        status=OrderStatus.DA_GIAO,
    )
    defaults.update(overrides)
    return Order(**defaults)


def _bot() -> AsyncMock:
    return AsyncMock()


# Task 1: formatter
def test_format_delivered_broadcast_fields_and_escaping():
    text = format_order_delivered_broadcast(
        _order(customer_name="<b>&Nguyễn"), operator_name="Anh & <i>Staff"
    )
    assert "ĐÃ GIAO THÀNH CÔNG" in text
    assert "#42" in text
    assert "0912345678" in text
    assert "VN123" in text
    assert "350.000 đ" in text
    assert "&lt;b&gt;&amp;Nguyễn" in text
    assert "&lt;i&gt;Staff" in text
    # Bot markup stays intact
    assert "<b>ĐƠN HÀNG ĐÃ GIAO THÀNH CÔNG</b>" in text
    assert "<i>Đơn hàng đã hoàn tất" in text


# Task 1: role-filtered broadcast, performer excluded, view button attached
async def test_broadcast_delivered_resolves_admin_roles_only(test_db):
    for uid, role in ((101, "SUPER_ADMIN"), (102, "ADMIN"), (103, "STAFF")):
        await create_or_update_admin_user(test_db, uid, f"user{uid}", role)

    bot = _bot()
    count = await broadcast_order_delivered_notification(
        bot, test_db, _order(), exclude_user_id=101
    )

    assert count == 1
    assert bot.send_message.call_count == 1
    kwargs = bot.send_message.call_args[1]
    assert kwargs["chat_id"] == 102
    assert "#42" in kwargs["text"]
    button = kwargs["reply_markup"].inline_keyboard[0][0]
    assert button.callback_data == "ord_v:42"


# Task 1 + Task 3: explicit admin IDs override, two orders, four sends
async def test_broadcast_delivered_explicit_ids_two_orders(test_db):
    bot = _bot()
    count = await broadcast_order_delivered_notification(
        bot, test_db, [_order(id=42), _order(id=43)], admin_ids=[101, 102]
    )

    assert count == 4
    assert bot.send_message.call_count == 4
    texts = [call[1]["text"] for call in bot.send_message.call_args_list]
    assert sum("#42" in t for t in texts) == 2
    assert sum("#43" in t for t in texts) == 2


# Task 3: full handler path — staff/performer excluded, DB status committed
async def test_status_callback_delivered_notifies_admin_only(test_db):
    oid = await create_order(
        test_db,
        Order(
            customer_name="Bà Lan",
            customer_phone="0912345678",
            shipping_address="12 Huế",
            items_text="2 băng Tuấn Vũ",
            total_amount=300000,
            cod_amount=300000,
            status=OrderStatus.CHO_LAM,
        ),
    )
    await create_or_update_admin_user(test_db, 101, "Admin", "SUPER_ADMIN")
    await create_or_update_admin_user(test_db, 103, "Staff", "STAFF")

    query = MagicMock(spec=CallbackQuery)
    query.from_user = User(id=999, first_name="Performer", is_bot=False)
    query.data = f"ord_st:{oid}:DA_GIAO"
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()

    update = MagicMock(spec=Update)
    update.callback_query = query

    bot = _bot()
    context = MagicMock()
    context.bot_data = {
        "db": test_db,
        "whitelist_user_ids": {999, 101, 103},
    }
    context.application.bot_data = context.bot_data
    context.bot = bot
    context.user_data = {}

    await handle_order_status_callback(update, context)

    assert (await get_order_by_id(test_db, oid)).status == OrderStatus.DA_GIAO
    assert bot.send_message.call_count == 1
    kwargs = bot.send_message.call_args[1]
    assert kwargs["chat_id"] == 101
    assert "#" + str(oid) in kwargs["text"]
    assert kwargs["reply_markup"].inline_keyboard[0][0].callback_data == f"ord_v:{oid}"


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
