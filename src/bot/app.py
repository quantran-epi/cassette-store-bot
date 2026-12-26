import asyncio
import html
import logging
import time
import zoneinfo
from dataclasses import dataclass
from datetime import datetime
from datetime import time as dt_time

import aiosqlite
from openai import AsyncOpenAI
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    TypeHandler,
    filters,
)

from src.bot.handlers.admin import admin_command, handle_admin_callback
from src.bot.handlers.backup import (
    backup_command,
    handle_backup_document,
    handle_restore_callback,
)
from src.bot.handlers.base import (
    handle_tutorial_callback,
    help_command,
    ping_command,
    start_command,
)
from src.bot.handlers.bulk_status import handle_bulk_callback
from src.bot.handlers.callbacks import (
    ORDER_CALLBACK_PREFIX,
    handle_mutation_callback,
    handle_order_callback,
)
from src.bot.handlers.ingest import handle_photo_order, handle_text_order
from src.bot.handlers.logs import handle_logs_callback, logs_command
from src.bot.handlers.order_actions import (
    handle_order_action_callback,
    handle_order_status_callback,
)
from src.bot.handlers.orders import handle_menu_reply, handle_order_nav_callback
from src.bot.handlers.search import handle_customer_callback, handle_search_callback
from src.bot.handlers.vnp_import import (
    handle_vnp_callback,
    handle_vnp_statement,
)
from src.bot.keyboards import DIVIDER
from src.bot.logging_handler import RingBufferLogHandler
from src.bot.security import UserRole, whitelist_gate
from src.config import Settings
from src.db.admin import list_admin_users, sync_root_super_admin
from src.db.settings import get_maintenance_mode, get_setting

VN_TZ = zoneinfo.ZoneInfo("Asia/Ho_Chi_Minh")
JOB_BACKUP_NAME = "daily_database_backup"
JOB_REMINDER_NAME = "check_due_reminders"
JOB_PACKED_ORDERS_NAME = "check_packed_orders"
JOB_INACTIVITY_NAME = "check_super_admin_inactivity"
HEARTBEAT_PATH = "/tmp/bot_heartbeat"
JOB_HEARTBEAT_NAME = "bot_liveness_heartbeat"


