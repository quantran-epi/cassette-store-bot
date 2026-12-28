import asyncio
import html
import json
import logging
import re
import time
import uuid
from contextlib import nullcontext
from datetime import datetime

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, ContextTypes

from src.bot.handlers.base import run_with_typing
from src.bot.keyboards import DIVIDER, format_customer_classification
from src.db.connection import get_db_connection
from src.db.customers import get_customer_by_phone
from src.db.orders import get_customer_order_stats
from src.models.extractor import ExtractedOrder
from src.models.mutation import IntentType
from src.services.extractor import _find_phone_in_text, extract_order_from_text
from src.services.incident import (
    USER_ASK_PHONE,
    USER_EDIT_HINT,
    USER_LOOKS_LIKE_LOOKUP,
    USER_NOT_AN_ORDER,
    USER_ORDER_NOT_FIXED,
    USER_RETRY_ORDER,
)
from src.services.tape_parser import build_tape_columns

logger = logging.getLogger(__name__)

MEDIA_GROUP_DEBOUNCE_SECONDS: float = 0.8
_MEDIA_GROUP_BUFFERS: dict[str, dict] = {}
_PROCESSED_MEDIA_GROUPS: dict[str, float] = {}

# Menu-button labels typed by hand. They name an order *list*, never an order itself.
_STATUS_LIST_PHRASES = frozenset(
    {
        "don cho lam",
        "don chua lam",
        "don da dong goi",
        "don da giao",
        "don da tao don",
        "don da tao",
        "don bom hang",
        "danh sach don",
        "xem don",
        # Labels from removed menu buttons (users still tap/send them).
        "don hom nay",
        "don hom qua",
        "don bua nay",
    }
)


def _looks_like_status_list(text: str) -> bool:
    """True for a bare status-list phrase with no digits (so no phone and no money).

    Such text can never become an order; running it through the extractor files a
    false "missing phone" incident and answers the user with no usable guidance.
    """
    if any(ch.isdigit() for ch in text):
        return False
    from src.db.connection import remove_accents

    key = " ".join(re.sub(r"[^a-z0-9 ]+", " ", remove_accents(text).lower()).split())
    if key in _STATUS_LIST_PHRASES:
        return True
    # Users paraphrase the labels ("Đơn chờ tạo mã" for "📑 Đã tạo mã đơn"). Any short
    # "đơn chờ …" / "đơn đã …" phrase with no digits is still a status list, never an
    # order: the 2026-12-28 15:41 incident filed a false missing-phone for exactly that.
    tokens = key.split()
    return (
        len(tokens) <= 6
        and tokens[0] == "don"
        and len(tokens) > 1
        and tokens[1] in ("cho", "da", "dang", "bom", "huy")
    )


_BARE_ORDER_ID = re.compile(r"^#?(\d{1,8})$")


def _bare_order_id(text: str) -> int | None:
    """Order id typed alone ("904"). Phones are 9-11 digits, so <=8 digits is unambiguous."""
    match = _BARE_ORDER_ID.match(text.strip())
    return int(match.group(1)) if match else None


async def _reply_with_order_card(
    update: Update, context: ContextTypes.DEFAULT_TYPE, order_id: int
) -> None:
    """Show the order detail card for a typed order id. Never an order draft, never an incident."""
    from src.bot.keyboards import (
        build_order_detail_keyboard,
        render_order_detail_card,
        to_vn_datetime,
    )
    from src.db.orders import get_order_by_id
    from src.db.reminders import get_reminders_by_order_id

    app_context = context.application.bot_data.get("app_context")
    db = getattr(app_context, "db", None) if app_context else context.application.bot_data.get("db")
    settings = context.application.bot_data.get("settings")
    db_path = (
        getattr(settings, "sqlite_db_path", "cassette_store.db")
        if settings
        else "cassette_store.db"
    )

    order = None
    reminders = []
    async with (nullcontext(db) if db else get_db_connection(db_path)) as active_db:
        if active_db:
            order = await get_order_by_id(active_db, order_id)
            if order:
                reminders = await get_reminders_by_order_id(active_db, order_id)

    if not order:
        await update.message.reply_text(
            f"Em không thấy đơn <b>#{order_id}</b> ạ.\n"
            "Bác bấm nút “🔍 Tra cứu đơn” ở dưới màn hình để tìm đơn nhé.",
            parse_mode="HTML",
        )
        return

    vn_dt = to_vn_datetime(order.created_at) if isinstance(order.created_at, datetime) else None
    await update.message.reply_text(
        text=render_order_detail_card(order, reminders=reminders),
        reply_markup=build_order_detail_keyboard(
            order,
            date_str=vn_dt.strftime("%Y-%m-%d") if vn_dt else "",
            page=1,
            has_reminder=bool(reminders),
        ),
        parse_mode="HTML",
    )


