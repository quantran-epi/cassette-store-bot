# cassette-store bot — CONTEXT

**Đọc file này trước khi làm bất cứ gì.** Đây là context chính thức, không phải lịch sử chat.

## Trạng thái (2026-12-05 00:05)

- Goal: bot Telegram bán cassette chạy 24/7, tự phát hiện + sửa lỗi bóc tách đơn.
- Status: **running** — pid **85391**, `Application started` lúc 2026-12-05 00:01:53.
- Git: `origin/main` @ **`997e100`**.
- Watcher: `scripts/watch-incidents.sh`, task `by78r1oux`, pid 85737.

### Sự cố 2026-12-04T23:59:06 — `ValueError: no active connection` (đã sửa, `997e100`)

Sếp gửi file COD thật + bấm **Nhận tất cả** (`vnp:all`) → callback ném lỗi.

Nguyên nhân gốc: `handle_vnp_statement` dựng state trong `async with db_ctx`, lưu connection
vào `state["db"]`; scope đóng khi handler return → callback dùng lại connection đã chết.
KHÔNG liên quan `CopyTextButton`/PTB 22.

Sửa: `_apply()` trong `src/bot/handlers/vnp_import.py` tự mở `_get_active_db_context(context)`,
không lưu connection vào `user_data`. Thêm nhánh lỗi: `report_incident(stage="vnp_import_apply")`
+ nhắn user lời đơn giản (`_VNP_FAILED_TEXT`), dùng cho cả `vnp:all`, Nhận từng đơn, Huỷ-cuối
(đều đi qua `_finish`/`_apply`).

Không ghi nửa chừng: đơn #843/#845 vẫn `DA_TAO_DON`, `order_history` 0 dòng sau 16:50 UTC.

Verify: `tests/test_vnp_import_callback.py` (3 test, có test tái hiện đúng incident);
`pytest tests -q` → **736 passed**; ruff sạch. Chạy thật `vnp:all` trên **bản copy DB prod**
(với connection giữ mở đúng như runtime): 2 đơn → `DA_GIAO`, card "ĐÃ CẬP NHẬT 2 ĐƠN THÀNH CÔNG",
không có nhánh lỗi.
Đã gửi sếp tin mời bấm lại (chat <owner-chat-id>) bằng lời đơn giản.
- `logs/incidents.jsonl`: 9 dòng, tất cả resolved. 0 incident mới trong ~25h.
- **Watch: bash watcher, KHÔNG dùng Monitor** (sếp yêu cầu; Monitor 30 phút re-arm tốn 1 lượt LLM).
  Script: **`scripts/watch-incidents.sh`** (đã chuyển từ `.claude/` vào repo theo yêu cầu sếp,
  commit `7c510b1`). Đang chạy background task `bo2mp0ide`, **pid 82213**,
  lock `/tmp/cassette-incident.offset.lock`.
  - poll 10s; offset lưu đĩa `inode size` ở `/tmp/cassette-incident.offset`;
  - 1-writer lock mkdir+pid, lock cũ pid chết tự thu hồi, trap dọn khi exit;
  - file mới inode / bị truncate → đọc lại từ đầu file mới; dòng trắng không wake;
  - in dòng mới rồi `exit 0` → harness wake. **Exit xong phải chạy lại ngay.**
  - Test đã chạy 10 case (fresh silent, append prints, rerun silent, second copy exits,
    stale lock reclaimed, lock cleaned, new inode re-read, append-only-new, blank no-wake,
    in-place truncate re-read): tất cả PASS.
- Git: `origin/main` @ **`67df6a3`** — feat(vnpost). Working tree chỉ còn `.workspace/` (untracked).

### Tính năng VNPost COD statement import (đã push + live)

- `67df6a3`. Sếp đã duyệt nguyên văn UI copy/nút ngày 2026-12-04.
- Sếp chốt: chỉ VNPost; mọi dòng = đã giao thành công; chỉ ADMIN; xác nhận từng đơn
  (Nhận/Huỷ) + all (Nhận tất cả / Huỷ bỏ); mã lạ chỉ báo danh sách.
- Files: mới `src/services/delivery_statement.py`, `src/services/delivery_import.py`,
  `src/bot/handlers/vnp_import.py`, `tests/test_delivery_import.py`, `tests/test_vnp_import_ui.py`;
  sửa `src/bot/keyboards.py`, `src/bot/app.py`, `src/bot/handlers/orders.py`, `pyproject.toml`
  (+xlrd==2.0.1, +openpyxl==3.1.5).
