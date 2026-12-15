"""Regression tests for the VNPost confirm callback.

Incident 2026-12-04T23:59:06: sếp bấm "Nhận tất cả" (chat 5585571794) and the
callback raised `ValueError: no active connection`, because the upload handler
stored its `async with` DB connection in `user_data` and the scope had closed.
"""

from types import SimpleNamespace

import pytest

from src.bot.handlers import vnp_import
from src.db.customers import create_customer
from src.db.orders import create_order, get_order_by_id
from src.models.customer import Customer
from src.models.order import Order, OrderStatus
from src.services.delivery_import import StatementMatch, match_statement_codes

SEND_TEXT = "Bác bấm lại nút"


class _FakeQuery:
    def __init__(self, chat_id: int = 5585571794):
        self.data = "vnp:all"
        self.from_user = SimpleNamespace(id=chat_id, full_name="Sếp")
        self.message = SimpleNamespace(chat_id=chat_id, reply_markup=None)
        self.edited: list[str] = []

    async def answer(self, text=None, show_alert=False):
        pass

    async def edit_message_text(self, text=None, **kwargs):
        self.edited.append(text or "")


def _db_ctx(db):
    class _C:
        async def __aenter__(self):
            return db

        async def __aexit__(self, *args):
            return False

    return _C()


def _context(db, bot=None):
    return SimpleNamespace(
        bot=bot or SimpleNamespace(send_message=None),
        bot_data={
            "app_context": SimpleNamespace(db=db, settings=None),
            "db": db,
            "settings": SimpleNamespace(telegram_super_admin_id=5585571794),
            "admin_roles": {},
            "whitelist_user_ids": {5585571794},
        },
        user_data={},
    )


def _state(match, pending_ids):
    return {
        "file_name": "x.xls",
        "match": match,
        "pending_ids": set(pending_ids),
        "user_id": 5585571794,
        "user_name": "Sếp",
        "expires_at": 9_999_999_999.0,
    }


async def _seed(db) -> int:
    cust = await create_customer(
        db, Customer(name="Khách", phones=["0900000001"], addresses=["Hà Nội"])
    )
    return await create_order(
        db,
        Order(
            customer_id=cust,
            customer_name="Khách",
            customer_phone="0900000001",
            shipping_address="Hà Nội",
            items_text="Băng",
            tracking_code="CJ370922614VN",
            status=OrderStatus.DA_TAO_DON,
        ),
    )


@pytest.fixture
def side_effects(monkeypatch):
    async def _noop(*args, **kwargs):
        return None

    monkeypatch.setattr(vnp_import, "_broadcast_delivered", _noop)
    monkeypatch.setattr("src.services.incident._write_entry", lambda entry: None)
    monkeypatch.setattr("src.services.milestones.check_and_trigger_milestones", _noop)


async def test_accept_all_works_after_upload_scope_closed(test_db, side_effects, monkeypatch):
    """The regression: state built inside `async with` must not keep that connection."""
    order_id = await _seed(test_db)
    async with _db_ctx(test_db) as db:  # upload handler's scope, now closed
        match = await match_statement_codes(db, ["CJ370922614VN"])

    monkeypatch.setattr(vnp_import, "_get_active_db_context", lambda ctx: _db_ctx(test_db))
    context = _context(test_db)
    context.user_data["vnp_import"] = _state(match, [order_id])

    user = SimpleNamespace(id=5585571794, full_name="Sếp")
    await vnp_import.handle_vnp_callback(
        SimpleNamespace(callback_query=_FakeQuery(), effective_user=user), context
    )

    assert (await get_order_by_id(test_db, order_id)).status == OrderStatus.DA_GIAO
    assert "vnp_import" not in context.user_data


async def test_state_does_not_contain_a_connection(test_db, side_effects, monkeypatch):
    """Guard against re-introducing `"db": db` into the state dict."""
    monkeypatch.setattr(vnp_import, "_get_active_db_context", lambda ctx: _db_ctx(test_db))
    monkeypatch.setattr(
        vnp_import, "parse_statement", lambda content, name: ["CJ370922614VN"]
    )
    context = _context(test_db)
    await vnp_import.handle_vnp_statement(_upload_update(), context)

    assert "vnp_import" in context.user_data
    assert "db" not in context.user_data["vnp_import"]


