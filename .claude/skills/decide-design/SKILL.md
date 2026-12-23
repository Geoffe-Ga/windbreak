---
name: decide-design
description: >-
  Run a visual design overhaul from choice to merged code. Build a one-page
  sample book whose options are live rendered samples, not descriptions, with
  a phone preview that combines every pick. Then write the picks into
  DESIGN.md, file an ordered epic of build issues, and drive them to merged
  PRs. Use when the user says "/decide-design", "give me design options",
  "help me pick a look", "design overhaul", "let me choose fonts, icons and
  colours", or pastes a block starting "# ... design overhaul: my picks". Do
  NOT use for decisions that are about trade-offs rather than looks, such as
  architecture, vendors or process (use decide). Do NOT use for polishing one
  screen to an existing system or for filing a single ticket (use flare).
metadata:
  author: Geoff
  version: 1.0.0
---

# Decide Design

Let the owner choose a new look by seeing it, then turn their picks into the design system and the code, one ordered, reviewed PR at a time.

A design choice made from a description is a guess. Every option on the sheet must be a real rendering of the product in that style, so the owner judges what they will get.

## Instructions

### Step 1: Ground in the project before drawing anything

1. Read `CLAUDE.md`, `DESIGN.md` (and the token file it mirrors, e.g. the `:root` block of the main stylesheet), the PRD or product spec, and any ADRs.
2. Write down the **non-negotiables** that every option must respect, and the **ratified records** an option would contradict. Typical ones: a content security policy that forbids remote fonts or images, an offline or PWA precache rule, a script/style size budget, WCAG contrast pairs checked by a test, minimum touch targets, a "light only" or "no animation" rule in the spec.
3. List what exists today for each element. The current look is always an option, labelled **Today**.

### Step 2: Choose the questions and the options

1. Pick 6–10 elements that change how the product feels. These ten covered a full overhaul well: typeface, page headings, icons, pictures, home layout, buttons, cards and depth, a second colour, motion, dark or evening theme.
2. For each, offer **Today** plus 2–4 alternatives that differ in character, not in degree. Name each in two or three words and give it a one-line description.
3. Give each option a **build spec**: exact fonts and weights, colours as hex values, sizes, radii, durations. The copy-out block hands this to the build step, so it must be precise enough to implement without asking.
4. An option that contradicts a ratified record stays on the sheet if the owner might want it, but its description says what would have to change (e.g. "Needs a PRD UI-001 amendment first").

### Step 3: Build the sample book

Build one self-contained HTML page. [references/page-architecture.md](references/page-architecture.md) describes how it is made. [assets/example-sample-book.html](assets/example-sample-book.html) is a full working example (Warmly, ten questions) to adapt; don't write it from scratch.

- The page wears the project's **own current** design system, so only the samples carry the new looks.
- Every option card holds a live mini rendering of the product in that style, combined with the owner's other current picks.
- A sticky phone mockup on wide screens (inline on phones) shows the whole home screen built from every pick so far.
- Picks and notes save in `localStorage`. **Copy for Claude** copies a markdown block: one line per element with its pick and build spec, the notes, and a "Keep while building" list of the non-negotiables from Step 1. The same text is always visible in a read-only box, for when the clipboard is blocked.
- Preview fonts may load from Google Fonts on the sheet itself; the spec still says to self-host them if the product's CSP requires it.

If an artifact or page-publishing tool is available, read its page rules, then publish the HTML as a plain single page. Otherwise open it locally and give the path. Tell the owner to pick, press **Copy for Claude** and paste the result back. Then end the turn. The picks exist only in their browser until they paste them.

### Step 4: Write the picks into the design system

When the block comes back:

1. Play it back as a short table of element and pick, and flag any pick that needs a ratified record changed.
2. Before building anything, check that the default branch's CI is green. If every PR fails the same way on code it did not touch (for example a new dependency advisory), fix that shared cause first in its own PR.
3. Check for open issues the picks supersede, and say on them which parts the picks replace.

### Step 5: File the build as an ordered epic

Use the `flare` skill's epic decomposition, or file directly with `gh issue create --body-file`. File one epic holding the picks table, and sub-issues in dependency order. Write each in the six-part prompt format: role, goal, context, output format, acceptance criteria, constraints.

1. **Foundation:** write every pick into `DESIGN.md`, build the token-level ones (fonts, colours, type, buttons, cards), and mark the rest "built in #N". This keeps `DESIGN.md` honest and its token-sync test green.
2. **Components:** the icon set, then the illustrations. These can run in parallel once the foundation has merged.
3. **Layouts** that use them, such as the home screen.
4. **Motion**, after the parts it animates exist.
5. **Ratified-record changes**, such as a new theme the spec forbids: the amendment and the ADR go in the same PR as the code, and that PR waits for the owner's approval.

### Step 6: Build: pilot one lane, then waves

1. Before starting any lane, free shared resources: a preview or dev server you left on the end-to-end test port will make every lane's browser tests run against the wrong build.
2. Pilot the foundation lane end to end, through CI and review, and merge it before starting any other lane. Every later lane rebases onto it.
3. Then run lanes in small waves, capped by available RAM (roughly cores ÷ 2, fewer if RAM is tight), each in its own git worktree. A lane brief names the issue, the files to read first, the gates, the test-database and port setup, and "drive to LGTM and green CI, do not merge".
4. Merge a lane when every required check is green and the latest review verdict for its HEAD is LGTM. A lane that changes a ratified record is merged only by the owner.
5. When a lane merges, tell the running lanes so they rebase.

### Step 7: Report

Give each PR with its state, what changed in `DESIGN.md`, any value you had to adjust for contrast (with the reason), and what is still open.

## Examples

### Example 1: Full overhaul (Warmly, December 2026)

The owner asked for "a font, more icons and images, centring, modern and beautiful". The sheet asked ten questions. They picked Instrument Serif and Sans, a wavy-underlined heading, hand-drawn icons, the "Letters" illustration, three square home tiles, pressed-paper buttons, tinted cards, plum, tender motion and an evening theme. The evening theme contradicted the PRD's "light only" rule, so the sheet flagged it and its issue carries the PRD amendment and waits for the owner. Before building, every PR was red on a new `cross-spawn` advisory; it was fixed first in its own PR. The foundation issue was piloted alone.

### Example 2: A narrower question

The owner says "help me pick a button style and a card style". Build a two-question sheet with the same structure: still rendered samples, still a combined preview of one screen and still the copy block. There is no epic: one issue, one PR.

### Example 3: The owner says "write my answers to DESIGN.md" but pasted nothing

The picks live in their browser. Ask them to press **Copy for Claude** and paste it. Don't guess the picks or try to read their browser storage.

## Troubleshooting

### The page shows unstyled samples or the wrong font

Each sample root needs every `data-*` attribute set (the current picks merged with the option being shown). If one is missing, the CSS selectors for that element don't match. In the example, `render()` sets them all.

### A lane's end-to-end tests fail on CSP or header checks it didn't touch

Something else is serving on the test port (often a preview you started for the owner). Playwright reuses whatever is already listening there. Move your server to another port and rerun.

### A pick fails a contrast test

Choose the nearest value that passes, keep its character, and say so in the PR and in `DESIGN.md`. Never weaken the test.