- Chạy thật với DB prod (chỉ đọc, chưa ghi): 9/9 mã khớp, **2 đơn sẽ chuyển** (#845 CJ370922614VN,
  #843 CJ370922251VN), 7 đã giao, 0 mã lạ. Test trên bản copy DB: ghi đúng 2 đơn → DA_GIAO,
  chạy lại lần 2 = no-op.
- `pytest tests -q` → **732 passed**; ruff file đã sửa sạch.
- CHƯA ghi đơn thật nào vào DB prod — chờ ADMIN gửi file qua Telegram để chạy thật lần đầu.

### Trạng thái cũ (2026-12-03) — giữ để tham chiếu

- pid 47279, `Application started` lúc 2026-12-03 22:53:46. Monitor cũ `b0fsthe46`.
- Hôm 2026-12-04 00:26:08 có 1 `NetworkError: httpx.ConnectError` DNS (nodename nor servname) trong
  error handler → đã đúng luật `_is_transient_error`: chỉ WARNING, không tạo incident, không báo ai.
  Bot tự hồi (getUpdates 200 OK ngay sau đó). Không cần sửa.
- Code: đã commit + push `origin/main` @ `c6fc5eb`. Working tree chỉ có `.workspace/` (untracked).
- Sự cố 2026-12-03 21:39 đã sửa + push; sếp đã nhận báo cáo qua Telegram.

## Quyết định đã chốt (kèm lý do)

- **Failover thay vì degrade.** Khi model 403/404/quota → chuyển model còn sống, retry 1 lần,
  rồi mới fallback regex. Lý do: regex chỉ vớt được SĐT, mất tên/địa chỉ/hàng/tiền — không phải fix.
- **Alert chỉ khi trạng thái đổi** (`llm_health_down`). Lý do: gateway sập hoàn toàn sẽ spam
  1 tin/10 phút nếu không dedupe.
- **`kill -TERM`, không `kill -9`.** Lý do: PTB flush shutdown hook; `-9` mất update đang chờ.
- **`bot_pid()` lọc theo cwd.** Lý do: `pgrep -f main.py` match cả `main.py` của project khác
  trên máy này.
- **Không restart bot đang sống.** Lý do: restart làm rơi update Telegram đang xử lý.
- **`.har` không commit.** Lý do: `my.vnpost.vn.har` chứa payload login VNPost thật
  (username/password) và repo GitHub là public.

## File đã sửa (commit `7b4c76d`)

- `src/services/extractor.py` — bóc outermost `{...}`, failover + retry 1 lần
- `src/services/llm_probe.py` — `is_model_unavailable_error`, `pick_working_model`, `failover_active_model`
- `src/services/mutation_extractor.py` — cùng logic fence/prose
- `src/services/incident.py` *(mới)* — `logs/incidents.jsonl`, redact SĐT + bot token, alert admin
- `src/bot/app.py` — job `llm_model_healthcheck` 10 phút, `_alert_admin` nuốt lỗi Telegram
- `src/bot/handlers/ingest.py` — mọi nhánh fail gọi `report_incident`
- `src/bot/handlers/mutation.py` — nhánh fail tương ứng
- `scripts/notify_user.py` *(mới)* — báo user đã sửa xong
- `tests/test_extractor.py`, `tests/test_llm_failover.py` *(mới)*
- `.gitignore` — `logs/`, `*.har`

## Verify đã đo thật

- `.venv/bin/python -m pytest tests -q` → **696 passed** (sau fix `d59192e`)
- `ruff check` trên file đã sửa → **All checks passed** (3 warning cũ ở
  `tests/test_legacy_importer.py`, `tests/test_order_search.py` — không thuộc phạm vi)
- Gateway thật: tách đúng tên / SĐT / địa chỉ / hàng / COD / reminder sau khi failover.
- 2026-12-03 21:33 smoke test model `ocg/deepseek-v4.1-flash`: đủ 6 field
  (<khách>, <phone>, <địa chỉ>, 3 băng Trịnh Công Sơn, COD 250k, reminder 2026-12-04 15:00).
  Tier 1 structured-output fail (model trả fence ```json) → lúc đó tier 2 đỡ được; xem sự cố 21:39 bên dưới.

## Sự cố 2026-12-03 21:39 (đã sửa, commit `d59192e`)

Đơn thật = **order #863**, khách **<khách>** (<phone>), nhân viên **Hà** (tg <tg-id>) nhập.
Lần nhập đầu lúc ~21:39 degrade thành stub chỉ có SĐT và **không vào `logs/incidents.jsonl`** nên
Monitor không fire. Hà nhập lại 21:48 → lưu thành công, **không mất đơn**.

> ĐÍNH CHÍNH: báo cáo đầu tiên ghi khách tên "chị Hoa" — SAI. Đó là chuỗi smoke test của Claude,
> không có trong tin nhắn thật. Đã sửa và đã gửi đính chính cho sếp qua Telegram.

Nguyên nhân gốc (5):
1. `.parse()` raise `ValidationError` mang theo JSON đã trả (bọc fence ```json); code vứt
   payload đó rồi gọi gateway lần 2 → lần 2 timeout. Gateway thật mất 17-50s, timeout cũ 10s.
2. Salvage trả `ExtractedOrder` bình thường → handler hiện card thiếu tên/địa chỉ/hàng,
   không coi là lỗi.
3. Không có `add_error_handler` → exception chỉ ra stdout (`No error handlers are registered`).
4. `query.answer()` không bọc try → query hết hạn giữa handler ném BadRequest, huỷ thao tác.
5. Retry failover gọi thiếu `bot_data` → failover lần 2 vô hiệu.

Đã sửa: parse payload fence tại chỗ; `salvage_only` là `PrivateAttr` (không lọt vào schema/JSON);
incident stage mới `text_extraction_salvage` / `photo_extraction_salvage` / `unhandled_update`;
`LLM_TIMEOUT_SECONDS = 25.0`; `error_handler` đăng ký trong `build_application`;
`query.answer()` bọc `BadRequest`; `bot_data` truyền lại khi retry.

Verify thật: 696 passed, ruff sạch trên file đã sửa, gateway thật **3/3** bóc đủ field
(trước: 1/3). Monitor đã tự fire trên dòng backfill → pipeline file→monitor chạy đúng.

## Quy tắc sếp chốt 2026-12-03 (`f3da8fb`)

Đơn nhập bị lỗi → phải FIX, và **phải báo người nhập biết** để họ nhập lại.
User là người lớn tuổi, không rành công nghệ:
- Lời lẽ đời thường, KHÔNG thuật ngữ/commit sha/tên model/stack trace/mã lỗi.
- Copy tập trung ở `src/services/incident.py`: `USER_RETRY_ORDER`, `USER_RETRY_ACTION`,
  `USER_ORDER_NOT_FIXED`, `USER_RETRY_MUTATION`. Có test chặn jargon.
- Mọi incident ghi `user_chat_id` (người gõ) bên cạnh `chat_id` (nguồn). Đơn do nhân viên
  nhập hộ khách → báo nhân viên, không im lặng.
- Nhánh đã phủ: text (gateway/empty/salvage/no_phone), photo (tương tự), mutation
  (no client/no DB/empty delta), confirm+confirm-mutation DB fail, `error_handler` toàn cục.
- Chỉ báo 1 lần/incident (`mark_notified`).
- **Lỗi mạng transient KHÔNG tạo incident** (`b173986`): `_is_transient_error()` nhận
  `telegram.error.NetworkError`/`TimedOut`/`RetryAfter` và `httpx.TransportError` → chỉ log
  warning, không báo sếp, không nhắn user. Lý do: rớt mạng sẽ spam monitor liên tục.

## Việc dở

- Chưa test end-to-end qua Telegram thật (gửi tin đặt hàng thật vào bot) sau restart.
- Chưa có test cho nhánh `report_incident` khi chính việc ghi file lỗi (đang chỉ log exception).
- Tier 1 `beta.chat.completions.parse` vẫn raise `ValidationError` với model flash (nó bọc fence
  ```json), nhưng từ `d59192e` payload trong exception được parse tại chỗ nên không tốn call thứ 2.

## Bước tiếp theo

1. Chờ Monitor báo incident; xử lý theo mục 3 của skill.
2. Monitor expiry (30 phút) → re-arm + `tail -20 logs/incidents.jsonl` bắt incident trong gap.
3. Xin sếp nhờ khách gửi lại tin đơn thật qua Telegram để xác nhận E2E UI (nút confirm).
4. Cân nhắc bỏ Tier 1 (`.parse()`) với model flash — nó luôn trả fence, Tier 2 gánh 100%.

## Findings mở

- **Gộp lỗi lặp (`c6fc5eb`)**: `src/services/error_storm.py`. ≥5 transient / 5 phút → đúng 1
  incident `network_degraded`; đang mở thì chỉ cộng `repeats`; dedupe 15 phút; yên 2 phút →
  1 dòng `resolved` (duration + total). Exception logic mở ngay lần đầu rồi cộng dồn.
  Job `error_storm_watch` (30s) đóng storm. Không nhắn user cho các incident này.
  Quy tắc đã ghi vào `.claude/skills/cassette-auto-fix-bot/SKILL.md` mục 2.
- Test từng ghi vào `logs/incidents.jsonl` thật (2 dòng `ts: null`) — đã dọn và đã cô lập
  bằng `tmp_path`. `_write_entry` giờ luôn set `ts`.

## Ghi chú môi trường

- Python: `.venv/bin/python` (3.13)
- DB: `cassette_store.db`, key model active: `system_settings.active_model_id`
- Owner Telegram: `TELEGRAM_SUPER_ADMIN_ID` trong `.env` (= <owner-chat-id>)
