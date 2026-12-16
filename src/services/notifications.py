import html
import logging
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import aiosqlite
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto
from telegram.error import TelegramError

from src.bot.keyboards import DIVIDER
from src.db.admin import get_admin_user_ids
from src.models.order import Order

logger = logging.getLogger(__name__)

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")

# Telegram caption limit. The order card is 580-750 chars, so it fits, but a status
# prefix or long notes can push it over and Telegram then rejects the whole send.
CAPTION_LIMIT = 1024

def fit_caption(text: str) -> str:
    """Clamp an HTML caption to Telegram's limit without cutting a tag in half."""
    if len(text) <= CAPTION_LIMIT:
        return text
    cut = text[: CAPTION_LIMIT - 1]
    # Drop a dangling tag fragment such as "<b" so the HTML parse does not fail.
    lt = cut.rfind("<")
    if lt > cut.rfind(">"):
        cut = cut[:lt]
    return cut.rstrip() + "…"

async def send_order_message(
    bot: Bot,
    chat_id: int,
    text: str,
    photo_file_ids: Iterable[str] | None = None,
    reply_markup: InlineKeyboardMarkup | None = None,
    parse_mode: str = "HTML",
) -> None:
    """Send an order card as chat-with-pictures: album + caption, photo + caption, or text.

    Falls back to a plain text message whenever Telegram rejects the media, so a broken
    file_id can never swallow an order notification.
    """
    photos = [p for p in (photo_file_ids or []) if p]
    if not photos:
        await bot.send_message(
            chat_id=chat_id, text=text, reply_markup=reply_markup, parse_mode=parse_mode
        )
        return

    caption = fit_caption(text)
    payload: tuple[str, ...] = tuple(photos[:10])
    while payload:
        try:
            if len(payload) == 1:
                await bot.send_photo(
                    chat_id=chat_id,
                    photo=payload[0],
                    caption=caption,
                    reply_markup=reply_markup,
                    parse_mode=parse_mode,
                )
                return
            # Album: Telegram refuses a keyboard on media groups, and a caption there
            # could not be refreshed in place later (we do not keep the album ids), so
            # the card goes in one message right under the album. That message is the
            # one callbacks edit, which keeps a status change from resending the album.
            media = [InputMediaPhoto(media=fid) for fid in payload]
            await bot.send_media_group(chat_id=chat_id, media=media)
            # Card + buttons as their own message: a media group cannot carry a keyboard,
            # and this text message is what later refreshes edit in place.
            await bot.send_message(
                chat_id=chat_id, text=caption, reply_markup=reply_markup, parse_mode=parse_mode
            )
            return
        except TelegramError as exc:
            # A dead file_id fails the whole album. Drop the offending photo and retry
            # so the good ones still reach the user; only then fall back to text.
            dropped = _drop_rejected_photo(payload, exc)
            if dropped is None:
                dropped = await _drop_dead_photos(bot, payload)
            if not dropped or dropped == payload:
                break
            payload = dropped
            logger.warning(
                "Order photo rejected for chat %s, retrying with %d of the remaining photos: %s",
                chat_id,
                len(payload),
                exc,
            )

    logger.warning(
        "Order media send failed for chat %s, falling back to text", chat_id
    )
    await bot.send_message(
        chat_id=chat_id, text=text, reply_markup=reply_markup, parse_mode=parse_mode
    )


def _drop_rejected_photo(payload: tuple[str, ...], exc: TelegramError) -> tuple[str, ...] | None:
    """Remove the photo Telegram complained about; None when the error names no photo."""
    message = str(exc)
    for fid in payload:
        if fid and fid in message:
            return tuple(p for p in payload if p != fid)
    return None

