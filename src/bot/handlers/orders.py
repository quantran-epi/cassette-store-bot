import logging
import re
import time
from contextlib import nullcontext
from datetime import datetime
from math import ceil

from telegram import InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from src.bot.handlers.base import send_tutorial
from src.bot.keyboards import (
    TZ_VN,
    build_date_picker_keyboard,
    build_order_detail_keyboard,
    build_order_list_keyboard,
    build_status_order_list_keyboard,
    render_order_detail_card,
    render_order_list_card,
    render_status_order_list_card,
)
from src.db.connection import get_db_connection
from src.db.orders import (
    count_orders_by_date,
    count_orders_by_status,
    get_order_by_id,
    list_orders_by_date,
    list_orders_by_status,
)
from src.db.reminders import get_reminders_by_order_id
from src.models.order import OrderStatus
from src.services.notifications import (
    edit_card_text,
    edit_or_send_order_card,
    send_order_message,
)

logger = logging.getLogger(__name__)

ORDER_NAV_PATTERN = re.compile(r"^ord_(dt|pg|v|bk):(.+)$")

# Quick-action labels. The Reply Keyboard sends the label with an emoji prefix
# ("⏳ Đơn chờ làm"), but users also type it by hand — without the emoji, and with
# typos like "Đơn chưa làm". Both must run the action, never the order pipeline.
MENU_ALIASES: dict[str, str] = {
    "don cho lam": "⏳ Đơn chờ làm",
    "don chua lam": "⏳ Đơn chờ làm",
    "don da dong goi": "📦 Đơn đã đóng gói",
    "don dong goi": "📦 Đơn đã đóng gói",
    "xem theo ngay": "📋 Xem theo ngày",
    "sua don": "✏️ Sửa đơn",
    "tra cuu don": "🔍 Tra cứu đơn",
    "doi trang thai": "🔄 Đổi trạng thái",
    "tro giup": "❓ Trợ giúp",
}

def resolve_menu_action(text: str) -> str | None:
    """Map a typed quick-action label (any spacing/accents/emoji) to its button label."""
    from src.db.connection import remove_accents

    key = " ".join(re.sub(r"[^a-z0-9 ]+", " ", remove_accents(text).lower()).split())
    return MENU_ALIASES.get(key)


def _get_active_db_context(context: ContextTypes.DEFAULT_TYPE):
    """Resolve active database connection or create context connection."""
    app_context = context.application.bot_data.get("app_context")
    db = getattr(app_context, "db", None) if app_context else context.application.bot_data.get("db")
    settings = context.application.bot_data.get("settings")
    db_path = getattr(settings, "sqlite_db_path", "cassette_store.db") if settings else "cassette_store.db"
    return nullcontext(db) if db else get_db_connection(db_path)


async def _render_status_list_page(
    active_db, status: OrderStatus, page: int, limit: int = 5
) -> tuple[str, InlineKeyboardMarkup]:
    """Render one page of a status-filtered list, clamping page into range."""
    total = await count_orders_by_status(active_db, status)
    total_pages = max(1, ceil(total / limit))
    page = min(max(page, 1), total_pages)

    orders = await list_orders_by_status(
        active_db, status, limit=limit, offset=(page - 1) * limit
    )
    card_text = render_status_order_list_card(
        orders=orders,
        status=status,
        page=page,
        total_pages=total_pages,
        total_orders=total,
    )
    keyboard = build_status_order_list_keyboard(
        orders=orders,
        status=status,
        page=page,
        total_pages=total_pages,
    )
    return card_text, keyboard


