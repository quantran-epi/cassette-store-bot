"""Tests for VNPost COD statement parsing and the delivery import service."""

import pytest

from src.db.customers import create_customer
from src.db.orders import create_order, get_order_by_id
from src.models.customer import Customer
from src.models.order import Order, OrderStatus
from src.services.delivery_import import apply_delivered, match_statement_codes
from src.services.delivery_statement import extract_tracking_codes, parse_statement

HEADER = [
    "Số hiệu bưu gửi",
    "Số hiệu giao dịch",
    "Số tiền COD",
    "Cước chuyển phát",
    "Cước thu chi hộ",
    "Ngày tạo",
    "Tên người nhận",
    "Địa chỉ người nhận",
    "Họ tên người gửi",
    "Địa chỉ người gửi",
]


def test_extract_codes_uses_header_column():
    rows = [
        HEADER,
        ["CK379298706VN", "673194961608", 120000.0, 21562.0, 0.0, "27/11/2026 00:34:02",
         "Anh Phương", "Hải Phòng", "Trần Quý Thành", "Hưng Yên"],
        ["CJ370922251VN", "673597273957", 330000.0, 21562.0, 0.0, "01/12/2026 00:32:44",
         "Lê Quang Lượng", "Bà Rịa", "Trần Quý Thành", "Hưng Yên"],
    ]
    assert extract_tracking_codes(rows) == ["CK379298706VN", "CJ370922251VN"]


def test_extract_codes_dedupes_and_skips_junk():
    rows = [
        HEADER,
        ["CK379298706VN"],
        ["CK379298706VN"],
        ["không phải mã"],
        ["", None],
        ["CH374602757VN"],
    ]
    assert extract_tracking_codes(rows) == ["CK379298706VN", "CH374602757VN"]


def test_extract_codes_without_header_scans_cells():
    rows = [["Báo cáo COD"], ["mã: CK379298706VN", "ghi chú"]]
    assert extract_tracking_codes(rows) == ["CK379298706VN"]


def test_parse_statement_rejects_unknown_extension():
    with pytest.raises(ValueError):
        parse_statement(b"", "bang.csv")


async def _seed_orders(db) -> dict[str, int]:
    cust_id = await create_customer(
        db,
        Customer(name="Khách", phones=["0900000001"], addresses=["Hà Nội"]),
    )
    codes = {
        "CK379298706VN": OrderStatus.DA_TAO_DON,
        "CJ370922251VN": OrderStatus.DA_TAO_DON,
        "CJ372415805VN": OrderStatus.DA_GIAO,
        "CJ372435274VN": OrderStatus.BOM_HANG,
    }
    ids: dict[str, int] = {}
    for code, status in codes.items():
        ids[code] = await create_order(
            db,
            Order(
                customer_id=cust_id,
                customer_name="Khách",
                customer_phone="0900000001",
                shipping_address="Hà Nội",
                items_text="Băng",
                tracking_code=code,
                status=status,
            ),
        )
    return ids


async def test_match_statement_splits_by_action(test_db):
    ids = await _seed_orders(test_db)
    codes = [
        "CK379298706VN",  # active -> will_update
        "CJ370922251VN",  # active -> will_update
        "CJ372415805VN",  # already delivered
        "CJ372435274VN",  # bom -> terminal skipped
        "KHONGCO123VN",  # missing
    ]
    match = await match_statement_codes(test_db, codes)

    assert {o.tracking_code for o in match.will_update} == {"CK379298706VN", "CJ370922251VN"}
    assert [o.tracking_code for o in match.already_delivered] == ["CJ372415805VN"]
    assert [o.tracking_code for o in match.terminal_skipped] == ["CJ372435274VN"]
    assert match.missing_codes == ["KHONGCO123VN"]
    assert match.matched["CK379298706VN"].id == ids["CK379298706VN"]


async def test_apply_delivered_marks_only_given_ids(test_db):
    ids = await _seed_orders(test_db)
    updated, refreshed = await apply_delivered(
        test_db, [ids["CK379298706VN"]], user_id=1, user_name="Admin"
    )

    assert updated == [ids["CK379298706VN"]]
    assert refreshed[0].status == OrderStatus.DA_GIAO
    untouched = await get_order_by_id(test_db, ids["CJ370922251VN"])
    assert untouched.status == OrderStatus.DA_TAO_DON


async def test_apply_delivered_handles_more_than_twenty_orders(test_db, monkeypatch):
    """A statement can list >20 matched orders; branch 20-limit must not drop the rest."""
    from src.db.customers import create_customer
    from src.db.orders import create_order
    from src.models.customer import Customer
    from src.models.order import Order, OrderStatus

    cust = await create_customer(
        test_db, Customer(name="Khách", phones=["0900000009"], addresses=["Hà Nội"])
    )
    ids = []
    for i in range(25):
        ids.append(
            await create_order(
                test_db,
                Order(
                    customer_id=cust,
                    customer_name="Khách",
                    customer_phone="0900000009",
                    shipping_address="Hà Nội",
                    items_text="Băng",
                    tracking_code=f"CJ{i:09d}VN",
                    status=OrderStatus.DA_TAO_DON,
                ),
            )
        )

    updated, refreshed = await apply_delivered(test_db, ids)

    assert len(updated) == 25 and len(refreshed) == 25
