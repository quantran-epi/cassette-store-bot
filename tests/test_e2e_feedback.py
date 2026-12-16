"""E2E through real dispatcher: 'Này AI' feedback -> admin approve -> user before/after messages."""


import pytest
from telegram import Update
from telegram.ext import Application

from src.bot.app import build_application
from src.bot.handlers import feedback as feedback_mod
from src.config import Settings
from src.db.feedbacks import get_feedback, list_feedbacks
from tests.test_e2e_photo_order_card import CHAT_ID, USER_ID, Replay

ADMIN_ID = 999


def _settings() -> Settings:
    return Settings(
        telegram_bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
        telegram_super_admin_id=ADMIN_ID,
        telegram_whitelist_user_ids=[USER_ID, ADMIN_ID],
        nine_router_base_url="https://test.9router.com/v1",
        nine_router_api_key="test-key",
        nine_router_model_id="test-model",
    )


def _text_update(app, replay, user_id, chat_id, text):
    replay.message_id += 1
    return Update.de_json(
        {
            "update_id": replay.message_id,
            "message": {
                "message_id": replay.message_id,
                "date": 0,
                "chat": {"id": chat_id, "type": "private"},
                "from": {"id": user_id, "is_bot": False, "first_name": "Bác Hà"},
                "text": text,
            },
        },
        app.bot,
    )


def _cb_update(app, replay, user_id, data):
    replay.message_id += 1
    return Update.de_json(
        {
            "update_id": replay.message_id,
            "callback_query": {
                "id": str(replay.message_id),
                "from": {"id": user_id, "is_bot": False, "first_name": "Admin"},
                "chat_instance": "offline",
                "data": data,
                "message": {
                    "message_id": replay.message_id,
                    "date": 0,
                    "chat": {"id": ADMIN_ID, "type": "private"},
                    "text": "card",
                },
            },
        },
        app.bot,
    )


@pytest.mark.asyncio
async def test_nay_ai_feedback_full_loop_through_dispatcher(test_db, tmp_path, monkeypatch):
    monkeypatch.setattr(feedback_mod, "CONTEXT_FILE", tmp_path / "CONTEXT.md")
    monkeypatch.setattr(
        feedback_mod,
        "handle_feedback_text",
        feedback_mod.handle_feedback_text,
    )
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
        app.bot_data["app_context"] = None
        app.bot_data.update(
            {
                "db": test_db,
                "whitelist_user_ids": {USER_ID, ADMIN_ID},
                "settings": _settings(),
            }
        )

        await app.process_update(
            _text_update(app, replay, USER_ID, CHAT_ID, "Này AI, nút Xem chi tiết bị lag")
        )
        assert errors == [], [repr(e) for e in errors]
        rows = await list_feedbacks(test_db)
        assert len(rows) == 1
        fid = rows[0]["id"]
        assert rows[0]["status"] == "new"

        sent = replay.bodies("sendMessage")
        texts = [p.get("text", "") for p in sent]
        assert any("Dạ em đã nhận góp ý của bác ạ" in t for t in texts)
        assert any(f"GÓP Ý #{fid}" in t for t in texts)
        admin_msgs = [p for p in sent if f"GÓP Ý #{fid}" in p.get("text", "")]
        assert admin_msgs and str(admin_msgs[0]["chat_id"]) == str(ADMIN_ID)

        # Non-admin cannot approve.
        await app.process_update(_cb_update(app, replay, USER_ID, f"fb:ok:{fid}"))
        assert (await get_feedback(test_db, fid))["status"] == "new"

        # Admin approves -> user gets "đã nhận yêu cầu".
        await app.process_update(_cb_update(app, replay, ADMIN_ID, f"fb:ok:{fid}"))
        assert (await get_feedback(test_db, fid))["status"] == "approved"
        texts = [p.get("text", "") for p in replay.bodies("sendMessage")]
        assert any(
            "đã nhận yêu cầu sửa lỗi/cải thiện" in t and "nút Xem chi tiết bị lag" in t
            for t in texts
        )

        # Admin marks done -> user gets "đã thực hiện xong".
        await app.process_update(_cb_update(app, replay, ADMIN_ID, f"fb:done:{fid}"))
        fb = await get_feedback(test_db, fid)
        assert fb["status"] == "done" and fb["done_at"] is not None
        texts = [p.get("text", "") for p in replay.bodies("sendMessage")]
        assert any(
            "đã thực hiện xong" in t and "nút Xem chi tiết bị lag" in t for t in texts
        )

        # Reject path on a second feedback sends only thanks.
        await app.process_update(
            _text_update(app, replay, USER_ID, CHAT_ID, "này ai đổi màu nút")
        )
        rows = await list_feedbacks(test_db)
        fid2 = rows[0]["id"]
        await app.process_update(_cb_update(app, replay, ADMIN_ID, f"fb:no:{fid2}"))
        assert (await get_feedback(test_db, fid2))["status"] == "rejected"
        texts = [p.get("text", "") for p in replay.bodies("sendMessage")]
        assert texts[-1] == "Dạ em cảm ơn bác đã góp ý ạ."
        assert errors == [], [repr(e) for e in errors]