async def _report_failure(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    stage: str,
    title: str,
    raw_text: str,
    exc: BaseException | None = None,
) -> None:
    """Record an extraction failure and alert the admin so it gets traced and fixed."""
    from src.services.incident import report_incident

    settings = context.application.bot_data.get("settings")
    admin_id = getattr(settings, "telegram_super_admin_id", None) or getattr(
        settings, "fallback_super_admin_id", None
    )
    chat_id = update.effective_chat.id if update.effective_chat else None
    user = update.effective_user
    await report_incident(
        bot=context.bot,
        chat_id=chat_id,
        stage=stage,
        title=title,
        raw_text=raw_text,
        exc=exc,
        admin_chat_id=admin_id,
        # Orders are typed by staff on the customer's behalf: this is who to tell.
        user_chat_id=user.id if user and isinstance(user.id, int) else None,
    )


def render_zero_cod_warning(draft: dict) -> tuple[str, InlineKeyboardMarkup]:
    """Warn that this order collects 0 đồng and offer the three ways out."""
    draft_id = draft["draft_id"]
    name = html.escape(draft.get("customer_name") or "[Chưa có]")
    total = f"{draft.get('total_amount', 0):,} đ".replace(",", ".")
    text = (
        f"⚠️ <b>ĐƠN NÀY THU 0 ĐỒNG</b>\n"
        f"👤 <b>KHÁCH:</b> {name}\n"
        f"💰 <b>TỔNG TIỀN:</b> {total}\n"
        f"💵 <b>TIỀN THU:</b> 0 đ\n"
        f"{DIVIDER}\n"
        f"Đơn này thật sự thu 0 đồng phải không bác?\n"
        f"• Nếu đúng: bấm <b>✅ Đúng, thu 0 đồng</b>\n"
        f"• Nếu gõ nhầm: bấm <b>✏️ Nhập lại số tiền thu</b> rồi gõ số tiền"
    )
    keyboard = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("✅ Đúng, thu 0 đồng", callback_data=f"ord:zc:{draft_id}")],
            [InlineKeyboardButton("✏️ Nhập lại số tiền thu", callback_data=f"ord:ze:{draft_id}")],
            [InlineKeyboardButton("❌ Huỷ bỏ", callback_data=f"ord:ca:{draft_id}")],
        ]
    )
    return text, keyboard


