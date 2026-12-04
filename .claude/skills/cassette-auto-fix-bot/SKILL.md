---
name: cassette-auto-fix-bot
description: Keep the cassette-store Telegram bot up 24/7 — watch its incident log in real time, trace and fix each incident in code, push the fix, restart the bot, and tell both the affected Telegram user and the owner. Use when the user says "chạy bot", "monitor bot", or invokes /cassette-auto-fix-bot.
---

# Cassette Store — run, watch, fix, push, report

Run end to end. Reuse what exists — incident log, model failover, notify script. Don't rebuild.

Repo: `/Users/tranducquan/Working/cassette-store` · branch `main` · remote `origin` (GitHub).
Owner chat: `TELEGRAM_SUPER_ADMIN_ID` in `.env`. Affected user: `chat_id` in the incident entry.

## 0. First thing in any new session

Read `.workspace/cassette-store/CONTEXT.md` if it exists — it is the authoritative context,
not chat history. Then continue from its "next step".

## 1. Start the bot (idempotent — never restart a live bot)

```bash
CASS_DIR=/Users/tranducquan/Working/cassette-store
# Only this project's bot. A bare `pgrep -f main.py` matches other projects' main.py.
bot_pid() {
  local p cwd
  for p in $(pgrep -f 'main\.py' 2>/dev/null); do
    cwd=$(lsof -a -p "$p" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p' | head -1)
    case "$cwd" in "$CASS_DIR"|"$CASS_DIR"/*) echo "$p"; return 0;; esac
  done
  return 1
}

cd "$CASS_DIR"
if ! bot_pid; then
  nohup .venv/bin/python main.py >>bot.run.log 2>&1 &
  sleep 9
fi
bot_pid && grep -E "Application started|ERROR" bot.run.log | tail -5
```

Healthy = pid whose cwd is `$CASS_DIR` **and** `Application started` in `bot.run.log`.
Never `pkill`/`killall`/`kill -9` by name — other projects here also run `main.py`.

## 2. Watch incidents in real time

```bash
mkdir -p "$CASS_DIR/logs" && touch "$CASS_DIR/logs/incidents.jsonl"
```

