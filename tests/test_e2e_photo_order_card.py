"""End-to-end through the real dispatcher: order with photos, ship-helper, status changes.

Uses build_application's registered handlers (no mocks of handler wiring) and a real
SQLite DB; only the Bot API transport is faked so nothing is sent to a real chat.
Every outgoing call is recorded, so the assertions check what Telegram would have shown.
"""

import json
from datetime import datetime

import pytest
from telegram import Update
from telegram.ext import Application
from telegram.request import BaseRequest

from src.bot.app import build_application
from src.config import Settings
from src.db.orders import create_order, get_order_by_id
from src.models.order import Order, OrderStatus

CHAT_ID = 123
USER_ID = 123


class Replay(BaseRequest):
    """Fake Bot API that answers like Telegram and records every call."""

    def __init__(self):
        self.calls = []
        self.message_id = 100
        self.photo_message_ids = set()

    @property
    def read_timeout(self):
        return 5

    async def initialize(self):
        pass

    async def shutdown(self):
        pass

    def _message(self, params, photo=False):
        self.message_id += 1
        if photo:
            self.photo_message_ids.add(self.message_id)
        base = {
            "message_id": self.message_id,
            "date": 0,
            "chat": {"id": params.get("chat_id", CHAT_ID), "type": "private"},
        }
        if photo:
            base["photo"] = [
                {"file_id": "f1", "file_unique_id": "u1", "width": 90, "height": 90}
            ]
            if params.get("caption"):
                base["caption"] = params["caption"]
        else:
            base["text"] = params.get("text", "")
        return base

    async def do_request(self, url, method, request_data=None, **kwargs):
        endpoint = url.rsplit("/", 1)[-1]
        params = dict(request_data.parameters) if request_data else {}
        self.calls.append((endpoint, params))

        if endpoint == "getMe":
            result = {"id": 999, "is_bot": True, "first_name": "Offline"}
        elif endpoint == "sendMessage":
            result = self._message(params)
        elif endpoint == "sendPhoto":
            result = self._message(params, photo=True)
        elif endpoint == "sendMediaGroup":
            result = [self._message(params, photo=True), self._message(params, photo=True)]
        elif endpoint in ("editMessageText", "editMessageCaption"):
            message_id = params.get("message_id")
            if endpoint == "editMessageText" and message_id in self.photo_message_ids:
                # Telegram's real answer for editing a photo message as text.
                return 400, json.dumps(
                    {
                        "ok": False,
                        "error_code": 400,
                        "description": "Bad Request: There is no text in the message to edit",
                    }
                ).encode()
            result = self._message(params)
            result["message_id"] = message_id
            if endpoint == "editMessageCaption":
                result["caption"] = params.get("caption")
            else:
                result["text"] = params.get("text")
        elif endpoint in ("answerCallbackQuery", "sendChatAction", "deleteMessage"):
            result = True
        else:
            raise AssertionError(f"Unexpected Bot API endpoint: {endpoint}")
        return 200, json.dumps({"ok": True, "result": result}).encode()

    def bodies(self, endpoint):
        return [p for e, p in self.calls if e == endpoint]

    def all_texts(self):
        out = []
        for endpoint, params in self.calls:
            value = params.get("text") or params.get("caption")
            if value:
                out.append(value)
        return out


def _settings() -> Settings:
    return Settings(
        telegram_bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
        telegram_super_admin_id=999,
        telegram_whitelist_user_ids=[USER_ID],
        nine_router_base_url="https://test.9router.com/v1",
        nine_router_api_key="test-key",
        nine_router_model_id="test-model",
    )


def _callback(app, replay, data, message_photo=False):
    message = {
        "message_id": replay.message_id,
        "date": 0,
        "chat": {"id": CHAT_ID, "type": "private"},
    }
    if message_photo:
        message["photo"] = [
            {"file_id": "f1", "file_unique_id": "u1", "width": 90, "height": 90}
        ]
    else:
        message["text"] = "card"
    return Update.de_json(
        {
            "update_id": replay.message_id,
            "callback_query": {
                "id": str(replay.message_id),
                "from": {"id": USER_ID, "is_bot": False, "first_name": "Tester"},
                "chat_instance": "offline",
                "data": data,
                "message": message,
            },
        },
        app.bot,
    )


