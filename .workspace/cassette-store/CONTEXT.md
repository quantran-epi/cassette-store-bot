# cassette-store bot — CONTEXT

**Đọc file này trước khi làm bất cứ gì.** Đây là context chính thức, không phải lịch sử chat.

## Trạng thái (2026-12-15 21:24) — 2 việc: callback cũ vnp:all + "Nhận tất cả" chậm

- **Incident 21:04:09 `unhandled_update` BadRequest "Query is too old" (vnp:all, sếp)**:
  bấm nút trên tin cũ; handler gọi query.answer() báo hết phiên → Telegram trả 400.
  Không phải lỗi logic, không mất dữ liệu. Fix **2e51045**: `error_handler` bỏ qua
  BadRequest "Query is too old"/"query id is invalid" (log WARNING, không ghi incident).
- **Sếp báo "NHẬN TẤT CẢ" mất cả phút (951667180)**: đo log thật 21:03:00–21:04:09:
  11 đơn DA_GIAO, DB commit xong 21:03:00 nhưng card chỉ hiện 21:04:09 (68s) vì 26 lượt
  gọi Telegram broadcast từng đơn (sendMediaGroup/sendPhoto/sendMessage/getFile) chạy
  TUẦN TỰ inline trước khi edit card. Fix **34cd8ea**: `_finish` hiện card ngay sau
  commit DB, broadcast + milestone chạy background task (cả nút lẫn text "✅ Nhận tất cả");
  broadcast lỗi chỉ log. Thêm chunk `apply_delivered` mỗi 20 id (bulk_update cắt [:20]).
  Mô phỏng 11 đơn RTT=0.3s: card 0.62s (trước ~7.2s+); thật kỳ vọng ~1s.
- Test: 801 passed, ruff clean. Restart pid cũ 25528 → **pid 95749**, Application started
  21:22:37, 0 ERROR. Watcher đã arm. Còn treo: failover không ghi active_model_id xuống DB.

## Trạng thái (2026-12-14 23:25) — mọi LLM call kèm giờ VN (yêu cầu sếp 951667148)

- Commit **94951d9**. `guard_llm_clock()` trong `src/bot/app.py` bọc
  `chat.completions.create` + `beta.chat.completions.parse` của client dùng chung ⇒ mọi call
  (hiện tại + tương lai) nối thêm system line
  `Thời điểm hiện tại: <YYYY-MM-DD HH:MM> (<thứ>) giờ Việt Nam (UTC+7)`.
- Trước đó thiếu: `intent_router.classify_intent`, `order_search.summarize_search_results`,
  `milestones.suggest_milestone_template` (+ mutation target search không có thời gian).
- Test `tests/test_llm_clock.py` (5) gồm test chặn tạo `AsyncOpenAI` ngoài factory.
  Probe thật: model trả đúng "Thứ 2, 14/12/2026, 23:23". **797 passed**, ruff clean.
- Restart: pid cũ 84262 → **pid 25528**, `Application started` 23:23:25, 0 ERROR.
- Watcher arm lại. Còn treo: failover không ghi `active_model_id` xuống DB (chờ sếp).

## Trạng thái (2026-12-14 21:50) — healthcheck giảm token: ĐÃ LÀM, đã deploy

- Sếp duyệt phương án 1 (951667144). Commit **ad19e83**.
- `interval` 600→**1800s** (144→48 lần/ngày); skip probe nếu `bot_data["last_llm_ok_at"]`
  trong **25 phút** qua và model không ở trạng thái down. Extractor + mutation_extractor
  đóng dấu `last_llm_ok_at` khi bóc tách thành công.
- Failover on-demand giữ nguyên. Ước tính **~407k → ~100k token/ngày**.
- Test: `tests/test_llm_health_skip.py` (5 test). Full suite **792 passed**, ruff clean.
- Restart: pid cũ 98399 SIGTERM → pid mới **84262**. `Application started` 21:47:00, 0 ERROR.
  Job chạy lần đầu 21:48:01 probe 9router OK, interval ghi `[0:30:00]`, next 22:18.
- Còn treo (chờ sếp): failover không ghi `active_model_id` xuống DB.

## Trạng thái (2026-12-14 20:25) — sếp hỏi chi phí healthcheck, ĐANG CHỜ DUYỆT

- Đo thật: `llm_model_healthcheck` = 144 call/ngày, mỗi call **2.824 token** (prompt "hi",
  max_tokens=1, nhưng 9router overhead → 2.823 prompt token) ⇒ **~407k token/ngày**.
- `GET /models` trả 200 miễn phí nhưng KHÔNG đủ để phát hiện chết (20:09: timeout lúc sinh chữ,
  /models vẫn liệt kê model).
- **Đề xuất chờ sếp duyệt:** `interval` 600→1800s + skip nếu có call LLM OK trong 25 phút qua
  (`last_llm_ok_at`) ⇒ ~100k token/ngày (giảm ~75%), vẫn phát hiện chết ≤30 phút. Failover
  on-demand trong `extractor`/`mutation_extractor` vẫn là lưới an toàn chính.
- Chưa sửa gì. Files liên quan: `src/bot/app.py::schedule_llm_health_job`, `llm_health_job_callback`.

## Trạng thái (2026-12-14 20:15) — failover 20:09 đã giải thích cho sếp

- 20:09:23 healthcheck 10 phút: `ocg/deepseek-v4.1-flash` **timeout 8s** → tự chuyển `cc-high`
  (RAM). Probe lại 20:14: **cả 2 model OK** (1.2s / 1.4s). Không phải 401/key/model gỡ.
- 0 incident đơn hàng mới. Bot **pid 98399** (13:48:15), watcher armed.
- Đã trả lời sếp 4 câu (model gì, cc-high là gì, đã khỏi chưa, ảnh hưởng gì) qua coordinator.
- **Vẫn treo chờ sếp duyệt:** failover chỉ đổi RAM, không ghi `active_model_id` vào DB
  (xem mục đầu file "Failover model không ghi DB"). Restart = quay về model cũ.

## Trạng thái (2026-12-14 13:49) — message tra cứu nhầm = NGUYÊN VĂN sếp (`4df2294`)

- Sếp chốt nguyên văn (tele 951667134/135). `USER_LOOKS_LIKE_LOOKUP` (`src/services/incident.py`)
  giờ đúng từng ký tự:
  "Có phải bác đang muốn tra cứu thông tin đơn hàng không:
  🔍 Nếu bác muốn TÌM đơn hàng cũ, bác bấm nút '🔍 Tra cứu đơn' ở dưới màn hình nhé.
  ✍️ Nếu bác muốn TẠO đơn mới, bác nhắn đủ: tên khách + số điện thoại + hàng + tiền"
