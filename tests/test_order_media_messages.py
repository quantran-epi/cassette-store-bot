"""Order notifications/detail cards must go out as picture messages when the order has photos."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from telegram import Chat, Message, Update, User
from telegram.error import BadRequest, TelegramError

from src.bot.handlers.order_actions import handle_order_status_callback
from src.db.orders import create_order, get_order_by_id
from src.models.order import Order, OrderStatus
from src.services.notifications import (
    CAPTION_LIMIT,
    broadcast_to_whitelist,
    edit_card_text,
    edit_or_send_order_card,
    fit_caption,
    format_order_created_broadcast,
    send_order_message,
)

CARD = "<b>CHI TIẾT ĐƠN HÀNG #7</b>\n👤 KHÁCH: Bà Lan"


def _bot() -> MagicMock:
    bot = MagicMock()
    bot.send_message = AsyncMock()
    bot.send_photo = AsyncMock()
    bot.send_media_group = AsyncMock()
    bot.get_file = AsyncMock()
    return bot


def _order(**overrides) -> Order:
    defaults = dict(
        id=7,
        customer_name="Bà Lan",
        customer_phone="0912345678",
        shipping_address="12 Huế",
        items_text="2 băng Tuấn Vũ",
        total_amount=350000,
        cod_amount=350000,
        status=OrderStatus.DA_DONG_GOI,
    )
    defaults.update(overrides)
    return Order(**defaults)


# --- send_order_message -------------------------------------------------------


@pytest.mark.asyncio
async def test_zero_photos_sends_plain_text():
    bot = _bot()
    await send_order_message(bot, 11, CARD, photo_file_ids=[])
    bot.send_message.assert_awaited_once()
    assert bot.send_message.call_args.kwargs["text"] == CARD
    bot.send_photo.assert_not_awaited()
    bot.send_media_group.assert_not_awaited()


@pytest.mark.asyncio
async def test_one_photo_sends_photo_with_card_as_caption():
    bot = _bot()
    keyboard = MagicMock()
    await send_order_message(bot, 11, CARD, photo_file_ids=["f1"], reply_markup=keyboard)
    kwargs = bot.send_photo.call_args.kwargs
    assert kwargs["photo"] == "f1"
    assert kwargs["caption"] == CARD
    assert kwargs["reply_markup"] is keyboard
    bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_three_photos_send_album_then_one_card_message_with_keyboard():
    bot = _bot()
    bot.send_message.return_value = MagicMock(message_id=555)
    keyboard = MagicMock()
    await send_order_message(bot, 11, CARD, photo_file_ids=["f1", "f2", "f3"], reply_markup=keyboard)
    media = bot.send_media_group.call_args.kwargs["media"]
    assert [m.media for m in media] == ["f1", "f2", "f3"]
    # Album cannot carry a keyboard: exactly one card message follows it.
    assert bot.send_message.await_count == 1
    assert bot.send_message.call_args.kwargs["text"] == CARD
    assert bot.send_message.call_args.kwargs["reply_markup"] is keyboard
    bot.send_photo.assert_not_awaited()


@pytest.mark.asyncio
async def test_broken_file_id_falls_back_to_text_message():
    bot = _bot()
    bot.send_media_group.side_effect = BadRequest("wrong file identifier/HTTP URL specified")
    bot.get_file.side_effect = TelegramError("Bad Request: invalid file_id")
    await send_order_message(bot, 11, CARD, photo_file_ids=["dead1", "dead2"])
    bot.send_message.assert_awaited_once()
    assert bot.send_message.call_args.kwargs["text"] == CARD


@pytest.mark.asyncio
async def test_album_drops_the_dead_photo_and_keeps_the_good_ones():
    """Order has 3 photos, photo #2 is dead: album retries with the other two + card."""
    bot = _bot()

    async def _get_file(fid, **_kw):
        if fid == "dead_2":
            raise BadRequest("Bad Request: invalid file_id")
        return MagicMock()

    bot.get_file.side_effect = _get_file
    attempts = []

    async def _group(chat_id, media):
        attempts.append([m.media for m in media])
        if "dead_2" in attempts[-1]:
            raise BadRequest("wrong file identifier/HTTP URL specified")

    bot.send_media_group.side_effect = _group

    await send_order_message(bot, 11, CARD, photo_file_ids=["good_1", "dead_2", "good_3"])

    assert attempts[0] == ["good_1", "dead_2", "good_3"]
    assert attempts[-1] == ["good_1", "good_3"]
    assert bot.send_message.call_args.kwargs["text"] == CARD
    bot.send_message.assert_awaited_once()  # card sent once, never degraded further


