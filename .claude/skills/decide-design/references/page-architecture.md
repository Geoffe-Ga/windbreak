# Sample book: how the page is built

The working example is `assets/example-sample-book.html` (about 350 lines). Adapt it: change the question data, the product mock and the style rules. The structure stays the same.

## Data

```js
const Q = [
  { id: 'font', name: 'Typeface', ask: 'Which typefaces should it speak in?',
    why: 'One line on what this decides and any constraint on it.',
    replay: 0, // 1 adds a "Play again" button (motion questions)
    opts: [
      { v: 'system', n: 'The device’s own', d: 'One-line description.', today: 1,
        spec: 'Keep the system-ui stack; no font files.' },
      { v: 'contrast', n: 'High contrast', d: '…',
        spec: 'Headings Instrument Serif 400 …; self-host Latin-subset woff2.' },
    ] },
];
```

- `DEF` holds each question's `today` option. `cur()` merges the owner's picks over it.
- The `state` shape is `{ picks: {font: 'contrast'}, notes: {font: '…'}, overall: '…' }`. It is saved to `localStorage` under a versioned key and also registered with `window.claude?.hot?.snapshot` when that exists.

## The product mock

- One root class (`.w`) carries the product's real tokens as CSS custom properties. Every look is a `data-*` attribute on that root: `data-font`, `data-head`, `data-icons`, `data-art`, `data-layout`, `data-shape`, `data-surface`, `data-accent`, `data-motion`, `data-eve`.
- Style rules key off those attributes (`.w[data-shape=pill] .btn {…}`), so a sample is just markup plus attributes.
- Markup comes from small functions: `bar()` for the top bar, `hb()` for the heading block, `body(o)` for the home layout, `home(o)` for the whole screen. `FR[question](o)` returns the fragment that best shows one question: the type sample, the icon grid, the empty state with a picture, the buttons and chips.
- Icons are inline SVG paths in an object `P`. Shapes that can take a wash have `class="f"`. Styles switch between line, duotone, medallion and roughened through CSS and one shared SVG filter.
- Illustrations are inline SVG strings coloured only through classes (`.st1`, `.seal`…), so they follow the accent and theme picks. Strokes meant to animate carry `class="draw"`.
- Motion uses CSS keyframes inside `@media (prefers-reduced-motion: no-preference)`, triggered by toggling a `play` class on the sample root after a reflow.

## Rendering

`render()` does all of this on every change:

1. Sets every attribute on the phone root and fills it with `home(cur())`.
2. For each option card, sets attributes to `cur()` with that one question overridden, and fills it with that question's fragment.
3. Syncs the radios, notes, the progress count, the index chips and the spec text.

Previews are `aria-hidden` mockups made of `span`s, not buttons. Each option is a `label` wrapping a visible native radio, inside a `fieldset` with a `legend`.

## The copy-out block

`spec()` produces:

```
# <Product> design overhaul: my picks

Picked on <local date> in the <product> design choices page. Please /flare this and build it.

1. Typeface: High contrast
   <build spec>
   My note: <note, if any>
…
Also: <overall note>

Keep while building:
- <each non-negotiable from the grounding step>
```

An element that wasn't picked says "(not picked, keep today)". The **Copy for Claude** button calls `navigator.clipboard.writeText` from its click handler. If that fails, it selects the read-only textarea and says to press Ctrl+C or ⌘C.

## Layout

- Wide screens: a `minmax(0,1fr) 380px` grid with the phone sticky on the right. Below 1040px: title, phone, questions, copy, in that order.
- Option grid: `repeat(auto-fill, minmax(232px, 1fr))`. In each card the text comes first and the preview is `flex: 1`, so the cards in a row line up.
- The page chrome supports `data-theme` light and dark and `prefers-color-scheme`. Samples stay in the product's own palette unless the evening pick is on.