def render_preview_card(draft: dict, stats: dict | None = None) -> tuple[str, InlineKeyboardMarkup]:
    """Format elderly-friendly HTML preview card and 1-tap inline buttons."""
    # A new order that collects nothing is usually a typo: show the warning itself
    # instead of the normal preview, so the user sees it the moment it is parsed.
    if not (draft.get("cod_amount") or 0):
        return render_zero_cod_warning(draft)

    name = html.escape(draft.get("customer_name") or "[Chưa có]")
    phone = html.escape(draft.get("customer_phone") or "[Chưa có]")
    address_val = draft.get("shipping_address") or "[Chưa có]"
    items = html.escape(draft.get("items_text") or "[Chưa có]")
    total = f"{draft.get('total_amount', 0):,} đ".replace(",", ".")
    cod = f"{draft.get('cod_amount', 0):,} đ".replace(",", ".")
    deposit = draft.get("deposit_amount", 0)

    classification = format_customer_classification(
        stats.get("total_orders", 0) if stats else 0,
        stats.get("total_spent", 0) if stats else 0,
    )
    warning_tag = ""
    if stats and stats.get("bom_count", 0) > 0:
        warning_tag = f"\n⚠️ <b>CẢNH BÁO: Khách từng có {stats['bom_count']} đơn BOM HÀNG!</b>"

    deposit_info = f" (đã cọc {deposit:,} đ)".replace(",", ".") if deposit > 0 else ""

    address_label = "📍 <b>ĐỊA CHỈ:</b>"
    if draft.get("address_auto_filled"):
        address_label = "📍 <b>ĐỊA CHỈ</b> <i>(tự lấy từ đơn trước)</i>:"

    photo_tag = ""
    photos = draft.get("photo_file_ids") or []
    if photos:
        photo_tag = f"\n📷 <b>ẢNH ĐÍNH KÈM:</b> {len(photos)} ảnh"

    notes_tag = ""
    if draft.get("notes"):
        notes_tag = f"\n📝 <b>GHI CHÚ:</b> {html.escape(draft['notes'])}"

    tape_tag = ""
    if draft.get("tape_quantity") is not None or draft.get("tapes"):
        from src.models.order import TapeItem
        from src.services.tape_parser import format_tape_summary

        tape_summary = format_tape_summary(
            draft.get("tape_quantity"),
            [TapeItem(**t) for t in draft.get("tapes") or []],
        )
        tape_tag = f"\n📼 <b>PHÔI BĂNG:</b> {html.escape(tape_summary)}"

    artist_tag = ""
    if draft.get("tape_artists"):
        from src.services.tape_parser import format_artist_summary

        artist_tag = (
            f"\n🎤 <b>CA SĨ:</b> "
            f"{html.escape(format_artist_summary(draft.get('tape_artists') or []))}"
        )

    reminder_tag = ""
    if draft.get("reminder_at"):
        r_note = html.escape(draft.get("reminder_note") or "Yêu cầu nhắc việc")
        reminder_tag = f"\n⏰ <b>LỊCH NHẮC:</b> {draft['reminder_at']} (<i>{r_note}</i>)"

    text = (
        f"📦 <b>ĐƠN HÀNG MỚI (Xem trước)</b>\n"
        f"👤 <b>KHÁCH:</b> {name}\n"
        f"{classification}\n"
        f"📞 <b>SĐT:</b> <code>{phone}</code>\n"
        f"{address_label} {html.escape(address_val)}\n"
        f"📼 <b>BĂNG CASSETTE:</b> {items}{tape_tag}{artist_tag}\n"
        f"💰 <b>TỔNG TIỀN:</b> <b>{total}</b>\n"
        f"💵 <b>TIỀN COD THU:</b> <b>{cod}</b>{deposit_info}"
        f"{notes_tag}"
        f"{reminder_tag}"
        f"{photo_tag}"
        f"{warning_tag}\n"
        f"{DIVIDER}\n"
        f"Bác bấm nút bên dưới để xác nhận (hoặc chat để sửa đơn) nhé:"
    )

    draft_id = draft["draft_id"]
    keyboard: list[list[InlineKeyboardButton]] = []

    # Optional address picker buttons for returning customer with multiple addresses
    available_addresses = draft.get("available_addresses") or []
    current_addr = (draft.get("shipping_address") or "").strip()
    if len(available_addresses) >= 2:
        for idx, addr in enumerate(available_addresses):
            short_addr = (addr[:22] + "...") if len(addr) > 22 else addr
            if addr.strip() == current_addr:
                btn_text = f"🔘 {short_addr}"
            else:
                btn_text = f"⚪ {short_addr}"
            keyboard.append(
                [InlineKeyboardButton(btn_text, callback_data=f"ord:ad:{draft_id}:{idx}")]
            )

    # Customer detail & order history button
    customer_id = draft.get("customer_id")
    if customer_id:
        total_orders = stats.get("total_orders", 0) if stats else 0
        btn_text = (
            f"👤 Chi tiết khách ({total_orders} đơn xong)"
            if total_orders > 0
            else "👤 Chi tiết khách hàng"
        )
        keyboard.append([InlineKeyboardButton(btn_text, callback_data=f"ord:cs:{draft_id}:1")])

    keyboard.append(
        [
            InlineKeyboardButton("✅ Xác nhận lưu", callback_data=f"ord:cf:{draft_id}"),
            InlineKeyboardButton("❌ Huỷ bỏ", callback_data=f"ord:ca:{draft_id}"),
        ]
    )
    return text, InlineKeyboardMarkup(keyboard)


PHONE_ONLY_ASK_TTL_SECONDS: float = 1800.0


def _known_fields_summary(extracted: ExtractedOrder) -> str:
    """What the user already said, so the one missing field does not restart the order."""
    parts = [p for p in (extracted.customer_name, extracted.shipping_address) if p]
    if extracted.items_text:
        parts.append(extracted.items_text)
    if extracted.total_amount:
        parts.append(f"{extracted.total_amount:,} đ".replace(",", "."))
    return " · ".join(parts)


async def _ask_for_phone_only(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    extracted: ExtractedOrder,
    raw_text: str = "",
) -> None:
    """Remember the partial order and ask for the phone alone, one question at a time."""
    if context.user_data is None:
        await update.message.reply_text(USER_RETRY_ORDER, parse_mode="HTML")
        return
    known = html.escape(_known_fields_summary(extracted)) or "thông tin vừa rồi"

    # Owner's final call, 2026-12-14: searching stays behind the Tra cứu button. A short
    # name+place typed into the chat is a lookup entered by mistake, so it gets the
    # owner's exact wording instead of the phone question. The partial order is still
    # remembered, so a phone number in reply finishes it.
    from src.services.order_search import looks_like_name_lookup

    if looks_like_name_lookup(raw_text):
        if context.user_data is not None:
            context.user_data["await_phone_draft"] = {
                "extracted": extracted.model_dump(),
                "expires_at": time.time() + PHONE_ONLY_ASK_TTL_SECONDS,
            }
        await update.message.reply_text(USER_LOOKS_LIKE_LOOKUP)
        return

    context.user_data["await_phone_draft"] = {
        "extracted": extracted.model_dump(),
        "expires_at": time.time() + PHONE_ONLY_ASK_TTL_SECONDS,
    }
    await update.message.reply_text(
        USER_ASK_PHONE.format(known=known), parse_mode="HTML"
    )