- Phân nhánh trong `_ask_for_phone_only` (`src/bot/handlers/ingest.py`):
  `looks_like_name_lookup(raw_text)` đúng → nhớ đơn một phần (`await_phone_draft`, 30 phút) rồi
  gửi đúng message trên, `return`. Sai → hỏi SĐT như cũ (`USER_ASK_PHONE`).
- KHÔNG auto-search. Test so khớp nguyên văn bằng `==`. **787 passed**, ruff sạch.
- Bot **pid 98399** (13:48:15). Watcher **pid 98717**. **đã báo user** 8797350555.

## Trạng thái (2026-12-14 13:42) — user đang TRA CỨU, chỉ dẫn bằng lời (`560681a`)

- **Sếp đúng, có bằng chứng DB:** order **#878 "Nguyễn Anh Tú"**, SĐT `0967888009`, địa chỉ
  "tổ 6, phường Đồng Quang, TP. Thái Nguyên". `order_history` cho thấy user `8797350555` (Thành)
  tự đổi #878 → `DA_DONG_GOI` lúc 2026-13-12 14:41 — đang theo dõi đơn này. Các text "Anh tú",
  "Nguyễn anh tú thái nguyên" là chép tên+tỉnh của #878 vào ô chat, không phải tạo đơn mới.
- **Sếp chốt (`560681a`):** KHÔNG đổi routing, KHÔNG auto-search từ text (huỷ `28dbf6e`).
  Tra cứu chỉ qua nút. Chỉ thêm lời chỉ dẫn vào reply khi text trông như tra cứu
  (`USER_LOOKS_LIKE_LOOKUP`): "muốn TÌM đơn cũ → bấm 🔍 Tra cứu đơn; muốn TẠO đơn mới → nhắn đủ
  tên + SĐT + hàng + tiền". Biểu thức nhận diện: `looks_like_name_lookup()` trong
  `src/services/order_search.py` (2–6 từ có nghĩa, không số, không có từ khoá đơn hàng).
- Giữ nguyên: đơn thiếu SĐT nhớ 30 phút + hỏi mỗi SĐT; 1 incident/tin.
- **787 passed**, ruff sạch. Bot **pid 95154** (13:41:23), watcher **pid 95597**.
- **đã báo user** 8797350555.

## Trạng thái (2026-12-14 13:06) — nhập đơn 1-câu-hỏi (`abea43d`) + log rác (`cb8dbf9`)

- User `8797350555` gõ 6 lần / 8 phút: "Anh tú" → "Đơn đã tạo" → "Nguyễn anh tú thái nguyên" ×2,
  lần nào cũng thiếu SĐT.
- **UX fix `abea43d`:** khi thiếu SĐT, bot giữ đơn một phần 30 phút
  (`user_data["await_phone_draft"]`) và chỉ hỏi đúng 1 thứ: "Bác đã ghi: {tên · địa chỉ} — còn thiếu
  mỗi SỐ ĐIỆN THOẠI CỦA KHÁCH… nhắn mỗi số, ví dụ 0901234567". User nhắn `0912345678` →
  `_find_phone_in_text` → khôi phục `ExtractedOrder` → `process_extracted_order` luôn, KHÔNG gọi LLM
  lại. Không nhận ra số thì rơi xuống pipeline bình thường (đơn một phần vẫn giữ nguyên).
- **2 dòng `text_extraction_empty` 13:03:01/13:03:12 KHÔNG phải incident thật** — do chính pytest
  ghi vào log thật (handler test thiếu stub). Probe gateway thật cùng text: 3.8s, 1 call, 0 failover.
  Fix `cb8dbf9`: conftest autouse fixture trỏ `incident.INCIDENT_LOG` vào tmp_path cho mọi test.
  Đã xoá 2 dòng rác + 1 dòng resolved ghi rõ.
- **785 passed**, ruff sạch. Bot **pid 79511**, `Application started` 2026-12-14 13:03:31.
- **đã báo user** 8797350555.
- Re-arm watcher phải chạy 2 lần sau khi append log (lần 1 đọc dòng mới rồi exit; lần 2 mới armed).

## Trạng thái (2026-12-14 13:00) — 2 incident 12:55/12:57 (`5a0802f`, `ea565a8`)

- **"Anh tú" 12:55** — no_phone ĐÚNG (đơn thật thiếu SĐT), reply đã gửi. Lỗi nền: schema từ chối
  `null` ở `total_amount`/`cod_amount`/`payment_method` → answer đúng bị coi là model chết →
  **failover ping-pong 7 vòng, 32 call LLM / 60s**. Fix `5a0802f`: validator null→0 / null→"COD";
  `extract_order_from_text(..., _after_failover=True)` = tối đa 1 retry. Gateway thật: 1 call.
- **"Đơn đã tạo" 12:57** — user tưởng đã lưu. Fix `ea565a8`: `USER_RETRY_ORDER` mở đầu
  "❗ ĐƠN CHƯA ĐƯỢC LƯU"; thêm `don da tao` vào `_STATUS_LIST_PHRASES`.
- **783 passed**, ruff sạch. Bot **pid 77047**, `Application started` 2026-12-14 12:59:08.
- **đã báo user** 8797350555.

## Trạng thái (2026-12-14 09:03) — SẾP CHỐT CUỐI: revert 36a1d8b (`3403011`)

- **Sếp chốt (tele 951667128-130):** user gõ tay "Đơn chờ làm" là **lỗi nhập**, không phải lỗi
  code. "Đơn chờ làm / Đơn đã đóng gói PHẢI thông qua quick action hoặc dùng tính năng tra cứu."
  → **Không route text thành action.**
- **Trạng thái cuối:**
  1. `36a1d8b` đã **revert** (`3403011`): bỏ `resolve_menu_action`, bỏ MessageFilter trong `app.py`,
     `handle_menu_reply` về chữ ký gốc (khớp nguyên văn nhãn có emoji).
  2. Giữ phần tốt của `3b58692`: **1 incident/tin** (`already_reported=True`) + `USER_RETRY_ORDER`
     có **ví dụ điền sẵn**.
  3. Shield `_looks_like_status_list` quay lại (revert khôi phục) — nhưng đổi copy
     `USER_NOT_AN_ORDER`: hướng dẫn **bấm nút "⏳ Đơn chờ làm"/"📦 Đơn đã đóng gói" hoặc "🔍 Tra cứu đơn"**,
     KHÔNG chạy action, KHÔNG gọi LLM, KHÔNG incident.
- **Test:** 3 test mới (1 incident/tin; đơn thiếu SĐT có ví dụ; nhãn danh sách → hướng dẫn nút/tra cứu,
  không gọi LLM) retarget sang hành vi mới. Test e2e "gõ tay chạy action" đã xoá.
  **779 passed**, ruff sạch.
