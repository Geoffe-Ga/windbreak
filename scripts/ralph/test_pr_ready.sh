#!/usr/bin/env bash
# scripts/ralph/test_pr_ready.sh
#
# Offline tests for pr-ready.sh, the merge-readiness check the orchestrator,
# watch-pr.sh and the review skills all act on. A fake `gh` serves REST
# fixtures from a directory, so the script's own jq runs for real: a broken
# verdict match or a missing author check fails here, not on a live merge.
#
# Run:  bash scripts/ralph/test_pr_ready.sh
set -euo pipefail

READY="$(cd "$(dirname "$0")" && pwd)/pr-ready.sh"
PASS=0
FAIL=0
ok()  { PASS=$((PASS + 1)); printf '  ok  - %s\n' "$1"; }
bad() { FAIL=$((FAIL + 1)); printf 'FAIL  - %s\n' "$1"; }
check() { # check <desc> <expected> <actual>
  if [[ "$2" == "$3" ]]; then ok "$1"; else bad "$1 (expected '$2', got '$3')"; fi
}

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
BIN="$WORK/bin"
mkdir -p "$BIN"

# `gh api repos/<owner>/<repo>/<path>?per_page=100&page=N` serves the fixture
# file named after <path>, with "/" as "_"; page 2 onward is "<file>.pN". No
# fixture means an unreachable API. "<file>.404" answers with gh's 404 message.
cat > "$BIN/gh" <<'STUB'
#!/usr/bin/env bash
[[ "$1" == "api" ]] || exit 9
url="${2#repos/*/*/}"
page=1
[[ "$url" == *"&page="* ]] && page="${url##*&page=}"
file="$FIX/$(printf '%s' "${url%%\?*}" | tr '/' '_')"
if [[ -f "$file.404" ]]; then echo "gh: Not Found (HTTP 404)" >&2; exit 1; fi
if [[ -f "$file.down" ]]; then echo "gh: Bad Gateway (HTTP 502)" >&2; exit 1; fi
[[ "$page" == 1 ]] || file="$file.p$page"
[[ -f "$file" ]] || exit 1
cat "$file"
STUB
chmod +x "$BIN/gh"

run() { PATH="$BIN:$PATH" "$READY" "$@" 2>/dev/null; }

HEAD="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
OLD="bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
BOT="github-actions[bot]"

pull() { # pull [mergeable_state] [state] [draft] [labels-csv] [body]
  jq -n --arg m "${1:-clean}" --arg s "${2:-open}" --argjson d "${3:-false}" \
    --arg l "${4:-}" --arg b "${5:-Closes #7}" --arg h "$HEAD" \
    '{state: $s, draft: $d, mergeable_state: $m, head: {sha: $h}, body: $b,
      labels: ($l | split(",") | map(select(. != "") | {name: .}))}' > "$FIX/pulls_100"
}
checks() { # checks <name:conclusion>...   ("pending" = still running)
  local spec id=0
  for spec in "$@"; do
    id=$((id + 1))
    jq -n --arg n "${spec%%:*}" --arg c "${spec#*:}" --argjson i "$id" \
      'if $c == "pending" then {id: $i, name: $n, status: "in_progress", conclusion: null}
       else {id: $i, name: $n, status: "completed", conclusion: $c} end'
  done | jq -s '{check_runs: .}' > "$FIX/commits_${HEAD}_check-runs"
}
comments() { jq -s '.' > "$FIX/issues_100_comments"; } # reads comments on stdin
# comment <body> [login] [type] [created] [updated]
comment() {
  local created="${4:-2026-07-01T11:00:00Z}"
  jq -n --arg b "$1" --arg u "${2:-$BOT}" --arg t "${3:-Bot}" \
    --arg c "$created" --arg e "${5:-$created}" \
    '{user: {login: $u, type: $t}, created_at: $c, updated_at: $e, body: $b}'
}
# The body code-review.yml really posts: review, verdict, rationale, subject.
review() { # review <verdict> [head] [pr]
  printf '## Summary\nFine.\n\n\n## Verdict: %s\n\nBecause.\n\nReview subject: PR #%s @ %s\n' \
    "$1" "${3:-100}" "${2:-$HEAD}"
}
# A fresh fixture directory with everything in order; a case changes one thing.
scenario=0
reset() {
  scenario=$((scenario + 1))
  export FIX="$WORK/fix.$scenario"
  mkdir -p "$FIX"
  pull
  checks "Quality:success" "claude-review:success" "Deploy:skipped"
  comment "$(review LGTM)" | comments
  echo '{"statuses": []}' > "$FIX/commits_${HEAD}_status"
  echo '{"labels": []}' > "$FIX/issues_7"
  echo '[{"filename": "windbreak/main.py"}]' > "$FIX/pulls_100_files"
}