async def test_apply_failure_alerts_incident_and_tells_user(test_db, side_effects, monkeypatch):
    """A DB failure is not silent: incident + plain-words retry message."""
    sent: list[str] = []
    incidents: list[dict] = []

    async def _send(chat_id, text):
        sent.append(text)

    async def _report(**kwargs):
        incidents.append(kwargs)

    monkeypatch.setattr(vnp_import, "report_incident", _report)

    def _boom(ctx):
        raise RuntimeError("db down")

    monkeypatch.setattr(vnp_import, "_get_active_db_context", _boom)

    empty = StatementMatch()
    context = _context(test_db, bot=SimpleNamespace(send_message=_send))
    state = _state(empty, [])
    state["accepted_ids"] = {42}
    query = _FakeQuery()

    await vnp_import._finish(query, context, state)

    assert sent and SEND_TEXT.split()[0] in sent[0]
    assert "chưa bị thay đổi gì" in sent[0]
    assert incidents[0]["stage"] == "vnp_import_apply"
    assert incidents[0]["user_chat_id"] == 5585571794


def _upload_update():
    class _File:
        async def download_as_bytearray(self):
            return bytearray(b"x")

    class _Doc:
        file_name = "bao-cao.xlsx"
        file_size = 100

        async def get_file(self):
            return _File()

    class _Msg:
        document = _Doc()

        async def reply_text(self, text, **kwargs):
            pass

    return SimpleNamespace(
        effective_message=_Msg(),
        effective_user=SimpleNamespace(id=5585571794, full_name="Sếp"),
        callback_query=None,
    )


async def test_accept_all_shows_the_done_card_before_broadcast_finishes(
    test_db, side_effects, monkeypatch
):
    """Incident 2026-12-15: 11 delivered orders = 68s before the card appeared.

    The per-order broadcasts ran inline; they now run after the card is rendered.
    """
    import asyncio

    order_id = await _seed(test_db)
    async with _db_ctx(test_db) as db:
        match = await match_statement_codes(db, ["CJ370922614VN"])

    release = asyncio.Event()
    broadcast_started = asyncio.Event()

    async def slow_broadcast(ctx, db, orders, user):
        broadcast_started.set()
        await release.wait()

    monkeypatch.setattr(vnp_import, "_broadcast_delivered", slow_broadcast)
    monkeypatch.setattr(vnp_import, "_get_active_db_context", lambda ctx: _db_ctx(test_db))
    context = _context(test_db)
    context.user_data["vnp_import"] = _state(match, [order_id])
    query = _FakeQuery()

    await asyncio.wait_for(
        vnp_import.handle_vnp_callback(
            SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=5585571794)),
            context,
        ),
        timeout=1.0,
    )

    assert query.edited, "done card must be shown without waiting for broadcasts"
    assert "ĐÃ CẬP NHẬT 1 ĐƠN" in query.edited[-1]
    await asyncio.wait_for(broadcast_started.wait(), timeout=1.0)
    release.set()


async def test_broadcast_failure_after_confirm_is_swallowed(
    test_db, side_effects, monkeypatch
):
    order_id = await _seed(test_db)
    async with _db_ctx(test_db) as db:
        match = await match_statement_codes(db, ["CJ370922614VN"])

    async def boom(*args, **kwargs):
        raise RuntimeError("telegram hiccup")

    monkeypatch.setattr(vnp_import, "_broadcast_delivered", boom)
    monkeypatch.setattr(vnp_import, "_get_active_db_context", lambda ctx: _db_ctx(test_db))
    context = _context(test_db)
    state = _state(match, [order_id])
    state["accepted_ids"] = {order_id}
    context.user_data["vnp_import"] = state

    await vnp_import._finish(_FakeQuery(), context, state)
    await asyncio_sleep_0()

    assert (await get_order_by_id(test_db, order_id)).status == OrderStatus.DA_GIAO


async def asyncio_sleep_0():
    import asyncio

    await asyncio.sleep(0)