- Bot **pid 91313**, `Application started` 2026-12-14 09:02:38, 0 ERROR. Watcher **pid 91668**, EOF.
- **đã báo user** 8797350555: bấm nút hoặc Tra cứu đơn, không cần gõ chữ; mẫu đơn mới kèm ví dụ.

## Trạng thái (2026-12-14 08:56) — chẩn đoán quick-action (`36a1d8b`, ĐÃ REVERT)

- **Sếp bác bỏ fix 3b58692:** "Đơn chờ làm, Đơn đóng gói là QUICK ACTION, sao lại đưa vào luồng
  bóc tách đơn?" — đúng.
- **Root cause thật:** `handle_menu_reply` (`src/bot/handlers/orders.py`) chỉ so khớp **nguyên văn
  có emoji** (`text == "⏳ Đơn chờ làm"`). Reply Keyboard gửi đúng nhãn đó nên **bấm nút = OK**.
  Nhưng gõ tay `Đơn chờ làm` / `Đơn chưa làm` / `don chua lam` **không khớp** → rơi xuống
  `handle_text_order` → gọi LLM extraction → incident `text_extraction_no_phone`.
- **Fix `36a1d8b`:**
  - `resolve_menu_action()` — bảng alias đã chuẩn hoá (bỏ dấu, khoảng trắng, emoji; `chưa làm`→`chờ làm`).
  - `handle_menu_reply(update, context, action=None)` — nhận action đã resolve; các nhánh so `action`.
  - MessageHandler thứ 2 dùng `telegram.ext.filters.MessageFilter` route nhãn gõ tay vào đúng action.
  - **Gỡ shield `_looks_like_status_list` khỏi ingest** (nó che lỗi: chặn quick action thay vì chạy).
  - `USER_NOT_AN_ORDER` xoá.
- **Test:** `tests/test_e2e_photo_order_card.py` — 5 biến thể gõ tay qua dispatcher thật: gửi card
  "ĐƠN CHỜ LÀM", KHÔNG gọi extractor. Tổng **781 passed**, ruff sạch.
- Bot **pid 87078**, `Application started` 2026-12-14 08:53:53, 0 ERROR. Watcher **pid 87582**, EOF.
- **đã báo user** 8797350555 (lần 2, lời lẽ mới: nhắn "Đơn chờ làm" là mở danh sách ngay).
- Lưu ý diff: 3 file `app.py`, `ingest.py`, `orders.py` gốc là **CRLF** — script rewrite dễ đổi
  thành LF làm diff phình; đã khôi phục CRLF.

## Trạng thái (2026-12-14 08:33) — "Đơn chưa làm" ×3 (chẩn đoán cũ, đã bị sửa bởi mục trên)

- User `8797350555` gõ "Đơn chưa làm" (08:16, 08:19), "Đơn chờ làm" (08:24). Mỗi tin → **2 dòng**
  incident (`text_extraction_no_phone` + `draft_build_no_phone`) và câu trả lời chung chung
  "chưa vào được máy" → user không biết thiếu gì, gửi lại y nguyên.
- Fix 3 tầng:
  1. `process_extracted_order(..., already_reported=True)` — handler đã ghi incident thì không ghi lần 2.
  2. `USER_RETRY_ORDER` có **ví dụ điền sẵn** (`Chị Lan 0901234567, 2 băng Tuấn Vũ, 250k, giao Hà Nội`).
  3. `_looks_like_status_list()` chặn cụm menu không có số ("đơn chờ/chưa làm", "đơn đã đóng gói", …)
     **trước khi gọi LLM** → trả `USER_NOT_AN_ORDER` (hướng dẫn + chỉ nút "⏳ Đơn chờ làm").
     Không gọi gateway, không incident.
- Verify: **779 passed**, ruff sạch. Tests mới: 1 incident/tin, ví dụ trong reply, cụm menu không gọi LLM.
- Bot **pid 78048**, `Application started` **2026-12-14 08:32:40**. Watcher **pid 78616**, offset EOF.
- Đã báo user 8797350555 bằng lời đơn giản + ví dụ. Đã append dòng `resolved` cho 3 mốc 08:16/08:19/08:24.

## Trạng thái (2026-12-13 23:55) — session monitor dựng lại

- Bot **pid 29845**, `Application started` **2026-12-13 21:14:35**, 0 ERROR từ đó, getUpdates 200 OK.
- Watcher incident: **pid 87023** (bash background task), EOF `46316405 14024`, lock `/tmp/cassette-incident.offset.lock`.
- 0 incident mới hôm nay. Các dòng `resolved: false` cũ (12-03→12-05) là lịch sử, không phải sự cố đang mở.
- **Chrome khi khởi động KHÔNG phải bot** (sếp hỏi, tin 951667124): plugin `chrome-devtools-mcp`
  bật scope user → mọi session Claude tự spawn Chrome riêng (`~/.cache/chrome-devtools-mcp`).
  `main.py`/`src/`/`scripts/` không gọi chrome/browser. Đã tắt plugin **scope project** cho
  cassette-store (`.claude/settings.json`, gitignored) + kill Chrome automation pid 87490.
  Project khác vẫn bật scope user; muốn tắt toàn máy: `claude plugin disable chrome-devtools-mcp --scope user`.
  Đừng dùng Chrome devtools trong project này nữa; screenshot thủ công nếu cần.

## Việc ĐANG CHỜ SẾP DUYỆT (KHÔNG được sửa khi chưa duyệt)

**Failover model không ghi DB** — mức độ ảnh hưởng:

- Chỗ sai: `failover_active_model()` (`src/services/llm_probe.py:72`) lấy `db = bot_data.get("db")`,
  fallback `app_context.db`. Runtime `main.py` gọi `build_application(settings)` với `db=None` →
  `bot_data["db"]` và `app_context.db` **đều là `None`** → khối `set_setting(db, "active_model_id", …)`
  bị bỏ qua im lặng (không lỗi, không log).
- Ai dùng: `llm_model_healthcheck` (job 10 phút, `src/bot/app.py::llm_health_job_callback`), plus
  nhánh failover trong `extractor.py:445` và `mutation_extractor.py`. Semantics của "matcher":
  `is_model_unavailable_error()` chỉ nhận 401/403/404 + các marker `not allowed to use model`,
  `model_not_found`, `insufficient_quota`; timeout/`ReadError` **không** khớp → không failover.
- Failover hiện ra sao: model sống chết được thay **trong RAM** (`bot_data["active_model_id"]`),
  log `LLM_FAILOVER_APPLIED`. Nhưng `system_settings.active_model_id` **không đổi** → lần restart
  sau bot bật lại bằng model cũ. Nếu model cũ vẫn timeout, `llm_model_healthcheck` phải chờ tới
  ~10 phút mới chuyển lại; trong gap đó đơn có thể trượt (timeout không kích hoạt failover).
  Admin panel (`admin.py:91`) đọc DB nên hiển thị model sai.
