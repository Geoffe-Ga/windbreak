#!/usr/bin/env bash
# scripts/ralph/pr-ready.sh
#
# Authoritative "is this lane safe to merge?" check for the Ralph orchestrator
# (ralph-tick.md Step 1), watch-pr.sh, and the address-feedback and
# await-claude-review skills. Prints exactly one token and exits 0. It is a
# query: exit 2 means a usage or tooling error, never a verdict on the PR.
#
#   Merge now
#     ready                LGTM for this head, every check passed, up to date
#     ready-comments       same with COMMENTS: file each finding as a follow-up
#                          issue first, then merge. Never iterate on it.
#   Act on the lane
#     behind               signed off and green, but main moved: sync first
#     conflicted           conflicts with main; GitHub starts no CI or review runs
#     ci-failed            a check other than the review failed
#     changes-requested    the verdict for this head is neither LGTM nor COMMENTS
#     review-failed        the review check failed with no verdict to explain it
#   Wait
#     pending              checks still running, or not started yet
#     awaiting-review      checks passed, no verdict for this head yet
#     unknown              GitHub has not finished computing mergeability
#     transport-error      GitHub could not be read; says nothing about the PR
#   Needs a person
#     draft                still a draft
#     optout               a hold label on the PR or on the issue it closes
#     blocked              signed off and green, but branch protection refuses
#     review-self-skipped  the PR edits code-review.yml, so the reviewer skips it
#   gone                   already merged or closed
#
# WHICH VERDICT COUNTS. The repository is public, so anyone can comment
# "## Verdict: LGTM". A verdict counts only when all of these hold:
#   * the github-actions[bot] app posted it, and nobody edited it since;
#   * it names this PR and this exact head commit on its "Review subject:" line
#     (issue #400), so a review of older code or of another PR never counts;
#   * it is the newest such comment, read from its LAST verdict line.
#
# The review check may be red on purpose: a CHANGES_REQUESTED verdict can fail
# it. So a failing review check on its own is explained by its verdict first,
# and reads as review-failed only when no verdict explains it.
#
# Everything here is REST (`gh api`), because some cloud sessions refuse the
# GraphQL that `gh pr view` and `gh pr checks` use.
#
# Usage:  pr-ready.sh <PR_NUMBER> [--repo <owner/repo>]
# Env:    RALPH_OPTOUT_LABELS  space-separated hold labels (do-not-auto-merge)
set -euo pipefail

readonly PAGE_SIZE=100
readonly MAX_PAGES=20 # 2,000 comments or checks: far past any real PR
readonly REVIEW_CHECK="claude-review"
readonly REVIEW_WORKFLOW=".github/workflows/code-review.yml"
readonly REVIEW_BOT="github-actions[bot]"
readonly OPTOUT_LABELS="${RALPH_OPTOUT_LABELS:-do-not-auto-merge}"

die() { echo "pr-ready: $1" >&2; exit 2; }
emit() { printf '%s\n' "$1"; exit 0; }

pr=""
# gh fills {owner}/{repo} in from the checkout's remote.
repo="{owner}/{repo}"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --repo) [[ $# -ge 2 ]] || die "--repo needs a value"; repo="$2"; shift 2 ;;
    -*)     die "unknown option: $1" ;;
    *)      [[ -z "$pr" ]] || die "unexpected extra argument: $1"; pr="$1"; shift ;;
  esac
done
[[ "$pr" =~ ^[0-9]+$ ]] || die "usage: pr-ready.sh <PR_NUMBER> [--repo <owner/repo>]"
command -v gh >/dev/null 2>&1 || die "gh CLI not found"
command -v jq >/dev/null 2>&1 || die "jq not found"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/ralph/verdict-regex.sh
# shellcheck disable=SC1091  # sourced at runtime; not followed without -x
source "$SCRIPT_DIR/verdict-regex.sh"

# Read one endpoint. An unreadable answer is about the network, not the PR.
api() {
  local out
  out="$(gh api "repos/$repo/$1" 2>/dev/null)" || return 1
  jq -e . >/dev/null 2>&1 <<<"$out" || return 1
  printf '%s\n' "$out"
}

# Read every page of a list endpoint as one JSON array. $2 selects the array
# inside each page. Pages are walked by hand because `gh api --paginate` can
# stop early without an error, and a missed page could hide the newest verdict.
api_list() {
  local path="$1" select="$2" page=1 body items all='[]'
  while ((page <= MAX_PAGES)); do
    body="$(api "$path?per_page=$PAGE_SIZE&page=$page")" || return 1
    items="$(jq -c "$select" <<<"$body")" || return 1
    all="$(jq -c -s 'add' <<<"$all $items")" || return 1
    (($(jq 'length' <<<"$items") == PAGE_SIZE)) || { printf '%s\n' "$all"; return 0; }
    page=$((page + 1))
  done
  return 1 # more pages than the cap: never judge a list we only half read
}

