import json
import logging
import traceback
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
INCIDENT_LOG = Path(__file__).resolve().parents[2] / "logs" / "incidents.jsonl"

# Shown to the user when something failed. Elderly, non-technical readers: no jargon,
# no error codes, no model names. Always ends with an invitation to try again.
USER_RETRY_ORDER = (
    "❗ <b>ĐƠN CHƯA ĐƯỢC LƯU</b> ạ — còn thiếu số điện thoại của khách.\n"
    "Bác nhắn lại giúp em theo mẫu này nhé:\n"
    "Tên khách + số điện thoại + hàng + tiền.\n"
    "Ví dụ: <code>Chị Lan 0901234567, 2 băng Tuấn Vũ, 250k, giao Hà Nội</code>"
)
USER_NOT_AN_ORDER = (
    "Bác ơi, tin này chưa phải là nội dung đặt hàng nên em chưa lưu ạ.\n"
    "Để xem đơn, bác bấm nút bên dưới màn hình "
    "(“⏳ Đơn chờ làm” hoặc “📦 Đơn đã đóng gói”), "
    "hoặc dùng nút “🔍 Tra cứu đơn” nhé.\n"
    "Còn muốn tạo đơn mới, bác nhắn đủ: tên khách + số điện thoại + hàng + tiền.\n"
    "Ví dụ: <code>Chị Lan 0901234567, 2 băng Tuấn Vũ, 250k, giao Hà Nội</code>"
)
# One question at a time. Four tries in four minutes showed that a full example sentence
# is not what an elderly user needs — they need to be told the single thing still missing,
# remembering what they already said.
USER_ASK_PHONE = (
    "Bác đã ghi: <b>{known}</b> — em đã giữ lại ạ.\n"
    "Còn thiếu mỗi <b>SỐ ĐIỆN THOẠI CỦA KHÁCH</b>.\n"
    "Bác nhắn cho em số điện thoại thôi, ví dụ: <code>0901234567</code>\n"
    "Đơn của bác ⚠️ <b>CHƯA được lưu</b> cho tới khi có số điện thoại ạ."
)
USER_LOOKS_LIKE_LOOKUP = (
    "Có phải bác đang muốn tra cứu thông tin đơn hàng không:\n"
    "🔍 Nếu bác muốn TÌM đơn hàng cũ, bác bấm nút '🔍 Tra cứu đơn' ở dưới màn hình nhé.\n"
    "✍️ Nếu bác muốn TẠO đơn mới, bác nhắn đủ: tên khách + số điện thoại + hàng + tiền"
)
USER_RETRY_ACTION = (
    "Bác ơi, thao tác vừa rồi chưa xong. Bác bấm lại giúp em một lần nữa nhé!"
)
USER_ORDER_NOT_FIXED = (
    "Tin nhắn đặt hàng của bác chưa vào được máy. Lần này bác nhắn lại giúp em nhé!"
)
USER_RETRY_MUTATION = (
    "Bác ơi, câu sửa đơn vừa rồi chưa xử lý được. "
    "Bác nhắn lại giúp em một lần nữa nhé, em sẽ sửa đơn ngay ạ!"
)
# A hand-typed edit command ("Sửa đơn 902 ...") when the bot could not open the edit
# flow for any reason: tell the user plainly, no technical words.
USER_EDIT_HINT = (
    "Bác muốn SỬA ĐƠN phải không ạ?\n"
    "Bác bấm nút <b>✏️ Sửa đơn</b> ở dưới màn hình trước, rồi nhắn lại câu cần sửa nhé.\n"
    "Ví dụ: <code>sửa đơn 12 thành COD 200k</code>"
)


def _redact(text: str) -> str:
    import re

    text = re.sub(r"\b0\d{9}\b", "<phone>", text or "")
    return re.sub(r"bot\d+:[A-Za-z0-9_-]+", "<bot-token>", text)


