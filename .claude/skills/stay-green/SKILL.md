---
name: stay-green
description: >-
  TDD development workflow through this repository's three automated gates:
  Gate 1 is the local `./scripts/check-all.sh` run, closed once after
  Red-Green-Refactor cycles on targeted tests, Gate 2 is CI, Gate 3 is code
  review. Mutation testing is a separate manual pre-v1.0.0 gate, not part of
  the run. Use when implementing features, fixing bugs, or doing any
  development work. Ensures code is never pushed without passing tests and
  quality checks. Do NOT use for bug-specific debugging (use
  bug-squashing-methodology), for red CI (use ci-debugging), for acting on a
  review (use address-feedback), or for draining a whole backlog autonomously
  (use ultracode).
metadata:
  author: Geoff
  version: 3.0.0
---

# Stay Green

Write tests first, then code. Never declare work finished until every gate is
green.

## The gate sequence

The gates are defined once, in
[`.claude/docs/workflow.md` §2.1](../../docs/workflow.md#21-the-gates). This is
a summary of that section, not a second copy of it — when the two disagree, the
document is right and this file is stale.

1. **Gate 1: Local Pre-Commit** — `./scripts/check-all.sh` exits 0.
2. **Gate 2: CI Pipeline** — every required CI job green.
3. **Gate 3: Code Review** — `LGTM`, or `COMMENTS` with every finding filed as
   a follow-up issue. `CHANGES_REQUESTED` sends you back to Gate 1.

Each is green before the next begins. A fix at Gate 2 or Gate 3 sends you back
to Gate 1.

Mutation testing (≥80%) is **not** a fourth automated gate. It is the
[manual pre-v1.0.0 release gate](../../docs/workflow.md#21a-manual-pre-release-gate-mutation-testing-80)
— `./scripts/mutation.sh`, run before shipping v1.0.0 and never on
push, PR or pre-commit (owner directive, issue #107).

## Instructions

### The ladder

Run each rung once, cheapest first. Running one on top of another buys nothing
and doubles the wait:

| Rung | Runs | Cost |
| --- | --- | --- |
| Targeted tests (`pytest --no-cov <path>`) | every Red-Green cycle | seconds |
| `./scripts/check-all.sh` | once, when the targeted tests are green | minutes |
| `git commit` hooks (staged files only) | automatic | seconds |
| CI | once per push | longest |

### The TDD loop (inside Gate 1)

1. **Red** — write a failing test describing the behavior you want
   ```bash
   pytest --no-cov tests/selector/test_sizing.py  # Should fail
   ```

2. **Green** — write just enough code to make the test pass
   ```bash
   pytest --no-cov tests/selector/test_sizing.py  # Should pass
   ```

3. **Refactor** — clean up while keeping tests green

Repeat for each small piece of functionality. Write tests incrementally, not
all at once. Run only the tests you are touching: a targeted run takes seconds,
so it is cheap enough to run every time. `--no-cov` is needed because the
configured coverage floor is measured over the whole suite, so any partial run
would fail it. The whole suite, and the floor, belong to closing Gate 1.

### Closing Gate 1

```bash
./scripts/check-all.sh
```

Run the project script, not the underlying tools directly — it dispatches the
whole pre-commit hook set plus the dedicated gates, so a green run here is a
superset of CI's checks rather than a hand-maintained subset of them.

When checks fail: read errors, fix issues, run again. Repeat until all green.
Use `./scripts/fix-all.sh` for lint and format failures; never hand-patch what
the formatter owns.

Quality checks include: the whole pre-commit hook set (file hygiene, vulture,
shellcheck), formatting (ruff format — the single formatter authority,
[ADR-0002](../../../docs/architecture/ADR/0002-single-formatter-ruff-format.md)),
linting and docstring presence (ruff), architecture boundaries (import-linter),
type checking (mypy), complexity ≤10 per function (xenon), security (bandit,
pip-audit, detect-secrets), and the test suite with coverage ≥90% (pytest). The
authoritative list is CLAUDE.md's `check-all.sh` section.

**Push once.** Every push costs a full CI run and a fresh review, and it
supersedes any verdict already posted. Finish the change and close Gate 1
first; never push to find out what CI thinks.

**Never green a flaky test.** Fix its root cause, decouple what it tests, or
delete it with a stated reason. Don't retry, quarantine or skip it.

### After the push: await the reviewer

Don't poll and don't `sleep`. Use `await-claude-review`: it subscribes to the
PR and ends the turn, and the verdict comment wakes the session. From there
`address-feedback` runs the merge gate or the fix loop.

### Work is DONE when

1. Gate 1 is green: `./scripts/check-all.sh` exits 0
2. Gate 2 is green: every required CI job passes
3. Gate 3 is green: the verdict for the current HEAD is `LGTM`, or `COMMENTS`
   with its findings filed

There is exactly one exception, and it is narrower than it sounds: a check
whose subject is **live GitHub repository configuration** — something a pull
request cannot change — under five conditions that must *all* hold. They are
stated in
[`workflow.md` §2.4](../../docs/workflow.md#24-exception-checks-whose-subject-is-live-repository-state)
and deliberately nowhere else; read them there before claiming it, because an
ordinary red test satisfies two of the five and is still not covered. Anything
else red means the work is not done.

## Examples

### Example 1: Adding a New Function

```python
# Red: write the failing test
def test_position_size_scales_with_conviction():
    assert position_size(base_micros=1_000_000, conviction=3) == 3_000_000

# Green: make it pass
def position_size(base_micros: int, conviction: int) -> int:
    return base_micros * conviction

# Refactor: (already clean, move on)
# Gate 1: ./scripts/check-all.sh -> exit 0
```

### Example 2: Fixing a Formatting Failure

```bash
# Gate 1 fails on formatting
$ ./scripts/check-all.sh
ruff-format..............................................................Failed

# Auto-fix and re-run
$ ./scripts/fix-all.sh
$ ./scripts/check-all.sh
# All passed!
```

## Troubleshooting

### Error: Coverage below 90%
```bash
./scripts/coverage.sh  # See what's not covered
# Add tests for uncovered lines, then re-run ./scripts/check-all.sh
```

### Error: Complexity above 10
```bash
./scripts/complexity.sh  # Find complex functions
# Extract helper functions, simplify branching
# Then verify: ./scripts/check-all.sh
```

### Error: Type errors
```bash
./scripts/typecheck.sh  # See specific errors
# Add/fix type annotations
# Then verify: ./scripts/check-all.sh
```