- Bằng chứng: log 2026-12-12 01:12:40 `LLM_FAILOVER_APPLIED: ocg/deepseek-v4.1-flash -> cc-high`,
  nhưng DB vẫn `active_model_id = ocg/deepseek-v4.1-flash`, `updated_at = 2026-12-02`.
  Probe 2026-12-12 20:58: cả 2 model đều trả lời OK → hiện không cấp bách.
- Cách sửa đề xuất (CHƯA LÀM): trong `failover_active_model`, nếu `db is None` thì mở
  `get_db_connection(settings.sqlite_db_path)` và ghi trong scope đó; test bằng DB tmp thật.
  Sửa xong phải restart bot (SIGTERM) để `bot_data` nạp lại từ DB.

## Trạng thái (2026-12-13 09:29) — thứ tự nút màn Tạo mã đơn + fix nút chết

- **Sếp yêu cầu đổi thứ tự nút** trên card "HỖ TRỢ TẠO MÃ ĐƠN" (`build_shipping_helper_keyboard`,
  `src/bot/keyboards.py:473`). Thứ tự mới (`a062cbd`), in ra từ code thật:
  1. `👤 Copy Tên khách` · `📞 Copy SĐT`
  2. `📍 Copy Địa chỉ`
  3. `📝 Copy Ghi chú giao hàng`
  4. `💰 Copy Tiền COD (…)`
  5. `📦 Copy Hàng hoá (băng cát sét)`
  6. `🚚 Copy Mã vận đơn` · `🚚 Đổi mã vận đơn`
  7. `⬅️ Quay lại chi tiết đơn`
  Test chặn thứ tự trong `tests/test_quick_order_delete_and_shipping.py`.
- **Sửa nút chết (`77f62c4` + `b700328`):** xem mục dưới.
- Bot **pid 69855**, `Application started` **2026-12-13 09:29:32**, 0 ERROR.
  Watcher **pid 68502** ở EOF `46316405 14024`. 773 passed.

## Trạng thái (2026-12-13 09:28) — sửa nút "Tạo mã đơn" không phản ứng

- **Sếp báo:** ở màn CHI TIẾT ĐƠN bấm "Tạo đơn vận chuyển" không có phản ứng gì.
- **Nguyên nhân gốc (2 tầng):**
  1. Chi tiết đơn **có 1 ảnh** gửi bằng `send_photo` → keyboard nằm **trên tin ảnh**.
     Bấm nút → handler gọi `query.edit_message_text` → Telegram trả
     `BadRequest: There is no text in the message to edit` (đã tái hiện thật bằng bot thật).
  2. `BadRequest` **kế thừa `NetworkError`** trong PTB (MRO xác nhận) → `_is_transient_error()`
     xếp nó là "transient network" → chỉ log WARNING, không incident, không ai biết. Đó là lý do
     bug im lặng. `error_storm` gom 6 lần/5 phút thành 1 dòng `network_degraded` 09:19.
- **Sửa (`77f62c4`):**
  - `src/bot/app.py::_is_transient_error` — `BadRequest` → `False` (lỗi của mình, không phải mạng).
  - `src/services/notifications.py::edit_card_text()` — sửa text; gặp "no text in the message"
    thì `edit_message_caption`; "not modified" = thành công; lỗi thật trả `False` thay vì ném
    (handler không chết).
  - Mọi `query.edit_message_text(...)` ở `orders.py` (9) + `order_actions.py` (19) đổi sang
    `edit_card_text` → **mọi nút trên card ảnh đều bấm được** (đổi trạng thái, xoá, nhắc,
    sửa, mở rộng, tạo mã đơn).
- Verify: tái hiện thật trên Telegram API (`edit_message_text` trên tin ảnh → BadRequest,
  `edit_message_caption` → OK). `pytest tests -q` → **773 passed**; ruff sạch.
- **Rà soát sau (peer bắt):** cả 28 chỗ gọi `edit_card_text` đều bỏ qua giá trị trả về → card
  không sửa được vẫn im lặng. Sửa `b700328`: fallback nằm ngay trong helper — gửi lại card bằng
  tin mới, không có chat thì `query.answer(show_alert=True)`. Có 2 test.
- `logs/incidents.jsonl`: dòng `network_degraded` 09:19 **đã được phân loại lại** bằng 1 dòng
  `resolved` ghi rõ `misclassified_as: network_degraded` / `actual_class: logic_bug` — để sau
  này không ai đọc log tưởng mạng hỏng.
- Tin test repro: đã `delete_message` ngay trong script (`cleaned up` in ra). Telegram không có
  API liệt kê lịch sử chat nên không kiểm lại được bằng API — chỉ có log của lần chạy.
- Bot (lúc sửa nút) pid 65378, `Application started` 2026-12-13 09:23:23, 0 ERROR.
  Watcher dựng lại nhiều lần do các dòng `resolved` (nó exit khi thấy dòng mới) —
  hiện **pid 65972** ở EOF `46316405 13262`, không dùng Monitor (luật sếp).
- `logs/incidents.jsonl`: 17 dòng; dòng `network_degraded` 09:19 đã có `resolved` (do
  `error_storm_watch` tự đóng lúc 09:21 sau 125s) + thêm 1 dòng resolved mô tả fix.
  7 dòng `resolved: false` cũ (2026-12-03→12-06) vẫn nguyên.
- **Chưa làm:** chưa bấm thử bằng user thật trên Telegram sau restart (cần người thật bấm nút
  trên 1 đơn có ảnh để xác nhận cuối). Code path đã test + tái hiện thật ở tầng API.

## Trạng thái (2026-12-12 21:16) — ảnh kèm tin nhắn đơn ĐÃ LIVE

- Chuỗi commit: `3803018` (gửi ảnh) → `1932520` (giữ ảnh tốt) → `ed71f4c` (chống spam)
  → `225beeb` (chống spam **bền qua restart**). `HEAD` = `origin/main`.
- Bot hiện tại **pid 6422**, `Application started` **2026-12-12 21:16:08** (restart 4 lần:
  2055 → 92466 → 97092 → 3144 → 6422, mỗi lần SIGTERM sạch). getUpdates 200 OK, 0 ERROR.
- Watcher vẫn sống suốt, pid **88898**, offset `46316405 12258` = EOF. Restart bot **không**
  làm chết watcher.
- Trong ngày (08:13, 15:00) thêm 2 `Unhandled exception` — `Bad Gateway` (Telegram) và
  `httpx.ReadError` → đều bị `_is_transient_error` lọc WARNING, **0 incident**. 0 incident mới.
