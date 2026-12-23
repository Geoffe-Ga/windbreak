---
name: review-diff
description: >-
  Perform a thorough self-review of the current branch's changes against its
  issue/spec before opening a PR — logic errors, missing edge cases,
  architectural misalignment, unclear naming, and incomplete implementations
  automated tools miss. Use when the user says "review diff", "review my
  changes", "self review", "check my work", or "am I ready for PR". Do NOT use
  for reviewing someone else's PR (use `comprehensive-pr-review`) or for running
  the tests and the quality gate (use `stay-green`).
metadata:
  author: Geoff
  version: 1.1.0
---
# Review Diff

Perform a thorough self-review of the current branch's changes before opening a
PR. Catch issues that automated tools miss: logic errors, missing edge cases,
architectural misalignment, unclear naming, and incomplete implementations.

---

## Trigger

Activate when the user says any of:
- "review diff"
- "review my changes"
- "self review"
- "check my work"
- "am I ready for PR"

---

## Instructions

### 1. Gather the Diff

```bash
# What branch are we on?
git branch --show-current

# What's the full diff against main?
git diff main...HEAD

# What commits are included?
git log main..HEAD --oneline

# Any uncommitted changes?
git status
git diff
```

### 2. Read the Issue Specification

Identify which issue this branch implements from the branch name (e.g.,
`issue/532-picker-sees-every-lane`) and read it:

```bash
gh issue view 532 --comments
```

Load the acceptance criteria. These are your review checklist.

### 3. Review Dimensions

Evaluate the diff across each of these dimensions. For each finding, note the
file, line number, and specific concern.

#### Correctness
- Does the code actually do what the issue asks for?
- Are there off-by-one errors, wrong comparisons, inverted conditions?
- Are error cases handled? What happens on empty input, None, 0, negative?
- Is every ledger write committed before the state it records is acted on?
- Is money integer micros or `Decimal` on every path, never a float?

#### Completeness
- Is every acceptance criterion addressed?
- Are there tasks in the issue that were skipped or partially done?
- Are there new code paths missing test coverage?
- Is the new code reachable from the shipped CLI, or is it built but wired to nothing?
- If a config field was added, does something read it?

#### Types and Contracts
- Are function signatures fully typed (no implicit `Any`)?
- Do parsed exchange and model responses match the schema the code assumes?
- Are Optional fields handled correctly (not assumed to be present)?

#### Naming and Clarity
- Do variable and function names accurately describe their purpose?
- Would a new team member understand this code without explanation?
- Are there abbreviations or acronyms that should be spelled out?
- Are boolean variables named as questions (`is_active`, `has_completed`)?

#### Patterns and Consistency
- Does new code follow existing patterns in the codebase?
- Are imports organized the same way as neighboring files?
- Are error responses consistent with existing endpoint conventions?
- Is the test structure consistent with existing tests?

#### Security
- Is user input validated at the boundary?
- Are SQL queries parameterized?
- Can untrusted text (a market title, a research page, a tracker comment) reach a prompt or a command unsanitized?
- Are secrets kept out of code and test fixtures?

#### Performance
- Are there repeated ledger scans inside a loop?
- Are exchange list calls paginated and rate-limited?
- Does a model call happen that a cache, a budget check or an earlier filter should have prevented?

### 4. Check Test Quality

Read every new or modified test. For each test, verify:

- It tests behavior, not implementation details
- It would fail if the feature broke (not a tautology)
- Edge cases are covered (empty, null, boundary values, error states)
- Test names clearly describe what they verify
- Test data is minimal and purposeful (no copy-pasted blobs)

### 5. Verify Gate 1

```bash
./scripts/check-all.sh
```

If it fails, fix the root cause (see `stay-green`) before continuing the review.

### 6. Present the Review

Structure your findings as:

#### Summary
One paragraph on the overall quality and completeness of the changes.

#### Acceptance Criteria Checklist
```
- [x] Criterion 1 — met (file:line)
- [x] Criterion 2 — met (file:line)
- [ ] Criterion 3 — NOT met, because...
```

#### Findings (if any)
Group by severity:

**Must fix** — Issues that would block a PR:
- Correctness bugs, missing acceptance criteria, security issues

**Should fix** — Issues worth addressing before merge:
- Missing edge case tests, unclear naming, minor type issues

**Consider** — Suggestions for improvement, not blockers:
- Style preferences, alternative approaches, future considerations

#### Verdict
One of:
- **Ready for PR** — all criteria met, no must-fix issues
- **Almost ready** — minor fixes needed, list them
- **Needs more work** — significant gaps, describe what's missing

---

## Rules

- Be honest. The point of self-review is to catch problems, not to rubber-stamp.
- Reference specific files and line numbers for every finding.
- If you find a bug, fix it — don't just report it.
- If the verdict is "Ready for PR," say so with confidence.