def _write_entry(entry: dict) -> None:
    # Callers may pass ts=None (aggregated storms); fill it here so every line on disk
    # can be sorted and windowed.
    if not entry.get("ts"):
        entry["ts"] = datetime.now(VN_TZ).isoformat(timespec="seconds")
    try:
        INCIDENT_LOG.parent.mkdir(parents=True, exist_ok=True)
        with INCIDENT_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        logger.exception("Failed to write incident log")


def append_incident_entry(entry: dict) -> None:
    """Append an already-built entry (used by the error-storm tracker)."""
    _write_entry(entry)


def bump_open_incident(stage: str, repeats: int) -> None:
    """Keep the open `stage` incident's counter current without adding another line."""
    try:
        lines = INCIDENT_LOG.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return
    for idx in range(len(lines) - 1, -1, -1):
        try:
            entry = json.loads(lines[idx])
        except json.JSONDecodeError:
            continue
        if entry.get("stage") == stage and not entry.get("resolved"):
            entry["repeats"] = repeats
            lines[idx] = json.dumps(entry, ensure_ascii=False)
            INCIDENT_LOG.write_text("\n".join(lines) + "\n", encoding="utf-8")
            return


async def report_incident(
    bot,
    chat_id: int | None,
    stage: str,
    title: str,
    raw_text: str = "",
    exc: BaseException | None = None,
    admin_chat_id: int | None = None,
    user_chat_id: int | None = None,
) -> None:
    """Record a user-blocking failure and alert the Super Admin so it can be traced.

    ``chat_id`` is where the order came from; ``user_chat_id`` is the human who typed it
    (a staff member when orders are entered on the customer's behalf). Either one is
    enough to tell someone to re-enter the order after the fix.
    """
    entry = {
        "ts": datetime.now(VN_TZ).isoformat(timespec="seconds"),
        "stage": stage,
        "title": title,
        "chat_id": chat_id,
        "user_chat_id": user_chat_id,
        "raw_text": _redact(raw_text),
        "error": _redact(str(exc)) if exc else None,
        "traceback": _redact("".join(traceback.format_exception(exc))) if exc else None,
        "resolved": False,
    }
    _write_entry(entry)

    logger.error("INCIDENT: stage=%s chat=%s title=%s", stage, chat_id, title)

    if not bot or not admin_chat_id:
        return
    lines = [
        "🚨 <b>LỖI BÓC TÁCH ĐƠN</b>",
        f"<b>Bước:</b> <code>{_redact(stage)}</code>",
        f"<b>Lỗi:</b> {_redact(title)[:300]}",
    ]
    if chat_id:
        lines.append(f"<b>Chat ID:</b> <code>{chat_id}</code>")
    if raw_text:
        lines.append(f"<b>Tin nhắn khách:</b>\n<code>{_redact(raw_text)[:600]}</code>")
    if exc:
        lines.append(f"<b>Chi tiết:</b> <code>{_redact(str(exc))[:300]}</code>")
    lines.append("<i>Claude đang trace và sẽ sửa. Bác chờ thông báo đã sửa xong.</i>")
    try:
        await bot.send_message(
            chat_id=admin_chat_id, text="\n".join(lines), parse_mode="HTML"
        )
    except Exception:
        logger.exception("Failed to send incident alert to admin")


def incident_chat_id() -> int | None:
    """Most recent unresolved incident's chat id, used to message the affected user."""
    try:
        lines = INCIDENT_LOG.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return None
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if entry.get("resolved") or entry.get("notified"):
            continue
        # Prefer the person who typed the order; fall back to the source chat.
        target = entry.get("user_chat_id") or entry.get("chat_id")
        if target:
            return target
    return None


def mark_notified() -> None:
    """Flag the newest unresolved incident as notified so the user is only told once."""
    try:
        lines = INCIDENT_LOG.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return
    for idx in range(len(lines) - 1, -1, -1):
        try:
            entry = json.loads(lines[idx])
        except json.JSONDecodeError:
            continue
        if entry.get("resolved") or entry.get("notified"):
            continue
        entry["notified"] = True
        lines[idx] = json.dumps(entry, ensure_ascii=False)
        INCIDENT_LOG.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return
