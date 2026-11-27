---
phase: quick-261127-qvs
plan: 01
type: execute
wave: 1
depends_on: []
autonomous: true
requirements:
  - QUICK-261127-QVS
files_modified:
  - src/services/notifications.py
  - src/bot/handlers/order_actions.py
  - src/bot/handlers/callbacks.py
  - src/bot/handlers/bulk_status.py
  - tests/test_delivered_notification.py
must_haves:
  truths:
    - "When any order transitions to DA_GIAO (status button, LLM mutation, or bulk change), users with ADMIN or SUPER_ADMIN role receive a Telegram notification naming the order and customer"
    - "STAFF and unranked whitelist users never receive the delivered-order notification"
    - "Notification carries a one-tap 'Xem chi tiết đơn' button using existing ord_v:<id> callback"
    - "A notification delivery failure never blocks or rolls back the status change"
  artifacts:
    - path: src/services/notifications.py
      provides: "format_order_delivered_broadcast and broadcast_order_delivered_notification helpers"
      exports: ["format_order_delivered_broadcast", "broadcast_order_delivered_notification"]
    - path: src/bot/handlers/order_actions.py
      provides: "DA_GIAO notification on single-order status button path"
    - path: src/bot/handlers/callbacks.py
      provides: "DA_GIAO notification on LLM mutation confirm path"
    - path: src/bot/handlers/bulk_status.py
      provides: "DA_GIAO notification on bulk status confirm path"
    - path: tests/test_delivered_notification.py
      provides: "Focused regression tests for formatting, role filtering, and handler wiring"
  key_links:
    - from: "src/bot/handlers/order_actions.py, src/bot/handlers/callbacks.py, src/bot/handlers/bulk_status.py"
      to: "src/services/notifications.py::broadcast_order_delivered_notification"
      via: "lazy import inside DA_GIAO branch, awaited after successful status write"
      pattern: "broadcast_order_delivered_notification"
    - from: "src/services/notifications.py::broadcast_order_delivered_notification"
      to: "src/db/admin.py::get_admin_user_ids"
      via: "async DB query filtering role IN ('SUPER_ADMIN','ADMIN')"
      pattern: "get_admin_user_ids"
    - from: "src/services/notifications.py::broadcast_order_delivered_notification"
      to: "src/services/notifications.py::build_order_view_button"
      via: "reply_markup on each sent message"
      pattern: "build_order_view_button"
user_setup: []
---

# Quick Task: Notify admins when an order is delivered

## Goal

Khi đơn hàng chuyển sang `DA_GIAO` (đã giao thành công) qua bất kỳ luồng nào, gửi tin nhắn thông báo tới mọi user có quyền `ADMIN` hoặc `SUPER_ADMIN`. Không gửi cho `STAFF` hay user không có role. Tận dụng `get_admin_user_ids` và `broadcast_to_whitelist` có sẵn — không thêm dependency, không đổi schema.

## Decision notes (Claude's discretion)

- Performer (người bấm xác nhận) bị loại khỏi danh sách nhận qua `exclude_user_id`, theo convention hiện có của broadcast đóng gói/tạo đơn vận chuyển. Người thao tác đã thấy kết quả trên chính thẻ đơn.
- Nguồn role là bảng `admin_users` qua `get_admin_user_ids(db)` (được seed lúc startup bởi `sync_root_super_admin`), không dùng `whitelist_user_ids` — tránh gửi nhầm cho STAFF.
- Helper tự bắt lỗi khi đọc danh sách admin và trả về `0`; lỗi gửi từng user đã được `broadcast_to_whitelist` xử lý. Status change vì thế không bao giờ bị chặn bởi notification.

<tasks>

<task type="auto" tdd="true">
  <name>Task 1: Delivered-order formatter and admin broadcast helper</name>
  <files>src/services/notifications.py, tests/test_delivered_notification.py</files>
  <behavior>
    - format_order_delivered_broadcast(Order) includes order id, customer name, phone, tracking code, amounts, and escaped user fields
    - broadcast_order_delivered_notification with seeded SUPER_ADMIN(101)/ADMIN(102)/STAFF(103) and exclude_user_id=101 sends only to 102, attaches ord_v button with order id, returns 1
    - explicit admin_ids=[101,102] with two orders sends exactly 4 messages
  </behavior>
  <action>
Add two module-level functions in `src/services/notifications.py`, reusing `DIVIDER`, `broadcast_to_whitelist`, `build_order_view_button`, and `Order` already imported in this file. Add top-level imports of `aiosqlite` and `get_admin_user_ids` from `src.db.admin` (no circular import: `src.db.admin` only imports `src.bot.security` lazily inside a function).

