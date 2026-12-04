#!/bin/bash
# Watch the cassette-store incident log with zero LLM cost while idle.
#
# Runs as a Bash run_in_background task. Prints new incident lines and exits on
# the first event; the harness wakes Claude, who re-launches it right after
# handling the incident. Exiting IS the notification — never loop forever here,
# or a new incident would never wake anyone.
#
# Robustness:
#   - single-writer lock (mkdir + pid); a second copy exits silently
#   - stale lock (dead pid) is reclaimed; lock is removed on exit via trap
#   - offset lives on disk, keyed by file size, so a re-run never re-alerts
#   - file rotated/truncated (size shrank) resets the offset instead of replaying
#   - burst of appended lines is coalesced into one wake
set -u

F="${WATCH_INC:-/Users/tranducquan/Working/cassette-store/logs/incidents.jsonl}"
STATE="${WATCH_STATE:-/tmp/cassette-incident.offset}"
LOCK="${WATCH_LOCK:-$STATE.lock}"
POLL="${WATCH_POLL:-10}"
SETTLE="${WATCH_SETTLE:-3}"   # wait for the line count to hold still before reading

mkdir -p "$(dirname "$F")" 2>/dev/null
touch "$F" 2>/dev/null

# --- single-writer lock -----------------------------------------------------
if ! mkdir "$LOCK" 2>/dev/null; then
  pid=$(cat "$LOCK/pid" 2>/dev/null)
  if [ -n "${pid:-}" ] && kill -0 "$pid" 2>/dev/null; then
    echo "watcher already running (pid $pid); this copy exits"
    exit 0
  fi
  rm -rf "$LOCK"
  mkdir "$LOCK" 2>/dev/null || exit 0
fi
echo $$ > "$LOCK/pid"
trap 'rm -rf "$LOCK"' EXIT

size() { wc -c < "$F" 2>/dev/null | tr -d ' ' || echo 0; }
ino() { stat -f %i "$F" 2>/dev/null || stat -c %i "$F" 2>/dev/null || echo 0; }
saved() { cat "$STATE" 2>/dev/null; }

cur=$(size)
cur_ino=$(ino)
read -r last_ino last _ < <(saved) 2>/dev/null || true
last=$(printf '%s' "${last:-}" | tr -dc '0-9')
last_ino=$(printf '%s' "${last_ino:-}" | tr -dc '0-9')
if [ -z "$last" ] || [ -z "$last_ino" ]; then
  # No prior state: watch from now on, don't replay history.
  last=$cur; last_ino=$cur_ino
elif [ "$cur_ino" != "$last_ino" ] || [ "$cur" -lt "$last" ]; then
  # File replaced (new inode) or truncated: re-read the new file from the top.
  last=0; last_ino=$cur_ino
fi
echo "$last_ino $last" > "$STATE"

settle() {  # read only after the size stops moving, so a burst is one event
  local a b i
  i=0
  while [ "$i" -lt 12 ]; do
    a=$(size); sleep "$SETTLE"; b=$(size)
    [ "$a" = "$b" ] && return 0
    i=$((i + 1))
  done
}

while :; do
  cur=$(size)
  cur_ino=$(ino)
  if [ "$cur_ino" != "$last_ino" ] || [ "$cur" -lt "$last" ]; then
    last=0; last_ino=$cur_ino
    echo "$last_ino $last" > "$STATE"
  fi
  if [ "$cur" -gt "$last" ]; then
    settle
    cur=$(size)
    [ "$cur" -le "$last" ] && continue
    out=$(tail -c "+$((last + 1))" "$F" | grep -v '^[[:space:]]*$')
    last=$cur
    echo "$last_ino $last" > "$STATE"
    if [ -n "$out" ]; then
      printf '%s\n' "$out"
      exit 0
    fi
  fi
  sleep "$POLL"
done