async def heartbeat_job_callback(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Periodic job updating heartbeat timestamp file for container healthcheck."""
    try:
        now_ts = str(time.time())
        with open(HEARTBEAT_PATH, "w", encoding="utf-8") as f:
            f.write(now_ts)
    except Exception as e:
        logging.getLogger(__name__).warning("Failed to update heartbeat file: %s", e)


def schedule_heartbeat_job(app: Application) -> None:
    """Schedule repeating heartbeat file touch every 30s."""
    if not app.job_queue:
        return
    for job in app.job_queue.get_jobs_by_name(JOB_HEARTBEAT_NAME):
        job.schedule_removal()
    app.job_queue.run_repeating(
        heartbeat_job_callback,
        interval=30,
        first=1,
        name=JOB_HEARTBEAT_NAME,
    )


async def post_shutdown_cleanup(app: Application) -> None:
    """Execute clean WAL checkpoint and close database resources on SIGTERM/SIGINT."""
    logger = logging.getLogger(__name__)
    logger.info("Initiating graceful shutdown sequence...")
    settings = app.bot_data.get("settings")
    db_path = getattr(settings, "sqlite_db_path", "cassette_store.db")

    start_t = time.perf_counter()
    try:
        async with aiosqlite.connect(db_path) as db:
            cursor = await db.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            res = await cursor.fetchall()
            dur = (time.perf_counter() - start_t) * 1000
            logger.info("SQLite WAL checkpoint TRUNCATE completed in %.2fms: %s", dur, res)
    except Exception as e:
        logger.error("Error during WAL checkpoint in post_shutdown: %s", e)
    finally:
        logger.info("Graceful shutdown finished cleanly.")


HEARTBEAT_PATH = "/tmp/bot_heartbeat"
JOB_HEARTBEAT_NAME = "bot_liveness_heartbeat"
JOB_LLM_HEALTH_NAME = "llm_model_healthcheck"
# Probing costs a real gateway call (~2.8k tokens). Every 10 minutes was ~400k
# tokens/day.
LLM_HEALTHCHECK_INTERVAL_SECONDS = 1800
# Skip a probe when a real order already proved the model alive recently.
LLM_HEALTHCHECK_SKIP_SECONDS = 1500
# Only probe while the bot had real LLM activity recently: a quiet shop costs
# 0 gateway tokens. After this window with no answered order, probes stop.
LLM_HEALTHCHECK_IDLE_WINDOW_SECONDS = 7200
JOB_STORM_WATCH_NAME = "error_storm_watch"


async def error_storm_watch_callback(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Close open storms once the failures stop, so recovery is recorded too."""
    from src.services.error_storm import LOGIC_STORM, TRANSIENT_STORM
    from src.services.incident import append_incident_entry

    for storm in (TRANSIENT_STORM, LOGIC_STORM):
        entry = storm.poll()
        if entry:
            append_incident_entry(entry)


def schedule_error_storm_watch(app: Application) -> None:
    """Check every 30s whether an open storm has gone quiet."""
    jq = getattr(app, "job_queue", None)
    if not jq:
        return
    for job in jq.get_jobs_by_name(JOB_STORM_WATCH_NAME):
        job.schedule_removal()
    jq.run_repeating(
        error_storm_watch_callback,
        interval=30,
        first=10,
        name=JOB_STORM_WATCH_NAME,
    )


async def llm_health_job_callback(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Probe the active model; fail over and alert admins when it stops answering.

    Alerts only on state changes (healthy -> down, down -> healthy) so a total gateway
    outage does not send one message every 10 minutes. Mirrors the whole-chain probe.
    """
    bot_data = context.bot_data
    client = bot_data.get("openai_client")
    current = bot_data.get("active_model_id")
    if not client or not current:
        return

    from src.services.llm_probe import failover_active_model, probe_model_reachability

    logger = logging.getLogger(__name__)
    was_down = bot_data.get("llm_health_down", False)

    # No real LLM activity in the idle window -> stay silent, 0 tokens.
    last_ok = bot_data.get("last_llm_ok_at", 0.0)
    idle = time.time() - last_ok
    if idle > LLM_HEALTHCHECK_IDLE_WINDOW_SECONDS:
        logger.info(
            "LLM_HEALTHCHECK_SKIPPED_IDLE: no LLM activity for %ds, model %s not probed",
            int(idle),
            current,
        )
        return

    # Cheap gate: the model answered a real order recently, so probing it again
    # only pays gateway tokens for an answer we already know. A down state still
    # probes, otherwise recovery would never be noticed.
    if not was_down and idle < LLM_HEALTHCHECK_SKIP_SECONDS:
        logger.info(
            "LLM_HEALTHCHECK_SKIPPED: model %s answered %ds ago", current, int(idle)
        )
        return

    ok, detail = await probe_model_reachability(client, current, timeout=8.0)
    if ok:
        if was_down:
            bot_data["llm_health_down"] = False
            logger.warning("LLM_HEALTH_RECOVERED: model %s answering again", current)
            await _alert_admin(
                context,
                "✅ <b>MODEL LLM ĐÃ HOẠT ĐỘNG LẠI</b>\n"
                f"Model: <code>{current}</code>\n"
                "<i>Bot đã bóc tách đơn bình thường trở lại.</i>",
            )
        return

    logger.error(
        "LLM_MODEL_UNAVAILABLE: active model %s failed healthcheck: %s", current, detail
    )
    new_model = await failover_active_model(bot_data)

    if new_model:
        bot_data["llm_health_down"] = False
        await _alert_admin(
            context,
            "⚠️ <b>MODEL LLM BỊ LỖI — ĐÃ TỰ CHUYỂN</b>\n"
            f"Model cũ: <code>{current}</code>\n"
            f"Model mới: <code>{new_model}</code>\n"
            "<i>Bot đã tự chuyển sang model hoạt động để bóc tách đơn không bị gián đoạn.</i>",
        )
        return

    # Total outage: alert once on transition, then stay quiet until recovery.
    if was_down:
        return
    bot_data["llm_health_down"] = True
    await _alert_admin(
        context,
        "🚨 <b>TOÀN BỘ MODEL LLM KHÔNG HOẠT ĐỘNG</b>\n"
        f"Model đang chọn: <code>{current}</code>\n"
        f"Lỗi: {detail[:200]}\n"
        "<i>Bác cần kiểm tra lại 9router / API key ngay!</i>",
    )


async def _alert_admin(context: ContextTypes.DEFAULT_TYPE, text: str) -> None:
    """Send an admin alert, swallowing Telegram errors so jobs never crash."""
    settings = context.bot_data.get("settings")
    admin_id = getattr(settings, "telegram_super_admin_id", None)
    if not admin_id:
        return
    try:
        await context.bot.send_message(chat_id=admin_id, text=text, parse_mode="HTML")
    except Exception:
        logging.getLogger(__name__).exception("Failed to alert admin about LLM health")


def _is_transient_error(exc: BaseException | None) -> bool:
    """True for network blips that fix themselves — not a user-blocking failure.

    PTB wraps httpx transport failures in telegram.error.NetworkError (TimedOut is a
    subclass); RetryAfter is Telegram rate limiting. Filing an incident for these would
    page the owner on every dropped connection.

    BadRequest is a *subclass* of NetworkError in PTB, so it must be excluded first:
    a 400 is our bug (editing a photo message as text, HTML that will not parse), not a
    blip, and classifying it as transient hid those failures behind a warning line.
    """
    from telegram.error import BadRequest, NetworkError, RetryAfter

    if isinstance(exc, BadRequest):
        return False
    if isinstance(exc, (NetworkError, RetryAfter)):
        return True
    try:
        import httpx
    except ImportError:  # pragma: no cover - httpx ships with the bot deps
        return False
    return isinstance(exc, httpx.TransportError)


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Last-resort handler: fold repeated failures into one incident.

    A network blip is noise, but a lasting outage must be visible. Transients only
    open an incident once they cross the storm threshold (see src/services/error_storm.py);
    logic errors open one immediately and bump its `repeats` counter instead of appending
    another line.
    """
    from src.services.error_storm import LOGIC_STORM, TRANSIENT_STORM
    from src.services.incident import (
        USER_RETRY_ACTION,
        append_incident_entry,
        bump_open_incident,
    )

    exc = context.error
    logger = logging.getLogger(__name__)

    # Tapping a button on an old message makes Telegram reject answerCallbackQuery
    # because the query id expired. Nothing to fix and nothing to page: the action
    # itself already ran or was already stale. Log it and stay out of the incident log.
    if type(exc).__name__ == "BadRequest" and (
        "Query is too old" in str(exc) or "query id is invalid" in str(exc)
    ):
        logger.warning("Ignoring expired callback query: %s", exc)
        return

    logger.error("Unhandled exception in update handler", exc_info=exc)

    settings = context.bot_data.get("settings")
    admin_id = getattr(settings, "telegram_super_admin_id", None)
    kind = f"{type(exc).__name__}: {str(exc)[:120]}"

    if _is_transient_error(exc):
        logger.warning("Transient network error, not filing an incident: %s", exc)
        entry = TRANSIENT_STORM.note(kind)
        if entry:
            append_incident_entry(entry)
        elif TRANSIENT_STORM.open:
            bump_open_incident(TRANSIENT_STORM.stage, TRANSIENT_STORM.count)
        return

    chat_id = None
    user_chat_id = None
    raw_text = ""
    if isinstance(update, Update):
        effective_chat = update.effective_chat
        chat_id = effective_chat.id if effective_chat else None
        effective_user = update.effective_user
        user_chat_id = (
            effective_user.id if effective_user and isinstance(effective_user.id, int) else None
        )
        if update.message and update.message.text:
            raw_text = update.message.text
        elif update.callback_query and update.callback_query.data:
            raw_text = update.callback_query.data

    entry = LOGIC_STORM.note(kind)
    if entry:
        entry.update(chat_id=chat_id, user_chat_id=user_chat_id, raw_text=raw_text)
        append_incident_entry(entry)
    elif LOGIC_STORM.open:
        bump_open_incident(LOGIC_STORM.stage, LOGIC_STORM.count)

    # Only the first failure of a storm pages the owner in full.
    if entry and admin_id and context.bot:
        try:
            await context.bot.send_message(
                chat_id=admin_id,
                text=(
                    "🚨 <b>LỖI LẶP LẠI TRONG BOT</b>\n"
                    f"<b>Loại:</b> <code>{html.escape(kind)}</code>\n"
                    f"<i>Em đang trace. Các lần lỗi tiếp theo được gộp vào dòng này.</i>"
                ),
                parse_mode="HTML",
            )
        except Exception:
            logger.debug("Could not alert admin about the error storm")

    # The user's action died silently. Say so in plain words so they can try again.
    if isinstance(update, Update) and (update.message or update.callback_query):
        try:
            if update.message:
                await update.message.reply_text(USER_RETRY_ACTION)
            else:
                await update.callback_query.answer(USER_RETRY_ACTION, show_alert=True)
        except Exception:
            logging.getLogger(__name__).debug("Could not tell the user about the failure")


def schedule_llm_health_job(app: Application) -> None:
    """Run a model healthcheck every 30 minutes and self-heal on failure."""
    jq = getattr(app, "job_queue", None)
    if not jq:
        return
    for job in jq.get_jobs_by_name(JOB_LLM_HEALTH_NAME):
        job.schedule_removal()
    jq.run_repeating(
        llm_health_job_callback,
        interval=LLM_HEALTHCHECK_INTERVAL_SECONDS,
        first=60,
        name=JOB_LLM_HEALTH_NAME,
    )


async def daily_backup_job_callback(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Scheduled background job: execute hot backup and upload to Super Admin."""
    settings = context.bot_data.get("settings")
    if not settings:
        return
    super_admin_id = getattr(settings, "telegram_super_admin_id", None)
    if not super_admin_id:
        return

    try:
        from src.bot.handlers.admin import _get_active_db_context
        from src.services.backup import execute_backup, send_backup_document

        async with _get_active_db_context(context) as db:
            if not db:
                return
            stats = await execute_backup(db)

        if stats["is_oversized"]:
            await context.bot.send_message(
                chat_id=super_admin_id,
                text=(
                    f"⚠️ <b>[Sao lưu tự động] File nén >= 48MB</b>\n"
                    f"Dung lượng: <code>{stats['gz_size'] / (1024 * 1024):.2f} MB</code> (Giới hạn Telegram: 50MB)\n"
                    f"Đường dẫn server: <code>{stats['gz_path']}</code>"
                ),
                parse_mode="HTML",
            )
            return

        reduction = (1 - (stats["gz_size"] / max(stats["raw_size"], 1))) * 100
        caption = (
            f"💾 <b>BẢN SAO LƯU ĐỊNH KỲ TỰ ĐỘNG</b>\n"
            f"{DIVIDER}\n"
            f"⏱️ <b>Thời gian:</b> {stats['timestamp_str']} (UTC+7)\n"
            f"📦 <b>Dung lượng:</b> {stats['raw_size'] / (1024 * 1024):.2f} MB ➔ {stats['gz_size'] / (1024 * 1024):.2f} MB (Giảm {reduction:.1f}%)\n"
            f"📊 <b>Dữ liệu:</b> {stats['order_count']} đơn hàng | {stats['customer_count']} khách hàng\n"
            f"{DIVIDER}"
        )

        sent = await send_backup_document(
            bot=context.bot,
            chat_id=super_admin_id,
            file_path=stats["gz_path"],
            caption=caption,
        )
        if not sent:
            await context.bot.send_message(
                chat_id=super_admin_id,
                text=(
                    f"❌ <b>[Sao lưu tự động] Gửi file thất bại sau 3 lần thử</b>\n"
                    f"Bản sao lưu đã được giữ lại trên máy chủ: <code>{stats['gz_path']}</code>"
                ),
                parse_mode="HTML",
            )
    except Exception as e:
        logging.getLogger(__name__).exception("Scheduled backup failed: %s", e)
        try:
            await context.bot.send_message(
                chat_id=super_admin_id,
                text=f"❌ <b>[Sao lưu tự động] Gặp lỗi nghiêm trọng:</b> {e}",
                parse_mode="HTML",
            )
        except Exception:
            pass


def schedule_daily_backup(app: Application, time_str: str = "02:00") -> None:
    """Schedule or replace daily backup in JobQueue at target HH:MM UTC+7."""
    jq = getattr(app, "job_queue", None)
    if not jq:
        return
    for job in jq.get_jobs_by_name(JOB_BACKUP_NAME):
        job.schedule_removal()

    h, m = map(int, time_str.split(":"))
    target_time = dt_time(h, m, tzinfo=VN_TZ)
    jq.run_daily(
        daily_backup_job_callback,
        time=target_time,
        name=JOB_BACKUP_NAME,
    )


async def reminder_checker_job_callback(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Scan and broadcast due reminders periodically."""
    db = context.bot_data.get("db")
    settings = context.bot_data.get("settings")
    whitelist_ids = context.bot_data.get("whitelist_user_ids", set())
    if not db and not settings:
        return

    from src.db.reminders import get_due_reminders, mark_reminder_sent
    from src.services.notifications import (
        broadcast_to_whitelist,
        build_order_view_button,
        format_reminder_broadcast,
    )

    async def _process(conn: aiosqlite.Connection) -> None:
        due = await get_due_reminders(conn)
        for r in due:
            rid = r["reminder_id"]
            oid = r.get("order_id")
            msg = format_reminder_broadcast(r)
            view_btn = build_order_view_button(oid) if oid else None
            await broadcast_to_whitelist(context.bot, whitelist_ids, msg, reply_markup=view_btn)
            await mark_reminder_sent(conn, rid)

    if db is not None:
        try:
            await _process(db)
        except Exception:
            logging.getLogger(__name__).exception("Error in reminder checker job")
    else:
        from src.db.connection import get_db_connection

        try:
            async with get_db_connection(settings.sqlite_db_path) as conn:
                await _process(conn)
        except Exception:
            logging.getLogger(__name__).exception("Error in reminder checker job")


def schedule_reminder_checker(app: Application) -> None:
    """Schedule repeating reminder checker in JobQueue every 30 seconds."""
    jq = getattr(app, "job_queue", None)
    if not jq:
        return
    for job in jq.get_jobs_by_name(JOB_REMINDER_NAME):
        job.schedule_removal()
    jq.run_repeating(
        reminder_checker_job_callback,
        interval=30,
        first=5,
        name=JOB_REMINDER_NAME,
    )


async def packed_orders_job_callback(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Remind the current Super Admin outside Vietnamese sleeping hours."""
    settings = context.bot_data.get("settings")
    if not settings or not settings.telegram_super_admin_id:
        return

    now = datetime.now(VN_TZ).time()
    if now >= dt_time(22) or now < dt_time(7) or dt_time(12, 45) <= now < dt_time(13, 30):
        return

    from src.bot.handlers.admin import _get_active_db_context
    from src.db.orders import count_orders_by_status
    from src.models.order import OrderStatus

    try:
        async with _get_active_db_context(context) as db:
            count = await count_orders_by_status(db, OrderStatus.DA_DONG_GOI)
        if not count:
            return
        await context.bot.send_message(
            chat_id=settings.telegram_super_admin_id,
            text=(
                "⏰ <b>NHẮC TẠO ĐƠN VẬN CHUYỂN</b>\n"
                f"Còn <b>{count} đơn đã đóng gói</b> đang chờ tạo đơn vận chuyển.\n"
                "Bác tạo đơn vận chuyển cho các đơn này nhé!"
            ),
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "📦 Xem đơn đã đóng gói", callback_data="ord_ls:DA_DONG_GOI:1"
                        )
                    ]
                ]
            ),
        )
    except Exception:
        logging.getLogger(__name__).exception("Packed orders reminder failed")


def schedule_packed_orders_checker(app: Application) -> None:
    """Check packed orders every hour, starting one hour after startup."""
    jq = getattr(app, "job_queue", None)
    if not jq:
        return
    for job in jq.get_jobs_by_name(JOB_PACKED_ORDERS_NAME):
        job.schedule_removal()
    jq.run_repeating(
        packed_orders_job_callback,
        interval=3600,
        first=3600,
        name=JOB_PACKED_ORDERS_NAME,
    )


async def inactivity_checker_job_callback(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Periodic job: check if Super Admin has been inactive for > 30 days and transfer."""
    settings = context.bot_data.get("settings")
    if not settings:
        return
    db = context.bot_data.get("db")
    target_id = getattr(settings, "fallback_super_admin_id", 1397365484)
    days = getattr(settings, "super_admin_inactivity_days", 30)

    async def _run(conn: aiosqlite.Connection) -> None:
        from src.db.admin import check_and_transfer_inactive_super_admin

        await check_and_transfer_inactive_super_admin(
            db=conn,
            bot=context.bot,
            settings=settings,
            target_id=target_id,
            inactivity_days=days,
            bot_data=context.bot_data,
        )

    if db is not None:
        try:
            await _run(db)
        except Exception:
            logging.getLogger(__name__).exception("Inactivity checker job failed")
    else:
        from src.db.connection import get_db_connection

        try:
            async with get_db_connection(settings.sqlite_db_path) as conn:
                await _run(conn)
        except Exception:
            logging.getLogger(__name__).exception("Inactivity checker job failed")


def schedule_inactivity_checker(app: Application) -> None:
    """Schedule repeating super admin inactivity checker every hour."""
    jq = getattr(app, "job_queue", None)
    if not jq:
        return
    for job in jq.get_jobs_by_name(JOB_INACTIVITY_NAME):
        job.schedule_removal()
    jq.run_repeating(
        inactivity_checker_job_callback,
        interval=3600,
        first=60,
        name=JOB_INACTIVITY_NAME,
    )


@dataclass
class AppContext:
    """Central container for application dependencies."""

    settings: Settings
    openai_client: AsyncOpenAI
    db: aiosqlite.Connection | None = None


async def _do_sync(app: Application, db: aiosqlite.Connection, settings: Settings) -> None:
    """Execute startup synchronization between settings, SQLite, and in-memory caches."""
    active_sa = await get_setting(db, "active_super_admin_id")
    if active_sa and active_sa.isdigit():
        settings.telegram_super_admin_id = int(active_sa)

    await sync_root_super_admin(
        db, settings.telegram_super_admin_id, settings.telegram_whitelist_user_ids
    )

    target_id_val = getattr(settings, "fallback_super_admin_id", 1397365484)
    try:
        target_id = int(target_id_val)
    except (ValueError, TypeError):
        target_id = 1397365484

    days_val = getattr(settings, "super_admin_inactivity_days", 30)
    try:
        days = int(days_val)
    except (ValueError, TypeError):
        days = 30
    from src.db.admin import check_and_transfer_inactive_super_admin

    await check_and_transfer_inactive_super_admin(
        db=db,
        bot=app.bot,
        settings=settings,
        target_id=target_id,
        inactivity_days=days,
        bot_data=app.bot_data,
    )

    admin_users = await list_admin_users(db)
    for user in admin_users:
        uid = user["telegram_id"]
        role = user.get("role", "STAFF")
        app.bot_data["admin_roles"][uid] = UserRole(role)
        app.bot_data["whitelist_user_ids"].add(uid)

    active_model = await get_setting(db, "active_model_id")
    if active_model:
        app.bot_data["active_model_id"] = active_model

    from src.db.settings import get_json_setting

    app.bot_data["available_models"] = (
        await get_json_setting(db, "available_models", default=[]) or []
    )

    maint_mode = await get_maintenance_mode(db)
    app.bot_data["maintenance_mode"] = maint_mode

    backup_time = await get_setting(db, "backup_schedule_time", default="02:00")
    schedule_daily_backup(app, backup_time or "02:00")
    schedule_reminder_checker(app)
    schedule_packed_orders_checker(app)
    schedule_inactivity_checker(app)
    schedule_heartbeat_job(app)
    schedule_llm_health_job(app)
    schedule_error_storm_watch(app)


async def startup_sync(app: Application) -> None:
    """Synchronize root Super Admin and whitelist into SQLite and bot_data caches."""
    db = app.bot_data.get("db")
    settings = app.bot_data.get("settings")
    if not settings:
        return

    if db is not None:
        await _do_sync(app, db, settings)
    else:
        from src.db.connection import get_db_connection

        try:
            async with get_db_connection(settings.sqlite_db_path) as conn:
                await _do_sync(app, conn, settings)
        except Exception:
            logging.getLogger(__name__).exception("Startup synchronization failed")


def guard_llm_clock(client) -> None:
    """Make every LLM call carry the current Vietnam wall-clock time.

    Chat messages such as "mai giao" / "chiều nay" are meaningless to a model that
    does not know today's date, and a call site added later would silently miss the
    time again. Wrapping both SDK paths here covers every caller, current and future.
    """
    completions = client.chat.completions
    completions.create = _with_clock(completions.create)
    parse = client.beta.chat.completions.parse
    client.beta.chat.completions.parse = _with_clock(parse)


def _with_clock(call):
    async def wrapped(*args, **kwargs):
        messages = kwargs.get("messages")
        if isinstance(messages, list):
            # Fresh copy: the caller may reuse its list.
            messages = list(messages)
            line = f"Thời điểm hiện tại: {_vn_clock_now()}"
            index = next(
                (i for i, m in enumerate(messages) if m.get("role") == "system"), None
            )
            if index is None:
                messages.append({"role": "system", "content": line})
            else:
                messages[index] = {
                    **messages[index],
                    "content": f"{messages[index].get('content') or ''}\n\n{line}",
                }
            kwargs["messages"] = messages
        return await call(*args, **kwargs)

    return wrapped


def _vn_clock_now() -> str:
    """Exact Vietnam wall-clock line for the prompt, e.g. 2026-12-14 21:55 (Thứ 2)."""
    now = datetime.now(VN_TZ)
    weekday = "Chủ Nhật" if now.weekday() == 6 else f"Thứ {now.weekday() + 2}"
    return f"{now.strftime('%Y-%m-%d %H:%M')} ({weekday}) giờ Việt Nam (UTC+7)"


def build_application(settings: Settings, db: aiosqlite.Connection | None = None) -> Application:
    """Build and configure the Telegram Bot Application."""
    app = (
        ApplicationBuilder()
        .token(settings.telegram_bot_token.get_secret_value())
        .post_init(startup_sync)
        .post_shutdown(post_shutdown_cleanup)
        .build()
    )

    api_key_str = settings.nine_router_api_key.get_secret_value() or "dummy_key_for_init"
    openai_client = AsyncOpenAI(
        base_url=settings.nine_router_base_url,
        api_key=api_key_str,
        # extractor/mutation services implement their own Tier 1 -> Tier 2 ->
        # regex fallback chain. SDK-level retries would multiply worst-case
        # latency by 3 and delay the user-facing fallback unnecessarily.
        max_retries=0,
    )
    guard_llm_clock(openai_client)
    app_context = AppContext(
        settings=settings,
        openai_client=openai_client,
        db=db,
    )

    # Initialize in-memory ring buffer log handler on root logger
    log_handler = RingBufferLogHandler(capacity=100)
    logging.getLogger().addHandler(log_handler)

    # Store settings, caches, and app_context in bot_data
    app.bot_data["settings"] = settings
    app.bot_data["whitelist_user_ids"] = set(settings.telegram_whitelist_user_ids)
    app.bot_data["admin_roles"] = {}
    app.bot_data["maintenance_mode"] = False
    app.bot_data["active_model_id"] = settings.nine_router_model_id
    app.bot_data["start_time"] = time.time()
    app.bot_data["log_handler"] = log_handler
    app.bot_data["app_context"] = app_context
    app.bot_data["db"] = db
    app.bot_data["openai_client"] = openai_client

    # Synchronize if loop is already running or db is provided
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop and loop.is_running():
        loop.create_task(startup_sync(app))
    elif db is not None:
        try:
            asyncio.run(startup_sync(app))
        except RuntimeError:
            pass

    # Register security gate at group -1 (runs before any application handler)
    app.add_handler(TypeHandler(Update, whitelist_gate), group=-1)

    # Register base command handlers at group 0
    app.add_handler(CommandHandler("start", start_command), group=0)
    app.add_handler(CommandHandler("ping", ping_command), group=0)
    app.add_handler(CommandHandler("help", help_command), group=0)

    # Register admin commands at group 0
    app.add_handler(CommandHandler("admin", admin_command), group=0)
    app.add_handler(CommandHandler("logs", logs_command), group=0)
    app.add_handler(CommandHandler("backup", backup_command), group=0)
    from src.bot.handlers.feedback import feedback_command

    app.add_handler(CommandHandler("gopy", feedback_command), group=0)

    # Register main menu Reply Keyboard handler (MUST be registered before LLM text ingestion)
    app.add_handler(
        MessageHandler(
            filters.Regex(
                r"^(⏳ Đơn chờ làm|📦 Đơn đã đóng gói|📋 Xem theo ngày|✏️ Sửa đơn|🔍 Tra cứu đơn|🔄 Đổi trạng thái|❓ Trợ giúp|✅ Nhận tất cả|❌ Huỷ bỏ báo cáo)$"
            ),
            handle_menu_reply,
        ),
        group=0,
    )

    # Register admin callback query handlers at group 0 (specific patterns first)
    from src.bot.handlers.feedback import handle_feedback_callback

    app.add_handler(
        CallbackQueryHandler(handle_feedback_callback, pattern=r"^fb:"),
        group=0,
    )
    app.add_handler(
        CallbackQueryHandler(
            handle_logs_callback,
            pattern=r"^adm:log:",
        ),
        group=0,
    )
    app.add_handler(
        CallbackQueryHandler(
            handle_restore_callback,
            pattern=r"^adm:rst:",
        ),
        group=0,
    )
    app.add_handler(
        CallbackQueryHandler(
            handle_admin_callback,
            pattern=r"^adm:",
        ),
        group=0,
    )

    # Register tutorial navigation callbacks at group 0
    app.add_handler(
        CallbackQueryHandler(handle_tutorial_callback, pattern=r"^help:"),
        group=0,
    )

    # Register bulk status callbacks at group 0
    app.add_handler(
        CallbackQueryHandler(
            handle_bulk_callback,
            pattern=r"^bs:",
        ),
        group=0,
    )

    # Register search callbacks at group 0
    app.add_handler(
        CallbackQueryHandler(
            handle_search_callback,
            pattern=r"^sch_",
        ),
        group=0,
    )
    app.add_handler(
        CallbackQueryHandler(
            handle_customer_callback,
            pattern=r"^cus_",
        ),
        group=0,
    )

    # Register navigation and order callbacks at group 0
    app.add_handler(
        CallbackQueryHandler(
            handle_order_action_callback,
            pattern=r"^ord_act:(track|add_photo|view_photo|remind|remind_del|cancel|ship_helper|del_prompt|del_confirm|edit_menu|edit_fld|more|less)(:\d+)?(:[a-z_]+)?$",
        ),
        group=0,
    )
    app.add_handler(
        CallbackQueryHandler(
            handle_order_status_callback,
            pattern=r"^(ord_st(_menu|_cf)?:|ord_v_cur:)",
        ),
        group=0,
    )
    app.add_handler(
        CallbackQueryHandler(
            handle_order_nav_callback,
            pattern=r"^(ord_(dt|pg|v|bk|ls|vls):|ord_noop$|ord_act:(pick_date|new)$)",
        ),
        group=0,
    )
    app.add_handler(
        CallbackQueryHandler(handle_mutation_callback, pattern=r"^ord_mut_"),
        group=0,
    )
    app.add_handler(
        CallbackQueryHandler(handle_order_callback, pattern=ORDER_CALLBACK_PREFIX),
        group=0,
    )
    app.add_handler(
        MessageHandler(filters.PHOTO, handle_photo_order),
        group=0,
    )
    # Backup restore uploads must be matched before the generic TEXT handler;
    # VNPost statements are handled first so they never reach backup/order ingestion.
    app.add_handler(
        MessageHandler(
            filters.Document.FileExtension("xls") | filters.Document.FileExtension("xlsx"),
            handle_vnp_statement,
        ),
        group=0,
    )
    app.add_handler(
        MessageHandler(filters.Document.ALL, handle_backup_document),
        group=0,
    )
    app.add_handler(
        CallbackQueryHandler(handle_vnp_callback, pattern=r"^vnp:"),
        group=0,
    )
    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text_order),
        group=0,
    )
    app.add_error_handler(error_handler)

    return app