- **Đã gửi thật 1 album 2 ảnh + card qua bot thật** (file_id thật đơn #871) → `SEND OK`, log
  sạch. **VIỆC PHẢI NHỚ:** tin đó gửi vào chat Telegram của sếp — lần sau gửi test thì báo
  trước, đừng lặng lẽ gửi vào chat sếp. 6 đơn prod gần nhất có ảnh: file_id đều `get_file` OK.

### Tính năng ảnh kèm tin (commit `3803018`)

Chốt với sếp: (a) ảnh **khách gửi kèm đơn** / nhân viên gửi thêm — không phải ảnh bìa sản phẩm;
(b) nhiều ảnh thì gửi **album** (`sendMediaGroup`), card làm caption của **ảnh đầu**; (c) đơn
không ảnh → chữ trơn như cũ; (d) cả thông báo nhóm lẫn màn chi tiết đơn đều phải có ảnh.

**Ảnh hỏng (`1932520`):** Telegram fail cả album nếu 1 file_id chết và không nói file_id nào.
`send_order_message` thử (1) lấy file_id từ chính câu lỗi, (2) `get_file` từng ảnh để tìm ảnh
chết, bỏ nó, gửi lại album còn ảnh tốt + card; chỉ khi **không còn ảnh nào dùng được** mới
fallback chữ. `get_file` **có timeout cứng** (`connect_timeout=3.0, read_timeout=5.0`) — gateway
chậm không treo bot.

**Chống spam album (`ed71f4c` → `225beeb`):** album không mang được keyboard, nên card + nút là
1 tin chữ riêng ngay dưới. Bug cũ: `edit_or_send_order_card` thấy `query.message` là tin chữ
trong khi đơn "có ảnh" → coi là đổi loại → **gửi lại cả album + tin "bấm nút"** mỗi lần đổi
trạng thái. `ed71f4c` sửa bằng dict RAM `_ALBUM_COMPANIONS` — **sai**: restart bot là dict rỗng,
bug quay lại (peer bắt được). `225beeb` bỏ hẳn state: **tin không phải media thì luôn
`edit_message_text` tại chỗ**, không bao giờ thay bằng album; album chỉ gửi khi *mở card mới*
(`allow_album=True` ở `ord_v` / `ord_vls`). Không còn gì để mất khi restart. Có test
`test_spam_stays_fixed_after_a_bot_restart` (reload module) chặn tái diễn.

- `src/services/notifications.py` — `send_order_message()` (0 ảnh → `send_message`; 1 ảnh →
  `send_photo` + caption; ≥2 → `send_media_group` + **1 tin card chữ có keyboard ngay dưới**),
  `fit_caption()` (cắt ≤1024 ký tự, không cắt đôi thẻ HTML), `edit_or_send_order_card()` (tin
  ảnh → `edit_message_caption`; tin chữ → `edit_message_text`; **đổi loại thật** thì gửi card mới
  rồi `delete` tin cũ, vì Telegram không cho đổi ảnh ↔ chữ tại chỗ),
  `broadcast_to_whitelist(..., photo_file_ids=)`.
- `src/bot/handlers/orders.py` — `ord_v` / `ord_vls` dùng `edit_or_send_order_card`.
- `src/bot/handlers/order_actions.py` — 3 màn chi tiết dùng helper; 3 broadcast (đóng gói,
  tạo vận đơn, giao) truyền `photo_file_ids`.
- `src/bot/handlers/callbacks.py` — broadcast đơn mới truyền `photo_file_ids`.
- `tests/test_order_media_messages.py` — 21 test: 0/1/3 ảnh, file_id hỏng → bỏ đúng ảnh hỏng
  rồi gửi lại, toàn bộ ảnh hỏng → fallback text, probe có timeout, caption >1024, cắt thẻ giữa
  chừng, `edit_message_caption` khi đổi trạng thái, **album không bị gửi lại khi đổi trạng thái**,
  **spam vẫn im sau restart (reload module)**, `allow_album` khi mở card mới, "not modified"
  im lặng, và 1 test chạy thật `ord_st:<id>:DA_DONG_GOI`.
- Verify: `pytest tests -q` → **767 passed**; ruff sạch; gửi thật 1 album 2 ảnh qua bot thật → OK.
- DB prod: 32/872 đơn có ảnh → phần lớn đơn không ảnh vẫn đi đường text như cũ.
- Chưa test end-to-end qua Telegram thật (cần 1 đơn có ảnh do người thật gửi).

### LỖI CÒN CHỜ SẾP DUYỆT — failover model không ghi DB

`failover_active_model()` (`src/services/llm_probe.py:72`) lấy `db = bot_data.get("db")` fallback
`app_context.db`; runtime `main.py` gọi `build_application(settings)` với `db=None` → cả hai
`None` → `set_setting` bị bỏ im. Bằng chứng: log 01:12:40 `LLM_FAILOVER_APPLIED: ... -> cc-high`
nhưng `system_settings.active_model_id` vẫn `ocg/deepseek-v4.1-flash` (updated_at 2026-12-02;
đến 20:58 vẫn vậy). Hệ quả: restart xong bot bật lại bằng model chết, chờ tới 10 phút
healthcheck; gap đó timeout không phải `model_unavailable` nên extractor không tự failover.
Đã probe 20:58: cả `ocg/deepseek-v4.1-flash` và `cc-high` đều **trả lời OK** → hiện tại không
cấp bách. Cách sửa đề xuất: trong `failover_active_model`, nếu `db is None` thì mở
`get_db_connection(settings.sqlite_db_path)`; test bằng DB tmp thật.

## Trạng thái (2026-12-12 08:15) — kiểm tra định kỳ

- Bot **sống**, không restart: pid **2055**, `Application started` **2026-12-11 19:01:32**
  (cùng tiến trình từ hôm qua). getUpdates 200 OK 10s, heartbeat + `check_due_reminders` +
  `error_storm_watch` + `llm_model_healthcheck` chạy đúng.
- Từ lúc restart: **5 dòng ERROR**, trong đó 3 `Unhandled exception` (19:26:42, 01:48:33,
  01:51:40 ngày 12-12) — tất cả `httpx.ConnectError` / `httpx.ReadError` →
  `_is_transient_error` lọc thành WARNING, **0 incident mới**. 2 dòng ERROR còn lại là
  failover LLM (xem dưới).
- 01:12:39 `llm_model_healthcheck` thấy `ocg/deepseek-v4.1-flash` timeout → failover
  `ocg/deepseek-v4.1-flash -> cc-high` trong RAM. Từ đó healthcheck sạch, không lỗi lại.
- Watcher: không có lock đầu phiên (chết cùng lúc nào đó sau 2026-12-11 19:05) → dựng lại:
  background task **`bypzxxfyv`**, pid **88898**, lock `/tmp/cassette-incident.offset.lock`
  (pid 88898), offset `46316405 12258` = EOF khớp `stat`. Bash watcher, **không dùng Monitor**
  (luật sếp).
- `logs/incidents.jsonl`: **14 dòng, 7 unresolved** (y nguyên lịch sử 2026-12-03→12-06),
  0 dòng mới. 0 `network_degraded`.
- Watchdog `bots-watchdog.sh` sống: pid 9974.
- Git: `HEAD` = `origin/main` @ **`1c454f9`**; working tree chỉ `.workspace/CONTEXT.md`.

### YÊU CẦU SẾP 2026-12-12 — ảnh kèm tin nhắn đơn (chờ sếp chốt, CHƯA code)

Sếp: "các thông báo đơn, hoặc chi tiết đơn, phải hiển thị hình ảnh kèm tin nhắn, giống như
nhắn tin kèm ảnh vậy".

Hiện trạng đo trong code: **toàn bộ là text**, chưa có ảnh kèm ở đâu:
- `render_order_detail_card` (`src/bot/keyboards.py:142`) trả chuỗi HTML, chỉ có dòng
  `📷 ẢNH ĐÍNH KÈM: N ảnh`; ảnh thật phải bấm nút `ord_act:view_photo` →
  `send_photo`/`send_media_group` riêng (`src/bot/handlers/order_actions.py:462-500`).
- Thông báo đơn mới / đóng gói / tạo vận đơn / đã giao: `src/services/notifications.py`
  `format_*_broadcast`, gửi bằng `bot.send_message` (text-only).
- Card preview lúc nhập đơn (`ingest.py:85`) cũng text-only.
- Ảnh **đã có dữ liệu**: `orders.photo_file_ids` (JSON list Telegram file_id) — khách gửi ảnh
  kèm caption (`ingest.py:690+`) hoặc nhân viên bấm `ord_act:add_photo` (`order_actions.py:1113`).
  Không có bảng sản phẩm / ảnh bìa băng nào; `assets/` chỉ có `bot_avatar.png`.

Giới hạn Telegram đã đo: 1 ảnh/tin; caption ≤ 1024 ký tự; card detail đo thực 581 ký tự
(744 ký tự khi có notes + reminder + 8 ảnh) → vừa, nhưng prefix "ĐÃ CẬP NHẬT THÀNH CÔNG"
(`callbacks.py:635`) có thể đẩy vượt → cần cắt an toàn. `edit_message_caption` cho phép đổi
chữ của tin ảnh khi trạng thái đổi, không gửi lại ảnh.

Kế hoạch đề xuất (chưa làm): helper `send_order_card(bot, chat_id, order, text, keyboard)`
→ có `photo_file_ids` thì `send_photo(photo=ảnh đại diện, caption=text)`, không có thì
`send_message`; đổi trạng thái thì `edit_message_caption`. Sửa ~8 chỗ gọi + broadcast.
**Chặn:** cần sếp chốt (a) ảnh nào — ảnh khách gửi hay ảnh sản phẩm bìa băng (cái sau
KHÔNG có trong hệ thống, là giai đoạn 2), (b) ảnh đại diện khi nhiều ảnh, (c) đơn không ảnh
có dùng ảnh mặc định không, (d) broadcast có kèm ảnh không.

### LỖI MỚI tìm ra 2026-12-12 (chưa sửa, chờ sếp duyệt)

**Failover model chỉ đổi trong RAM, không ghi DB.**
`failover_active_model()` (`src/services/llm_probe.py:72`) lấy `db = bot_data.get("db")`,
fallback `app_context.db`; nhưng runtime `main.py` gọi `build_application(settings)` với
`db=None` → cả hai đều `None` → khối `set_setting(db, "active_model_id", ...)` bị bỏ qua
im lặng. Bằng chứng: log 01:12:40 `LLM_FAILOVER_APPLIED: ocg/deepseek-v4.1-flash -> cc-high`
nhưng `system_settings.active_model_id` vẫn = `ocg/deepseek-v4.1-flash`, `updated_at`
= 2026-12-02.

Hệ quả: sau mỗi lần restart bot lại bật lên bằng model chết; `llm_model_healthcheck` phải
chờ tới 10 phút mới chuyển lại, trong gap đó đơn có thể trượt (timeout **không** phải
`model_unavailable` nên extractor không tự failover). Admin panel (`admin.py:91`) cũng đọc
DB nên hiển thị model sai.

Cách sửa đề xuất (theo pattern sẵn có của handlers: `nullcontext(db) if db else
get_db_connection(db_path)`): trong `failover_active_model`, nếu `db is None` thì mở
`get_db_connection(settings.sqlite_db_path)` và ghi trong scope đó. Test: mở rộng
`tests/test_llm_failover.py::test_failover_swaps_to_reachable_model_and_persists` dùng
DB tmp thật, assert `active_model_id` đã ghi. Sửa xong phải restart bot (SIGTERM) để
`bot_data` nạp lại từ DB.

## Trạng thái (2026-12-11 19:05) — sau shutdown máy

- Máy shutdown bất ngờ lúc **2026-12-11 ~14:15** (log bot dừng giữa dòng, **không** có
  `Application is stopping` → không phải SIGTERM graceful). Boot lại **18:58:56**
  (`kern.boottime`), watchdog dựng bot lúc **19:01:31**.
- Bot **sống**: pid **2055** (cwd = `$CASS_DIR`), `Application started` **2026-12-11 19:01:32**.
  getUpdates 200 OK đều 10s, `bot_liveness_heartbeat` + `check_due_reminders` +
  `error_storm_watch` + `llm_model_healthcheck` chạy đúng. **0 ERROR / 0 Unhandled exception**
  từ lúc restart.
- Ngày 2026-12-11 trước shutdown: 3 `Unhandled exception` (01:15:39, 08:28:58, 08:32:17) —
  cả 3 `httpx.ReadError` → `_is_transient_error` lọc thành WARNING, **0 incident**.
- Watcher: chết vì shutdown (không phải bug mới) → dựng lại lần 4: background task
  **`bttpodjev`**, pid **2536**, lock `/tmp/cassette-incident.offset.lock` (pid 2536),
  offset `46316405 12258` = EOF khớp `stat`. Bash watcher, **không dùng Monitor** (luật sếp).
- `logs/incidents.jsonl`: **14 dòng, 7 unresolved** — y nguyên lịch sử 2026-12-03→12-06,
  không có dòng mới. 0 `network_degraded`.
- Watchdog `bots-watchdog.sh` (coordinator-tele) sống: pid 2045/2053/2166.
- Git: `HEAD` = `origin/main` @ **`1c454f9`**; working tree chỉ `.workspace/CONTEXT.md`.

## Trạng thái (2026-12-10 22:08)

- Bot **sống**: pid **1603**, `Application started` 2026-12-08 19:33:51 (uptime 2 ngày 2 giờ).
  getUpdates 200 OK, `error_storm_watch` chạy đều mỗi 30s. Không restart, không kill.
- 5 `Unhandled exception` hôm nay (12:47, 17:45, 18:04, 19:08, 20:56) — **tất cả**
  `telegram.error.NetworkError: httpx.ReadError` → `_is_transient_error` lọc thành WARNING,
  **0 incident mới**. Rải rác cả ngày, không phải storm (5 lỗi/5 phút mới tính).
- Watcher **chết lần thứ 3** (task `bn4iva1bv`/pid 99901 không còn, lock cũng không có)
  → dựng lại: task **`bvkhhxj78`**, pid **79822**, lock `/tmp/cassette-incident.offset.lock`,
  offset `46316405 12258` = EOF (khớp `stat`). Bash watcher, **không dùng Monitor** (luật sếp).
  - Đây là lần chết thứ 3 liên tiếp của background task → **cân nhắc thật**: để
    `bots-watchdog.sh` (60s loop) trông watcher thay vì tin background task của harness.
- `logs/incidents.jsonl`: vẫn **14 dòng, 7 unresolved** — y nguyên lịch sử 2026-12-03→12-05,
  không có dòng mới. 0 incident mới 2026-12-08→12-10.
- Git: `HEAD` = `origin/main` @ **`1c454f9`**; working tree chỉ `.workspace/CONTEXT.md`.

## Trạng thái (2026-12-09 21:18)

- Bot **sống**: pid **1603** (uptime 1 ngày 1 giờ, từ 2026-12-08 19:33:51), `Application started`
  2026-12-08 19:33:51. getUpdates 200 OK, `bot_liveness_heartbeat` + `error_storm_watch` chạy đều.
- Watcher **đã chết lần nữa** (task cũ `b35obdxc5`, pid 7447 không còn, lock không tồn tại)
  → dựng lại: task **`bn4iva1bv`**, pid **99901**, lock `/tmp/cassette-incident.offset.lock`,
  offset `46316405 12258` = EOF (khớp `stat` file). Bash watcher, không dùng Monitor (luật sếp).
- `logs/incidents.jsonl`: vẫn **14 dòng, 7 unresolved** — y nguyên lịch sử 2026-12-03→12-05,
  không có dòng mới. 0 incident mới 2026-12-08→12-09.
- Git: `origin/main` @ **`1c454f9`**; working tree chỉ `.workspace/CONTEXT.md`.

### Việc dở (chưa đổi)

- Fix `classify_intent` cho tin chat thường bị đẩy vào pipeline tạo đơn vẫn **chờ sếp duyệt**.
- Watcher chết im lặng 2 lần liên tiếp (7447, rồi không rõ) — nếu chết tiếp lần 3, cân nhắc
  để `bots-watchdog.sh` (60s loop) trông watcher thay vì tin vào background task của harness.

## Trạng thái (2026-12-08 19:45)

- Bot **sống**: pid **1603**, `Application started` 2026-12-08 19:33:51, uptime ~11 phút.
  getUpdates 200 OK, heartbeat + `check_due_reminders` + `error_storm_watch` chạy đều.
- Watcher **đã chết** (task cũ `b7gsvvl8c`, pid 2517 không còn) → đã dựng lại:
  task **`b35obdxc5`**, pid **7447**, lock `/tmp/cassette-incident.offset.lock`,
  offset `46316405 12258` = EOF. Bash watcher, không dùng Monitor (luật sếp).
- `logs/incidents.jsonl`: **14 dòng, 7 unresolved** — toàn bộ là lịch sử 2026-12-03→12-05
  (3 dòng text_extraction_salvage/correction/mutation_extraction_empty, 2 dòng unhandled_update
  đã sửa `d59192e`/`997e100`, 2 dòng no_phone đã đánh dấu resolved bằng dòng 2026-12-06 15:45).
  **0 incident mới hôm nay**; 5 `httpx.ReadError` trong ngày đều bị `_is_transient_error`
  lọc thành WARNING.

## Trạng thái (2026-12-08 19:34)

- Goal: bot Telegram bán cassette chạy 24/7, tự phát hiện + sửa lỗi bóc tách đơn.
- Status: **running** — pid **1603**, `Application started` lúc **2026-12-08 19:33:51**.
  - Trước đó 19:30:30 có SIGTERM: PTB log "Application is stopping" + graceful shutdown
    sạch, rồi watchdog (`bots-watchdog.sh`) dựng lại. Không phải crash.
  - Sau restart: getUpdates 200 OK liên tục (19:34:02, 19:34:12…), heartbeat +
    `check_due_reminders` + `error_storm_watch` chạy đúng.
  - Trong ngày chỉ có 5 `Unhandled exception` kèm `httpx.ReadError` (09:51, 13:46, 17:43,
    17:59, 18:00) — đều bị `_is_transient_error` lọc thành WARNING, **0 incident mới**.
- Git: `origin/main` @ **`1c454f9`**; working tree chỉ còn `.workspace/`.
- Watchdog: `bots-watchdog.sh` (coordinator-tele) 3 tiến trình 1593/1601/1738 vẫn sống.
- Watcher: `scripts/watch-incidents.sh`, task **`b7gsvvl8c`**, pid **2517**, lock
  `/tmp/cassette-incident.offset.lock`, offset `inode=46316405 size=12258` = EOF.
  Bật bằng bash watcher, **không dùng Monitor** theo luật của sếp.
- 2 incident `text_extraction_no_phone` + `draft_build_no_phone` lúc 23:01 **đã đánh dấu
  resolved** 2026-12-06 15:45: là tin góp ý của sếp bị đẩy vào pipeline tạo đơn, không phải
  đơn lỗi. Fix `classify_intent` vẫn **chờ sếp duyệt** (mục "Việc dở").

### BUG sếp bắt 2026-12-05 22:45 — "nhập đơn 0đ vẫn báo preview đơn" (`2da1f3e`)

Hai nguyên nhân độc lập, cả hai đều lọt test cũ:
1. **`src/bot/app.py` đăng ký `pattern=r"^ord:(cf|ca|ad|cs|bk|noop):"`, thiếu `zc|ze`**
   → nút cảnh báo bấm không ai nhận (chết im). Test cũ gọi thẳng
   `handle_order_callback` nên không qua dispatch → pass giả.
2. Cảnh báo chỉ hiện **sau khi bấm Xác nhận**; lúc nhập xong vẫn là preview thường.

Sửa:
- `ORDER_CALLBACK_PREFIX` trong `callbacks.py` là nguồn duy nhất; `app.py` đăng ký
  đúng hằng đó (không chép regex nữa).
- `render_preview_card()` trong `ingest.py`: `cod_amount == 0` → trả card cảnh báo
  (copy sếp duyệt, 3 nút) thay cho preview thường → **thấy ngay khi nhập**.
- `render_zero_cod_warning` chỉ còn 1 bản (ở `ingest.py`), `callbacks.py` import.
- Test mới: preview-is-warning / preview-thường; pattern lấy từ `build_application`
  phải khớp mọi action; 1 test dispatcher offline xử lý update `ord:zc` thật → DB.
- `tests/test_customer_classification_runtime.py` fixture thêm `cod_amount` (nếu 0
  thì giờ ra card cảnh báo, làm hỏng ý đồ test classification).

Verify: `pytest tests -q` → **745 passed**; ruff sạch. Đã báo sếp bằng lời đơn giản
(xin lỗi + hướng dẫn bấm), mời nhập thử 1 đơn 0đ.

### Tính năng cảnh báo đơn thu 0 đồng (`7aef2fb` → `2da1f3e`, sếp duyệt copy 2026-12-05)

Đơn mới mà `cod_amount = 0` → ngay khi bóc xong tin nhắn (không cần bấm gì) card
cảnh báo hiện thay cho preview, 3 nút: `✅ Đúng, thu 0 đồng` (`ord:zc`),
`✏️ Nhập lại số tiền thu` (`ord:ze`), `❌ Huỷ bỏ` (`ord:ca`). `ord:zc` lưu đơn với
COD 0. `ord:ze` đặt `action_state = await_zero_cod` (5 phút); gõ số tiền →
`parse_vnd_amount` → **chỉ ghi vào draft rồi hiện lại preview** kèm dòng
"TIỀN THU MỚI: …"; lưu chỉ khi bấm `ord:cf`. Nhập sai → hỏi lại; gõ 0 → cảnh báo
0 đồng lại (không bypass). Bỏ `persist_draft_order` khỏi nhánh này (`1c454f9`).

- `src/bot/handlers/ingest.py` — `render_zero_cod_warning` (1 bản duy nhất) +
  `render_preview_card` chuyển hướng khi COD 0.
- `src/bot/handlers/callbacks.py` — `ORDER_CALLBACK_PREFIX` (nguồn duy nhất cho
  dispatch + parse), `persist_draft_order` tách khỏi handler để nhánh nút và nhánh
  gõ chữ dùng chung.
- `src/bot/handlers/order_actions.py` — nhánh `await_zero_cod`.
- `tests/test_zero_cod_warning.py` — 9 test, gồm dispatcher offline chạy thật.
- `ord:ca` xoá luôn `action_state` cũ để nhập lại tiền không bị treo.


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

- **TẠM DỪNG (2026-12-05 23:05)**: 2 incident `text_extraction_no_phone` +
  `draft_build_no_phone` lúc 23:01:46 với raw_text là tin góp ý của sếp
  ("Đã được đâu, nhập đơn 0đ vẫn báo preview đơn đấy"). Đã trace: `handle_text_order`
  đẩy MỌI text chưa khớp state vào pipeline tạo đơn; `classify_intent()` trong
  `src/services/intent_router.py` có sẵn nhưng **không được gọi ở đó**, nên câu chat
  thường bị bóc đơn → 2 incident rác. Log 23:00 cho thấy LLM trả đúng "không phải
  đơn hàng" nhưng bị vứt. **Chưa sửa** — coordinator báo sếp nói "nhắn nhầm", đang
  chờ sếp xác nhận trước khi sửa. 2 dòng incident vẫn `resolved: false`.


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

## 2026-12-16 12:14 — Fix "Xem chi tiết" làm mất tin "Đã tạo thành công" (83d8873)

- Nguyên nhân: `edit_or_send_order_card(allow_album=True)` khi mở chi tiết đơn có ảnh từ tin chữ (success card) gửi `sendPhoto`/`sendMediaGroup` rồi `message.delete()` xoá chính tin thành công; nhánh ảnh không có fallback khi Telegram trả BadRequest → mất tin, không hiện chi tiết.
- Fix: không bao giờ xoá tin được bấm; luôn sửa tại chỗ (caption cho tin ảnh, text cho tin chữ); Telegram từ chối → gửi tin mới. Thêm `safe_edit(query, *args, **kwargs)` dùng chung, mọi `query.edit_message_text` trực tiếp trong handler đã chuyển sang `safe_edit` (admin, admin_milestones, backup, base, callbacks, logs, mutation, search, vnp_import). `_safe_edit` (search) delegate `edit_card_text`. `_replace_uneditable_card` lấy bot qua `query.bot`/`query.get_bot()`/fallback.
- Test: e2e `tests/test_e2e_photo_order_card.py` (0/1/3 ảnh, không deleteMessage, hiện tên khách) + unit `tests/test_order_media_messages.py` (fallback ảnh, safe_edit). 806 passed.
- Restart pid 17772 lúc 12:14:40, 0 ERROR. Đã báo user 8798829578 thân thiện. Incident resolved đã ghi.

## 2026-12-16 14:05 — Tính năng góp ý "Này AI, ..." (f43d831)

- Bảng `feedbacks` (id, chat_id, user_id, sender_name, text, status new|approved|rejected|done, admin_note, decided_by, created_at, decided_at, done_at) — chỉ THÊM, `src/db/feedbacks.py`.
- `src/bot/handlers/feedback.py`: `extract_feedback_text` (không phân biệt hoa/thường/dấu), `handle_feedback_text` (lưu DB, ack user, gửi card admin), `handle_feedback_callback` (`fb:list|view|ok|no|done|note|close`, `@require_role(ADMIN)`), `feedback_command` (`/gopy`), `handle_feedback_text_input` (ghi chú admin, action_state `await_feedback_note`).
- `ingest.py::handle_text_order` chặn tiền tố "Này AI" trước mọi luồng (kể cả action_state/mutation) — không gọi LLM.
- Admin: nút "💬 Góp ý người dùng" (`adm:fb:list`) trong menu chính + `/gopy`; admin nhận card có nút ✅ Duyệt (làm) / ❌ Không duyệt / 📝 Ghi chú.
- Luồng: duyệt → user nhận «đã nhận yêu cầu sửa lỗi/cải thiện «...»», ticket ghi vào CONTEXT.md; admin bấm 🏁 Đã xử lý xong → user nhận «đã thực hiện xong», status=done. Từ chối → status=rejected, user chỉ nhận cảm ơn.
- Test: `tests/test_feedback_feature.py` (unit) + `tests/test_e2e_feedback.py` (e2e dispatcher); 830 passed. Restart pid 77345, 0 ERROR.
- Đã gửi tin giới thiệu tính năng tới 8798829578 và 8797350555.