Define `format_order_delivered_broadcast(order: Order, operator_name: str | None = None) -> str`. Follow the exact visual grammar of sibling formatters `format_order_created_broadcast` / `format_order_shipping_label_broadcast`: uppercase bold Vietnamese label line, `DIVIDER`, detail lines, `DIVIDER`, italic closing line. Content in order: heading `✅ <b>ĐƠN HÀNG ĐÃ GIAO THÀNH CÔNG</b> #{order.id}` plus ` (bởi <name>)` when `operator_name` given; `👤 <b>KHÁCH:</b>` with `customer_name` and `(customer_phone)`; `📼 <b>BĂNG CASSETTE:</b>` with `items_text`; `📍 <b>ĐỊA CHỈ:</b>` with `shipping_address`; `🚚 <b>MÃ VẬN ĐƠN:</b>` with `tracking_code` or `<i>(Chưa cập nhật mã)</i>`; `💰 <b>TỔNG TIỀN:</b> <b>{total} đ</b> | 💵 <b>COD:</b> <b>{cod} đ</b>` using the same `f"{n:,} đ".replace(",", ".")` convention; closing `<i>Đơn hàng đã hoàn tất. Cảm ơn bác đã xử lý!</i>`. Apply `html.escape` to every dynamic field including `operator_name`; keep `DIVIDER` and markup literal.

Define `async def broadcast_order_delivered_notification(bot: Bot, db: aiosqlite.Connection, orders: Order | Iterable[Order], exclude_user_id: int | None = None, admin_ids: Iterable[int] | None = None) -> int`. Resolve targets from explicit `admin_ids` when supplied (dedupe via `set`), otherwise `await get_admin_user_ids(db)`; wrap only that DB read in try/except with a `logger.warning` and return `0` on failure. Normalize `orders` into a list. For each order with non-None `id`, call `broadcast_to_whitelist(bot, target_ids, format_order_delivered_broadcast(order), reply_markup=build_order_view_button(order.id), exclude_user_id=exclude_user_id)` and accumulate its returned count. Skip orders with no `id`. Do not mutate `Order` objects; do not write to DB; do not add retry logic beyond what `broadcast_to_whitelist` already does.
  </action>
  <verify>
    <automated>.venv/bin/python -m pytest -q tests/test_delivered_notification.py -k 'format or broadcast'</automated>
  </verify>
  <done>Both helpers importable; formatter output contains ĐÃ GIAO THÀNH CÔNG, order id, customer name, and escaped markup; helper resolves ADMIN/SUPER_ADMIN IDs only and attaches ord_v button.</done>
</task>

<task type="auto">
  <name>Task 2: Wire helper into the three DA_GIAO transitions</name>
  <files>src/bot/handlers/order_actions.py, src/bot/handlers/callbacks.py, src/bot/handlers/bulk_status.py</files>
  <action>
Keep all existing milestone logic untouched; add the notification call immediately before each `check_and_trigger_milestones(...)` call in the existing `DA_GIAO` branches.

In `order_actions.py` inside `handle_order_status_callback` `if target_status == OrderStatus.DA_GIAO:` block, after `updated_order` is available, lazily import `broadcast_order_delivered_notification` and await it with `bot=context.bot`, `db=active_db`, `orders=updated_order`, `exclude_user_id=user.id if user else None`.

In `callbacks.py` inside `handle_mutation_callback` confirmation branch where `new_st == OrderStatus.DA_GIAO` (existing `fresh_order`, `user_id`, `user_name` in scope), lazily import and await with `orders=fresh_order`, `exclude_user_id=user_id`. Place it alongside the existing packed/shipping broadcast block so both use the same confirmed order snapshot.

In `bulk_status.py` inside the `bs:cf` branch guarded by `if target_status == OrderStatus.DA_GIAO and updated_ids:`, lazily import and await with `orders=` a list built by calling the already-imported `get_order_by_id(active_db, oid)` for each `oid` in `updated_ids`, discarding `None` results, and `exclude_user_id=user.id if user else None`. Fetch inside the existing `async with db_ctx as active_db:` block; do not call `_resolve_selected_orders` here because its cached snapshots predate the status write.

No handler should gain a new top-level import of the new helper. Do not change status enum, keyboards, DB schema, or whitelist logic.
  </action>
  <verify>
    <automated>grep -n 'broadcast_order_delivered_notification' src/bot/handlers/order_actions.py src/bot/handlers/callbacks.py src/bot/handlers/bulk_status.py</automated>
  </verify>
  <done>All three DA_GIAO paths call the helper with the post-write order snapshot; no other status path calls it; full test suite still passes.</done>
</task>

<task type="auto" tdd="true">
  <name>Task 3: Focused tests and full verification</name>
  <files>tests/test_delivered_notification.py</files>
  <behavior>
    - Handler integration: DA_GIAO status callback with seeded admin 101, staff 103, performer 999 sends delivered notice to 101 only; DB status is DA_GIAO
    - Formatting test confirms dynamic fields HTML-escaped while bot markup stays intact
    - Explicit admin_ids override with two orders produces exactly 4 sends
  </behavior>
  <action>
