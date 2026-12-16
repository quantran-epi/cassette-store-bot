"""Feature: user feedback/bug reports via "Này AI, ..." messages."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telegram.error import BadRequest

from src.bot.handlers import feedback as fb_mod
from src.bot.handlers.feedback import (
    extract_feedback_text,
    handle_feedback_callback,
    handle_feedback_text,
    handle_feedback_text_input,
)
from src.bot.security import UserRole
from src.db.feedbacks import create_feedback, get_feedback, list_feedbacks, update_feedback


class _SB:
    """Minimal context: bot_data dict + real user_data + bot mock."""

    def __init__(self, db, super_admin_id=999):
        settings = MagicMock()
        settings.telegram_super_admin_id = super_admin_id
        self.bot_data = {"db": db, "settings": settings, "admin_roles": {}}
        self.user_data = {}
        self.bot = MagicMock()
        self.bot.send_message = AsyncMock()
        self.application = MagicMock()
        self.application.bot_data = self.bot_data


def _msg_update(user_id, chat_id, text, name="Bác Hà"):
    update = MagicMock()
    user = MagicMock()
    user.id = user_id
    user.full_name = name
    update.effective_user = user
    msg = MagicMock()
    msg.text = text
    msg.chat_id = chat_id
    msg.reply_text = AsyncMock()
    update.message = msg
    update.effective_message = msg
    update.callback_query = None
    return update


def _cb_update(user_id, data):
    update = MagicMock()
    user = MagicMock()
    user.id = user_id
    user.full_name = "Admin"
    update.effective_user = user
    query = MagicMock()
    query.data = data
    query.from_user = user
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    query.edit_message_caption = AsyncMock()
    query.message = None
    update.callback_query = query
    update.effective_message = None
    update.message = None
    return update


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Này AI, nút xem chi tiết bị lag", "nút xem chi tiết bị lag"),
        ("này ai nút xem chi tiết bị lag", "nút xem chi tiết bị lag"),
        ("NAY AI: bị lỗi tạo đơn", "bị lỗi tạo đơn"),
        ("Nay AI... nút bấm chậm quá", "nút bấm chậm quá"),
        ("Này AI,", ""),
        ("Này AI", ""),
    ],
)
def test_extract_feedback_trigger_case_and_diacritics_insensitive(text, expected):
    assert extract_feedback_text(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Tạo đơn cho bác Ba 2 băng",
        "Này em ơi tạo đơn giúp bác",
        "Cần AI hỗ trợ không",
        "",
    ],
)
def test_normal_order_text_is_not_feedback(text):
    assert extract_feedback_text(text) is None


@pytest.mark.asyncio
async def test_feedback_is_saved_acknowledged_and_sent_to_admins(test_db):
    ctx = _SB(test_db)
    upd = _msg_update(8798829578, 8798829578, "Này AI, nút Xem chi tiết bị lag")
    with patch(
        "src.bot.handlers.feedback._admin_chat_ids", new=AsyncMock(return_value=[999, 888])
    ):
        await handle_feedback_text(upd, ctx, "nút Xem chi tiết bị lag")

    rows = await list_feedbacks(test_db)
    assert len(rows) == 1
    assert rows[0]["text"] == "nút Xem chi tiết bị lag"
    assert rows[0]["chat_id"] == 8798829578
    assert rows[0]["user_id"] == 8798829578
    assert rows[0]["sender_name"] == "Bác Hà"
    assert rows[0]["status"] == "new"

    ack = upd.message.reply_text.await_args[0][0]
    assert "Dạ em đã nhận góp ý của bác ạ" in ack
    assert "sẽ sửa" not in ack.lower()

    sent = ctx.bot.send_message.await_args_list
    assert [c.kwargs["chat_id"] for c in sent] == [999, 888]
    card = sent[0].kwargs["text"]
    assert "GÓP Ý #1" in card
    assert "nút Xem chi tiết bị lag" in card
    assert "8798829578" in card
    assert "Bác Hà" in card
    cb = [b.callback_data for row in sent[0].kwargs["reply_markup"].inline_keyboard for b in row]
    assert "fb:ok:1" in cb and "fb:no:1" in cb


@pytest.mark.asyncio
async def test_feedback_with_html_is_escaped_in_admin_card(test_db):
    ctx = _SB(test_db)
    upd = _msg_update(1, 1, "Này AI, <b>hỏng</b> & <script>")
    with patch("src.bot.handlers.feedback._admin_chat_ids", new=AsyncMock(return_value=[999])):
        await handle_feedback_text(upd, ctx, "<b>hỏng</b> & <script>")
    card = ctx.bot.send_message.await_args.kwargs["text"]
    assert "&lt;b&gt;hỏng&lt;/b&gt; &amp; &lt;script&gt;" in card


@pytest.mark.asyncio
async def test_empty_feedback_asks_for_content_and_saves_nothing(test_db):
    ctx = _SB(test_db)
    upd = _msg_update(1, 1, "Này AI,")
    await handle_feedback_text(upd, ctx, "")
    assert await list_feedbacks(test_db) == []
    assert "ghi rõ giúp em" in upd.message.reply_text.await_args[0][0]


@pytest.mark.asyncio
async def test_non_admin_cannot_approve_feedback(test_db):
    fid = await create_feedback(test_db, 55, 55, "Bác", "lag")
    ctx = _SB(test_db)
    upd = _cb_update(123, f"fb:ok:{fid}")
    await handle_feedback_callback(upd, ctx, )
    fb = await get_feedback(test_db, fid)
    assert fb["status"] == "new"
    upd.callback_query.answer.assert_awaited_once()
    assert upd.callback_query.answer.await_args.kwargs.get("show_alert") is True
    ctx.bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_approve_then_done_sends_user_before_and_after_messages(test_db, tmp_path):
    fid = await create_feedback(test_db, 8798829578, 8798829578, "Bác Hà", "Nút xem chi tiết bị lag")
    ctx = _SB(test_db, super_admin_id=999)
    ctx.bot_data["settings"].telegram_super_admin_id = 999

    with patch.object(fb_mod, "CONTEXT_FILE", tmp_path / "CONTEXT.md"):
        upd_ok = _cb_update(999, f"fb:ok:{fid}")
        await handle_feedback_callback(upd_ok, ctx)
        fb = await get_feedback(test_db, fid)
        assert fb["status"] == "approved"
        assert fb["decided_by"] == 999
        before = ctx.bot.send_message.await_args_list[-1]
        assert before.kwargs["chat_id"] == 8798829578
        assert "đã nhận yêu cầu sửa lỗi/cải thiện" in before.kwargs["text"]
        assert "Nút xem chi tiết bị lag" in before.kwargs["text"]
        ticket = (tmp_path / "CONTEXT.md").read_text(encoding="utf-8")
        assert f"Feedback ticket #{fid}" in ticket

        # Approve twice: second tap refused, no second user message.
        before_count = len(ctx.bot.send_message.await_args_list)
        await handle_feedback_callback(_cb_update(999, f"fb:ok:{fid}"), ctx)
        assert len(ctx.bot.send_message.await_args_list) == before_count

        upd_done = _cb_update(999, f"fb:done:{fid}")
        await handle_feedback_callback(upd_done, ctx)
        fb = await get_feedback(test_db, fid)
        assert fb["status"] == "done"
        assert fb["done_at"] is not None
        after = ctx.bot.send_message.await_args_list[-1]
        assert after.kwargs["chat_id"] == 8798829578
        assert "đã thực hiện xong" in after.kwargs["text"]
        assert "Nút xem chi tiết bị lag" in after.kwargs["text"]


@pytest.mark.asyncio
async def test_reject_marks_rejected_and_sends_only_thanks(test_db):
    fid = await create_feedback(test_db, 55, 55, "Bác", "đổi màu nút")
    ctx = _SB(test_db)
    upd = _cb_update(999, f"fb:no:{fid}")
    await handle_feedback_callback(upd, ctx)
    fb = await get_feedback(test_db, fid)
    assert fb["status"] == "rejected"
    sent = ctx.bot.send_message.await_args.kwargs["text"]
    assert sent == "Dạ em cảm ơn bác đã góp ý ạ."
    assert "yêu cầu" not in sent


@pytest.mark.asyncio
async def test_done_before_approve_is_refused(test_db):
    fid = await create_feedback(test_db, 55, 55, "Bác", "x")
    ctx = _SB(test_db)
    await handle_feedback_callback(_cb_update(999, f"fb:done:{fid}"), ctx)
    assert (await get_feedback(test_db, fid))["status"] == "new"
    ctx.bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_admin_note_is_saved_via_text_input(test_db):
    fid = await create_feedback(test_db, 55, 55, "Bác", "x")
    ctx = _SB(test_db)
    prompt_upd = _cb_update(999, f"fb:note:{fid}")
    await handle_feedback_callback(prompt_upd, ctx)
    assert ctx.user_data["action_state"]["action"] == "await_feedback_note"

    upd = _msg_update(999, 999, "Sẽ sửa tuần này")
    upd.effective_message.chat_id = 999
    handled = await handle_feedback_text_input(upd, ctx)
    assert handled is True
    assert (await get_feedback(test_db, fid))["admin_note"] == "Sẽ sửa tuần này"
    assert "await_feedback_note" not in ctx.user_data


@pytest.mark.asyncio
async def test_feedback_list_and_view_callbacks(test_db):
    fid = await create_feedback(test_db, 55, 55, "Bác Hà", "nội dung góp ý")
    ctx = _SB(test_db)
    upd = _cb_update(999, "fb:list")
    await handle_feedback_callback(upd, ctx)
    shown = upd.callback_query.edit_message_text.await_args
    text = shown.kwargs.get("text") or shown.args[0]
    assert f"#{fid}" in text
    assert "nội dung góp ý" in text

    upd_view = _cb_update(999, f"fb:view:{fid}")
    await handle_feedback_callback(upd_view, ctx)
    shown = upd_view.callback_query.edit_message_text.await_args
    text = shown.kwargs.get("text") or shown.args[0]
    assert "GÓP Ý #" in text


@pytest.mark.asyncio
async def test_feedback_edit_failure_resends_card_instead_of_silent(test_db):
    fid = await create_feedback(test_db, 55, 55, "Bác", "x")
    ctx = _SB(test_db)
    bot = MagicMock()
    bot.send_message = AsyncMock()
    upd = _cb_update(999, f"fb:view:{fid}")
    q = upd.callback_query
    q.edit_message_text = AsyncMock(side_effect=BadRequest("message is too old"))
    q.edit_message_caption = AsyncMock()
    q.message = MagicMock(chat_id=999, photo=None)
    q.get_bot = MagicMock(return_value=bot)
    await handle_feedback_callback(upd, ctx)
    bot.send_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_update_feedback_rejects_unknown_status(test_db):
    fid = await create_feedback(test_db, 55, 55, "Bác", "x")
    with pytest.raises(ValueError):
        await update_feedback(test_db, fid, status="bogus")


@pytest.mark.asyncio
async def test_ingest_routes_nay_ai_to_feedback_not_order_llm(test_db):
    """Through handle_text_order: 'Này AI' is saved as feedback and never calls LLM."""
    from src.bot.handlers.ingest import handle_text_order

    ctx = _SB(test_db)
    ctx.application.bot_data = ctx.bot_data
    upd = _msg_update(8798829578, 8798829578, "Này AI, nút xem chi tiết bị lag")
    upd.message.chat = MagicMock()
    with patch(
        "src.bot.handlers.feedback._admin_chat_ids", new=AsyncMock(return_value=[999])
    ), patch(
        "src.bot.handlers.ingest.extract_order_from_text", new=AsyncMock()
    ) as llm_flow:
        await handle_text_order(upd, ctx)
    llm_flow.assert_not_awaited()
    rows = await list_feedbacks(test_db)
    assert len(rows) == 1 and rows[0]["text"] == "nút xem chi tiết bị lag"
    assert "Dạ em đã nhận góp ý" in upd.message.reply_text.await_args_list[0][0][0]


def test_feedback_module_imports_clean():
    assert fb_mod.STATUS_LABEL["new"]
    assert UserRole.ADMIN


@pytest.mark.asyncio
async def test_admin_menu_feedback_button_opens_list(test_db):
    """adm:fb:list previously assigned query.data -> AttributeError on real CallbackQuery."""
    from src.bot.handlers.admin import handle_admin_callback

    await create_feedback(test_db, 55, 55, "Bác", "nội dung góp ý")
    ctx = _SB(test_db)
    upd = _cb_update(999, "adm:fb:list")
    await handle_admin_callback(upd, ctx)
    args = upd.callback_query.edit_message_text.await_args
    text = args.kwargs.get("text") or args.args[0]
    assert "DANH SÁCH GÓP Ý" in text
