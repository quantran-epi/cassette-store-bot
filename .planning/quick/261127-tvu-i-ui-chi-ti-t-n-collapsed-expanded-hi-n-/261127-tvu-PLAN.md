---
phase: quick-261127-tvu
plan: 01
type: execute
wave: 1
depends_on: []
autonomous: true
requirements:
  - QUICK-261127-TVU
files_modified:
  - src/bot/keyboards.py
  - src/bot/handlers/callbacks.py
  - tests/test_orders_ui.py
  - tests/test_quick_order_delete_and_shipping.py
  - tests/test_status_suggestions.py
must_haves:
  truths:
    - "Collapsed and expanded order detail keyboards show two fixed status buttons in one row: 📦 Đã đóng gói and ✅ Đã giao thành công"
    - "A fixed status button is omitted when the order already has that exact status"
    - "Collapsed keyboard has no photo button; expanded keyboard keeps 🖼️ Xem N ảnh beside ➕ Gửi thêm ảnh in the photo row"
    - "User-facing shipping labels read 🚚 Tạo mã đơn, 📑 Đã tạo mã đơn, and HỖ TRỢ TẠO MÃ ĐƠN; callback ship_helper and enum DA_TAO_DON stay unchanged"
    - "Existing ord_st confirmation flow (including sensitive DA_GIAO confirmation) remains intact"
  artifacts:
    - path: src/bot/keyboards.py
      provides: "Fixed status row, collapsed photo removal, renamed status/shipping labels"
      exports: ["build_order_detail_keyboard", "STATUS_NAMES", "NEXT_STATUS_MAP", "get_suggested_next_statuses", "build_shipping_helper_card"]
    - path: src/bot/handlers/callbacks.py
      provides: "Renamed post-creation shipping button label"
    - path: tests/test_orders_ui.py
      provides: "Assertions for fixed row, hidden current status, collapsed photo removal, expanded photo row"
    - path: tests/test_quick_order_delete_and_shipping.py
      provides: "Renamed shipping labels in keyboard/card/handler assertions"
    - path: tests/test_status_suggestions.py
      provides: "Old-label guard for DA_TAO_DON suggestions"
  key_links:
    - from: "src/bot/keyboards.py::build_order_detail_keyboard"
      to: "src/bot/handlers/order_actions.py::handle_order_status_callback"
      via: "ord_st:<order_id>:DA_DONG_GOI and ord_st:<order_id>:DA_GIAO callback_data"
      pattern: "ord_st:"
    - from: "src/bot/handlers/callbacks.py success keyboard and src/bot/keyboards.py::build_shipping_helper_card"
      to: "ord_act:ship_helper:<order_id>"
      via: "renamed visible label only; callback_data unchanged"
      pattern: "ship_helper"
---

# Quick Task: Đổi UI chi tiết đơn — 2 nút trạng thái cố định

## Goal

Thay dòng gợi ý trạng thái tiếp theo bằng hai nút cố định 📦 Đã đóng gói / ✅ Đã giao thành công trên cả chế độ thu gọn và mở rộng, ẩn nút trùng trạng thái hiện tại. Dời nút xem ảnh vào "Thao tác khác", đồng bộ tên gọi "Tạo mã đơn" / "Đã tạo mã đơn" trên toàn bộ nhãn hiển thị. Không đổi callback, enum, schema hay luồng xác nhận.

## Decision notes (Claude's discretion)

- Giữ `NEXT_STATUS_MAP` nguyên vẹn; chỉ ngừng dùng trong `build_order_detail_keyboard`. Map vẫn được test và có thể dùng ở chỗ khác.
- Hai nút cố định nằm trên **một row duy nhất**, sinh trước nhánh `expanded`, nên áp dụng cho cả hai chế độ. Thứ tự: đóng gói rồi giao thành công.
- Nút giao thành công đi qua callback `ord_st` cũ, nên vẫn đi qua modal xác nhận hiện có cho trạng thái nhạy cảm (`SENSITIVE_STATUSES`). Không thêm confirm mới.
- Chế độ thu gọn bỏ hẳn row ảnh; chế độ mở rộng giữ nguyên row ảnh hiện tại (View + "➕ Gửi thêm ảnh") — không tạo row mới.
- Đổi chuỗi hiển thị, không đổi `OrderStatus.DA_TAO_DON.value`, `callback_data="ord_act:ship_helper:<id>"`, hay key `ship_helper`.

## Tasks

### Task 1: Fixed status row + photo placement in `src/bot/keyboards.py`

