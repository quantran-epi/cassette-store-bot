"""VNPost COD statement import: match tracking codes to orders and mark them delivered.

Statement lines are COD-collected deliveries, so every matched order becomes DA_GIAO.
Orders already delivered or in a terminal state (BOM_HANG/HUY_DON) are left alone.
"""

from dataclasses import dataclass, field

import aiosqlite

from src.db.orders import (
    ACTIVE_MUTATION_STATUSES,
    bulk_update_order_status,
    find_orders_by_tracking_codes,
    get_order_by_id,
)
from src.models.order import Order, OrderStatus


@dataclass
class StatementMatch:
    """Result of matching a statement's codes against the store."""

    matched: dict[str, Order] = field(default_factory=dict)  # code -> order
    will_update: list[Order] = field(default_factory=list)  # active status
    already_delivered: list[Order] = field(default_factory=list)
    terminal_skipped: list[Order] = field(default_factory=list)  # bom/huỷ
    missing_codes: list[str] = field(default_factory=list)

    def summary_line(self) -> str:
        return (
            f"{len(self.matched)} đơn khớp · {len(self.will_update)} sẽ chuyển thành Đã giao "
            f"· {len(self.already_delivered)} đã giao rồi "
            f"· {len(self.terminal_skipped)} bom/huỷ (bỏ qua) "
            f"· {len(self.missing_codes)} mã lạ"
        )


async def match_statement_codes(
    db: aiosqlite.Connection, codes: list[str]
) -> StatementMatch:
    """Match statement codes to orders and split them by what the import will do."""
    orders = await find_orders_by_tracking_codes(db, codes)
    by_code = {(o.tracking_code or "").strip().upper(): o for o in orders}

    result = StatementMatch()
    active = set(ACTIVE_MUTATION_STATUSES)
    for code in codes:
        order = by_code.get(code.upper())
        if order is None:
            result.missing_codes.append(code)
            continue
        result.matched[code.upper()] = order
        if order.status == OrderStatus.DA_GIAO:
            result.already_delivered.append(order)
        elif order.status.value in active:
            result.will_update.append(order)
        else:
            result.terminal_skipped.append(order)
    return result


async def apply_delivered(
    db: aiosqlite.Connection,
    order_ids: list[int],
    user_id: int | None = None,
    user_name: str | None = None,
) -> tuple[list[int], list[Order]]:
    """Mark the given orders DA_GIAO; returns (updated ids, refreshed orders)."""
    # bulk_update_order_status handles at most 20 ids per call; a COD statement can
    # carry more, and silently dropping the rest would leave them undelivered.
    updated_ids: list[int] = []
    for start in range(0, len(order_ids), 20):
        updated_ids.extend(
            await bulk_update_order_status(
                db,
                order_ids[start : start + 20],
                OrderStatus.DA_GIAO,
                user_id=user_id,
                user_name=user_name,
            )
        )
    if not updated_ids:
        return [], []
    refreshed: list[Order] = []
    for oid in updated_ids:
        order = await get_order_by_id(db, oid)
        if order is not None:
            refreshed.append(order)
    return updated_ids, refreshed