async def _drop_dead_photos(bot: Bot, payload: tuple[str, ...]) -> tuple[str, ...] | None:
    """Find unusable file_ids with get_file so one bad photo does not sink the album.

    Telegram's media-group rejection does not say which file_id is wrong, so probing is
    the only way to keep the good photos. Returns None when the probe itself fails.
    """
    alive: list[str] = []
    try:
        for fid in payload:
            try:
                # Hard timeout: a slow gateway must not stall the full album fallback.
                await bot.get_file(fid, connect_timeout=3.0, read_timeout=5.0)
                alive.append(fid)
            except TelegramError:
                logger.warning("Dropping unusable order photo file_id")
    except Exception:
        return None
    return tuple(alive) if alive else None


def _format_time_vn(val: Any, is_utc: bool = False) -> str:
    """Format datetime or string timestamp into clean VN display format (HH:MM DD/MM/YYYY)."""
    if not val:
        return ""
    if isinstance(val, str):
        val = val.strip()
        try:
            dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
        except ValueError:
            dt = None
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
                try:
                    dt = datetime.strptime(val, fmt)
                    break
                except ValueError:
                    continue
            if dt is None:
                return val
    elif isinstance(val, datetime):
        dt = val
    else:
        return str(val)

    if is_utc:
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt = dt.astimezone(VN_TZ)

    if dt.hour == 0 and dt.minute == 0 and (isinstance(val, str) and len(val) <= 10):
        return dt.strftime("%d/%m/%Y")
    return dt.strftime("%H:%M %d/%m/%Y")


def build_order_view_button(order_id: int) -> InlineKeyboardMarkup:
    """Build 1-tap view order detail button for broadcast messages."""
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("📦 Xem chi tiết đơn", callback_data=f"ord_v:{order_id}")]]
    )


def _is_media_message(message: Any) -> bool:
    """True only for a real Telegram photo message (tests use MagicMocks, not tuples)."""
    photos = getattr(message, "photo", None)
    return isinstance(photos, (list, tuple)) and len(photos) > 0

async def edit_or_send_order_card(
    query: Any,
    bot: Bot,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
    photo_file_ids: Iterable[str] | None = None,
    allow_album: bool = False,
) -> None:
    """Refresh a card in place: caption for photo cards, text for text cards.

    The card the user tapped is always edited in place when Telegram allows it. If the
    edit is rejected (message too old, chat gone, wrong message kind) a fresh card is
    sent instead — the tapped card is NEVER deleted, so the "Đã tạo thành công"
    message can never vanish without showing the detail. ``allow_album`` is kept for
    callers but no longer replaces the tapped message with an album.
    """
    from telegram.error import BadRequest

    message = getattr(query, "message", None)
    is_media = _is_media_message(message)
    chat_id = getattr(message, "chat_id", None)

    if is_media:
        try:
            await query.edit_message_caption(
                caption=fit_caption(text), reply_markup=reply_markup, parse_mode="HTML"
            )
            return
        except BadRequest as exc:
            if "not modified" in str(exc).lower():
                return
            logger.warning("Photo card edit failed, sending a new card instead: %s", exc)
        except TelegramError as exc:
            logger.warning("Photo card edit failed, sending a new card instead: %s", exc)
        if bot is not None and chat_id:
            try:
                await send_order_message(bot, chat_id, text, reply_markup=reply_markup)
                return
            except Exception as exc:
                logger.warning("Could not re-send card for chat %s: %s", chat_id, exc)
        await _replace_uneditable_card(query, text, reply_markup, "HTML", bot=bot)
        return

    # Text card (album companion, notification, success card, or plain detail): edit in
    # place. Never replaced by an album here — that is what made every status change
    # resend the photos and made the tapped success card disappear.
    try:
        await query.edit_message_text(
            text=text, reply_markup=reply_markup, parse_mode="HTML"
        )
        return
    except BadRequest as exc:
        reason = str(exc).lower()
        if "not modified" in reason:
            return
        logger.warning("Card edit failed, sending a new card instead: %s", exc)
        if "no text in the message" in reason:
            try:
                await query.edit_message_caption(
                    caption=fit_caption(text), reply_markup=reply_markup, parse_mode="HTML"
                )
                return
            except BadRequest as cap_exc:
                if "not modified" in str(cap_exc).lower():
                    return
            except TelegramError:
                pass
    except TelegramError as exc:
        logger.warning("Card edit failed, sending a new card instead: %s", exc)
    if bot is not None and chat_id:
        try:
            await send_order_message(bot, chat_id, text, reply_markup=reply_markup)
            return
        except Exception as exc:
            logger.warning("Could not re-send card for chat %s: %s", chat_id, exc)
    await _replace_uneditable_card(query, text, reply_markup, "HTML", bot=bot)