@pytest.mark.asyncio
async def test_photo_order_card_end_to_end(test_db, tmp_path):
    replay = Replay()
    built = build_application(_settings())

    app = (
        Application.builder()
        .token("999:offline")
        .request(replay)
        .get_updates_request(Replay())
        .build()
    )
    for group, handlers in built.handlers.items():
        for handler in handlers:
            app.add_handler(handler, group=group)
    app.bot_data.update(getattr(built, "bot_data", {}))

    errors = []

    async def on_error(update, context):
        errors.append(context.error)

    app.add_error_handler(on_error)

    async with app:
        # build_application carries an app_context whose .db is None; handlers prefer that
        # attribute over bot_data["db"], so it must be cleared or the test would open the
        # production database.
        app.bot_data["app_context"] = None
        app.bot_data.update({"db": test_db, "whitelist_user_ids": {USER_ID}})

        oid = await create_order(
            test_db,
            Order(
                customer_name="Bà Lan",
                customer_phone="0912345678",
                shipping_address="12 Huế",
                items_text="2 băng Tuấn Vũ",
                total_amount=350000,
                cod_amount=350000,
                status=OrderStatus.CHO_LAM,
                photo_file_ids=["real_photo_1"],
                created_at=datetime(2026, 12, 13, 9, 0),
            ),
        )

        # 1. 🚚 Tạo mã đơn tapped on a PHOTO card: the case that used to do nothing.
        replay.photo_message_ids.add(replay.message_id)  # the card the user taps is a photo
        await app.process_update(
            _callback(app, replay, f"ord_act:ship_helper:{oid}", message_photo=True)
        )
        ship_captions = [
            p["caption"] for p in replay.bodies("editMessageCaption") if p.get("caption")
        ]
        assert any("HỖ TRỢ TẠO MÃ ĐƠN" in c for c in ship_captions), ship_captions

        # Buttons are on the card the user just got: check the order they arrive in.
        ship_buttons = replay.bodies("editMessageCaption")[-1]
        markup = ship_buttons["reply_markup"]
        if isinstance(markup, (str, bytes)):
            markup = json.loads(markup)
        labels = [[b["text"] for b in row] for row in markup["inline_keyboard"]]
        assert labels[0] == ["👤 Copy Tên khách", "📞 Copy SĐT"]
        assert labels[1] == ["📍 Copy Địa chỉ"]
        assert labels[2][0].startswith("📝 Copy Ghi chú giao hàng")
        assert labels[3][0].startswith("💰 Copy Tiền COD")
        assert labels[4][0].startswith("📦 Copy Hàng hoá")
        assert labels[5][0].startswith("🚚")  # nhập/đổi mã vận đơn (tuỳ đơn đã có mã chưa)
        assert labels[-1] == ["⬅️ Quay lại chi tiết đơn"]

        # 3. Change status a few times from the detail card.
        albums_before = len(replay.bodies("sendMediaGroup"))
        for status in (OrderStatus.DA_DONG_GOI, OrderStatus.DA_GIAO):
            await app.process_update(
                _callback(app, replay, f"ord_st:{oid}:{status.value}", message_photo=True)
            )
            fresh = await get_order_by_id(test_db, oid)
            assert fresh.status == status

        # The album is never resent on a status change (the spam bug).
        assert len(replay.bodies("sendMediaGroup")) == albums_before

        assert errors == [], [repr(e) for e in errors]

def _build_app(replay):
    built = build_application(_settings())
    app = (
        Application.builder()
        .token("999:offline")
        .request(replay)
        .get_updates_request(Replay())
        .build()
    )
    for group, handlers in built.handlers.items():
        for handler in handlers:
            app.add_handler(handler, group=group)
    app.bot_data.update(getattr(built, "bot_data", {}))
    errors = []

    async def on_error(update, context):
        errors.append(context.error)

    app.add_error_handler(on_error)
    return app, errors


@pytest.mark.asyncio
@pytest.mark.parametrize("photo_count", [0, 1, 3])
async def test_tapping_view_detail_on_success_card_never_deletes_it(test_db, photo_count):
    """Owner bug: success card tapped 'Xem chi tiết' vanished and nothing was shown."""
    replay = Replay()
    app, errors = _build_app(replay)
    async with app:
        app.bot_data["app_context"] = None
        app.bot_data.update({"db": test_db, "whitelist_user_ids": {USER_ID}})
        oid = await create_order(
            test_db,
            Order(
                customer_name="Hà Test",
                customer_phone="0912345678",
                shipping_address="12 Huế",
                items_text="1 băng",
                total_amount=100000,
                cod_amount=100000,
                status=OrderStatus.DA_TAO_DON,
                photo_file_ids=[f"p{i}" for i in range(photo_count)],
                created_at=datetime(2026, 12, 13, 9, 0),
            ),
        )
        # Tapped message is the TEXT success card (as sent by persist_draft_order).
        await app.process_update(_callback(app, replay, f"ord_v:{oid}", message_photo=False))
        assert errors == [], [repr(e) for e in errors]
        assert replay.bodies("deleteMessage") == []
        shown = [p.get("text") for p in replay.bodies("editMessageText") if p.get("text")]
        assert shown and "Hà Test" in shown[-1]