async def handle_menu_reply(
    update: Update, context: ContextTypes.DEFAULT_TYPE, action: str | None = None
) -> None:
    """Handle main Reply Keyboard button clicks, and the same labels typed as text."""
    if context.user_data:
        context.user_data.pop("action_state", None)
        context.user_data.pop("mutation_state", None)
        context.user_data.pop("search_state", None)

    if not update.message or not update.message.text:
        return

    text = update.message.text.strip()
    if action is None:
        action = resolve_menu_action(text) or text

    from src.bot.handlers.vnp_import import handle_vnp_text

    if await handle_vnp_text(update, context, text):
        return

    now_vn = datetime.now(TZ_VN)

    if action == "⏳ Đơn chờ làm":
        db_ctx = _get_active_db_context(context)
        async with db_ctx as active_db:
            if not active_db:
                logger.error("DB connection unavailable for handle_menu_reply")
                await update.message.reply_text("⚠️ Lỗi cơ sở dữ liệu. Bác vui lòng thử lại sau!")
                return

            card_text, keyboard = await _render_status_list_page(
                active_db, OrderStatus.CHO_LAM, 1
            )
            await update.message.reply_text(
                text=card_text,
                reply_markup=keyboard,
                parse_mode="HTML",
            )
        return

    if action == "📦 Đơn đã đóng gói":
        db_ctx = _get_active_db_context(context)
        async with db_ctx as active_db:
            if not active_db:
                logger.error("DB connection unavailable for handle_menu_reply")
                await update.message.reply_text("⚠️ Lỗi cơ sở dữ liệu. Bác vui lòng thử lại sau!")
                return

            card_text, keyboard = await _render_status_list_page(
                active_db, OrderStatus.DA_DONG_GOI, 1
            )
            await update.message.reply_text(
                text=card_text,
                reply_markup=keyboard,
                parse_mode="HTML",
            )
        return

    if action == "📋 Xem theo ngày":
        keyboard = build_date_picker_keyboard(base_date=now_vn)
        await update.message.reply_text(
            text="📅 <b>CHỌN NGÀY XEM ĐƠN HÀNG</b>\n\nBác chạm vào ngày muốn xem bên dưới nhé:",
            reply_markup=keyboard,
            parse_mode="HTML",
        )
        return

    if action == "✏️ Sửa đơn":
        context.user_data["mutation_state"] = {"expires_at": time.time() + 300}
        await update.message.reply_text(
            "✏️ <b>SỬA ĐƠN HÀNG</b>\n\n"
            "Bác nhập nội dung cần sửa, kèm mã đơn hoặc thông tin khách nhé.\n"
            "Ví dụ: <code>đổi địa chỉ đơn 12 sang Hà Nội</code>",
            parse_mode="HTML",
        )
        return

    if action == "🔍 Tra cứu đơn":
        from src.bot.handlers.search import handle_search_menu_reply

        await handle_search_menu_reply(update, context)
        return

    if action == "🔄 Đổi trạng thái":
        from src.bot.handlers.bulk_status import start_bulk_status

        await start_bulk_status(update, context)
        return

    if action == "❓ Trợ giúp":
        await send_tutorial(update, context, 0, message=update.message)
        return


