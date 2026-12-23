#!/usr/bin/env bash
# scripts/ralph/watch-pr.sh
#
# Watch one PR and exit the moment there is something to do about it. A local
# session gets no PR webhooks, but a background task's exit does wake it, so
# one watcher per lane turns "CI went green" or "the verdict landed" into a
# wake instead of a wait for the next timer.
#
# Polls pr-ready.sh every INTERVAL seconds while the lane is in flight, then
# prints one line, "WATCH <PR> <token>", with pr-ready.sh's token. Two more
# tokens belong to the watcher:
#   timeout <last>    still in flight after TIMEOUT seconds
#   already-watching  a live watcher holds this PR, so launching one for every
#                     open PR on every wake costs nothing
#
# Every one of those exits 0. Exit 2 means the watch could not run at all:
# bad arguments, or pr-ready.sh reporting a usage or tooling error. A network
# failure is not that; pr-ready.sh says transport-error and the watch goes on.
#
# Usage:  watch-pr.sh <PR_NUMBER> [INTERVAL_SECONDS=30] [TIMEOUT_SECONDS=1800]
set -euo pipefail

readonly DEFAULT_INTERVAL_SECONDS=30
readonly DEFAULT_TIMEOUT_SECONDS=1800

# The tokens that mean "nothing to do yet". Every other token ends the watch.
# changes-requested is deliberately not here: that lane needs a fix now.
readonly IN_FLIGHT_TOKENS=" pending awaiting-review unknown transport-error "

die() { echo "watch-pr: $1" >&2; exit 2; }

pr="${1:-}"
interval="${2:-$DEFAULT_INTERVAL_SECONDS}"
timeout="${3:-$DEFAULT_TIMEOUT_SECONDS}"
[[ "$pr" =~ ^[0-9]+$ ]] || die "usage: watch-pr.sh <PR_NUMBER> [INTERVAL_SECONDS] [TIMEOUT_SECONDS]"
[[ "$interval" =~ ^[1-9][0-9]*$ ]] || die "INTERVAL_SECONDS must be a positive integer"
[[ "$timeout" =~ ^[1-9][0-9]*$ ]] || die "TIMEOUT_SECONDS must be a positive integer"

READY="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/pr-ready.sh"

# One pidfile per PR, in the shared git directory so that every worktree of
# this repository sees the same one.
git_dir="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" \
  || die "not inside a git repository"
pidfile="$git_dir/ralph-watch-$pr.pid"
if old_pid="$(cat "$pidfile" 2>/dev/null)" \
  && [[ "$old_pid" =~ ^[0-9]+$ ]] && kill -0 "$old_pid" 2>/dev/null; then
  echo "WATCH $pr already-watching"
  exit 0
fi
echo "$$" > "$pidfile"
# Remove the pidfile only while it is still ours: a later watcher may have
# taken over a stale one.
trap '[[ "$(cat "$pidfile" 2>/dev/null || true)" != "$$" ]] || rm -f "$pidfile"' EXIT

token="unknown"
SECONDS=0
while ((SECONDS < timeout)); do
  token="$("$READY" "$pr")" || die "pr-ready.sh could not check PR #$pr"
  if [[ "$IN_FLIGHT_TOKENS" != *" $token "* ]]; then
    echo "WATCH $pr $token"
    exit 0
  fi
  sleep "$interval"
done
echo "WATCH $pr timeout $token"
