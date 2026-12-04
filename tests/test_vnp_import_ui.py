"""Tests for the VNPost statement confirmation UI (cards + keyboards)."""

from src.bot.keyboards import (
    build_vnp_done_keyboard,
    build_vnp_import_keyboard,
    render_vnp_done_card,
    render_vnp_import_card,
)
from src.models.order import Order, OrderStatus
from src.services.delivery_import import StatementMatch


def _order(oid: int, code: str, status=OrderStatus.DA_TAO_DON) -> Order:
    return Order(
        id=oid,
        customer_name="Lê Quang Lượng",
        customer_phone="0912345678",
        shipping_address="Bà Rịa",
        items_text="Băng",
        tracking_code=code,
        status=status,
    )


def _match() -> StatementMatch:
    return StatementMatch(
        matched={
            "CK379298706VN": _order(1, "CK379298706VN"),
            "CJ370922251VN": _order(2, "CJ370922251VN"),
        },
        will_update=[_order(1, "CK379298706VN"), _order(2, "CJ370922251VN")],
        already_delivered=[_order(3, "CJ372415805VN", OrderStatus.DA_GIAO)],
        terminal_skipped=[_order(4, "CJ372435274VN", OrderStatus.BOM_HANG)],
        missing_codes=["KHONGCO123VN"],
    )


def test_import_card_shows_counts_and_pending_rows():
    card = render_vnp_import_card("bao-cao.xls", _match(), {1, 2})

    assert "BÁO CÁO GIAO HÀNG COD" in card
    assert "Sẽ báo <b>giao thành công</b>: <b>2</b> đơn" in card
    assert "#1 ·" in card and "<code>CK379298706VN</code>" in card
    assert "KHONGCO123VN" in card


def test_import_keyboard_has_copy_button_per_order():
    kb = build_vnp_import_keyboard(_match(), {1, 2})
    copies = [
        btn
        for row in kb.inline_keyboard
        for btn in row
        if btn.copy_text is not None
    ]
    codes = [c.copy_text["text"] for c in copies]

    assert codes == ["CK379298706VN", "CJ370922251VN"]
    for btn in copies:
        assert btn.callback_data is None


def test_import_keyboard_has_per_order_and_accept_all():
    kb = build_vnp_import_keyboard(_match(), {1, 2})
    data = [btn.callback_data for row in kb.inline_keyboard for btn in row]

    assert "vnp:ok:1" in data and "vnp:no:1" in data
    assert "vnp:ok:2" in data
    assert "vnp:all" in data
    assert "vnp:cancel" in data


def test_import_keyboard_after_accepting_one_drops_its_row():
    kb = build_vnp_import_keyboard(_match(), {2})
    data = [btn.callback_data for row in kb.inline_keyboard for btn in row]

    assert "vnp:ok:1" not in data
    assert "vnp:all" in data  # still pending #2


def test_import_keyboard_without_pending_hides_accept_all():
    kb = build_vnp_import_keyboard(_match(), set())
    data = [btn.callback_data for row in kb.inline_keyboard for btn in row]

    assert "vnp:all" not in data
    assert data == ["vnp:cancel"]


def test_done_card_reports_updated_and_skipped():
    card = render_vnp_done_card(
        [_order(1, "CK379298706VN", OrderStatus.DA_GIAO)], 1, _match()
    )

    assert "ĐÃ CẬP NHẬT 1 ĐƠN" in card
    assert "bỏ qua 1 đơn" in card
    assert "CK379298706VN" in card
    assert build_vnp_done_keyboard().inline_keyboard[0][0].callback_data == "vnp:close"