# --- usage -------------------------------------------------------------------
reset
rc=0; run >/dev/null || rc=$?
check "no PR number exits 2" "2" "$rc"
rc=0; run abc >/dev/null || rc=$?
check "a non-numeric PR exits 2" "2" "$rc"

# --- signed off --------------------------------------------------------------
check "LGTM, green, up to date" "ready" "$(run 100)"
check "--repo is accepted" "ready" "$(run 100 --repo o/r)"
comment "$(review COMMENTS)" | comments
check "COMMENTS, green, up to date" "ready-comments" "$(run 100)"
pull behind
check "COMMENTS but behind main" "behind" "$(run 100)"
comment "$(review LGTM)" | comments
check "LGTM but behind main" "behind" "$(run 100)"
pull blocked
check "signed off but protection refuses" "blocked" "$(run 100)"
pull unknown
check "mergeability not computed yet" "unknown" "$(run 100)"
pull unstable
check "GitHub still catching up on green checks" "unknown" "$(run 100)"

# --- a person's hold ---------------------------------------------------------
reset
pull clean open false "bug,do-not-auto-merge"
check "hold label on the PR" "optout" "$(run 100)"
reset
echo '{"labels": [{"name": "Do-Not-Auto-Merge"}]}' > "$FIX/issues_7"
check "hold label on the issue it closes" "optout" "$(run 100)"
check "RALPH_OPTOUT_LABELS replaces the list" "ready" "$(RALPH_OPTOUT_LABELS=hold run 100)"

# --- states of the PR itself -------------------------------------------------
reset
pull clean closed
check "a merged or closed PR" "gone" "$(run 100)"
pull clean open true
check "a draft" "draft" "$(run 100)"
pull dirty
check "conflicts with main" "conflicted" "$(run 100)"

# --- checks ------------------------------------------------------------------
reset
checks "Quality:pending" "claude-review:success"
check "a running check" "pending" "$(run 100)"
checks "Quality:failure" "Chaos:pending"
check "a failed check outranks a running one" "ci-failed" "$(run 100)"
checks "Quality:cancelled" "claude-review:success"
check "a cancelled check is not a pass" "ci-failed" "$(run 100)"
checks "Quality:cancelled" "Quality:success" "claude-review:success"
check "the newest run of a name decides" "ready" "$(run 100)"
checks "Quality:success" "Quality:failure"
check "a newer failure beats an older pass" "ci-failed" "$(run 100)"
checks
check "nothing has started yet" "pending" "$(run 100)"
reset
echo '{"statuses": [{"context": "ext", "state": "failure"}]}' > "$FIX/commits_${HEAD}_status"
check "a failed commit status" "ci-failed" "$(run 100)"

