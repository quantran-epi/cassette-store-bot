import json
import logging
import traceback
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
INCIDENT_LOG = Path(__file__).resolve().parents[2] / "logs" / "incidents.jsonl"


def _redact(text: str) -> str:
    import re

    text = re.sub(r"\b0\d{9}\b", "<phone>", text or "")
    return re.sub(r"bot\d+:[A-Za-z0-9_-]+", "<bot-token>", text)


async def report_incident(
    bot,
    chat_id: int | None,
    stage: str,
    title: str,
    raw_text: str = "",
    exc: BaseException | None = None,
    admin_chat_id: int | None = None,
) -> None:
    """Record a user-blocking failure and alert the Super Admin so it can be traced."""
    entry = {
        "ts": datetime.now(VN_TZ).isoformat(timespec="seconds"),
        "stage": stage,
        "title": title,
        "chat_id": chat_id,
        "raw_text": _redact(raw_text),
        "error": _redact(str(exc)) if exc else None,
        "traceback": _redact("".join(traceback.format_exception(exc))) if exc else None,
        "resolved": False,
    }
    try:
        INCIDENT_LOG.parent.mkdir(parents=True, exist_ok=True)
        with INCIDENT_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        logger.exception("Failed to write incident log")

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
        if not entry.get("resolved") and entry.get("chat_id"):
            return entry["chat_id"]
    return None
