#!/usr/bin/env bash
# scripts/ralph/test_watch_pr.sh
#
# Offline tests for watch-pr.sh. The watcher is copied next to a fake
# pr-ready.sh that plays back a list of tokens, inside a throwaway git
# repository, so nothing here reaches GitHub or a real watcher's pidfile.
#
# Run:  bash scripts/ralph/test_watch_pr.sh
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)/watch-pr.sh"
PASS=0
FAIL=0
ok()  { PASS=$((PASS + 1)); printf '  ok  - %s\n' "$1"; }
bad() { FAIL=$((FAIL + 1)); printf 'FAIL  - %s\n' "$1"; }
check() { # check <desc> <expected> <actual>
  if [[ "$2" == "$3" ]]; then ok "$1"; else bad "$1 (expected '$2', got '$3')"; fi
}

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
git init -q "$WORK/repo"
cp "$SRC" "$WORK/repo/watch-pr.sh"
PIDFILE="$WORK/repo/.git/ralph-watch-100.pid"

# Call N prints token N of $TOKENS; the last one repeats. "err" exits 2.
cat > "$WORK/repo/pr-ready.sh" <<'STUB'
#!/usr/bin/env bash
echo x >> "$CALLS"
read -ra tokens <<<"$TOKENS"
n=$(($(wc -l < "$CALLS") - 1))
((n < ${#tokens[@]})) || n=$((${#tokens[@]} - 1))
[[ "${tokens[$n]}" != "err" ]] || exit 2
echo "${tokens[$n]}"
STUB
chmod +x "$WORK/repo/watch-pr.sh" "$WORK/repo/pr-ready.sh"

case_no=0
play() { # play "<tokens>" [args...] : sets OUT, RC, POLLS
  export TOKENS="$1" CALLS
  shift
  case_no=$((case_no + 1))
  CALLS="$WORK/calls.$case_no"
  : > "$CALLS"
  RC=0
  OUT="$(cd "$WORK/repo" && ./watch-pr.sh "$@" 2>/dev/null)" || RC=$?
  POLLS="$(($(wc -l < "$CALLS")))"
}

play ready;             check "no PR number exits 2" "2" "$RC"
play ready abc;         check "a non-numeric PR exits 2" "2" "$RC"
play ready 100 0;       check "a zero interval exits 2" "2" "$RC"
play ready 100 1 soon;  check "a non-numeric timeout exits 2" "2" "$RC"

play "pending awaiting-review ready" 100 1 30
check "in-flight tokens wait, the next one ends the watch" "WATCH 100 ready" "$OUT"
check "it polled once per token" "3" "$POLLS"
check "a finished watch exits 0" "0" "$RC"
if [[ -e "$PIDFILE" ]]; then bad "the pidfile is removed"; else ok "the pidfile is removed"; fi

for token in ready-comments behind changes-requested ci-failed review-failed conflicted gone; do
  play "$token" 100 1 30
  check "$token ends the watch at once" "WATCH 100 $token" "$OUT"
done
play "transport-error unknown ready" 100 1 30
check "an outage never ends the watch" "WATCH 100 ready" "$OUT"
play pending 100 1 1
check "a timeout reports the last token" "WATCH 100 timeout pending" "$OUT"
play err 100 1 30
check "a tooling error is loud, not an endless poll" "2" "$RC"

echo "$$" > "$PIDFILE" # this test's own live process
play ready 100 1 30
check "a live watcher is left alone" "WATCH 100 already-watching" "$OUT"
check "and nothing is polled twice" "0" "$POLLS"
check "its pidfile survives" "$$" "$(cat "$PIDFILE")"
sleep 0 & dead=$!
wait "$dead"
echo "$dead" > "$PIDFILE"
play ready 100 1 30
check "a dead watcher's pidfile is taken over" "WATCH 100 ready" "$OUT"

echo
echo "watch-pr tests: $PASS passed, $FAIL failed"
[[ "$FAIL" -eq 0 ]]