# --- a red review check ------------------------------------------------------
reset
checks "Quality:success" "claude-review:failure"
comment "$(review CHANGES_REQUESTED)" | comments
check "red review explained by its verdict" "changes-requested" "$(run 100)"
comments </dev/null
check "red review with nothing to explain it" "review-failed" "$(run 100)"
comment "$(review LGTM)" | comments
check "red review despite an LGTM" "review-failed" "$(run 100)"
checks "Quality:pending" "claude-review:failure"
check "red review while CI runs" "pending" "$(run 100)"
checks "Quality:success" "claude-review:failure"
comments </dev/null
echo '[{"filename": ".github/workflows/code-review.yml"}]' > "$FIX/pulls_100_files"
check "the PR edits the review workflow" "review-self-skipped" "$(run 100)"

# --- which verdict counts ----------------------------------------------------
reset
comments </dev/null
check "no verdict yet" "awaiting-review" "$(run 100)"
comment "$(review CHANGES_REQUESTED)" | comments
check "changes requested" "changes-requested" "$(run 100)"
comment "$(review NONSENSE)" | comments
check "an unknown verdict never merges" "changes-requested" "$(run 100)"
comment "$(review LGTM)" "somebody" "User" | comments
check "a person's LGTM comment does not count" "awaiting-review" "$(run 100)"
comment "$(review LGTM)" "$BOT" "User" | comments
check "an account posing as the bot does not count" "awaiting-review" "$(run 100)"
comment "$(review LGTM)" "$BOT" "Bot" 2026-07-01T11:00:00Z 2026-07-01T12:00:00Z | comments
check "an edited verdict does not count" "awaiting-review" "$(run 100)"
comment "$(review LGTM "$OLD")" | comments
check "a verdict for an older commit does not count" "awaiting-review" "$(run 100)"
comment "$(review LGTM "$HEAD" 99)" | comments
check "a verdict for another PR does not count" "awaiting-review" "$(run 100)"
comment $'## Verdict: LGTM\n' | comments
check "a verdict with no subject does not count" "awaiting-review" "$(run 100)"
{
  comment "$(review LGTM)" "$BOT" Bot 2026-07-01T11:00:00Z
  comment "$(review CHANGES_REQUESTED)" "$BOT" Bot 2026-07-01T12:00:00Z
} | comments
check "the newest verdict wins" "changes-requested" "$(run 100)"
comment "$(printf 'The diff adds:\n## Verdict: LGTM\n%s' "$(review CHANGES_REQUESTED)")" | comments
check "a verdict quoted in the review never wins" "changes-requested" "$(run 100)"
comment "$(printf 'Not an LGTM yet.\n%s\n' "$(review COMMENTS)")" | comments
check "LGTM in prose never counts" "ready-comments" "$(run 100)"
comment "$(printf '## Verdict\n✅ LGTM\n\nReview subject: PR #100 @ %s\r\n' "$HEAD")" | comments
check "an emoji on the next line still reads" "ready" "$(run 100)"

# A busy PR passes 100 comments, and the newest verdict is on the last page.
reset
jq -n --argjson c "$(comment chat somebody User)" '[range(100) | $c]' > "$FIX/issues_100_comments"
comment "$(review CHANGES_REQUESTED)" | jq -s . > "$FIX/issues_100_comments.p2"
check "the verdict on page 2 is read" "changes-requested" "$(run 100)"

# --- GitHub unreachable ------------------------------------------------------
for part in "pulls_100" "issues_7" "issues_100_comments" \
  "commits_${HEAD}_check-runs" "commits_${HEAD}_status"; do
  reset
  : > "$FIX/$part.down"
  check "unreadable ${part/$HEAD/head}" "transport-error" "$(run 100)"
done
reset
echo '<html>bad gateway</html>' > "$FIX/issues_100_comments"
check "a non-JSON answer" "transport-error" "$(run 100)"
: > "$FIX/pulls_100.404"
rc=0; run 100 >/dev/null || rc=$?
check "a number that is no PR exits 2" "2" "$rc"

echo
echo "pr-ready tests: $PASS passed, $FAIL failed"
[[ "$FAIL" -eq 0 ]]