async def handle_order_nav_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle order navigation callbacks: ord_dt, ord_pg, ord_v, ord_bk, ord_ls, ord_vls."""
    query = update.callback_query
    if not query or not query.data:
        return

    await query.answer()
    data = query.data

    # Ignore no-op page indicator button
    if data == "ord_noop":
        return

    # Handle pick date from list card empty state / footer
    if data == "ord_act:pick_date":
        now_vn = datetime.now(TZ_VN)
        keyboard = build_date_picker_keyboard(base_date=now_vn)
        try:
            await edit_card_text(query,
                text="📅 <b>CHỌN NGÀY XEM ĐƠN HÀNG</b>\n\nBác chạm vào ngày muốn xem bên dưới nhé:",
                reply_markup=keyboard,
                parse_mode="HTML",
            )
        except BadRequest as e:
            if "Message is not modified" not in str(e):
                raise
        return

    # Handle direct new order prompt from empty list card
    if data == "ord_act:new":
        if context.user_data:
            context.user_data.pop("action_state", None)
        try:
            await edit_card_text(query,
                text="📝 <b>NHẬP ĐƠN HÀNG MỚI</b>\n\n"
                "Bác hãy dán đoạn tin nhắn đặt hàng của khách vào ô chat bên dưới nhé!",
                parse_mode="HTML",
            )
        except BadRequest as e:
            if "Message is not modified" not in str(e):
                raise
        return

    # Status-filtered list: ord_ls:<STATUS>:<page>
    if data.startswith("ord_ls:"):
        parts = data.split(":")
        if len(parts) < 2:
            return
        try:
            status = OrderStatus(parts[1])
        except ValueError:
            return  # ignore garbage status from client callback
        try:
            page = int(parts[2]) if len(parts) > 2 else 1
        except ValueError:
            page = 1

        db_ctx = _get_active_db_context(context)
        async with db_ctx as active_db:
            if not active_db:
                logger.error("DB connection unavailable for status list")
                await edit_card_text(query, "⚠️ Lỗi cơ sở dữ liệu. Bác vui lòng thử lại sau!")
                return

            card_text, keyboard = await _render_status_list_page(active_db, status, page)
            try:
                await edit_card_text(query,
                    text=card_text,
                    reply_markup=keyboard,
                    parse_mode="HTML",
                )
            except BadRequest as e:
                if "Message is not modified" not in str(e):
                    raise
        return

    # Detail view opened from a status list: ord_vls:<STATUS>:<id>:<page>
    if data.startswith("ord_vls:"):
        parts = data.split(":")
        if len(parts) < 3:
            return
        try:
            status = OrderStatus(parts[1])
            order_id = int(parts[2])
            page = int(parts[3]) if len(parts) > 3 else 1
        except ValueError:
            return

        db_ctx = _get_active_db_context(context)
        async with db_ctx as active_db:
            if not active_db:
                logger.error("DB connection unavailable for order detail")
                await edit_card_text(query, "⚠️ Lỗi cơ sở dữ liệu. Bác vui lòng thử lại sau!")
                return

            order = await get_order_by_id(active_db, order_id)
            if not order:
                try:
                    await edit_card_text(query, "⚠️ Đơn hàng không tồn tại hoặc đã bị xoá.")
                except BadRequest as e:
                    if "Message is not modified" not in str(e):
                        raise
                return

            reminders = await get_reminders_by_order_id(active_db, order_id)
            card_text = render_order_detail_card(order, reminders=reminders)
            back_cb = f"ord_ls:{status.value}:{page}"
            if context.user_data is not None:
                context.user_data[f"ord_back_{order_id}"] = back_cb
            keyboard = build_order_detail_keyboard(
                order,
                date_str=datetime.now(TZ_VN).strftime("%Y-%m-%d"),
                page=page,
                back_callback_data=back_cb,
                has_reminder=bool(reminders),
            )
            try:
                await edit_or_send_order_card(
                    query,
                    context.bot,
                    card_text,
                    reply_markup=keyboard,
                    photo_file_ids=order.photo_file_ids,
                    allow_album=True,
                )
            except BadRequest as e:
                if "Message is not modified" not in str(e):
                    raise
        return

    match = ORDER_NAV_PATTERN.match(data)
    if not match:
        return

    action = match.group(1)
    payload = match.group(2)

    db_ctx = _get_active_db_context(context)
    async with db_ctx as active_db:
        if not active_db:
            logger.error("DB connection unavailable for handle_order_nav_callback")
            await edit_card_text(query, "⚠️ Lỗi cơ sở dữ liệu. Bác vui lòng thử lại sau!")
            return

        if action in ("dt", "pg", "bk"):
            # ord_dt:YYYY-MM-DD
            # ord_pg:YYYY-MM-DD:PAGE
            # ord_bk:YYYY-MM-DD:PAGE
            parts = payload.split(":")
            date_str = parts[0]
            page = int(parts[1]) if len(parts) > 1 else 1
            limit = 5
            offset = (page - 1) * limit

            total = await count_orders_by_date(active_db, date_str)
            total_pages = max(1, ceil(total / limit))
            if page > total_pages:
                page = total_pages
                offset = (page - 1) * limit

            orders = await list_orders_by_date(active_db, date_str, limit=limit, offset=offset)
            card_text = render_order_list_card(
                orders=orders,
                date_str=date_str,
                page=page,
                total_pages=total_pages,
                total_orders=total,
            )
            keyboard = build_order_list_keyboard(
                orders=orders,
                date_str=date_str,
                page=page,
                total_pages=total_pages,
            )

            try:
                await edit_card_text(query,
                    text=card_text,
                    reply_markup=keyboard,
                    parse_mode="HTML",
                )
            except BadRequest as e:
                if "Message is not modified" not in str(e):
                    raise
            return

        if action == "v":
            # ord_v:ID:DATE:PAGE
            parts = payload.split(":")
            order_id = int(parts[0])
            date_str = parts[1] if len(parts) > 1 else datetime.now(TZ_VN).strftime("%Y-%m-%d")
            page = int(parts[2]) if len(parts) > 2 else 1

            order = await get_order_by_id(active_db, order_id)
            if not order:
                try:
                    await edit_card_text(query,
                        "⚠️ Đơn hàng không tồn tại hoặc đã bị xoá.",
                    )
                except BadRequest as e:
                    if "Message is not modified" not in str(e):
                        raise
                return

            reminders = await get_reminders_by_order_id(active_db, order_id)
            card_text = render_order_detail_card(order, reminders=reminders)
            back_cb = f"ord_bk:{date_str}:{page}"
            if context.user_data is not None:
                context.user_data[f"ord_back_{order_id}"] = back_cb
            keyboard = build_order_detail_keyboard(
                order,
                date_str=date_str,
                page=page,
                back_callback_data=back_cb,
                has_reminder=bool(reminders),
            )

            try:
                await edit_or_send_order_card(
                    query,
                    context.bot,
                    card_text,
                    reply_markup=keyboard,
                    photo_file_ids=order.photo_file_ids,
                    allow_album=True,
                )
            except Exception as e:
                logger.exception("Unexpected error showing order detail %d: %s", order_id, e)
                await send_order_message(
                    context.bot,
                    update.effective_chat.id if update.effective_chat else query.message.chat_id,
                    card_text,
                    photo_file_ids=order.photo_file_ids,
                    reply_markup=keyboard,
                )
            return
