"""VNPost COD statement upload: per-order accept/reject, then mark orders delivered."""

import asyncio
import logging
import time
from typing import Any

from telegram import Update
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from src.bot.handlers.search import _get_active_db_context, _safe_edit
from src.bot.keyboards import (
    build_vnp_done_keyboard,
    build_vnp_import_keyboard,
    render_vnp_done_card,
    render_vnp_import_card,
)
from src.bot.security import UserRole, require_role
from src.services.delivery_import import StatementMatch, apply_delivered, match_statement_codes
from src.services.delivery_statement import parse_statement
from src.services.incident import report_incident
from src.services.notifications import safe_edit

logger = logging.getLogger(__name__)

EXCEL_SUFFIXES = (".xls", ".xlsx")
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
VNP_STATE_TTL_SECONDS = 1800.0  # 30 minutes
_BACKGROUND_TASKS: set[asyncio.Task] = set()

_VNP_TEXTS = (
    "✅ Nhận tất cả",
    "❌ Huỷ bỏ báo cáo",
)


def is_statement_file(file_name: str | None) -> bool:
    return bool(file_name) and file_name.lower().endswith(EXCEL_SUFFIXES)


async def _broadcast_delivered(context: ContextTypes.DEFAULT_TYPE, db, orders, user) -> None:
    """Reuse the existing delivered broadcast + milestone side effects."""
    from src.services.milestones import check_and_trigger_milestones
    from src.services.notifications import broadcast_order_delivered_notification

    if not orders:
        return
    await broadcast_order_delivered_notification(
        bot=context.bot,
        db=db,
        orders=orders,
        exclude_user_id=user.id if user else None,
    )
    try:
        await check_and_trigger_milestones(bot=context.bot, db=db, trigger_point="order_delivered")
    except Exception as e:
        logger.warning("Milestone check failed on VNPost import: %s", e)


def _state(context: ContextTypes.DEFAULT_TYPE) -> dict[str, Any] | None:
    state = context.user_data.get("vnp_import")
    if not isinstance(state, dict):
        return None
    if time.time() > state.get("expires_at", 0):
        context.user_data.pop("vnp_import", None)
        return None
    return state


def _pending_ids(state: dict[str, Any]) -> set[int]:
    return set(state["pending_ids"])


async def _render(query, state: dict[str, Any]) -> None:
    match: StatementMatch = state["match"]
    await _safe_edit(
        query,
        render_vnp_import_card(state["file_name"], match, _pending_ids(state)),
        build_vnp_import_keyboard(match, _pending_ids(state)),
    )


def _start_background(context: ContextTypes.DEFAULT_TYPE, coro) -> None:
    """Fire-and-forget a coroutine, keeping a strong reference until it finishes.

    PTB's Application.create_task does that; tests pass a plain namespace without it.
    """
    application = getattr(context, "application", None)
    if application is not None and hasattr(application, "create_task"):
        application.create_task(coro)
        return
    task = asyncio.create_task(coro)
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)


