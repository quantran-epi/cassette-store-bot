"""User feedback / bug reports via messages starting with "Này AI, ...".

Flow: user sends "Này AI, ..." -> row saved in `feedbacks` -> user gets a friendly
acknowledgement -> admins (super admin + admin_users with ADMIN/SUPER_ADMIN) get a
card with approve/reject/note buttons -> approve tells the user "đã nhận yêu cầu" and
opens a ticket in CONTEXT.md for the dev session -> after fixing, admin taps "Đã xử lý
xong" and the user is told it is done. Reject files status=rejected and only thanks
the user (no promise).
"""

import html
import logging
import re
import time
import unicodedata
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest, TelegramError
from telegram.ext import ContextTypes

from src.bot.handlers.admin import _get_active_db_context
from src.bot.security import UserRole, require_role
from src.db.admin import list_admin_users
from src.db.feedbacks import (
    create_feedback,
    get_feedback,
    list_feedbacks,
    update_feedback,
)
from src.services.notifications import safe_edit

logger = logging.getLogger(__name__)

CONTEXT_FILE = Path(".workspace/cassette-store/CONTEXT.md")
SNIPPET_LEN = 100

STATUS_LABEL = {
    "new": "🆕 Mới",
    "approved": "✅ Đã duyệt (đang xử lý)",
    "rejected": "❌ Không duyệt",
    "done": "🏁 Đã xử lý xong",
}


def _normalize_with_map(text: str) -> tuple[str, list[int]]:
    """Lowercase, strip Vietnamese diacritics; keep original index per normalized char."""
    chars: list[str] = []
    index: list[int] = []
    for i, ch in enumerate(text):
        for c in unicodedata.normalize("NFD", ch):
            if unicodedata.category(c) == "Mn":
                continue
            if c in "đĐ":
                c = "d"
            chars.append(c.lower())
            index.append(i)
    return "".join(chars), index


def extract_feedback_text(text: str) -> str | None:
    """Return the feedback content when ``text`` starts with 'Này AI'; else None.

    Case and diacritics are ignored: "Này AI, ...", "nay ai ...", "Nay AI ...".
    Returns "" when the trigger is present but no content follows.
    """
    if not text:
        return None
    normalized, index = _normalize_with_map(text.lstrip())
    leading = len(text) - len(text.lstrip())
    match = re.match(r"nay\s*ai\b[\s,.:;!\-–—]*", normalized)
    if not match:
        return None
    if match.end() >= len(index):
        return ""
    content = text[leading + index[match.end() :][0] :]
    return content.strip(" \t\r\n,.:;!-–—")


def _admin_keyboard(fb: dict) -> InlineKeyboardMarkup:
    fid = fb["id"]
    status = fb["status"]
    rows: list[list[InlineKeyboardButton]] = []
    if status == "new":
        rows.append(
            [
                InlineKeyboardButton("✅ Duyệt (làm)", callback_data=f"fb:ok:{fid}"),
                InlineKeyboardButton("❌ Không duyệt", callback_data=f"fb:no:{fid}"),
            ]
        )
    elif status == "approved":
        rows.append(
            [InlineKeyboardButton("🏁 Đã xử lý xong (báo user)", callback_data=f"fb:done:{fid}")]
        )
    rows.append([InlineKeyboardButton("📝 Ghi chú", callback_data=f"fb:note:{fid}")])
    rows.append(
        [
            InlineKeyboardButton("⬅️ Danh sách góp ý", callback_data="fb:list"),
            InlineKeyboardButton("❌ Đóng", callback_data="fb:close"),
        ]
    )
    return InlineKeyboardMarkup(rows)


def render_feedback_admin_card(fb: dict) -> str:
    name = html.escape(fb.get("sender_name") or "Không tên")
    body = html.escape(fb.get("text") or "")
    note = html.escape(fb.get("admin_note") or "")
    lines = [
        f"💬 <b>GÓP Ý #{fb['id']}</b> — {STATUS_LABEL.get(fb['status'], fb['status'])}",
        "──────────",
        f"👤 Người gửi: <b>{name}</b>",
        f"🆔 User ID: <code>{fb['user_id']}</code> | Chat ID: <code>{fb['chat_id']}</code>",
        f"🕒 {html.escape(str(fb.get('created_at') or ''))}",
        f"📝 <b>Nội dung:</b>\n{body}",
    ]
    if note:
        lines.append(f"🗒️ <b>Ghi chú admin:</b> {note}")
    return "\n".join(lines)


def _feedback_snippet(text: str) -> str:
    clean = " ".join((text or "").split())
    return clean if len(clean) <= SNIPPET_LEN else clean[: SNIPPET_LEN - 1] + "…"


def render_feedback_list_card(items: list[dict]) -> str:
    if not items:
        return "💬 <b>DANH SÁCH GÓP Ý</b>\n──────────\nChưa có góp ý nào ạ."
    lines = ["💬 <b>DANH SÁCH GÓP Ý</b> (mới nhất trước)", "──────────"]
    for fb in items:
        lines.append(
            f"#{fb['id']} {STATUS_LABEL.get(fb['status'], fb['status'])} — "
            f"{html.escape(fb.get('sender_name') or 'Không tên')}: "
            f"{html.escape(_feedback_snippet(fb.get('text') or ''))}"
        )
    return "\n".join(lines)