Then start the watcher as a **background Bash task** (not the Monitor tool — owner's rule:
Monitor's 30-minute expiry forces a re-arm that costs an LLM turn even when nothing happened):

```bash
/Users/tranducquan/Working/cassette-store/scripts/watch-incidents.sh
```

Run it with Bash `run_in_background: true`. It polls every 10s, prints new incident lines and
**exits on the first event**; the exit is what wakes Claude. After handling the incident (section 3),
start it again immediately — it must never be left down.

What the script guarantees, so do not hand-roll a replacement:

- **Single writer**: `mkdir` lock + pid file. A second copy exits silently; a stale lock (dead pid)
  is reclaimed; the lock is removed by `trap` on exit.
- **Offset on disk** (inode + byte count in `/tmp/cassette-incident.offset`): a re-run never
  re-alerts old lines. File replaced (new inode) or truncated → re-read from the top instead of
  replaying the wrong slice.
- **No empty wakes**: blank lines alone never exit the loop.
- `-n 0` equivalent: first run starts at the current end of file, so history is not re-announced.

Tunable via env: `WATCH_INC`, `WATCH_STATE`, `WATCH_POLL` (10), `WATCH_SETTLE` (3).

Verify it after any edit (fresh start silent → append prints → re-run silent → second copy exits):

```bash
cd /tmp && rm -rf wt && mkdir wt && cd wt
S=/Users/tranducquan/Working/cassette-store/scripts/watch-incidents.sh
WATCH_INC=/tmp/wt/i WATCH_STATE=/tmp/wt/s WATCH_POLL=1 WATCH_SETTLE=1 "$S" & p=$!; sleep 2; kill $p
printf '  {"a":1}\n' >> i
WATCH_INC=/tmp/wt/i WATCH_STATE=/tmp/wt/s WATCH_POLL=1 WATCH_SETTLE=1 "$S"   # prints the line
WATCH_INC=/tmp/wt/i WATCH_STATE=/tmp/wt/s WATCH_POLL=1 WATCH_SETTLE=1 "$S" & p=$!; sleep 2; kill $p  # silent
```

If the watcher dies, or the bot restarts, re-read the tail by hand once to cover the gap:

```bash
tail -20 /Users/tranducquan/Working/cassette-store/logs/incidents.jsonl
```

Each line is one user-blocking failure:
`{ts, stage, title, chat_id, raw_text, error, traceback, resolved}`.
`stage`: `text_extraction`, `text_extraction_empty`, `text_extraction_no_phone`,
`photo_extraction*`, `draft_build_no_phone`.

### Repeated failures collapse into ONE incident (owner rule)

A single network blip is noise; a lasting outage must still be seen. `src/services/error_storm.py`
does this — don't hand-count, and don't add a line per occurrence:

- Transient errors (`telegram.error.NetworkError`/`TimedOut`/`RetryAfter`, `httpx.TransportError`):
  log warning only. At **≥5 in 5 min** the bot writes exactly one `network_degraded` incident.
- While that incident is open, further hits only bump its `repeats` — no new line.
- **15 min dedupe**: at most one incident per failure family in that period.
- Recovery: after **2 min** with no hit, the `error_storm_watch` job appends one `resolved`
  line with duration and total error count.
- Logic exceptions open their incident on the first hit, then fold repeats into `repeats`.
- Never message the user about these — they are not order failures.

When you see a `network_degraded` line: it is one aggregated event, not N. Diagnose the whole
outage, then mark it resolved like any other incident.

### Long-running errors count as ONE incident (owner's rule)

A single network blip is noise; a sustained outage is an incident. The code owns this, the skill
only records the contract:

- A lone transient (`NetworkError`, `TimedOut`, `RetryAfter`, `httpx.TransportError`) → warning only,
  no incident, no user message.
- ≥5 transients within 5 minutes → **exactly one** `network_degraded` incident, with count, error
  kinds and the window.
- Dedupe: at most one `network_degraded` per 15-minute window; further errors only bump the counter.
- Recovery (2 minutes with no transient) → one `resolved` line with duration and total count.
- Same for logic exceptions: the same exception type ≥5 times in 5 minutes → one incident with
  `repeats: N`, never N lines.
- These incidents never message the end user — they are not order failures.

On seeing a `network_degraded` incident: check connectivity / Telegram API reachability first,
then the bot's own HTTP client. Do not restart blindly — a live bot in a short outage recovers
on its own, and a restart drops pending updates.

## 3. On every incident — in this order, never skip one

### 3a. Alert the owner on Telegram (immediately, before the fix)

```bash
cd /Users/tranducquan/Working/cassette-store
.venv/bin/python - <<'EOF'
import sys; sys.path.insert(0, ".")
from src.config import Settings
from src.services.incident import incident_chat_id
s = Settings()
print("owner:", s.telegram_super_admin_id)
EOF
```

Send the owner a short HTML message via `scripts/notify_user.py`:
stage, title, chat id, what is being traced. Do **this first** — the owner must know before
the fix lands, not after.

### 3b. Trace and fix

1. `grep -rn "<title substring>" src/ | head` and open the failing branch.
2. Check in this order (covers everything seen so far):
   - **Gateway/model dead** (403 / `not allowed to use model` / quota): failover lives in
     `src/services/llm_probe.py`, job `llm_model_healthcheck`. If it didn't fire, the bug is in
     `is_model_unavailable_error` or the failure never reached `failover_active_model`.
   - **LLM returned prose around the JSON**: `_clean_json_markdown` in `src/services/extractor.py`
     and `mutation_extractor.py` must isolate the outermost `{...}`.
   - **Fields silently dropped**: `_apply_deterministic_fallbacks` in `extractor.py`.
3. Write a regression test in the matching `tests/test_*.py`. Both must pass:
   ```bash
   cd /Users/tranducquan/Working/cassette-store
   .venv/bin/python -m pytest tests -q
   .venv/bin/python -m ruff check <changed files> --output-format=concise
   ```
4. Reproduce against the real gateway before declaring victory:

```bash
cd /Users/tranducquan/Working/cassette-store && .venv/bin/python - <<'EOF'
import asyncio, sqlite3
from openai import AsyncOpenAI
from src.config import Settings
from src.services.extractor import extract_order_from_text
s = Settings()
model = sqlite3.connect("cassette_store.db").execute(
    "select value from system_settings where key='active_model_id'").fetchone()[0]
async def main():
    c = AsyncOpenAI(base_url=s.nine_router_base_url,
                    api_key=s.nine_router_api_key.get_secret_value(), timeout=60)
    r = await extract_order_from_text(c, model, "<failing raw_text here>")
    print(r.model_dump_json(indent=1) if r else None)
asyncio.run(main())
EOF
```

`raw_text` in the log has phones replaced by `<phone>`; ask the owner for the original if the
fix needs the real digits.

### 3c. Push the fix

Only code and tests. Never `logs/`, `.env`, `*.log`, `*.db`, `*.har`.

```bash
cd /Users/tranducquan/Working/cassette-store
git status --porcelain
git add -A -- src tests scripts .gitignore
git add -N src/services/incident.py scripts/notify_user.py tests/test_llm_failover.py 2>/dev/null
git commit -m "fix(<stage>): <one-line root cause>

Incident <ts>: <title>
Tests: <n> passed, ruff clean."
git pull --rebase --autostash
git push origin main
```

If push is rejected or conflicts: `git pull --rebase --autostash`, resolve, re-run tests,
push again. Never force push, never `reset --hard`. Link the commit sha in the owner report.

### 3d. Restart so the fix takes effect

```bash
cd /Users/tranducquan/Working/cassette-store
bot_pid && kill -TERM "$(bot_pid)"; sleep 3
bot_pid && echo "still alive — investigate before starting another"
nohup .venv/bin/python main.py >>bot.run.log 2>&1 &
sleep 9
bot_pid && grep -E "Application started|ERROR" bot.run.log | tail -3
```

`SIGTERM` first — PTB flushes shutdown hooks. `kill -9` drops pending updates.
If the fix is code-only and the bot never restarted, restart anyway: a new process is the only
proof the change is live.

### 3e. Tell the affected user — mandatory, every time

Rules (owner's standing request):
- Every failed order must be fixed, **and** the user told so they can re-enter it. Silence is not acceptable.
- The end user is **elderly and non-technical**. Plain Vietnamese only. Never mention commits,
  model names, timeouts, error codes, stack traces, "bóc tách", "JSON", "salvage".
- Say three things: the order did not go through, it is fixed now, please send it again.
- If the order was typed by a **staff/admin member on behalf of a customer** (customer has no
  chat_id in DB), tell **that staff member** — do not go silent because the customer is unreachable.
  Do not message the customer's phone by any other channel.
- One message per affected user per incident.

```bash
cd /Users/tranducquan/Working/cassette-store
.venv/bin/python scripts/notify_user.py --chat-id <chat_id from incident> \
  --text "Đơn của bác chưa vào được ạ. Cháu đã sửa xong, bác gửi lại tin nhắn đơn hàng giúp cháu nhé. Xin lỗi bác vì bất tiện."
```

Only skip when **no** chat_id exists for either the customer or the staff member who entered the
order; then report that fact to the owner instead of staying silent.

### 3f. Mark resolved + report to owner

Append a resolution line so the log shows it was handled:

```bash
cd /Users/tranducquan/Working/cassette-store
.venv/bin/python - <<'EOF'
import json, os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
p = Path("logs/incidents.jsonl")
entry = {"ts": datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).isoformat(timespec="seconds"),
         "stage": "resolved", "title": "<what fixed it>", "resolved": True}
with p.open("a", encoding="utf-8") as f:
    f.write(json.dumps(entry, ensure_ascii=False) + "\n")
EOF
```

Then send the owner the full report over Telegram — this is mandatory, not optional:
timestamp, stage, chat id, root cause, files changed, tests run and result, commit sha,
new pid, whether the user was notified. Send it through the coordinator (`@coordinator-tele`)
so it reaches the owner's Telegram.

## 4. Uptime 24/7

The bot itself is kept alive by bash outside this skill (`bots-watchdog.sh`, 60s loop:
restarts on death, no LLM cost). This skill handles the part bash cannot: **logic failures**
that leave the process alive but produce wrong output.

- Never kill the bot to "clean up". Restart only to apply a pushed fix.
- If a fix needs a new dependency: `.venv/bin/pip install <pkg>`, then pin it in
  `pyproject.toml`, commit both.
- If the bot crash-loops more than twice in 10 minutes, stop restarting and report the loop to
  the owner with the last 20 log lines, then fix the crash.

## 5. Persistent context

Keep `.workspace/cassette-store/CONTEXT.md` (one file) so a restarted session continues without
chat history. Rewrite after each fix and before going idle:

- goal + status (fixing / waiting owner / idle)
- settled decisions **with the reason**
- files touched, done vs pending, next step
- open findings, verify command + measured result, commit sha, current pid
- link long detail — don't paste it

## Guardrails

- `logs/` is gitignored — never commit it, it holds customer chat text.
- Never print the bot token or full phone numbers; `_redact` exists for this.
- Fix the real cause. A regex salvage that drops name/address/items is not a fix.
- A fix is not done until the affected user (or the staff member who entered the order) has been
  told, in plain non-technical Vietnamese, to re-enter it — see 3e.
- Push only `src/`, `tests/`, `scripts/`, `.gitignore`. If `git status` shows anything else
  (db, har, logs), leave it out.
