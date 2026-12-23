# Claude Code Project Context: windbreak

An always-on AI forecast trader for binary event markets such as Kalshi, run by
one person on their own machine. [`README.md`](README.md) says what it is and
[`plans/SPEC_v3.md`](plans/SPEC_v3.md) specifies it.

**Read first:** [Critical Principles](.claude/docs/principles.md)

| For | Read |
|-----|------|
| The gates and the change process | [Workflow](.claude/docs/workflow.md) |
| What each threshold is and what enforces it | [Quality Standards](.claude/docs/quality-standards.md) |
| Test patterns | [Testing Strategy](.claude/docs/testing.md) |
| Scripts and code style | [Tool Usage](.claude/docs/tools.md) |
| When a check fails | [Troubleshooting](.claude/docs/troubleshooting.md) |
| The unattended backlog loop | [Ralph Fleet](scripts/ralph/FLEET.md), [agent map](.claude/agents/README.md) |

---

## 📋 Critical Principles (Quick Reference)

**For detailed explanation, see [.claude/docs/principles.md](.claude/docs/principles.md)**

1. **Use project scripts, not direct tools** - Invoke `./scripts/*`, never raw tools
2. **Never duplicate content (DRY)** - Always reference the canonical source
3. **No shortcuts - fix root causes** - Never bypass quality checks
4. **Stay Green** - Never request review with failing checks (gated workflow: 3 automated gates + manual pre-v1.0.0 mutation gate)
5. **Quality First** - Meet MAXIMUM QUALITY standards (90% coverage, ≤10 complexity); mutation ≥80% is the manual pre-v1.0.0 release gate
6. **Operate from project root** - Use relative paths, never `cd`
7. **Verify before commit** - All checks must pass (`./scripts/check-all.sh` → exit 0)
8. **A flaky test is worse than no test** - Fix its root cause, decouple what it tests, or delete it with a stated reason. Never retry, quarantine or skip it to get green
9. **No AI stand-ins** - Where a feature is meant to use a model, never answer with a keyword, regex or rule in its place. Without a model the feature refuses or reports "not checked". Recorded replies are for tests and demos, and say that they are recorded