1. Trong `build_order_detail_keyboard`, thay block `if order.status in NEXT_STATUS_MAP:` (dòng ~232-242) bằng một `status_row` xây từ các cặp `(OrderStatus.DA_DONG_GOI, "📦 Đã đóng gói")` và `(OrderStatus.DA_GIAO, "✅ Đã giao thành công")`. Bỏ entry nếu `order.status == target`; append row khi còn ít nhất một nút; callback `f"ord_st:{order.id}:{target.value}"`.
2. Xoá block photos row trong nhánh `not expanded` (dòng ~246-255). Không đụng photo_row ở nhánh expanded (dòng ~327-342).
3. Đổi nhãn nút shipping ở cả hai nhánh (dòng ~261 và ~359) từ `"🚚 Tạo đơn vận chuyển"` sang `"🚚 Tạo mã đơn"`.

### Task 2: Đồng bộ nhãn "Đã tạo mã đơn" / "Tạo mã đơn"

1. `src/bot/keyboards.py`: `STATUS_NAMES[OrderStatus.DA_TAO_DON]`, nhãn trong `NEXT_STATUS_MAP[OrderStatus.DA_DONG_GOI]`, và hai nhãn `DA_TAO_DON` trong `get_suggested_next_statuses` đều thành `"📑 Đã tạo mã đơn"`. Tiêu đề thẻ trong `build_shipping_helper_card` thành `"🚚 <b>HỖ TRỢ TẠO MÃ ĐƠN #{order.id}</b>"`.
2. `src/bot/handlers/callbacks.py` (~dòng 335): nhãn nút success card thành `"🚚 Tạo mã đơn"`, giữ nguyên `callback_data=f"ord_act:ship_helper:{order_id}"`.

### Task 3: Cập nhật test và chạy verification

1. `tests/test_orders_ui.py::test_build_order_detail_keyboard_copy_buttons_and_callbacks`: thay assertion `ord_st:101:DANG_LAM` bằng `ord_st:101:DA_DONG_GOI` và `ord_st:101:DA_GIAO`, kiểm tra hai nút cùng một row và text đúng; đổi `assert "ord_act:view_photo:101" in flat_collapsed` thành assert nút này **vắng mặt** ở collapsed nhưng **có mặt** ở expanded, nằm cùng row với `ord_act:add_photo:101`. Thêm parametrized case cho `DA_DONG_GOI` và `DA_GIAO`: nút tương ứng bị ẩn, nút kia còn lại.
2. `tests/test_quick_order_delete_and_shipping.py`: đổi docstring/nhãn kỳ vọng sang "Tạo mã đơn", `"HỖ TRỢ TẠO MÃ ĐƠN #88"`, và assertion ở handler success card. Giữ assertion callback `ord_act:ship_helper:99` / `:88`.
3. `tests/test_status_suggestions.py`: thêm assert `"📑 Đã tạo mã đơn"` trong labels của suggestions cho `DANG_LAM` và `DA_DONG_GOI`; assert không còn `"📑 Đã tạo đơn ship"`.
4. Rà soát lại các test còn lại (đặc biệt `tests/test_notes_maintenance_notifications_reminders.py`, `tests/test_order_search.py`) nếu có assert nhãn/callback cũ; chỉ sửa assertion bị ảnh hưởng bởi task 1-2.

## Verification

- Focused: `.venv/bin/python -m pytest -q tests/test_orders_ui.py tests/test_quick_order_delete_and_shipping.py tests/test_status_suggestions.py`
- Full: `.venv/bin/python -m pytest -q`
- Lint: `.venv/bin/ruff check src/bot/keyboards.py src/bot/handlers/callbacks.py tests/test_orders_ui.py tests/test_quick_order_delete_and_shipping.py tests/test_status_suggestions.py`
- Ripgrep guard: không còn cụm `"Tạo đơn vận chuyển"`, `"Đã tạo đơn ship"`, `"HỖ TRỢ TẠO ĐƠN VẬN CHUYỂN"` trong `src/` và `tests/`.

## Success criteria

- Hai trạng thái cố định xuất hiện đúng một row ở cả collapsed/expanded, ẩn đúng nút trùng trạng thái hiện tại.
- Collapsed không còn nút xem ảnh; expanded giữ xem ảnh cạnh gửi thêm ảnh.
- Mọi nhãn user-facing đổi theo yêu cầu; callback và enum giữ nguyên; `rg` guard sạch.
- Full pytest pass (báo riêng failure baseline không liên quan, không sửa ngoài scope).