async def edit_card_text(
    query: Any,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
    parse_mode: str = "HTML",
    bot: Any = None,
) -> bool:
    """Edit the text of the card the button was pressed on, whatever kind it is.

    Buttons live on photo cards too (a 1-photo detail), and Telegram answers
    ``edit_message_text`` there with "There is no text in the message to edit".
    When Telegram refuses the edit outright (message too old, chat gone, network
    error) the card is re-sent as a fresh message so the tap is never silent.
    Returns True when the card was updated in place.
    """
    from telegram.error import BadRequest

    try:
        await query.edit_message_text(text=text, reply_markup=reply_markup, parse_mode=parse_mode)
        return True
    except BadRequest as exc:
        message = str(exc).lower()
        if "not modified" in message:
            return True
        if "no text in the message" not in message:
            await _replace_uneditable_card(query, text, reply_markup, parse_mode, bot=bot)
            return False
    except TelegramError as exc:
        logger.warning("Card edit failed, sending a new card instead: %s", exc)
        await _replace_uneditable_card(query, text, reply_markup, parse_mode, bot=bot)
        return False
    try:
        await query.edit_message_caption(
            caption=fit_caption(text), reply_markup=reply_markup, parse_mode=parse_mode
        )
        return True
    except BadRequest as exc:
        if "not modified" in str(exc).lower():
            return True
    except TelegramError as exc:
        logger.warning("Caption edit failed, sending a new card instead: %s", exc)
    await _replace_uneditable_card(query, text, reply_markup, parse_mode, bot=bot)
    return False

async def _replace_uneditable_card(
    query: Any,
    text: str,
    reply_markup: InlineKeyboardMarkup | None,
    parse_mode: str,
    bot: Any = None,
) -> None:
    """The tapped card cannot be edited: put the content somewhere the user can see it."""

    message = getattr(query, "message", None)
    chat_id = getattr(message, "chat_id", None)
    if bot is None:
        try:
            bot = query.__dict__.get("bot")
        except Exception:
            bot = None
    if bot is None:
        get_bot = getattr(query, "get_bot", None)
        if callable(get_bot):
            try:
                bot = get_bot()
            except Exception:
                bot = None
    if bot is None:
        bot = getattr(query, "bot", None)
    if chat_id and bot is not None:
        try:
            await bot.send_message(
                chat_id=chat_id, text=fit_caption(text), reply_markup=reply_markup, parse_mode=parse_mode
            )
            return
        except Exception as exc:
            logger.warning("Could not re-send card for chat %s: %s", chat_id, exc)
    try:
        await query.answer("Bác bấm lại giúp cháu lần nữa nhé!", show_alert=True)
    except Exception as exc:  # expired query: nothing left to tell the user with
        logger.debug("Could not notify user about an uneditable card: %s", exc)

