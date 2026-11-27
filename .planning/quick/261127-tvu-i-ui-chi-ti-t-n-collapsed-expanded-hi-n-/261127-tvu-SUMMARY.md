---
phase: quick-261127-tvu
plan: 01
type: execute
status: complete
completed_at: 2026-11-27T21:40:00+07:00
commits:
  - f6d0115
  - 1bc38e0
  - b00708b
---

# Quick Task Summary: Đổi UI chi tiết đơn — 2 nút trạng thái cố định

## What was done

### Task 1 — Fixed status row + photo placement
`build_order_detail_keyboard` now builds one shared status row before the `expanded` branch with two buttons: 📦 Đã đóng gói (`ord_st:<id>:DA_DONG_GOI`) and ✅ Đã giao thành công (`ord_st:<id>:DA_GIAO`). A button is skipped when it matches `order.status`. Removed the photos row from collapsed mode; expanded mode keeps 🖼️ Xem N ảnh beside ➕ Gửi thêm ảnh.

### Task 2 — Renamed shipping labels
`STATUS_NAMES[DA_TAO_DON]`, `NEXT_STATUS_MAP[DA_DONG_GOI]`, both `DA_TAO_DON` entries in `get_suggested_next_statuses` now read "📑 Đã tạo mã đơn". Shipping action buttons read "🚚 Tạo mã đơn" in both keyboard modes and the post-creation success card; helper card header reads "🚚 HỖ TRỢ TẠO MÃ ĐƠN #<id>". Callback data (`ord_act:ship_helper:<id>`) and enum values unchanged.

### Task 3 — Tests and verification
Updated `tests/test_orders_ui.py` to assert the two-button row, its texts and placement in both modes, absent collapsed photo button, expanded photo row, and per-status button hiding. Updated shipping-label assertions in `tests/test_quick_order_delete_and_shipping.py`; added renamed-label guards in `tests/test_status_suggestions.py`.

## Verification

- Focused: 81 passed (`tests/test_orders_ui.py tests/test_quick_order_delete_and_shipping.py tests/test_status_suggestions.py`)
- Full: 682 passed (`.venv/bin/python -m pytest -q`)
- Lint: `ruff check` passed on all five touched files
- Ripgrep: no production/test assertion uses the retired labels; two negative guards intentionally contain "📑 Đã tạo đơn ship"

## Commits

| Task | Commit | Files |
| --- | --- | --- |
| 1 | `f6d0115` | `src/bot/keyboards.py` |
| 2 | `1bc38e0` | `src/bot/keyboards.py`, `src/bot/handlers/callbacks.py` |
| 3 | `b00708b` | three test files |

## Deviations

- Restacked commits into three atomic code-only commits after initial combined commits; final tree byte-identical to verified version.
- No `STATE.md` or `ROADMAP.md` edits (orchestrator handles docs). No push.