def _feedback_list_keyboard(items: list[dict]) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(f"#{fb['id']} — {fb.get('sender_name') or ''}"[:60], callback_data=f"fb:view:{fb['id']}")]
        for fb in items
    ]
    rows.append([InlineKeyboardButton("❌ Đóng", callback_data="fb:close")])
    return InlineKeyboardMarkup(rows)


async def _admin_chat_ids(context: ContextTypes.DEFAULT_TYPE, db) -> list[int]:
    ids: list[int] = []
    settings = context.bot_data.get("settings")
    super_admin_id = getattr(settings, "telegram_super_admin_id", None)
    if super_admin_id is not None:
        ids.append(int(super_admin_id))
    try:
        for row in await list_admin_users(db):
            if row.get("role") in ("ADMIN", "SUPER_ADMIN") and row.get("telegram_id"):
                tid = int(row["telegram_id"])
                if tid not in ids:
                    ids.append(tid)
    except Exception as exc:
        logger.warning("Could not list admin users for feedback notify: %s", exc)
    return ids


async def handle_feedback_text(update: Update, context: ContextTypes.DEFAULT_TYPE, content: str) -> None:
    """Save the feedback, acknowledge the user, and notify all admins."""
    message = update.message
    if not message:
        return
    user = update.effective_user
    user_id = user.id if user else 0
    chat_id = message.chat_id
    sender_name = (user.full_name if user else "") or ""

    if not content:
        await message.reply_text(
            "Dạ bác ghi rõ giúp em điều bác muốn góp ý sau chữ “Này AI” nhé.\n"
            "Ví dụ: <i>Này AI, nút Xem chi tiết bị lag</i>",
            parse_mode="HTML",
        )
        return

    async with _get_active_db_context(context) as db:
        if not db:
            await message.reply_text("Dạ em chưa lưu được góp ý, bác thử lại giúp em nhé.")
            return
        feedback_id = await create_feedback(db, chat_id, user_id, sender_name, content)
        fb = await get_feedback(db, feedback_id)
        admin_ids = await _admin_chat_ids(context, db)

    await message.reply_text("Dạ em đã nhận góp ý của bác ạ, em chuyển admin xem giúp nhé.")

    if not fb:
        return
    card = render_feedback_admin_card(fb)
    keyboard = _admin_keyboard(fb)
    for admin_id in admin_ids:
        try:
            await context.bot.send_message(
                chat_id=admin_id, text=card, reply_markup=keyboard, parse_mode="HTML"
            )
        except TelegramError as exc:
            logger.warning("Could not send feedback #%s to admin %s: %s", feedback_id, admin_id, exc)


@require_role(UserRole.ADMIN)
async def feedback_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """`/gopy` — admin list of user feedbacks."""
    if not update.effective_message:
        return
    async with _get_active_db_context(context) as db:
        if not db:
            await update.effective_message.reply_text("⚠️ Lỗi cơ sở dữ liệu, bác thử lại sau nhé!")
            return
        items = await list_feedbacks(db, limit=20)
    await update.effective_message.reply_text(
        render_feedback_list_card(items),
        reply_markup=_feedback_list_keyboard(items),
        parse_mode="HTML",
    )


async def _notify_user(context: ContextTypes.DEFAULT_TYPE, chat_id: int, text: str) -> None:
    try:
        await context.bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML")
    except TelegramError as exc:
        logger.warning("Could not notify user chat %s about feedback: %s", chat_id, exc)


def _append_ticket_to_context(fb: dict) -> None:
    """Record an approved feedback in CONTEXT.md so the dev session picks it up."""
    try:
        CONTEXT_FILE.parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M")
        name = (fb.get("sender_name") or "Không tên").replace("\n", " ")
        body = " ".join((fb.get("text") or "").split())
        entry = (
            f"\n### Feedback ticket #{fb['id']} — approved {stamp}\n"
            f"- Từ chat `{fb['chat_id']}` ({name}): {body}\n"
            f"- Trạng thái: chờ dev xử lý. Xong thì cập nhật/mở ticket để admin bấm "
            f"\"Đã xử lý xong\" (callback `fb:done:{fb['id']}`) hoặc dev cập nhật status=done.\n"
        )
        with CONTEXT_FILE.open("a", encoding="utf-8") as f:
            f.write(entry)
    except Exception as exc:
        logger.warning("Could not append feedback ticket to CONTEXT.md: %s", exc)


async def _safe_answer(query, text: str | None = None, alert: bool = False) -> None:
    try:
        if text:
            await query.answer(text, show_alert=alert)
        else:
            await query.answer()
    except BadRequest as exc:
        logger.debug("answerCallbackQuery ignored: %s", exc)


