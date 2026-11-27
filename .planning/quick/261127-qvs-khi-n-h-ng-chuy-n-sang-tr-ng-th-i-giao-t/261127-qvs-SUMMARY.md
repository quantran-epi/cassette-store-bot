---
phase: quick-261127-qvs
plan: 01
type: execute
subsystem: notifications
tags: [delivered-order, admin-broadcast, rbac, telegram]
dependency_graph:
  requires: []
  provides: [delivered-order-admin-notification]
  affects: [src/services/notifications.py, src/bot/handlers/order_actions.py, src/bot/handlers/callbacks.py, src/bot/handlers/bulk_status.py]
tech_stack:
  added: []
  patterns: [lazy-import-in-handler, admin-role-recipient-resolution, html-escaped-broadcast]
key_files:
  created: [tests/test_delivered_notification.py]
  modified: [src/services/notifications.py, src/bot/handlers/order_actions.py, src/bot/handlers/callbacks.py, src/bot/handlers/bulk_status.py]
decisions:
  - "Recipients sourced only from admin_users via get_admin_user_ids (ADMIN/SUPER_ADMIN), never whitelist — avoids leaking customer PII to STAFF."
  - "Performer excluded via Telegram-derived user id; no callback-data values used for exclusion."
  - "Helper catches admin-ID lookup failure and returns 0; status write always precedes any send."
metrics:
  duration: ~2m
  completed_date: "2026-11-27"
  task_count: 3
  file_count: 5
---

# Quick Task 261127-qvs: Notify admins when an order is delivered Summary

Added DA_GIAO admin-only broadcast: escaped Vietnamese order card with one-tap `ord_v:<id>` view button, wired into all three status-transition paths (button, LLM mutation confirm, bulk confirm).

## What happened

- **Task 1 (TDD):** RED test commit `75500e9`; GREEN helper commit `036d69c`. Added `format_order_delivered_broadcast` and `broadcast_order_delivered_notification` to `src/services/notifications.py`. Recipients resolved via `get_admin_user_ids(db)`, deduped, performer excluded; DB-lookup errors logged and return `0`. All dynamic fields `html.escape`d; amounts use `350.000 đ` convention; tracking code falls back to `(Chưa cập nhật mã)`.
- **Task 2:** Commit `0679b2e`. Lazy-imported and awaited helper in the three DA_GIAO branches, immediately before existing milestone checks, using post-write snapshots. Bulk path refetches each updated order inside the existing `async with db_ctx` block. No top-level imports, schema, keyboard, or whitelist changes.
- **Task 3:** Focused tests in `tests/test_delivered_notification.py`: formatter escaping/fields, role-filtered target resolution with view button, explicit `admin_ids` two-order four-send case, and full `handle_order_status_callback` path (admin 101 only; staff 103 and performer 999 excluded; DB status committed).

## Verification

- `.venv/bin/python -m pytest -q tests/test_delivered_notification.py` — 4 passed
- `.venv/bin/python -m pytest -q` — 679 passed, 0 failed
- `.venv/bin/ruff check` on all 5 changed files — clean
- `grep` confirms one helper call in each of the three DA_GIAO branches

TDD gate: `test(quick-261127-qvs): ...` precedes `feat(quick-261127-qvs): ...` in git log. Compliant.

## Deviations from Plan

None — plan executed as written.

## Threat flags

None — no new endpoints, auth paths, file access, or schema changes. Recipient filtering, escaping, performer exclusion, and failure isolation match the plan's mitigations T-QVS-02/03/04.

## Commits

| Hash | Message |
|------|---------|
| `75500e9` | test(quick-261127-qvs): add failing tests for delivered-order broadcast |
| `036d69c` | feat(quick-261127-qvs): add delivered-order formatter and admin broadcast helper |
| `0679b2e` | feat(quick-261127-qvs): notify admins on all three DA_GIAO transitions |

## Self-Check: PASSED

- Files present: `src/services/notifications.py`, `src/bot/handlers/order_actions.py`, `src/bot/handlers/callbacks.py`, `src/bot/handlers/bulk_status.py`, `tests/test_delivered_notification.py`
- Commits `75500e9`, `036d69c`, `0679b2e` present in git log
- No unexpected tracked-file deletions in commits