async def process_extracted_order(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    extracted: ExtractedOrder,
    raw_text: str,
    photo_file_ids: list[str] | None = None,
    already_reported: bool = False,
) -> None:
    """Check customer history, auto-fill address, create draft, and reply with preview card."""
    if not extracted.customer_phone:
        if not already_reported:
            await _report_failure(
                update,
                context,
                "draft_build_no_phone",
                "Thiếu SĐT khách — không tạo được đơn",
                raw_text,
            )
        await _ask_for_phone_only(update, context, extracted, raw_text)
        return

    app_context = context.application.bot_data.get("app_context")
    db = getattr(app_context, "db", None) if app_context else context.application.bot_data.get("db")
    settings = context.application.bot_data.get("settings")
    db_path = (
        getattr(settings, "sqlite_db_path", "cassette_store.db")
        if settings
        else "cassette_store.db"
    )

    stats = None
    customer_id = None
    address_auto_filled = False
    available_addresses: list[str] = []

    db_ctx = nullcontext(db) if db else get_db_connection(db_path)
    try:
        async with db_ctx as active_db:
            if active_db:
                customer = await get_customer_by_phone(active_db, extracted.customer_phone)
                if customer and customer.id:
                    customer_id = customer.id
                    stats = await get_customer_order_stats(active_db, customer.id)
                    # Auto-fill customer name if missing from extracted order
                    if not extracted.customer_name and customer.name:
                        extracted.customer_name = customer.name

                    if not extracted.shipping_address:
                        if len(customer.addresses) == 1:
                            extracted.shipping_address = customer.addresses[0]
                            address_auto_filled = True
                        elif len(customer.addresses) >= 2:
                            extracted.shipping_address = customer.addresses[-1]
                            address_auto_filled = True
                            available_addresses = list(customer.addresses)
                    elif len(customer.addresses) >= 1:
                        available_addresses = list(customer.addresses)
                        if extracted.shipping_address not in available_addresses:
                            available_addresses.append(extracted.shipping_address)
    except Exception as e:
        logger.warning("Customer history lookup failed: %s", e)

    cols = build_tape_columns(
        extracted.items_text,
        extracted.tapes,
        extracted.tape_genres,
        extracted.tape_artists,
    )

    draft_id = uuid.uuid4().hex[:8]
    draft_data = {
        "draft_id": draft_id,
        "customer_id": customer_id,
        "customer_name": extracted.customer_name,
        "customer_phone": extracted.customer_phone,
        "shipping_address": extracted.shipping_address,
        "items_text": extracted.items_text,
        "tape_quantity": cols.quantity,
        "tapes": json.loads(cols.tapes_json),
        "tape_genres": json.loads(cols.genres_json),
        "tape_artists": json.loads(cols.artists_json),
        "total_amount": extracted.total_amount,
        "cod_amount": extracted.cod_amount,
        "deposit_amount": extracted.deposit_amount,
        "payment_method": extracted.payment_method,
        "notes": extracted.notes,
        "reminder_at": getattr(extracted, "reminder_at", None),
        "reminder_note": getattr(extracted, "reminder_note", None),
        "raw_text": raw_text,
        "photo_file_ids": photo_file_ids or [],
        "address_auto_filled": address_auto_filled,
        "available_addresses": available_addresses,
        "stats": stats,
    }

    pending_orders = context.user_data.setdefault("pending_orders", {})
    pending_orders[draft_id] = draft_data
    context.user_data["active_draft_id"] = draft_id

    preview_text, reply_markup = render_preview_card(draft_data, stats)
    await update.message.reply_text(
        text=preview_text,
        reply_markup=reply_markup,
        parse_mode="HTML",
    )