async def safe_edit(query: Any, *args: Any, **kwargs: Any) -> bool:
    """Forward an edit_message_text call; on any Telegram refusal re-send the card fresh.

    Keeps the caller's positional/keyword style so existing behaviour is unchanged.
    "not modified" counts as success; if the card has no text (photo card) the caption
    is edited instead; otherwise a new message is sent so the tap is never silent.
    """
    from telegram.error import BadRequest

    text = kwargs.get("text") or (args[0] if args else "")
    reply_markup = kwargs.get("reply_markup") or (args[1] if len(args) > 1 else None)
    parse_mode = kwargs.get("parse_mode", "HTML")
    try:
        await query.edit_message_text(*args, **kwargs)
        return True
    except BadRequest as exc:
        reason = str(exc).lower()
        if "not modified" in reason:
            return True
        if "no text in the message" not in reason:
            await _replace_uneditable_card(query, text, reply_markup, parse_mode)
            return False
    except TelegramError as exc:
        logger.warning("Card edit failed, sending a new card instead: %s", exc)
        await _replace_uneditable_card(query, text, reply_markup, parse_mode)
        return False
    try:
        await query.edit_message_caption(
            caption=fit_caption(text), reply_markup=reply_markup, parse_mode=parse_mode
        )
        return True
    except BadRequest as exc:
        if "not modified" in str(exc).lower():
            return True
    except TelegramError as exc:
        logger.warning("Caption edit failed, sending a new card instead: %s", exc)
    await _replace_uneditable_card(query, text, reply_markup, parse_mode)
    return False

async def broadcast_to_whitelist(
    bot: Bot,
    whitelist_ids: Iterable[int],
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
    exclude_user_id: int | None = None,
    parse_mode: str = "HTML",
    message_effect_id: str | None = None,
    photo_file_ids: Iterable[str] | None = None,
) -> int:
    """Broadcast a notification message to whitelisted users, excluding performer.

    With ``photo_file_ids`` the message goes out as a photo/album carrying the text as
    caption (chat-with-pictures). Returns the count of successfully sent messages.
    """
    sent_count = 0
    unique_ids = set(whitelist_ids)
    for uid in unique_ids:
        if exclude_user_id is not None and uid == exclude_user_id:
            continue
        try:
            if photo_file_ids:
                await send_order_message(
                    bot,
                    uid,
                    text,
                    photo_file_ids=photo_file_ids,
                    reply_markup=reply_markup,
                    parse_mode=parse_mode,
                )
                sent_count += 1
                continue
            kwargs: dict[str, Any] = {
                "chat_id": uid,
                "text": text,
                "reply_markup": reply_markup,
                "parse_mode": parse_mode,
            }
            if message_effect_id:
                kwargs["message_effect_id"] = message_effect_id
            try:
                await bot.send_message(**kwargs)
            except TelegramError as te:
                if message_effect_id:
                    # Retry without effect in case client/bot restriction
                    kwargs.pop("message_effect_id", None)
                    await bot.send_message(**kwargs)
                else:
                    raise te
            sent_count += 1
        except TelegramError as e:
            logger.warning("Failed to broadcast message to user %s: %s", uid, e)
        except Exception as e:
            logger.exception("Unexpected error broadcasting to user %s: %s", uid, e)
    return sent_count


def format_maintenance_broadcast(is_enabled: bool) -> str:
    """Format maintenance mode change notification."""
    if is_enabled:
        return (
            "🚧 <b>THÔNG BÁO BẢO TRÌ HỆ THỐNG</b>\n"
            f"{DIVIDER}\n"
            "⚠️ Hệ thống tạm dừng tiếp nhận và xử lý tin nhắn để bảo trì.\n"
            "Quý khách và nhân viên vui lòng quay lại sau khi bảo trì hoàn tất."
        )
    return (
        "✅ <b>HỆ THỐNG ĐÃ HOẠT ĐỘNG TRỞ LẠI</b>\n"
        f"{DIVIDER}\n"
        "Bảo trì hệ thống đã hoàn tất. Bạn có thể tiếp tục sử dụng bot bình thường."
    )