@pytest.mark.asyncio
async def test_probing_dead_photos_is_time_bounded(monkeypatch):
    """get_file must carry explicit timeouts so a slow gateway cannot stall the bot."""
    seen = []

    async def _get_file(fid, **kw):
        seen.append(kw)
        raise BadRequest("Bad Request: invalid file_id")

    bot = _bot()
    bot.get_file.side_effect = _get_file
    bot.send_media_group.side_effect = BadRequest("wrong file identifier/HTTP URL specified")

    await send_order_message(bot, 11, CARD, photo_file_ids=["a", "b"])

    assert seen, "get_file was never probed"
    for kw in seen:
        assert kw["connect_timeout"] > 0
        assert kw["read_timeout"] > 0
    bot.send_message.assert_awaited_once()  # nothing usable -> back to text


@pytest.mark.asyncio
async def test_error_naming_the_photo_drops_it_without_probing():
    bot = _bot()
    bot.send_media_group.side_effect = [
        BadRequest('bad photo "p2"'),
        MagicMock(),
    ]
    await send_order_message(bot, 11, CARD, photo_file_ids=["p1", "p2", "p3"])
    assert len(bot.send_media_group.call_args.kwargs["media"]) == 2
    bot.get_file.assert_not_awaited()


@pytest.mark.asyncio
async def test_network_error_on_photo_also_falls_back():
    bot = _bot()
    bot.send_photo.side_effect = TelegramError("timed out")
    await send_order_message(bot, 11, CARD, photo_file_ids=["f1"])
    bot.send_message.assert_awaited_once()


def test_long_caption_is_clamped_and_keeps_markup_parseable():
    text = "<b>" + "x" * 2000 + "</b>"
    fitted = fit_caption(text)
    assert len(fitted) <= CAPTION_LIMIT
    assert fitted.endswith("…")


def test_caption_cut_never_leaves_half_a_tag():
    text = "a" * 1020 + "<b>bold</b>"
    fitted = fit_caption(text)
    assert "<" not in fitted[fitted.rfind("…") - 1 :].replace("…", "")
    assert not fitted.rstrip("…").endswith("<")


# --- broadcast ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_broadcast_uses_photos_when_order_has_them():
    bot = _bot()
    text = format_order_created_broadcast(_order())
    sent = await broadcast_to_whitelist(bot, {1}, text, photo_file_ids=["f1"])
    assert sent == 1
    assert bot.send_photo.call_args.kwargs["photo"] == "f1"
    assert bot.send_photo.call_args.kwargs["caption"] == text


@pytest.mark.asyncio
async def test_broadcast_without_photos_stays_text():
    bot = _bot()
    await broadcast_to_whitelist(bot, {1}, CARD)
    bot.send_message.assert_awaited_once()
    bot.send_photo.assert_not_awaited()


# --- edit_or_send_order_card --------------------------------------------------


def _query(message: MagicMock) -> MagicMock:
    query = MagicMock()
    query.message = message
    query.edit_message_text = AsyncMock()
    query.edit_message_caption = AsyncMock()
    return query


def _text_message() -> MagicMock:
    message = MagicMock(spec=Message)
    message.photo = None
    message.chat_id = 11
    message.delete = AsyncMock()
    return message


def _photo_message() -> MagicMock:
    message = MagicMock(spec=Message)
    message.photo = ("small", "large")
    message.chat_id = 11
    message.delete = AsyncMock()
    return message


@pytest.mark.asyncio
async def test_status_change_edits_caption_on_a_photo_card():
    bot = _bot()
    query = _query(_photo_message())
    await edit_or_send_order_card(query, bot, CARD, photo_file_ids=["f1"])
    query.edit_message_caption.assert_awaited_once()
    assert query.edit_message_caption.call_args.kwargs["caption"] == CARD
    query.edit_message_text.assert_not_awaited()
    bot.send_photo.assert_not_awaited()  # no duplicate photo message


@pytest.mark.asyncio
async def test_status_change_edits_text_on_a_text_card():
    bot = _bot()
    query = _query(_text_message())
    await edit_or_send_order_card(query, bot, CARD)
    query.edit_message_text.assert_awaited_once()
    query.edit_message_caption.assert_not_awaited()


@pytest.mark.asyncio
async def test_opening_a_detail_with_photos_edits_the_tapped_card_in_place():
    """The tapped success card is edited in place, never replaced or deleted."""
    bot = _bot()
    old = _text_message()
    query = _query(old)
    await edit_or_send_order_card(
        query, bot, CARD, photo_file_ids=["new_photo"], allow_album=True
    )
    query.edit_message_text.assert_awaited_once()
    query.edit_message_caption.assert_not_awaited()
    bot.send_photo.assert_not_awaited()
    old.delete.assert_not_awaited()


@pytest.mark.asyncio
async def test_photo_added_while_refreshing_keeps_the_text_card():
    """A refresh never turns the card into media, so no duplicate card is sent."""
    bot = _bot()
    query = _query(_text_message())
    await edit_or_send_order_card(query, bot, CARD, photo_file_ids=["new_photo"])
    query.edit_message_text.assert_awaited_once()
    bot.send_photo.assert_not_awaited()