# True when the JSON label array on stdin holds one of the hold labels.
has_optout() {
  jq -e --arg want "$OPTOUT_LABELS" \
    '($want | ascii_downcase | split(" ")) as $w
     | any(.[]; (.name | ascii_downcase) as $n | $w | index($n))' >/dev/null
}

if ! pull="$(api "pulls/$pr")"; then
  # A number that is not a pull request would otherwise read as an outage and
  # keep a watcher polling until its timeout.
  if [[ "$(gh api "repos/$repo/pulls/$pr" 2>&1 || true)" == *"HTTP 404"* ]]; then
    die "no pull request #$pr in this repository"
  fi
  emit transport-error
fi
[[ "$(jq -r '.state' <<<"$pull")" == "open" ]] || emit gone
[[ "$(jq -r '.draft' <<<"$pull")" != "true" ]] || emit draft

# --- a person's hold, on the PR or on any issue it closes --------------------
if jq '.labels' <<<"$pull" | has_optout; then emit optout; fi
linked="$(jq -r '.body // ""' <<<"$pull" \
  | grep -oiE '(close[sd]?|fix(e[sd])?|resolve[sd]?)[[:space:]]+#[0-9]+' \
  | grep -oE '[0-9]+' | sort -u || true)"
for issue in $linked; do
  issue_json="$(api "issues/$issue")" || emit transport-error
  if jq '.labels' <<<"$issue_json" | has_optout; then emit optout; fi
done

merge_state="$(jq -r '.mergeable_state // "unknown"' <<<"$pull")"
[[ "$merge_state" != "dirty" ]] || emit conflicted

# --- checks on the head commit -----------------------------------------------
head_sha="$(jq -r '.head.sha' <<<"$pull")"
runs="$(api_list "commits/$head_sha/check-runs" '.check_runs')" || emit transport-error
statuses="$(api_list "commits/$head_sha/status" '.statuses')" || emit transport-error
# The newest run of each name decides, as it does for branch protection: a run
# cancelled by a newer push of the same commit is not a failure.
checks="$(jq -r --argjson statuses "$statuses" '
  (group_by(.name) | map(max_by(.id))
   | map({name, state: (if .status != "completed" then "pending"
       elif (.conclusion | IN("success", "neutral", "skipped")) then "pass"
       else "fail" end)}))
  + ($statuses | map({name: .context, state: (if .state == "success" then "pass"
       elif .state == "pending" then "pending" else "fail" end)}))
  | .[] | "\(.state)\t\(.name)"' <<<"$runs")"

[[ -n "$checks" ]] || emit pending # nothing has started for this head yet
failed="$(sed -n 's/^fail\t//p' <<<"$checks")"
if [[ -n "$failed" && "$failed" != "$REVIEW_CHECK" ]]; then emit ci-failed; fi
if grep -q '^pending' <<<"$checks"; then emit pending; fi

# --- the verdict for this exact head -----------------------------------------
comments="$(api_list "issues/$pr/comments" '.')" || emit transport-error
verdict="$(jq -r --arg bot "$REVIEW_BOT" \
  --arg subject "Review subject: PR #$pr @ $head_sha" '
  map(select(.user.login == $bot and .user.type == "Bot"
      and .created_at == .updated_at
      and ((.body // "") | split("\n") | map(rtrimstr("\r")) | index($subject))
      and (.body | test("'"$VERDICT_RE"'"))))
  | max_by(.created_at)
  | if . == null then "" else
      ([.body | scan("'"$VERDICT_TOKEN_RE"'") | .[0]] | last // "unreadable"
       | ascii_upcase)
    end' <<<"$comments")"

if [[ -z "$verdict" ]]; then
  files="$(api_list "pulls/$pr/files" '.')" || emit transport-error
  if jq -e --arg f "$REVIEW_WORKFLOW" 'any(.[]; .filename == $f)' >/dev/null <<<"$files"; then
    emit review-self-skipped
  fi
  [[ -z "$failed" ]] || emit review-failed
  emit awaiting-review
fi

case "$verdict" in
  LGTM)     signed_off="ready" ;;
  COMMENTS) signed_off="ready-comments" ;;
  *)        emit changes-requested ;;
esac
# Signed off, yet the review check is red: something after the verdict broke.
[[ -z "$failed" ]] || emit review-failed

case "$merge_state" in
  clean | has_hooks) emit "$signed_off" ;;
  behind) emit behind ;;
  # Every check passed above, so "unstable" is GitHub still catching up.
  unknown | unstable) emit unknown ;;
  *) emit blocked ;;
esac