def format_order_created_broadcast(order: Order) -> str:
    """Format notification when a new order is created."""
    total_fmt = f"{order.total_amount:,} đ".replace(",", ".")
    cod_fmt = f"{order.cod_amount:,} đ".replace(",", ".")
    notes_line = f"📝 <b>GHI CHÚ:</b> {html.escape(order.notes)}\n" if order.notes else ""
    creator = f" (bởi {html.escape(order.created_by_name)})" if order.created_by_name else ""

    return (
        f"🆕 <b>CÓ ĐƠN HÀNG MỚI TẠO</b> #{order.id}{creator}\n"
        f"{DIVIDER}\n"
        f"👤 <b>KHÁCH:</b> {html.escape(order.customer_name)}\n"
        f"📞 <b>SĐT:</b> <code>{html.escape(order.customer_phone)}</code>\n"
        f"📍 <b>ĐỊA CHỈ:</b> <code>{html.escape(order.shipping_address)}</code>\n"
        f"📼 <b>BĂNG CASSETTE:</b> {html.escape(order.items_text)}\n"
        f"💰 <b>TỔNG TIỀN:</b> <b>{total_fmt}</b> | 💵 <b>COD:</b> <b>{cod_fmt}</b>\n"
        f"{notes_line}"
        f"{DIVIDER}\n"
        f"🔄 <b>TRẠNG THÁI:</b> <i>⏳ Chờ làm</i>"
    )


def format_order_packed_broadcast(order: Order, operator_name: str | None = None) -> str:
    """Format notification when an order is packed (DA_DONG_GOI)."""
    operator = f" (bởi {html.escape(operator_name)})" if operator_name else ""
    return (
        f"📦 <b>ĐƠN HÀNG ĐÃ ĐÓNG GÓI</b> #{order.id}{operator}\n"
        f"{DIVIDER}\n"
        f"👤 <b>KHÁCH:</b> {html.escape(order.customer_name)} ({html.escape(order.customer_phone)})\n"
        f"📼 <b>BĂNG CASSETTE:</b> {html.escape(order.items_text)}\n"
        f"📍 <b>ĐỊA CHỈ:</b> {html.escape(order.shipping_address)}\n"
        f"{DIVIDER}\n"
        f"<i>Sẵn sàng tạo đơn vận chuyển / giao shipper!</i>"
    )


def format_order_shipping_label_broadcast(order: Order, operator_name: str | None = None) -> str:
    """Format notification when an order has created shipping label (DA_TAO_DON)."""
    operator = f" (bởi {html.escape(operator_name)})" if operator_name else ""
    track_str = (
        f"<code>{html.escape(order.tracking_code)}</code>"
        if order.tracking_code
        else "<i>(Chưa cập nhật mã)</i>"
    )
    return (
        f"🚚 <b>ĐƠN HÀNG ĐÃ TẠO ĐƠN VẬN CHUYỂN</b> #{order.id}{operator}\n"
        f"{DIVIDER}\n"
        f"👤 <b>KHÁCH:</b> {html.escape(order.customer_name)} ({html.escape(order.customer_phone)})\n"
        f"🚚 <b>MÃ VẬN ĐƠN:</b> {track_str}\n"
        f"📍 <b>ĐỊA CHỈ:</b> {html.escape(order.shipping_address)}\n"
        f"{DIVIDER}\n"
        f"<i>Chờ shipper lấy hàng!</i>"
    )