@pytest.mark.asyncio
async def test_not_modified_is_silent():
    bot = _bot()
    query = _query(_photo_message())
    query.edit_message_caption.side_effect = BadRequest("Message is not modified")
    await edit_or_send_order_card(query, bot, CARD, photo_file_ids=["f1"])
    bot.send_photo.assert_not_awaited()
    query.message.delete.assert_not_awaited()


# --- album card companion: no album resend on status change -------------------


@pytest.mark.asyncio
async def test_status_change_on_an_album_card_edits_text_and_never_resends_the_album():
    """Reproduces the spam bug: the card under an album is a text message."""
    bot = _bot()
    bot.send_message.return_value = MagicMock(message_id=555)

    await send_order_message(bot, 11, CARD, photo_file_ids=["f1", "f2", "f3"])

    # Operator taps a status; the callback's message is that text card.
    query = MagicMock()
    query.message = MagicMock(spec=Message, message_id=555, photo=None, chat_id=11)
    query.edit_message_text = AsyncMock()
    query.edit_message_caption = AsyncMock()

    bot.send_media_group.reset_mock()
    bot.send_message.reset_mock()

    await edit_or_send_order_card(
        query, bot, "CARD SAU KHI ĐỔI", photo_file_ids=["f1", "f2", "f3"]
    )

    query.edit_message_text.assert_awaited_once()
    query.edit_message_caption.assert_not_awaited()
    bot.send_media_group.assert_not_awaited()  # the album is not resent
    bot.send_message.assert_not_awaited()  # no extra "bấm nút" spam


@pytest.mark.asyncio
async def test_spam_stays_fixed_after_a_bot_restart():
    """Fresh process keeps no state at all: the old album card must still be editable.

    This is the regression the in-memory registry hid: after a restart the companion
    map was empty, so every status change resent the whole album.
    """
    import importlib

    from src.services import notifications

    importlib.reload(notifications)  # a brand-new process state

    bot = _bot()
    # A card message sent by the previous process: text, no media.
    query = MagicMock()
    query.message = MagicMock(spec=Message, message_id=999, photo=None, chat_id=11)
    query.edit_message_text = AsyncMock()
    query.edit_message_caption = AsyncMock()

    await notifications.edit_or_send_order_card(
        query, bot, "CARD MỚI", photo_file_ids=["f1", "f2", "f3"]
    )

    query.edit_message_text.assert_awaited_once()
    bot.send_media_group.assert_not_awaited()
    bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_album_companion_edit_falls_back_when_telegram_rejects():
    bot = _bot()
    bot.send_message.return_value = MagicMock(message_id=777)
    await send_order_message(bot, 11, CARD, photo_file_ids=["f1", "f2"])

    message = MagicMock(spec=Message, message_id=777, photo=None, chat_id=11)
    message.delete = AsyncMock()
    query = MagicMock()
    query.message = message
    query.edit_message_text = AsyncMock(side_effect=BadRequest("text too long"))
    query.edit_message_caption = AsyncMock()
    bot.send_message.reset_mock()

    await edit_or_send_order_card(query, bot, CARD, photo_file_ids=["f1", "f2"])
    # Replaced with a fresh card instead of leaving the old one stale.
    assert bot.send_message.call_count >= 1


# --- buttons must work on a photo card ---------------------------------------


@pytest.mark.asyncio
async def test_ship_helper_button_works_on_a_photo_card(test_db):
    """Regression: the button looked dead because edit_message_text on a photo raises."""
    from src.bot.handlers.order_actions import handle_order_action_callback

    oid = await create_order(
        test_db, _order(status=OrderStatus.CHO_LAM, photo_file_ids=["f1"])
    )

    query = MagicMock()
    query.answer = AsyncMock()
    query.data = f"ord_act:ship_helper:{oid}"
    photo_message = MagicMock(spec=Message, photo=("small", "large"), chat_id=11)
    query.message = photo_message
    query.edit_message_text = AsyncMock(
        side_effect=BadRequest("There is no text in the message to edit")
    )
    query.edit_message_caption = AsyncMock()

    update = MagicMock(spec=Update)
    update.callback_query = query
    update.effective_chat = MagicMock(spec=Chat, id=11)

    context = MagicMock()
    context.application.bot_data = {"db": test_db}
    context.bot_data = {"db": test_db}

    await handle_order_action_callback(update, context)

    query.edit_message_caption.assert_awaited_once()
    assert "HỖ TRỢ TẠO MÃ ĐƠN" in query.edit_message_caption.call_args.kwargs["caption"]