@require_role(UserRole.ADMIN)
async def handle_vnp_statement(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Stage an uploaded VNPost COD statement and ask the admin to confirm."""
    message = update.effective_message
    doc = getattr(message, "document", None) if message else None
    if not message or not doc or not is_statement_file(doc.file_name):
        return

    file_size = getattr(doc, "file_size", None) or 0
    if file_size > MAX_UPLOAD_BYTES:
        await message.reply_text(
            f"❌ File quá lớn ({file_size / (1024 * 1024):.1f} MB). Giới hạn "
            f"{MAX_UPLOAD_BYTES // (1024 * 1024)} MB."
        )
        return

    try:
        tg_file = await doc.get_file()
        content = bytes(await tg_file.download_as_bytearray())
        codes = parse_statement(content, doc.file_name or "")
    except Exception as e:
        logger.exception("VNPost statement parse failed: %s", e)
        await message.reply_text(
            "❌ Cháu không đọc được file này ạ. Bác kiểm tra lại đúng file báo cáo COD "
            "của bưu điện (dạng .xls hoặc .xlsx) giúp cháu nhé."
        )
        return

    if not codes:
        await message.reply_text(
            "❌ Trong file không thấy mã vận đơn nào ạ. Bác kiểm tra lại file giúp cháu nhé."
        )
        return

    db_ctx = _get_active_db_context(context)
    async with db_ctx as db:
        if not db:
            await message.reply_text("❌ Lỗi kết nối dữ liệu, bác thử lại giúp cháu nhé.")
            return
        match = await match_statement_codes(db, codes)
        pending = {o.id for o in match.will_update if o.id is not None}

        state = {
            "file_name": doc.file_name or "báo cáo COD",
            "match": match,
            "pending_ids": pending,
            "user_id": update.effective_user.id if update.effective_user else None,
            "user_name": update.effective_user.full_name if update.effective_user else None,
            "expires_at": time.time() + VNP_STATE_TTL_SECONDS,
        }
        context.user_data["vnp_import"] = state

        await message.reply_text(
            render_vnp_import_card(state["file_name"], match, pending),
            reply_markup=build_vnp_import_keyboard(match, pending),
            parse_mode="HTML",
        )


@require_role(UserRole.ADMIN)
async def handle_vnp_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle per-order ✅Nhận / 🚫Huỷ, accept-all, cancel, close."""
    query = update.callback_query
    if not query or not query.data:
        return
    parts = query.data.split(":")
    action = parts[1] if len(parts) > 1 else ""

    if action == "close":
        await query.answer()
        try:
            await safe_edit(query, "❌ Đã đóng.")
        except BadRequest as e:
            if "Message is not modified" not in str(e):
                raise
        return

    state = _state(context)
    if state is None:
        await query.answer("Phiên làm việc đã hết hạn, bác gửi lại file giúp cháu nhé.", show_alert=True)
        return

    if action == "cancel":
        context.user_data.pop("vnp_import", None)
        await query.answer()
        await _safe_edit(query, "❌ Đã huỷ bỏ báo cáo, không đơn nào bị thay đổi.")
        return

    if action in ("ok", "no") and len(parts) > 2:
        try:
            order_id = int(parts[2])
        except ValueError:
            await query.answer()
            return
        pending = _pending_ids(state)
        if order_id not in pending:
            await query.answer("Đơn này đã xử lý rồi ạ.", show_alert=True)
            return
        pending.discard(order_id)
        state["pending_ids"] = pending
        state["accepted_ids"] = state.get("accepted_ids", set())
        rejected: set[int] = state.get("rejected_ids", set())
        if action == "ok":
            state["accepted_ids"].add(order_id)
        else:
            rejected.add(order_id)
            state["rejected_ids"] = rejected
        await query.answer("Đã nhận" if action == "ok" else "Đã bỏ qua")

        if not pending:
            await _finish(query, context, state)
            return
        await _render(query, state)
        return

    if action == "all":
        state["accepted_ids"] = set(state.get("accepted_ids", set())) | _pending_ids(state)
        state["pending_ids"] = set()
        await query.answer("Đã nhận tất cả")
        await _finish(query, context, state)
        return

    await query.answer()


async def _apply(
    context: ContextTypes.DEFAULT_TYPE, state: dict[str, Any], user
) -> tuple[list, int]:
    """Apply accepted orders and return (refreshed orders, rejected count).

    Only the DB write belongs to the answer the user is waiting for. The per-order
    broadcasts and milestone checks are Telegram round-trips that ran inline before,
    holding "Nhận tất cả" for a full minute on a real statement; they run after the
    result card is already on screen.

    The DB connection is opened here, not stored in ``user_data``: the handler that
    created the state closes its own ``async with`` block, so any connection kept in
    the state would be dead by the time a callback runs.
    """
    match: StatementMatch = state["match"]
    accepted = sorted(int(x) for x in state.get("accepted_ids", set()))
    rejected_count = len(match.will_update) - len(accepted)
    if not accepted:
        context.user_data.pop("vnp_import", None)
        return [], rejected_count

    async with _get_active_db_context(context) as db:
        if not db:
            raise RuntimeError("no database connection for VNPost import")
        _, refreshed = await apply_delivered(
            db,
            accepted,
            user_id=state.get("user_id"),
            user_name=state.get("user_name"),
        )

    context.user_data.pop("vnp_import", None)
    return refreshed, rejected_count


async def _broadcast_pending(context: ContextTypes.DEFAULT_TYPE, refreshed: list, user) -> None:
    """Send the delivered notices after the confirm card is on screen.

    Runs as a background task: these are per-order Telegram round-trips (albums plus
    cards) and ran inline before, holding "Nhận tất cả" for a full minute on a real
    statement. Failures are logged only; the status change is already committed.
    """
    if not refreshed:
        return
    try:
        async with _get_active_db_context(context) as db:
            if not db:
                return
            await _broadcast_delivered(context, db, refreshed, user)
    except Exception:
        logger.exception("VNPost delivered broadcast failed after confirm")

_VNP_FAILED_TEXT = (
    "⚠️ Cháu chưa cập nhật được các đơn này ạ. Bác bấm lại nút giúp cháu nhé — "
    "các đơn vẫn giữ nguyên, chưa bị thay đổi gì."
)


async def _finish(query, context: ContextTypes.DEFAULT_TYPE, state: dict[str, Any]) -> None:
    """Apply the accepted orders, show the result card, then broadcast in the background."""
    user = query.from_user if query else None
    try:
        refreshed, rejected_count = await _apply(context, state, user)
    except Exception as exc:
        logger.exception("VNPost import apply failed")
        await report_incident(
            bot=context.bot,
            chat_id=query.message.chat_id if query.message else None,
            stage="vnp_import_apply",
            title=f"Không cập nhật được đơn từ báo cáo COD: {type(exc).__name__}",
            raw_text="vnp:apply",
            exc=exc,
            user_chat_id=query.from_user.id if query.from_user else None,
        )
        if query.message:
            await context.bot.send_message(
                chat_id=query.message.chat_id, text=_VNP_FAILED_TEXT
            )
        return
    await _safe_edit(
        query,
        render_vnp_done_card(refreshed, rejected_count, state["match"]),
        build_vnp_done_keyboard(),
    )
    # The card is visible now; the per-order Telegram sends must not hold the user.
    _start_background(context, _broadcast_pending(context, refreshed, user))


async def handle_vnp_text(
    update: Update, context: ContextTypes.DEFAULT_TYPE, text: str
) -> bool:
    """Handle a menu reply while a VNPost statement is open. Returns True when handled."""
    state = _state(context)
    if state is None or text not in _VNP_TEXTS:
        return False
    message = update.effective_message
    if text == "✅ Nhận tất cả":
        state["accepted_ids"] = set(state.get("accepted_ids", set())) | _pending_ids(state)
        state["pending_ids"] = set()
        try:
            refreshed, rejected_count = await _apply(context, state, update.effective_user)
        except Exception as exc:
            logger.exception("VNPost import apply failed (text path)")
            await report_incident(
                bot=context.bot,
                chat_id=message.chat_id if message else None,
                stage="vnp_import_apply",
                title=f"Không cập nhật được đơn từ báo cáo COD: {type(exc).__name__}",
                raw_text="vnp:all (menu)",
                exc=exc,
                user_chat_id=update.effective_user.id if update.effective_user else None,
            )
            if message:
                await message.reply_text(_VNP_FAILED_TEXT)
            return True
        if message:
            await message.reply_text(
                render_vnp_done_card(refreshed, rejected_count, state["match"]),
                reply_markup=build_vnp_done_keyboard(),
                parse_mode="HTML",
            )
        _start_background(
            context, _broadcast_pending(context, refreshed, update.effective_user)
        )
        return True
    context.user_data.pop("vnp_import", None)
    if message:
        await message.reply_text("❌ Đã huỷ bỏ báo cáo, không đơn nào bị thay đổi.")
    return True