def format_order_delivered_broadcast(order: Order, operator_name: str | None = None) -> str:
    """Format notification when an order is delivered (DA_GIAO)."""
    operator = f" (bởi {html.escape(operator_name)})" if operator_name else ""
    total_fmt = f"{order.total_amount:,} đ".replace(",", ".")
    cod_fmt = f"{order.cod_amount:,} đ".replace(",", ".")
    track_str = (
        f"<code>{html.escape(order.tracking_code)}</code>"
        if order.tracking_code
        else "<i>(Chưa cập nhật mã)</i>"
    )
    return (
        f"✅ <b>ĐƠN HÀNG ĐÃ GIAO THÀNH CÔNG</b> #{order.id}{operator}\n"
        f"{DIVIDER}\n"
        f"👤 <b>KHÁCH:</b> {html.escape(order.customer_name)} ({html.escape(order.customer_phone)})\n"
        f"📼 <b>BĂNG CASSETTE:</b> {html.escape(order.items_text)}\n"
        f"📍 <b>ĐỊA CHỈ:</b> {html.escape(order.shipping_address)}\n"
        f"🚚 <b>MÃ VẬN ĐƠN:</b> {track_str}\n"
        f"💰 <b>TỔNG TIỀN:</b> <b>{total_fmt}</b> | 💵 <b>COD:</b> <b>{cod_fmt}</b>\n"
        f"{DIVIDER}\n"
        f"<i>Đơn hàng đã hoàn tất. Cảm ơn bác đã xử lý!</i>"
    )


async def broadcast_order_delivered_notification(
    bot: Bot,
    db: aiosqlite.Connection,
    orders: Order | Iterable[Order],
    exclude_user_id: int | None = None,
    admin_ids: Iterable[int] | None = None,
) -> int:
    """Notify ADMIN/SUPER_ADMIN users when orders are delivered. Never blocks the status write."""
    if admin_ids is not None:
        target_ids: Iterable[int] = set(admin_ids)
    else:
        try:
            target_ids = await get_admin_user_ids(db)
        except Exception as e:
            logger.warning("Failed to resolve admin IDs for delivered notice: %s", e)
            return 0

    order_list = [orders] if isinstance(orders, Order) else list(orders)
    sent_count = 0
    for order in order_list:
        if order.id is None:
            continue
        sent_count += await broadcast_to_whitelist(
            bot,
            target_ids,
            format_order_delivered_broadcast(order),
            reply_markup=build_order_view_button(order.id),
            exclude_user_id=exclude_user_id,
            photo_file_ids=order.photo_file_ids,
        )
    return sent_count


def format_reminder_broadcast(reminder_dict: dict) -> str:
    """Format notification when a reminder is due."""
    order_id = reminder_dict.get("order_id")
    cust_name = html.escape(str(reminder_dict.get("customer_name") or "Khách lẻ"))
    cust_phone = html.escape(str(reminder_dict.get("customer_phone") or ""))
    note_text = html.escape(str(reminder_dict.get("reminder_text") or ""))
    items = html.escape(str(reminder_dict.get("items_text") or ""))
    address = html.escape(str(reminder_dict.get("shipping_address") or ""))

    phone_part = f" ({cust_phone})" if cust_phone else ""
    items_line = f"📼 <b>BĂNG:</b> {items}\n" if items else ""
    addr_line = f"📍 <b>ĐỊA CHỈ:</b> {address}\n" if address else ""

    remind_at = reminder_dict.get("remind_at")
    created_at = reminder_dict.get("created_at")

    time_lines = []
    if remind_at:
        remind_fmt = _format_time_vn(remind_at, is_utc=False)
        time_lines.append(f"⏰ <b>HẸN LÚC:</b> <code>{remind_fmt}</code>")
    if created_at:
        created_fmt = _format_time_vn(created_at, is_utc=True)
        time_lines.append(f"🕒 <b>GHI CHÚ LÚC:</b> {created_fmt}")

    time_block = "\n".join(time_lines) + "\n" if time_lines else ""

    return (
        f"⏰ <b>NHẮC VIỆC ĐƠN HÀNG #{order_id}</b>\n"
        f"{DIVIDER}\n"
        f"👤 <b>KHÁCH:</b> {cust_name}{phone_part}\n"
        f"📝 <b>NỘI DUNG NHẮC:</b> <b>{note_text}</b>\n"
        f"{time_block}"
        f"{items_line}"
        f"{addr_line}"
        f"{DIVIDER}\n"
        f"<i>Bác và nhân viên lưu ý xử lý đơn đúng hẹn nhé!</i>"
    )