@pytest.mark.asyncio
async def test_edit_card_text_on_a_photo_card_falls_back_to_caption():
    query = MagicMock()
    query.edit_message_text = AsyncMock(
        side_effect=BadRequest("There is no text in the message to edit")
    )
    query.edit_message_caption = AsyncMock()
    assert await edit_card_text(query, CARD) is True
    query.edit_message_caption.assert_awaited_once()


@pytest.mark.asyncio
async def test_edit_card_text_reports_failure_instead_of_raising():
    query = MagicMock()
    query.edit_message_text = AsyncMock(side_effect=BadRequest("chat not found"))
    query.edit_message_caption = AsyncMock(side_effect=BadRequest("chat not found"))
    query.message = MagicMock(spec=Message, chat_id=11, photo=None)
    query.bot = _bot()
    query.answer = AsyncMock()

    assert await edit_card_text(query, CARD) is False
    # The card is re-sent so the button never looks dead.
    query.bot.send_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_uneditable_card_is_resent_so_the_tap_is_never_silent():
    """Analysed gap: every caller ignores the False return value."""
    query = MagicMock()
    query.edit_message_text = AsyncMock(side_effect=BadRequest("message is too old"))
    query.edit_message_caption = AsyncMock()
    query.message = MagicMock(spec=Message, chat_id=11, photo=None)
    query.bot = _bot()

    await edit_card_text(query, CARD)

    query.bot.send_message.assert_awaited_once()
    assert query.bot.send_message.call_args.kwargs["text"] == CARD


@pytest.mark.asyncio
async def test_uneditable_card_without_chat_falls_back_to_a_visible_alert():
    query = MagicMock()
    query.edit_message_text = AsyncMock(side_effect=BadRequest("message is too old"))
    query.edit_message_caption = AsyncMock()
    query.message = None
    query.bot = None
    query.answer = AsyncMock()

    await edit_card_text(query, CARD)

    query.answer.assert_awaited_once()
    assert query.answer.call_args.kwargs.get("show_alert") is True


def test_bad_request_is_not_treated_as_a_network_blip():
    """BadRequest subclasses NetworkError, which used to hide 400s as warnings."""
    from src.bot.app import _is_transient_error

    assert _is_transient_error(BadRequest("There is no text in the message to edit")) is False


# --- end to end through a handler --------------------------------------------


@pytest.mark.asyncio
async def test_packing_an_order_with_photos_broadcasts_a_photo_card(test_db, monkeypatch):
    oid = await create_order(
        test_db,
        _order(status=OrderStatus.CHO_LAM, photo_file_ids=["pack_photo"]),
    )

    user = User(id=500, first_name="Chị Hà", is_bot=False)

    query = MagicMock()
    query.answer = AsyncMock()
    query.data = f"ord_st:{oid}:DA_DONG_GOI"
    query.message = _photo_message()
    query.edit_message_caption = AsyncMock()
    query.from_user = user

    update = MagicMock(spec=Update)
    update.callback_query = query
    update.effective_user = user
    update.effective_chat = MagicMock(spec=Chat)
    update.effective_chat.id = 11

    context = MagicMock()
    bot_data = {
        "db": test_db,
        "whitelist_user_ids": {900},
        "admin_roles": {},
    }
    context.bot_data = bot_data
    context.application.bot_data = bot_data
    context.user_data = {}
    context.bot = _bot()

    await handle_order_status_callback(update, context)

    assert (await get_order_by_id(test_db, oid)).status == OrderStatus.DA_DONG_GOI
    # The group notification carried the order's photo.
    assert context.bot.send_photo.call_args.kwargs["photo"] == "pack_photo"
    # The card the operator is looking at was refreshed in place, not resent.
    query.edit_message_caption.assert_awaited_once()


@pytest.mark.asyncio
async def test_photo_card_edit_rejection_resends_detail_instead_of_vanishing():
    bot = _bot()
    query = _query(_photo_message())
    query.edit_message_caption.side_effect = BadRequest("message can't be edited")
    await edit_or_send_order_card(query, bot, CARD, photo_file_ids=["f1"], allow_album=True)
    bot.send_message.assert_awaited_once()
    query.message.delete.assert_not_awaited()


@pytest.mark.asyncio
async def test_safe_edit_on_a_photo_card_edits_caption_then_resends():
    from src.services.notifications import safe_edit

    query = MagicMock()
    query.edit_message_text = AsyncMock(
        side_effect=BadRequest("There is no text in the message to edit")
    )
    query.edit_message_caption = AsyncMock()
    assert await safe_edit(query, CARD) is True
    query.edit_message_caption.assert_awaited_once()

    query.edit_message_caption.side_effect = BadRequest("message is too old")
    query.message = MagicMock(spec=Message, chat_id=11, photo=None)
    bot = _bot()
    query.get_bot = MagicMock(return_value=bot)
    assert await safe_edit(query, CARD) is False
    bot.send_message.assert_awaited_once()