**The Automated Gates**:
1. Gate 1: `./scripts/check-all.sh` passes (exit 0)
2. Gate 2: CI pipeline green (all jobs ✅)
3. Gate 3: Code review LGTM, or COMMENTS once every finding is filed (see [Reviews](#-reviews-comments-never-iterates))

**Manual pre-release gate** (run before a v1.0.0 ship — NOT an automated check):
- Mutation score ≥80% via `./scripts/mutation.sh` or the `mutation-gate.yml`
  workflow (`gh workflow run mutation-gate.yml`). Owner directive, issue #107.

**The one exception to Gate 1** covers checks whose subject is live GitHub
repository configuration rather than code in this tree — today that is exactly
one test. Five conditions, all required together, stated in full in
[Workflow §2.4](.claude/docs/workflow.md#24-exception-checks-whose-subject-is-live-repository-state)
and enforced by `tests/toolchain/test_live_state_gate_exception.py`, which fails
if that section and the tree disagree. An ordinary failing test is not covered
and never can be (issue #534).

---

## 🎯 Quality Standards (Quick Reference)

**For complete standards, see [.claude/docs/quality-standards.md](.claude/docs/quality-standards.md)**

| Metric | Threshold | Tool |
|--------|-----------|------|
| **Code Coverage** | ≥90%, over line **and** branch outcomes combined | pytest-cov |
| **Branch Coverage** | measured (`branch = true`) and folded into the ≥90% figure above — there is no second floor | pytest-cov |
| **Docstring Coverage** | 100% of public symbols (ruff `D1`) | ruff |
| **Mutation Score** | ≥80% (manual pre-v1.0.0 gate, not automated) | mutmut |
| **Cyclomatic Complexity** | ≤10 per function (xenon `--max-absolute B`) | xenon |
| **Security Vulnerabilities** | 0 critical/high | bandit, pip-audit |

Every row above is verified by `tests/toolchain/test_quality_standards_table.py`,
which reads this table and fails if a row names a tool the repo does not pin or a
threshold it does not configure. A row that cannot fail is worse than no row: it
is believed. Issue #411 removed one such row after it had been quoted as a hard
constraint in agent briefs.

**Linting is ruff's remit alone.** No second linter is installed, pinned, or run;
`pyproject.toml` records which rule families are selected, which are deliberately
not, and why. Beyond the table, code quality is enforced by ruff (lint + format,
ADR-0002), mypy strict, import-linter, vulture, and the whole pre-commit hook set
via `scripts/precommit.sh` (issue #401).

---

## 📖 Project Overview

```
windbreak/
├── windbreak/            # The package. Its processes, in the order an order travels:
│   ├── connector/        #   market data and account reads (Kalshi, paper exchange)
│   ├── screener/         #   which markets are worth a forecast
│   ├── forecast/         #   the model ensemble, citations, research budget
│   ├── selector/         #   edge after fees, sizing, correlation limits
│   ├── riskkernel/       #   independent veto over every order
│   ├── order_gateway/    #   the only code that submits orders
│   ├── ledger/           #   hash-chained record of everything above
│   ├── evaluation/       #   resolution tracking and forecast scoring
│   └── …                 #   scheduler, pipeline, dashboard, reports, alerts, config
├── tests/                # Mirrors the package, plus:
│   ├── toolchain/        #   tests that the gates and these docs say the same thing
│   ├── chaos/            #   fault injection over the order gateway
│   └── e2e/              #   real processes; the container tier needs docker
├── plans/                # SPEC_v3.md
├── plan/                 # Dated scope and backlog notes
├── docs/architecture/ADR/  # Decision records
├── git-issues/           # The epics and issues the backlog was filed from
├── deploy/               # Compose files and service units
├── prompts/              # Prompts for the scheduled scans
├── scripts/              # Every check. ralph/ is the unattended loop
└── .claude/              # docs, skills, agents, session hook
```

Import boundaries between the packages are enforced by import-linter, through
`scripts/architecture.sh`. Money, prices and probabilities never use floats
(`scripts/lint_no_floats.py`, SPEC S6.1).

---

## 🔄 Development Workflow

```bash
git checkout -b issue/<number>-<slug>
pytest --no-cov tests/selector/test_sizing.py   # red, then green, in seconds
./scripts/check-all.sh                          # the gate: must exit 0
git commit -m "feat(selector): add my feature (#123)"
git push -u origin HEAD                         # once, when it is ready to merge
```

Push when the branch is finished, not to see what CI says: every push re-runs
the whole of CI and the review. The full process is in
[Workflow](.claude/docs/workflow.md), and the `stay-green` skill walks it.

### Scripts

Run checks through `./scripts/*`, which use the pinned toolchain in `.venv`
(`./scripts/provision-venv.sh` creates it, shared by every worktree). `pytest`
on a path is the one exception, for the red-green loop.

| Script | What it does |
|--------|--------------|
| `./scripts/check-all.sh` | Every check below. Exit 0 means ready to commit |
| `./scripts/precommit.sh` | The whole pre-commit hook set over all files. Some hooks fix files: read the diff, then re-run |
| `./scripts/lint.sh` | ruff (with `D1` docstring presence), float-lint, shellcheck |
| `./scripts/format.sh` | ruff format, the only formatter (ADR-0002) |
| `./scripts/architecture.sh` | Import boundaries |
| `./scripts/typecheck.sh` | mypy, strict |
| `./scripts/security.sh` | bandit, pip-audit, detect-secrets |
| `./scripts/complexity.sh` | xenon enforces, radon reports |
| `./scripts/coverage.sh` | The whole test suite, once, in parallel, with the coverage floor |
| `./scripts/test.sh` | A slice of the suite: `--unit`, `--integration`, `--e2e` |
| `./scripts/e2e.sh --container` | The container tier. Needs docker, and is not in check-all |
| `./scripts/mutation.sh` | Mutation testing. Manual, before v1.0.0 only |

One hook is left out of check-all by name: `no-commit-to-branch`, which is a
branch policy and not a quality check (issue #127).

### Code style

Everything public has a type annotation and a docstring.

**Docstring Style (Google Format)**: a one-line summary, then `Args:`,
`Returns:` and `Raises:` where they apply. Longer examples are in
[Tool Usage](.claude/docs/tools.md) and [Testing Strategy](.claude/docs/testing.md).

Never add `# noqa`, `# type: ignore` or a skipped test to get past a check. The
one allowed form names a tracking issue: `# noqa: RULE  # Issue #N: <reason>`.

---

## 💬 Reviews: COMMENTS never iterates

`.github/workflows/code-review.yml` posts one comment per head commit, as
`github-actions[bot]`, ending in `## Verdict: LGTM | COMMENTS | CHANGES_REQUESTED`
and a `Review subject:` line that names the PR and the commit. This repository
is public, so trust a verdict only from that author, unedited, for the current
head. `./scripts/ralph/pr-ready.sh <PR>` checks all of that and says what to do.

- **LGTM**: merge on green CI.
- **COMMENTS**: a sign-off with findings that do not block. Never push a fix for
  them. File each one as a follow-up issue labeled `P0` (security, data loss,
  crash), `P1` (wrong on a reachable path), `P2` (degraded, or a missing test) or
  `P3` (style, docs), then merge on green CI.
- **CHANGES_REQUESTED**: fix it test-first, push once, wait for the new verdict.
- Anything else: do not merge. Say so.

A PR labeled `do-not-auto-merge` belongs to a person. A PR that edits
`code-review.yml` is never reviewed automatically and needs a person to merge it.

---

## 📚 Skills

In `.claude/skills/<name>/SKILL.md`. Load the one that fits before starting.

| Stage | Skills |
|-------|--------|
| Decide | [decide](.claude/skills/decide/SKILL.md) and [decide-design](.claude/skills/decide-design/SKILL.md) (an interactive sheet for open questions), [architectural-decisions](.claude/skills/architectural-decisions/SKILL.md) |
| Plan | [spec-decomposition](.claude/skills/spec-decomposition/SKILL.md), [tracer-code](.claude/skills/tracer-code/SKILL.md), [backlog-grooming](.claude/skills/backlog-grooming/SKILL.md), [prompt-engineering](.claude/skills/prompt-engineering/SKILL.md) |
| Build | [stay-green](.claude/skills/stay-green/SKILL.md), [testing](.claude/skills/testing/SKILL.md), [bug-squashing-methodology](.claude/skills/bug-squashing-methodology/SKILL.md), [max-quality-no-shortcuts](.claude/skills/max-quality-no-shortcuts/SKILL.md), [mutation-testing](.claude/skills/mutation-testing/SKILL.md) |
| Secure | [security](.claude/skills/security/SKILL.md), [cve-remediation](.claude/skills/cve-remediation/SKILL.md) |
| Ship | [git-workflow](.claude/skills/git-workflow/SKILL.md), [review-diff](.claude/skills/review-diff/SKILL.md), [await-claude-review](.claude/skills/await-claude-review/SKILL.md), [address-feedback](.claude/skills/address-feedback/SKILL.md), [ci-debugging](.claude/skills/ci-debugging/SKILL.md), [comprehensive-pr-review](.claude/skills/comprehensive-pr-review/SKILL.md) |
| Drain and scan | [ultracode](.claude/skills/ultracode/SKILL.md) (many lanes at once), [flare](.claude/skills/flare/SKILL.md) (file one bug well), [de-slopify](.claude/skills/de-slopify/SKILL.md), [scan-issue-writer](.claude/skills/scan-issue-writer/SKILL.md), [discord-ralph-recap](.claude/skills/discord-ralph-recap/SKILL.md) |

The skills are shared with the owner's other repositories. Fix one here only for
something true of this repository, and take the rest upstream.

---

## Appendix A: AI Subagent Guidelines

Give each subagent the task and why it matters, the files and issues it needs,
what must finish first, and how you will know it is done (`check-all.sh` exits
0). Say which decisions come back to you.

**Run work in parallel only when it cannot collide.** Before giving a lane a
task, list the files it will change and compare them with every unmerged branch:
`git diff --name-only $(git merge-base origin/main <head>) <head>`. On any
overlap the task waits. A conflict costs a re-push, and every push re-runs CI.

## Appendix B: Key Files

- `pyproject.toml`: every tool's configuration, with the reasons
- `constraints-quality.txt`: the pinned toolchain, in CI and locally
- `.pre-commit-config.yaml`: the hook set
- `scripts/ralph/state.json`: the loop's lane cap and counters
