#!/usr/bin/env bash
# .claude/hooks/session-start.sh
#
# Set up a cloud session: the pinned toolchain in .venv and the git hooks, so
# check-all.sh gives the same verdict there as on a laptop and in CI. Does
# nothing on a person's own machine, where they run these two steps themselves.
set -euo pipefail

[[ "${CLAUDE_CODE_REMOTE:-}" == "true" ]] || exit 0

cd "${CLAUDE_PROJECT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"

# provision-venv.sh installs only when .venv is missing or has drifted from the
# pins, so a resumed session starts at once. Its output goes to a log: whatever
# this hook prints lands in the session's context.
log="$(mktemp)"
if ! bash scripts/provision-venv.sh >"$log" 2>&1; then
  tail -n 20 "$log" >&2
  echo "session-start: could not install the toolchain; run scripts/provision-venv.sh" >&2
  exit 1
fi
# The commit-msg hook is left out: it refuses git's own merge messages, and PRs
# land squashed under their title.
.venv/bin/pre-commit install >/dev/null
echo "windbreak: toolchain ready in .venv, pre-commit hook installed"