async def handle_text_order(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle incoming text order message."""
    if not update.message or not update.message.text:
        return

    text = update.message.text.strip()
    if text.startswith("/"):
        return  # Allow command handlers to process

    # "Này AI, ..." = user feedback/bug report, never order ingestion.
    from src.bot.handlers.feedback import extract_feedback_text, handle_feedback_text

    feedback_content = extract_feedback_text(text)
    if feedback_content is not None:
        await handle_feedback_text(update, context, feedback_content)
        return

    # Check for active action_state (e.g. await_tracking or admin prompts) per D-12
    action_state = context.user_data.get("action_state")
    if action_state:
        action_name = action_state.get("action", "")
        if action_name in (
            "await_whitelist_id",
            "await_model_name",
            "await_backup_time",
            "await_user_rename",
            "await_milestone_val",
            "await_milestone_tpl",
            "await_milestone_edit_tpl",
            "await_feedback_note",
        ):
            if action_name.startswith("await_milestone_"):
                from src.bot.handlers.admin_milestones import handle_milestone_text_input

                handled = await handle_milestone_text_input(update, context)
            else:
                from src.bot.handlers.admin import handle_admin_text_input

                handled = await handle_admin_text_input(update, context)
            if handled:
                return

        expires_at = action_state.get("expires_at", 0)
        if time.time() <= expires_at:
            from src.bot.handlers.order_actions import handle_action_state_text

            handled = await handle_action_state_text(update, context, action_state)
            if handled:
                return
        else:
            # Expired after 120s: clean up state and proceed to regular ingestion
            context.user_data.pop("action_state", None)

    mutation_state = context.user_data.get("mutation_state")
    if mutation_state:
        if time.time() <= mutation_state.get("expires_at", 0):
            context.user_data.pop("mutation_state", None)
            from src.bot.handlers.mutation import handle_mutation_flow

            await handle_mutation_flow(update, context, text)
            return
        context.user_data.pop("mutation_state", None)

    # Bot asked for the phone alone after a partial order: take just the number here, so
    # a senior user is never asked to retype the whole order again.
    pending = context.user_data.get("await_phone_draft")
    if pending:
        if time.time() > pending.get("expires_at", 0):
            context.user_data.pop("await_phone_draft", None)
        else:
            phone = _find_phone_in_text(text)
            if phone:
                context.user_data.pop("await_phone_draft", None)
                restored = ExtractedOrder.model_validate(pending["extracted"])
                restored.customer_phone = phone
                await process_extracted_order(update, context, restored, raw_text=text)
                return
            # No phone and no number at all: the user is still filling the form field
            # by field (a name, an address). Keep the draft and ask again — running the
            # extractor here is what filed three incidents in a row on 2026-12-28.
            if (
                not any(ch.isdigit() for ch in text)
                and len(text.split()) <= 6
                and not _looks_like_status_list(text)
            ):
                known = html.escape(_known_fields_summary(
                    ExtractedOrder.model_validate(pending["extracted"])
                )) or "thông tin vừa rồi"
                pending["expires_at"] = time.time() + PHONE_ONLY_ASK_TTL_SECONDS
                await update.message.reply_text(
                    USER_ASK_PHONE.format(known=known), parse_mode="HTML"
                )
                return

    # Check for active preview draft editing session (no timeout - ends on confirm or cancel)
    active_draft_id = context.user_data.get("active_draft_id")
    pending_orders = context.user_data.get("pending_orders", {})
    if active_draft_id and active_draft_id in pending_orders:
        if text.lower() in (
            "huỷ",
            "hủy",
            "cancel",
            "bo",
            "bỏ",
            "thôi",
            "thoát",
            "không lưu",
            "khong luu",
        ):
            pending_orders.pop(active_draft_id, None)
            context.user_data.pop("active_draft_id", None)
            await update.message.reply_text(
                text="❌ <b>ĐÃ HUỶ ĐƠN HÀNG</b>\n<i>Đơn nháp đã được huỷ bỏ.</i>",
                parse_mode="HTML",
            )
            return

        app_context = context.application.bot_data.get("app_context")
        if not app_context:
            settings = context.application.bot_data.get("settings")
            openai_client = context.application.bot_data.get("openai_client")
        else:
            settings = getattr(app_context, "settings", None)
            openai_client = getattr(app_context, "openai_client", None)

        active_model = context.application.bot_data.get("active_model_id") or (
            settings.nine_router_model_id if settings else ""
        )

        if openai_client:
            from src.services.mutation_extractor import extract_mutation_delta
            from src.services.tape_parser import build_tape_columns

            draft = pending_orders[active_draft_id]
            try:
                delta = await run_with_typing(
                    update.message.chat,
                    extract_mutation_delta(
                        client=openai_client,
                        model_id=active_model,
                        text=text,
                        current_order=draft,
                        bot_data=context.application.bot_data,
                    ),
                )
            except Exception:
                logger.exception("Failed to extract mutation delta for active draft")
                delta = None

            if delta:
                if delta.new_customer_name:
                    draft["customer_name"] = delta.new_customer_name
                if delta.new_customer_phone:
                    draft["customer_phone"] = delta.new_customer_phone
                if delta.new_shipping_address:
                    draft["shipping_address"] = delta.new_shipping_address
                    draft["address_auto_filled"] = False
                if delta.new_items_text:
                    draft["items_text"] = delta.new_items_text
                    cols = build_tape_columns(
                        items_text=delta.new_items_text,
                        llm_tapes=delta.new_tapes,
                        llm_genres=delta.new_tape_genres,
                        llm_artists=delta.new_tape_artists,
                    )
                    draft["tape_quantity"] = cols.quantity
                    draft["tapes"] = json.loads(cols.tapes_json)
                    draft["tape_genres"] = json.loads(cols.genres_json)
                    draft["tape_artists"] = json.loads(cols.artists_json)
                elif delta.new_tapes:
                    cols = build_tape_columns(
                        items_text=draft.get("items_text") or "",
                        llm_tapes=delta.new_tapes,
                        llm_genres=delta.new_tape_genres or draft.get("tape_genres"),
                        llm_artists=delta.new_tape_artists or draft.get("tape_artists"),
                    )
                    draft["tape_quantity"] = cols.quantity
                    draft["tapes"] = json.loads(cols.tapes_json)
                    if cols.genres_json != "[]":
                        draft["tape_genres"] = json.loads(cols.genres_json)
                    if cols.artists_json != "[]":
                        draft["tape_artists"] = json.loads(cols.artists_json)
                if delta.new_total_amount is not None:
                    draft["total_amount"] = delta.new_total_amount
                if delta.new_cod_amount is not None:
                    draft["cod_amount"] = delta.new_cod_amount
                if delta.new_notes:
                    draft["notes"] = delta.new_notes
                if delta.clear_reminder:
                    draft["reminder_at"] = None
                    draft["reminder_note"] = None
                elif delta.new_reminder_at:
                    draft["reminder_at"] = delta.new_reminder_at
                    if delta.new_reminder_note:
                        draft["reminder_note"] = delta.new_reminder_note

            preview_text, reply_markup = render_preview_card(draft, draft.get("stats"))
            await update.message.reply_text(
                text=f"✏️ <b>ĐÃ CẬP NHẬT THEO YÊU CẦU CỦA BÁC:</b>\n\n{preview_text}",
                reply_markup=reply_markup,
                parse_mode="HTML",
            )
            return

    # Search only after user explicitly entered search mode from the menu.
    search_state = context.user_data.get("search_state")
    if search_state:
        if time.time() <= search_state.get("expires_at", 0):
            from src.bot.handlers.search import process_search_query

            await process_search_query(update, context, text, intent=IntentType.ORDER_SEARCH)
            return
        context.user_data.pop("search_state", None)

    # All other text is the fast path for creating a new order.
    app_context = context.application.bot_data.get("app_context")
    if not app_context:
        settings = context.application.bot_data.get("settings")
        openai_client = context.application.bot_data.get("openai_client")
    else:
        settings = getattr(app_context, "settings", None)
        openai_client = getattr(app_context, "openai_client", None)

    active_model = context.application.bot_data.get("active_model_id") or (
        settings.nine_router_model_id if settings else ""
    )

    # Intercept text if bulk status change state is active
    bulk_state = context.user_data.get("bulk_status")
    if bulk_state and time.time() <= bulk_state.get("expires_at", 0):
        if bulk_state.get("awaiting_codes"):
            from src.bot.handlers.bulk_status import handle_bulk_codes_text

            await handle_bulk_codes_text(update, context, text)
            return
        if bulk_state.get("awaiting_query"):
            from src.bot.handlers.search import process_search_query

            bulk_state.pop("awaiting_query", None)
            await process_search_query(
                update, context, text, intent=IntentType.ORDER_SEARCH, bulk=True
            )
            return
    elif bulk_state:
        context.user_data.pop("bulk_status", None)

    # A status-list phrase ("Đơn chờ làm") is a menu button, not an order. With no phone,
    # no money and no goods it can never become one: no LLM call, no incident, just the
    # guidance the user is missing (and a pointer to the real button that lists orders).
    if _looks_like_status_list(text):
        await update.message.reply_text(USER_NOT_AN_ORDER, parse_mode="HTML")
        return

    # An order id typed alone ("904") is a lookup of that order, not a new order: the
    # 2026-12-28 15:38 incident answered it with "missing phone" and filed an incident.
    typed_id = _bare_order_id(text)
    if typed_id is not None:
        await _reply_with_order_card(update, context, typed_id)
        return

    # Hand-typed edit commands ("Sửa đơn 902 tiền thu Cod.220k") never reached the
    # mutation flow: edit mode was only armed by the ✏️ Sửa đơn menu button, so such
    # text went to new-order extraction and filed a false "missing phone" incident.
    # Divert only clear edit commands; ordinary order text stays on CREATE.
    from src.services.intent_router import (
        extract_order_id_from_reply,
        looks_like_bare_edit_label,
        looks_like_mutation_command,
    )

    reply_msg = update.message.reply_to_message
    reply_text = (reply_msg.text or reply_msg.caption) if reply_msg else None
    has_reply_order = extract_order_id_from_reply(reply_text) is not None
    if looks_like_bare_edit_label(text):
        context.user_data["mutation_state"] = {"expires_at": time.time() + 300}
        await update.message.reply_text(USER_EDIT_HINT, parse_mode="HTML")
        return
    if looks_like_mutation_command(text, has_reply_order=has_reply_order):
        from src.bot.handlers.mutation import handle_mutation_flow

        await handle_mutation_flow(update, context, text)
        return

    if not openai_client or not settings:
        logger.error("OpenAI client or settings missing from application data")
        await update.message.reply_text(USER_ORDER_NOT_FIXED)
        return

    try:
        extracted = await run_with_typing(
            update.message.chat,
            extract_order_from_text(
                client=openai_client,
                model_id=active_model,
                text=text,
                bot_data=context.application.bot_data,
            ),
        )
    except Exception as exc:
        logger.exception("Failed to extract order via 9router gateway")
        await _report_failure(
            update, context, "text_extraction", "Gateway/LLM lỗi khi bóc đơn", text, exc
        )
        await update.message.reply_text(USER_ORDER_NOT_FIXED)
        return

    if not extracted:
        await _report_failure(
            update,
            context,
            "text_extraction_empty",
            "Không bóc được đơn (LLM trả rỗng)",
            text,
        )
        await update.message.reply_text(USER_RETRY_ORDER, parse_mode="HTML")
        return

    # LLM died and only the phone was recovered: do not show a half-empty preview card
    # the owner has to retype. Report it, then fall through so the user still gets a
    # draft they can confirm — but the incident log now knows.
    if extracted.salvage_only:
        await _report_failure(
            update,
            context,
            "text_extraction_salvage",
            "LLM sập — chỉ cứu được SĐT, đơn thiếu tên/địa chỉ/hàng",
            text,
        )
        await update.message.reply_text(USER_ORDER_NOT_FIXED)

    # A single field typed on its own ("Trần thái châu") is not a failed order:
    # 2026-12-28 15:44 filed an incident for exactly that. Report a missing phone only
    # when the message carried real order content and merely missed the phone.
    has_order_content = bool(
        extracted.items_text or extracted.total_amount or extracted.shipping_address
    )
    if not extracted.customer_phone:
        # One failure per message: report here, and let process_extracted_order know
        # not to file the same failure a second time under draft_build_no_phone.
        if has_order_content:
            await _report_failure(
                update,
                context,
                "text_extraction_no_phone",
                "Bóc đơn thiếu SĐT — không tạo được đơn",
                text,
            )

    await process_extracted_order(
        update,
        context,
        extracted,
        raw_text=text,
        photo_file_ids=[],
        already_reported=not extracted.customer_phone or not has_order_content,
    )


async def _extract_and_process_photo_order(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    caption: str,
    photo_file_ids: list[str],
) -> None:
    """Extract order info from photo caption and reply with preview card."""
    app_context = context.application.bot_data.get("app_context")
    if not app_context:
        settings = context.application.bot_data.get("settings")
        openai_client = context.application.bot_data.get("openai_client")
    else:
        settings = getattr(app_context, "settings", None)
        openai_client = getattr(app_context, "openai_client", None)

    if not openai_client or not settings:
        logger.error("OpenAI client or settings missing from application data")
        await update.message.reply_text(USER_ORDER_NOT_FIXED)
        return

    active_model = (
        context.application.bot_data.get("active_model_id") or settings.nine_router_model_id
    )
    try:
        extracted = await run_with_typing(
            update.message.chat,
            extract_order_from_text(
                client=openai_client,
                model_id=active_model,
                text=caption,
                bot_data=context.application.bot_data,
            ),
        )
    except Exception as exc:
        logger.exception("Failed to extract photo order caption via 9router gateway")
        await _report_failure(
            update, context, "photo_extraction", "Gateway/LLM lỗi khi bóc đơn ảnh", caption, exc
        )
        await update.message.reply_text(USER_ORDER_NOT_FIXED)
        return

    if not extracted:
        await _report_failure(
            update,
            context,
            "photo_extraction_empty",
            "Không bóc được đơn ảnh (LLM trả rỗng)",
            caption,
        )
        await update.message.reply_text(USER_RETRY_ORDER, parse_mode="HTML")
        return

    if extracted.salvage_only:
        await _report_failure(
            update,
            context,
            "photo_extraction_salvage",
            "LLM sập — ảnh chỉ cứu được SĐT, đơn thiếu tên/địa chỉ/hàng",
            caption,
        )
        await update.message.reply_text(USER_ORDER_NOT_FIXED)

    await process_extracted_order(
        update,
        context,
        extracted,
        raw_text=caption,
        photo_file_ids=photo_file_ids,
    )


async def _finalize_media_group(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    media_group_id: str,
) -> None:
    """Wait out the album debounce then process the collected photos (runs in the background)."""
    try:
        await asyncio.sleep(MEDIA_GROUP_DEBOUNCE_SECONDS)

        buf = _MEDIA_GROUP_BUFFERS.get(media_group_id)
        if not buf:
            return

        effective_update = buf["caption_update"] or buf["first_update"]
        final_caption = buf["caption"]
        photos = list(buf["photos"])

        if not final_caption:
            await effective_update.message.reply_text(
                "Bác vui lòng gửi kèm ảnh với phần chú thích (caption) là thông tin đơn hàng nhé!"
            )
            return

        await _extract_and_process_photo_order(
            effective_update,
            context,
            final_caption,
            photos,
        )
    except Exception:
        # Background task: log instead of dying silently or taking down sibling tasks.
        logger.exception("Failed to finalize media group %s", media_group_id)
    finally:
        _MEDIA_GROUP_BUFFERS.pop(media_group_id, None)
        _PROCESSED_MEDIA_GROUPS[media_group_id] = time.time()


def _spawn_finalizer(context: ContextTypes.DEFAULT_TYPE, coro) -> asyncio.Task:
    """Schedule the debounce finalizer without blocking the sequential update pump."""
    application = getattr(context, "application", None)
    if isinstance(application, Application):
        return application.create_task(coro)
    return asyncio.create_task(coro)


async def handle_photo_order(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle incoming photo or photo album with caption as an order message."""
    if not update.message or not update.message.photo:
        return

    # Check for active action_state (e.g. await_photo) per D-11, D-12
    action_state = context.user_data.get("action_state")
    if action_state:
        expires_at = action_state.get("expires_at", 0)
        if time.time() <= expires_at:
            from src.bot.handlers.order_actions import handle_action_state_photo

            handled = await handle_action_state_photo(update, context, action_state)
            if handled:
                return
        else:
            # Expired after 120s: clean up state and proceed to regular ingestion
            context.user_data.pop("action_state", None)

    media_group_id = getattr(update.message, "media_group_id", None)
    if not isinstance(media_group_id, str):
        media_group_id = None

    # Single photo flow (media_group_id is None)
    if not media_group_id:
        caption = (update.message.caption or "").strip()
        if not caption:
            await update.message.reply_text(
                "Bác vui lòng gửi kèm ảnh với phần chú thích (caption) là thông tin đơn hàng nhé!"
            )
            return

        highest_res_photo = update.message.photo[-1]
        photo_file_id = highest_res_photo.file_id
        await _extract_and_process_photo_order(
            update,
            context,
            caption,
            [photo_file_id],
        )
        return

    # Media group album flow
    now = time.time()
    # Prune expired processed media groups (>60s)
    to_prune = [mg_id for mg_id, ts in _PROCESSED_MEDIA_GROUPS.items() if now - ts > 60.0]
    for mg_id in to_prune:
        _PROCESSED_MEDIA_GROUPS.pop(mg_id, None)

    if media_group_id in _PROCESSED_MEDIA_GROUPS:
        return

    caption = (update.message.caption or "").strip()
    highest_res_photo = update.message.photo[-1]
    photo_file_id = highest_res_photo.file_id

    # If album buffer already exists, append photo and capture caption if provided
    if media_group_id in _MEDIA_GROUP_BUFFERS:
        buf = _MEDIA_GROUP_BUFFERS[media_group_id]
        if photo_file_id not in buf["photos"]:
            buf["photos"].append(photo_file_id)
        if caption and not buf["caption"]:
            buf["caption"] = caption
            buf["caption_update"] = update
        return

    # First photo in album: initialize buffer and schedule the debounce finalizer in the
    # background so the sequential update pump keeps draining photos 2..N immediately.
    buf = {
        "photos": [photo_file_id],
        "caption": caption,
        "caption_update": update if caption else None,
        "first_update": update,
        "task": None,
    }
    _MEDIA_GROUP_BUFFERS[media_group_id] = buf
    buf["task"] = _spawn_finalizer(context, _finalize_media_group(update, context, media_group_id))