@require_role(UserRole.ADMIN)
async def handle_feedback_callback(
    update: Update, context: ContextTypes.DEFAULT_TYPE, action: str | None = None
) -> None:
    """Admin callbacks: fb:list, fb:view:<id>, fb:ok:<id>, fb:no:<id>, fb:done:<id>, fb:note:<id>, fb:close.

    ``action="list"`` lets the admin menu (``adm:fb:list``) open the list without
    mutating the immutable CallbackQuery.data.
    """
    query = update.callback_query
    user = update.effective_user
    if not query or not user:
        return
    data = f"fb:{action}" if action else (query.data or "")
    if not data:
        return
    await _safe_answer(query)

    if data == "fb:close":
        await safe_edit(query, "❌ Đã đóng danh sách góp ý.")
        return

    async with _get_active_db_context(context) as db:
        if not db:
            await safe_edit(query, "⚠️ Lỗi cơ sở dữ liệu, bác thử lại sau nhé!")
            return

        if data == "fb:list":
            items = await list_feedbacks(db, limit=20)
            await safe_edit(
                query, render_feedback_list_card(items), _feedback_list_keyboard(items)
            )
            return

        parts = data.split(":")
        if len(parts) != 3 or not parts[2].isdigit():
            return
        action, fid = parts[1], int(parts[2])
        fb = await get_feedback(db, fid)
        if not fb:
            await safe_edit(query, f"⚠️ Không tìm thấy góp ý #{fid}.")
            return

        if action == "view":
            await safe_edit(query, render_feedback_admin_card(fb), _admin_keyboard(fb))
            return

        if action == "note":
            context.user_data["action_state"] = {
                "action": "await_feedback_note",
                "feedback_id": fid,
                "expires_at": time.time() + 120,
            }
            kb = InlineKeyboardMarkup(
                [[InlineKeyboardButton("⬅️ Quay lại", callback_data=f"fb:view:{fid}")]]
            )
            await safe_edit(
                query,
                f"✏️ <b>Ghi chú cho góp ý #{fid}</b>\nBác gõ nội dung ghi chú rồi gửi nhé (trong 2 phút).",
                kb,
            )
            return

        if action == "ok":
            if fb["status"] != "new":
                await _safe_answer(
                    query, f"Góp ý #{fid} đã được xử lý trước đó ({fb['status']}).", alert=True
                )
                return
            await update_feedback(
                db, fid, status="approved", decided_by=user.id
            )
            fb = await get_feedback(db, fid) or fb
            snippet = html.escape(_feedback_snippet(fb["text"]))
            await _notify_user(
                context,
                fb["chat_id"],
                f"Dạ bác ơi, bên em đã nhận yêu cầu sửa lỗi/cải thiện «{snippet}» ạ, "
                "bên em sẽ xử lý nhé. Cảm ơn bác đã góp ý ạ!",
            )
            _append_ticket_to_context(fb)
            await safe_edit(query, render_feedback_admin_card(fb), _admin_keyboard(fb))
            return

        if action == "no":
            if fb["status"] != "new":
                await _safe_answer(
                    query, f"Góp ý #{fid} đã được xử lý trước đó ({fb['status']}).", alert=True
                )
                return
            await update_feedback(db, fid, status="rejected", decided_by=user.id)
            fb = await get_feedback(db, fid) or fb
            await _notify_user(context, fb["chat_id"], "Dạ em cảm ơn bác đã góp ý ạ.")
            await safe_edit(query, render_feedback_admin_card(fb), _admin_keyboard(fb))
            return

        if action == "done":
            if fb["status"] != "approved":
                await _safe_answer(
                    query, f"Chỉ đánh dấu xong được góp ý đã duyệt (hiện: {fb['status']}).", alert=True
                )
                return
            await update_feedback(db, fid, status="done", decided_by=user.id, mark_done=True)
            fb = await get_feedback(db, fid) or fb
            snippet = html.escape(_feedback_snippet(fb["text"]))
            await _notify_user(
                context,
                fb["chat_id"],
                f"Dạ em đã thực hiện xong yêu cầu «{snippet}» của bác ạ. "
                "Cảm ơn bác đã góp ý giúp em nhé!",
            )
            await safe_edit(query, render_feedback_admin_card(fb), _admin_keyboard(fb))
            return


async def handle_feedback_text_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Admin typed a note for a feedback after tapping 'Ghi chú'."""
    action_state = context.user_data.get("action_state")
    if not action_state or action_state.get("action") != "await_feedback_note":
        return False
    message = update.effective_message
    if not message or not message.text:
        return False
    if time.time() > action_state.get("expires_at", 0):
        context.user_data.pop("action_state", None)
        return False
    fid = int(action_state.get("feedback_id", 0))
    context.user_data.pop("action_state", None)
    note = message.text.strip()[:500]
    async with _get_active_db_context(context) as db:
        if not db:
            await message.reply_text("⚠️ Lỗi cơ sở dữ liệu, bác thử lại sau nhé!")
            return True
        await update_feedback(db, fid, admin_note=note, decided_by=update.effective_user.id)
        fb = await get_feedback(db, fid)
    if not fb:
        await message.reply_text(f"⚠️ Không tìm thấy góp ý #{fid}.")
        return True
    await message.reply_text(
        render_feedback_admin_card(fb), reply_markup=_admin_keyboard(fb), parse_mode="HTML"
    )
    return True