Create the test module using the existing in-memory `test_db` fixture from `tests/conftest.py`, `MagicMock`/`AsyncMock` and `User` from `telegram`, plus `create_or_update_admin_user`, `create_order`, `get_order_by_id`, and `handle_order_status_callback`.

Cover: (1) `format_order_delivered_broadcast` output includes order id, customer name, phone, tracking code, both amounts, and `ĐÃ GIAO THÀNH CÔNG`; a customer name containing `<b>&` is escaped while bot markup remains intact. (2) Seed `admin_users` via `create_or_update_admin_user` with one `SUPER_ADMIN` (101), one `ADMIN` (102), one `STAFF` (103); call the helper with an `Order(id=...)` and `exclude_user_id=101`. Assert `bot.send_message` reached exactly `{102}`, text contains the order id, `reply_markup.inline_keyboard[0][0].callback_data == "ord_v:<id>"`, and returned count is `1`. (3) Call the helper with explicit `admin_ids=[101, 102]` and two orders; assert exactly four sends and each order id appears in two messages. (4) Create an order with `status=CHO_LAM`, seed admin 101 and staff 103, build a `CallbackQuery` with `data=f"ord_st:{oid}:DA_GIAO"`, `from_user` id 999, `context.bot_data` with `db`, `whitelist_user_ids={999,101,103}`, and `context.bot` with `AsyncMock.send_message`; call `handle_order_status_callback`. Assert DB status is `DA_GIAO` and delivered notice reached 101 only (staff 103 and performer 999 excluded). No milestone rules exist, so no extra sends.

Run `.venv/bin/python -m pytest -q tests/test_delivered_notification.py`, then full `.venv/bin/python -m pytest -q`, then `.venv/bin/ruff check src/services/notifications.py src/bot/handlers/order_actions.py src/bot/handlers/callbacks.py src/bot/handlers/bulk_status.py tests/test_delivered_notification.py`. Report unrelated baseline failures separately; do not fix unrelated tests.
  </action>
  <verify>
    <automated>.venv/bin/python -m pytest -q tests/test_delivered_notification.py && .venv/bin/ruff check src/services/notifications.py src/bot/handlers/order_actions.py src/bot/handlers/callbacks.py src/bot/handlers/bulk_status.py tests/test_delivered_notification.py</automated>
  </verify>
  <done>Every DA_GIAO entry point covered by direct handler test or explicit helper assertion; STAFF exclusion and 1-tap view button proven; full suite has no new failures; Ruff clean on changed files.</done>
</task>

</tasks>

<threat_model>
## Trust Boundaries

| Boundary | Description |
|----------|-------------|
| Telegram callback -> status handler | Untrusted callback data selects order and target status; existing whitelist + RBAC gates apply |
| DB `admin_users` -> broadcast recipient list | Role column is authoritative for who receives customer PII |
| Bot -> Telegram user chat | Outbound message contains customer name, phone, address, items |

## STRIDE Threat Register

| Threat ID | Category | Component | Disposition | Mitigation Plan |
|-----------|----------|-----------|-------------|-----------------|
| T-QVS-01 | Tampering | `ord_st:<id>:DA_GIAO` and `bs:cf` callbacks | mitigate | Existing `whitelist_gate` + `require_role` in `src/bot/security.py` and the existing sensitive-transition confirm step stay unchanged; no new write path added |
| T-QVS-02 | Information disclosure | `broadcast_order_delivered_notification` | mitigate | Resolve recipients only via `get_admin_user_ids(db)` filtering `role IN ('SUPER_ADMIN','ADMIN')`; never use `whitelist_user_ids`; exclude performer; `html.escape` all customer fields before sending |
| T-QVS-03 | Spoofing | `exclude_user_id` input | mitigate | Pass `update.effective_user.id` / Telegram-derived `user_id`, never a value from callback data or user text |
| T-QVS-04 | Denial of service | Notification failure during status change | mitigate | Helper catches admin-ID lookup failure and returns 0; per-user send failures already caught in `broadcast_to_whitelist`; status write completes before any send |
| T-QVS-SC | Tampering | Package installs | accept | No new packages, installs, or external services in this plan |

</threat_model>

## Verification

- `grep` confirms one helper call in each of the three DA_GIAO branches.
- Focused tests and full suite pass; Ruff clean on changed files.
- Manual sanity (optional, after deploy): mark a test order delivered as STAFF and confirm only ADMIN/SUPER_ADMIN chats receive the message with a working `📦 Xem chi tiết đơn` button.

## Success criteria

- Admin and Super Admin users receive a delivered-order notification on every DA_GIAO path.
- Staff and other whitelist users receive none.
- Notification failure cannot block or undo a status change.
- No schema, dependency, or whitelist changes.

## Output

Write `.planning/quick/261127-qvs-khi-n-h-ng-chuy-n-sang-tr-ng-th-i-giao-t/261127-qvs-SUMMARY.md` when done.
