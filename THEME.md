# Autome theme

The interface is monospace, warm-monochrome, and flat — Nothing OS for the
structure, [luyuhang.net](https://www.luyuhang.net/) for the typography, and the
**Autome Brand Kit** (`docs/brand-kit/` — tokens, SVG/PNG marks, Omarchy
`colors.toml`, and terminal ASCII art) for the Direction 4A contour identity and
warm Alabaster / Obsidian / Deep Pine palette. This file is the contract. **If
you change how the app looks, change this file in the same commit.**

The single rule everything else follows:

> **Chrome is monochrome. Colour means something or it isn't there.**

---

## Typeface

Everything is **Geist Mono** (one exception, below), self-hosted via `@fontsource/geist-mono` and
imported at the top of `src/index.css`.

**Exception: narrative text is Geist Sans, app-wide.** Any multi-sentence
explanatory or narrative text a person reads as a paragraph is set in **Geist
Sans** (`@fontsource/geist-sans`, weights 400, 500 and 600, imported beside the
mono; 600 is for bold inside a paragraph, which the browser would otherwise
fake). A paragraph in a monospace face was hard to read (user testing, Oct 19);
it started on the DNA pages (HUD-329) and covers the whole app since HUD-375
Apply it with the `.prose-body` class (`font-body`, line-height
1.6, `max-width: 68ch`), or `<Fact prose>` for a fact value. Prose runs one
step above the mono sizes around it, because Geist Sans reads small beside the
mono: **17px for a summary or lead, 15px for body text, 13px for a note**
(never `text-xs` or `text-sm` on `.prose-body`). `font-body` is its own token:
`sans` and `mono` still resolve to Geist Mono. Figures inside a prose paragraph
are proportional; figures anywhere else keep `tabular-nums` in mono.

What counts as narrative, and is `.prose-body`:

- **Rendered markdown and written notes:** wiki pages (`WikiDocEditor`, and
  Claude's notes in it), outline pages and daily notes (`Outliner`, both the
  textarea and the reading view, which must match), AI note text
  (`AgentMarkdown` rows), backlink and mention snippets, the demo's answers
  and journal.
- **Generated or curated explanation:** daily narrative (`/insights`,
  two-column at `lg` in 15px–16px at `1.65` leading), life insight verdicts
  (`font-body`), multi-paragraph bodies, and their "Do", health action details,
  DNA insight text, PharmGKB and gene summaries, page intros (`BrowserPage`
  description, polygenic risk), import instructions.
- **Help, terms, the landing page and the waitlist:** paragraphs and
  bulleted copy; the landing's and the waitlist's leads are 17px.
- **Empty states and setup steps:** `EmptyState` body, a setup step's body.
- **What a person wrote:** workout, exercise, supplement, book, link,
  condition and GLP-1 dose notes, medical notes and documents, support
  messages, imaging findings and impressions.

What stays mono: headings, labels, small-caps micro-labels, numbers, tables
(table cells included, even when they hold a note), captions and one-line
provenance, controls, form fields (other than the outliner's, which is the
note itself), nav, charts, dashboard widgets, settings descriptions, the ⌘K search
results (`components/search/UniversalSearchResults.tsx`) and the /search
page's result rows (`pages/Search.tsx`), and the doctor summary, which is a dense one-page sheet of
lists and tables. A label inside a prose block (an agent's name on its diary
row, a note's kind) takes `font-mono` itself. Inside `.prose-body`, markdown
headings, `code`, `pre`, `kbd` and tables go back to mono in `index.css`.

**The 68ch measure** applies to a paragraph standing in a page. Where the
container already sets the width (a bordered note strip, a text field), lift it
with `!max-w-none`: `.prose-body` is outside `@layer`, so plain `max-w-none`
loses to it. `frontend/test_prose_body_font.py` lists the known surfaces and
fails when one loses `.prose-body`, or when new text styled as a paragraph
appears without it. That sweep finds a paragraph only by its classes: a
paragraph leading (`leading-relaxed`, `leading-loose`, `leading-6`,
`leading-7`, `leading-[1.5]` and up) or `max-w-prose`, at a body size. A
paragraph styled any other way is invisible to it, so add a new narrative
surface to the test's `SURFACES` list yourself. Text it flags that stays mono
goes in `KEPT_MONO`, keyed by file and a phrase from the line, with the
reason.

- Tailwind's `sans` **and** `mono` stacks both resolve to it (`tailwind.config.js`),
  so existing `font-sans` classes and the unstyled default land on the same face.
- Self-hosted, never a CDN link. The iOS build bundles its assets and runs from
  `capacitor://localhost`; a remote font is a network dependency that fails
  offline.
- `body` sets `font-variant-numeric: tabular-nums` so columns of figures don't
  shift as values change. Use `tabular-nums` explicitly on any number that
  updates in place.
- **Monospace needs more leading than a proportional face.** A mono line
  that wraps runs at `1.75`; `.prose-body` runs at `1.6`. The outliner's time
  column and agent glyph sit on that first line, so they're `24px` from `sm`
  (15px × 1.6) and `25.6px` on a phone (16px × 1.6).

The reference site uses ABC Diatype Semi-Mono, which is commercial. Don't copy
it in. Geist Mono is the closest openly-licensed neutral grotesque mono.

**Brand wordmark (`font-brand`):** **Plus Jakarta Sans**
(`@fontsource-variable/plus-jakarta-sans`, self-hosted beside Geist Mono and
Geist Sans) is used exclusively for the lowercase `autome` brand wordmark
(`AutomeWordmark` in `components/common/AutomeMark.tsx`, weight 400, tracking
`-0.025em`). It never replaces Geist Mono for UI labels or Geist Sans for
`.prose-body` narrative.

## Greys

Use Tailwind's **`neutral`** ramp, tuned in `frontend/tailwind.config.js` to the
Autome warm neutral scale (`docs/brand-kit/tokens.css`: Alabaster → Bone → Stone
→ Slate → Obsidian). Never `gray` — that ramp is cool and carries a blue cast
that shows badly in dark mode. There should be zero `gray-*` utilities in the
codebase.

| | Light (Alabaster) | Dark (Matte Obsidian) |
|---|---|---|
| Page | `neutral-50` (`#F6F4EF`) | `neutral-950` (`#0A0B0A`) |
| Panel | `white` (`#FFFFFF`) | `black` (`#000000`) |
| Border | `neutral-200` (`#D8D3C8`) | `neutral-800` (`#252826`) |
| Hairline divider | `neutral-100` (`#ECE8DF`) | `neutral-800`/`900` |
| Ink | `neutral-900` (`#171918`) | `neutral-50` (`#F6F4EF`) |

Panels are pure black against a near-black `#0A0B0A` Obsidian page in dark mode,
and pure white against warm `#F6F4EF` Alabaster paper in light mode. That
half-step is what separates a card from the page now that there are no shadows —
don't collapse them to the same value.

**Signature brand anchor (`pine` / `sage`):** Deep Pine (`#1C3D32`, dark
`#244D3F`, `bg-pine`) and Sage (`#5E8373`, dark `#7AA694`) are reserved for
flagship brand moments — the iOS app icon, notification icon, physical kit
packaging, terminal art, and the signed-out landing page's single primary hero
CTA ("Join the waitlist"). Inside the signed-in app, chrome stays strictly
monochrome.

## Colour policy

Three permitted uses. Anything else is monochrome.

> **"Colour means something or it isn't there" is not "when in doubt, remove
> colour."** It is a test, and it runs in both directions. Before stripping a
> hue, ask what the chart is *for* and whether the colour is answering it. If
> removing it stops the chart answering its own question, that colour was
> information and it stays.
>
> This was got wrong twice in one session, both times by reading the rule as a
> licence to desaturate. The blood-test reference band went neutral, and a grey
> band behind a grey line stopped saying whether a reading was good — the only
> question that page exists to answer. The genome density heatmap went to ink,
> and a density map with no colour scale is just a smear. Both had to come back.

**Where a field has its own convention, it wins.** The theme governs chrome; it
does not get to overrule the domain. Follow the established encoding and say so
in a comment:

- **Genomic density → viridis.** Perceptually uniform, colourblind-safe, and
  what replaced jet across the field. Not a house choice to be re-litigated.
- **Cytobands → Giemsa.** Greyscale `gneg`→`gpos100` with a red centromere.
- **Variant significance → ClinVar.** Red pathogenic, green protective, grey VUS.
- **Oura scores → Oura's own bands.** `≥85` / `70–84` / `<70`, coloured by
  what Oura *calls* them: Optimal, Good, Pay attention.

**1. Semantic — hit vs miss, thresholds.** Harmonized softer tones in
`panelKit.tsx` (`GOOD` `#3A916E`, `OK` `#C88A2E`, `BAD` `#CC5243`) and matching
botanical `green`/`emerald`/`amber`/`red` ramps in `frontend/tailwind.config.js`
(`green-600: #2B6B54` on light paper, `green-400: #5FA88A` on dark panels;
`amber-600: #9C6219` / `amber-400: #D9A45B`; `red-600: #B44332` / `red-400: #DF6E5E` —
tuned to hold crisp WCAG AA contrast on both pure white and pure black without
Tailwind's neon `#4ADE80` / `#22C55E` glare). Green when a target is met, red
when it isn't. A middle band gets **no colour** — being unremarkable is not a
state worth spending colour on, and colouring it amber turns "fine" into a
warning.

- Oura scores: `≥85` green, `70–84` **ink**, `<70` red (Oura's own bands).
  The middle band is what Oura calls *Good*. It was amber until a 79 read as
  alarming, which is the colour contradicting the number.
- Calories: green under burn, red over
- Daily goals (protein, fiber; labeled "goal"): green at or past the goal, **amber**
  within 10% short of it, red beyond — `goalTone` in `panelKit`. The exception
  to "no middle color": 159.9 g against a 160 g
  goal drew red. Compared as the rounded number the label shows, so
  "160 / 160" is always green. Not used for calories: a 10%-over-goal ceiling
  makes every lower intake greener, rewarding a 900 kcal day over one slightly
  past goal.
- **Macros are identity colours** (policy 2): protein, carbs and fat are three
  series sharing one stacked bar, and shade did not tell them apart (Sep 26,
  2026). `MACRO_COLORS` in `panelKit` — protein `PALETTE[0]`, carbs
  `PALETTE[2]`, fat `PALETTE[1]` — on the calorie panel's stack and the
  dashboard's macro bars alike; fiber is outside the stack and stays ink.
- Weight / body fat / bio-age deltas: green down, red up
- Assessment severity, blood flags, pathogenicity: unchanged, they were always
  semantic

**2. Identity — only when several series share one chart.** Overlaid lines need
hue to be told apart; a lone series does not. Desaturate so it sits inside the
chrome rather than fighting it:

```
#7c8cf8  #4fb3c4  #d9a441  #c9789b  #9b8bc4
```

These are `PALETTE` in `panelKit`, and `SCORE_COLORS` is defined from it.
**Import them; never restate a hex.** A metric keeps **one** colour everywhere
it appears, and a copied hex is how that breaks — `SCORE_COLORS` existed for
months while `Oura.tsx` still drew readiness in activity's colour and vice
versa, so the same score was two colours depending on the page. The same file
drew HRV Balance and Sleep Balance in one chart in the *same* colour, and a
legend chip in red for a line that was pink.

Tailwind's JIT scans source for literal class names, so a JS constant inside
`bg-[…]` generates no CSS and an arbitrary value has to be written out by
hand. There are none left in `src`, and that is the state to keep: if you are
reaching for one, the colour belongs in `panelKit` or the element belongs in
ink.

**A lone tracker does not get an accent.** Caffeine carried `#d9a441` and
alcohol `#9b8bc4`, on the theory that two trackers side by side are told apart
by hue. They are told apart by their headings. The hue was doing nothing the
word wasn't already doing, and on the alcohol card a saturated colour on every
figure read as a verdict rather than a label. Both are ink now. Hue separates
series that **share an axis**, which two cards never do.

A band with **one** series is drawn in ink. Two series in one band separate by
**shade**, not hue (see the weight / body-fat band). Three or more get the
palette above.

**3. Alert red — `#d71921`.** Nothing's red, for chrome-level emphasis. Spend it
sparingly; if it's on screen twice it means half as much.

### Verdict vs. confidence: hue vs. weight

A field that says *whether something is good or bad* keeps its colour. A field
that says *how sure we are* or *how noteworthy this is* gets **weight, not
hue** — darker and heavier as it climbs, in the neutral ramp.

Get this wrong and a ranking reads as a severity heat map. SNPedia magnitude ran
blue → yellow → orange → red, so a high-magnitude **protective** variant came
out bright red. Same trap in PharmGKB evidence level (green "1A" reads as "good
for you", not "well established"), in ClinGen gene-disease validity, and in the
GWAS effect size that was red above 1.0 and green below — whether a higher odds
ratio is bad depends on the trait, and for a beta the sign matters, not the 1.

In a variant row exactly one field is the verdict — repute, or clinical
significance — and it's the only one carrying colour.

**Verdicts are coloured text, not filled capsules.** A saturated block in every
row of a long list is a lot of shouting for a field that is often "neutral", and
it turns a table into a quilt. `text-xs font-medium uppercase
tracking-[0.1em]` plus the hue. Drop decorative glyphs too: repute's `+` and `!`
said nothing the word didn't.

A genotype is confidence, not a verdict. `GenotypeDisplay` writes the
call in letters (`A/G`, a single letter with a hemizygous marker for chrY,
chrM and male chrX), mutes the reference allele and weights the alternate,
and states the zygosity in words in its title. It used to paint
heterozygous orange and homozygous-alt red, which read as "bad" for what
is often the common allele at that site. One notation everywhere: the
numeric `0/1` and SNPedia's `(C;T)` are inputs, never what the page shows.

### Meaning first, filing information last

In a row about a thing, lead with **what it means** and end with **what you'd
type to look it up**. Variant rows now read: description (`flex-1 min-w-0`),
repute (`w-20`), magnitude (`w-14 text-right`), then one quiet group —
`rsid · chrom:pos · genotype` in `w-56 pl-4 text-[10px] tabular-nums
text-neutral-400`. rsID, locus and genotype are one idea, not three columns.

**Header and rows must be the same kind of element.** `ImportantFindings` had a
`<table>` header over flex-`div` rows, which is why `GOOD`/`BAD` sat to the left
of their own column heading — the two layouts never agreed on a width. Either
both are a table or both are flex rows with matching `w-*`/`shrink-0` classes.

Everything else — buttons, links, active states, focus, progress fills, single
trend lines, macro stacks — is ink. Series that need separating without hue use
the three ink steps from `usePanelChrome()`: `ink`, `ink2`, `ink3`. **Only
series sharing an axis.** The big-three lift charts each had their own step, on
three separate charts, which read as one comparison with a ranking in it —
bench darkest, deadlift faintest — when they're three views of the same thing.
Charts that don't share an axis all take `ink`.

**There is no blue in chrome.** Blue survives only where it marks data (protein
swatches, progress fills, legend dots).

### Colour has to survive both themes

A single saturated hex rarely works on white *and* black. Anything bright
enough to read on black washes out on paper, and anything dark enough for paper
sinks into black. Such colours are **pairs**, resolved from the theme:

- `rangeRule` in `usePanelChrome()` — `#5FA88A` on black, `#2B6B54` on paper

**A sequential ramp must move luminance *away* from the background**, and that
can mean reversing it per theme. Plain viridis runs dark purple → yellow, so on
a white panel the *densest* bins come out palest and the sparsest darkest —
visual weight exactly inverted. The genome density map runs viridis on black
and reversed viridis on white, so in both cases sparse fades into the
background and dense pops.

**Never write a literal `white` or `black` into a chart.** A heterozygous pin on
the genome page was filled `'white'`, which on a black panel rendered as a solid
white dot — reading as the *opposite* of the hollow ring it was meant to be, so
homozygous and heterozygous were inverted in dark mode. Take the panel colour
from the theme.

**Render colours before shipping them.** `rsvg-convert` on a throwaway SVG
takes a minute and has caught: the two ink steps being indistinguishable, a
ramp oriented backwards, and a green that vanished on black. Judging a hex by
reading it is not the same as looking at it.

## Surfaces

- Cards: `rounded-2xl`, `border border-neutral-200 dark:border-neutral-800`,
  `bg-white dark:bg-black`
- Inner cards / controls: `rounded-xl`
- **No shadows.** Hairline borders do the separating.
- Grouped readings go in one surface with `divide-*` hairlines, not as a row of
  separately bordered tiles — see `MetricSlab`.

## Type

- Section and card labels: `text-xs uppercase tracking-[0.18em] font-semibold`
- Band and micro labels: `text-[10px]`/`text-[11px] uppercase tracking-[0.14em]`,
  muted
- Figures: `font-bold tabular-nums`, `text-xl sm:text-2xl` in a widget cell
- **Lab results show three significant figures**, never fewer than the
  value's whole-number digits, trailing zeros dropped: `formatResultValue`
  in `hooks/useBloodTests.ts`. A value converted to the canonical unit is
  stored at full precision and printed "4.1234 mmol/L" raw; it reads 4.12.
  Ranges use the same formatter. The stored value doesn't change.
- **A series stored as printed** (its unit couldn't be trusted) carries its
  unit, or "(no unit)", in its name; the unit isn't shown a second time.
- Prefer a **label over a pictogram**. Type tags (`exercise`, `supp`, `book`)
  beat emoji: they say what the glyph was gesturing at and hold up at any size.
- **Reading text steps down on a phone, and the step is a breakpoint, not a
  smaller constant.** Wiki titles are `text-xl sm:text-2xl`, a daily note's
  date `text-base sm:text-xl`. A phone column is about twenty characters at
  the desktop size, so a page named for a person wrapped to three lines
  before the writing started. Narrative text is the exception: Geist Sans at
  15px at every width, except outline blocks and agent rows, which are
  `text-base sm:text-[15px]` because their field must clear 16px on a phone
  (below). The proportional face fits more on a phone line than the mono did
  at 14px.
- **Anything you can focus stays at 16px on a phone.** iOS zooms the whole
  page into a field with a smaller font, and the viewport tag has no
  `maximum-scale` to prevent it — nor should it, since that also kills
  pinch-zoom. So the outliner's textarea is `text-base` on mobile while the
  block it replaces renders at `text-sm`: a tapped block grows by 2px, which
  is the cost of not having the page lurch every time you tap a bullet. Read
  and edit sizes are allowed to differ, and this is why.

## Controls

- Primary action: `ACTION_PILL_CLS` from `components/common/controls.ts` — the
  ink pill. **Import it; there is no local copy.** It existed four times before
  it lived there and had already drifted into a `rounded-lg` button with a plus
  glyph on Supplements and a full-width dashed box at the foot of Habits.
  Wording is **New**, not Add: "New workout", "New supplement", "New habit",
  "New condition"
- **On a dashboard card, the action is the header "+"**, not a pill:
  `CardAddButton` from `components/common/CardAddButton.tsx`, the food card's
  28px ink square with a plus, top right of every card that adds something.
  See **Dashboard cards**. Pages keep the worded `ACTION_PILL_CLS`.
- A live workout: `WorkoutSessionPill` from `components/workouts/`, on
  /workouts only: the "New workout" action pill, or, while a session is in
  progress, a green `bg-green-600` "Ongoing" pill with a pinging white dot that
  opens `/workouts/log`. The one place green fills a control. On the dashboard
  the same state is a line, not a pill: a 6px green dot, "Ongoing" and the
  start time, linking to `/workouts/log` (HUD-141). The pill was on the
  HUD-135 card and was the loudest thing on the page. A session row in a
  list is `WorkoutRow` from the same folder. The Food Log's Workouts section
  (`DayWorkouts`, HUD-476) lists the day's sessions with it in a meal
  section's shell, without the date column (`hideDate`). Its muted figures read
  "8,420 kg · 18 min Z2 · 455 kcal", each only when it exists (no "0 kg"
  for a ride); on a phone they move to a second line under the name.
- Segmented choice — tabs, ranges, any one-of-N: `togglePillCls(active)`. The
  selected one is ink filled, the rest are hairline outlines, and there is **no
  grey trough behind them**. Health History's tabs were a Material segmented
  control — raised white tab, drop shadow, sentence case — which is a second
  surface drawn for one idea
- Secondary: `SECONDARY_PILL_CLS` from `components/common/controls.ts` (also
  re-exported by `EmptyState.tsx`) — same dimensions and small-caps typography
  as `ACTION_PILL_CLS`, outlined in a hairline
  `hover:border-neutral-900 dark:hover:border-white`. **Import it; no local
  `pill` copies** for header actions (`Sync`, `Share`, `Recalculate`,
  `Close upload`).
- Destructive: outlined and muted, red **only on hover**, and placed away from
  the primary controls — a footer, not the header
- **Fields have no fill.** `FIELD_CLS` / `INLINE_FORM_CLS` from `controls.ts`:
  transparent, `rounded-xl`, a hairline that goes ink on focus. Health History's
  fields were `bg-white dark:bg-neutral-700` inside forms that were themselves
  `bg-neutral-50 dark:bg-neutral-800`, on a black module — three surfaces deep
  for one row of typing, and two greys that appear nowhere else in the palette
- **A selected state has to state both colours.** `bg-neutral-900 dark:bg-white`
  with a bare `text-white` is invisible in dark mode; the fat-loss rate buttons
  had that, and their sub-line had the inverse, so the label disappeared in one
  theme and the rate in the other. Fill and text flip together:
  `bg-neutral-900 dark:bg-white text-white dark:text-black`. Better still, don't
  fill — the goal-mode rows mark selection with an ink hairline and a small-caps
  "Selected", which needs no second colour at all
- Active nav / selected item: ink inversion (`bg-neutral-900 dark:bg-white
  text-white dark:text-black`)
- Focus: ink ring, from the global `:focus-visible` rule. **Inline editors opt
  out** with `.no-focus-ring` — the outliner textarea *is* the content, and
  ringing it boxes the paragraph you're typing. Note `outline-none` does not
  cancel this; the ring is a `box-shadow`.

### On/off is a switch, and the switch is ink

`components/common/Switch.tsx` — the only on/off control. Track goes ink when
on (`bg-neutral-900 dark:bg-white`), hairline outline when off, knob inverts.
No grey trough, for the same reason the segmented pills don't have one.

It is ink rather than colour because "this setting is on" is not a meaning
that needs a hue, and selection everywhere else in the app is an ink
inversion. The first switch in Settings was `bg-blue-600` — the Material
default rather than a decision — and because there was no shared component,
the next one was a `<button>` reading "On"/"Off", which is a third idiom for
one idea.

A binary setting gets a switch. A one-of-N choice gets `togglePillCls`. A
button is for something that happens, not for something that is.

### Filters: one row, and no labels

`components/common/controls.ts` holds the one filter-control style —
`CONTROL_CLS` (selects and buttons), `SEARCH_CLS` (free text), `FILTER_BAR_CLS`
(the bar). Import it; don't write a seventh local copy. Six genome browsers
each had their own inline version, which is how six pages end up looking like
six apps.

- **One row.** The bar scrolls sideways on a narrow screen rather than wrapping
  into a second row. Two rows of filters read as two unrelated things.
- **The bar lives inside the module with the list it filters**, separated by a
  rule — it has no border or radius of its own. A filter bar in its own box is
  a second module for something that isn't a second idea.
- **A page description goes above the filters**, directly under the title or
  tabs. Sat between the filters and the table, it reads as a caption for the
  controls rather than an introduction to the page.
- **No label beside the control.** The options or the placeholder name the
  field, so a label is the same word twice: `All Zygosity`, `Any Mag`,
  `Good Repute`, `All Classifications`, `Search by rsID or description text`.
- **No filter row inside the table header.** Per-column boxes were the second
  row of filters in disguise. One search box that ORs the fields you'd actually
  search beats five that each match one.
- A control that promises a comparison has to make one. The GWAS "p < 5e-8"
  select routed through `filterData`, which is a **substring match** — it only
  ever matched rows whose p-value happened to contain the characters `5e-8`. A
  threshold needs a numeric compare.

### Long lists scroll; they don't page

`components/common/BrowserPage.tsx` is the one shape a long list has, and every
DNA browser goes through it. It exists because the same page had grown three
answers: SNPedia scrolled infinitely inside a fixed-height column, Important and
Clinical had Previous/Next under a page that grew, ClinGen had a third set of
buttons, and "Showing X of Y" sat above the table on some pages, below it on
others, and nowhere on Traits.

- **Fixed-height column, `flex flex-col`.** Title and filters stay put; only the
  list scrolls. Nothing below the fold moves as you go.
- **Virtualized rows, `useInfiniteQuery`, fetch on approach.** No Previous/Next
  — the scroll bar already promised scrolling. A sentinel row past the end
  renders as a spinner and trips the next fetch.
- **The count appears twice, answering different questions.** Beside the title:
  how much exists. Under the list: how much you're looking at, which is the one
  that moves when you filter (`Showing X of Y … (filtered)`).
- Rows are absolutely positioned into a slot, so a row sets `h-full` and no
  vertical padding of its own. Page size is 100, not 50 — at 52px a 50-row page
  barely fills the viewport and refetches before you've read the first screen.
- A page with its own furniture above the list (ClinGen's cards and tabs) passes
  `heightClass`; otherwise the list runs off the bottom.

## Emoji

- **Content and chrome:** removed. Use a label.
- **Nav menus (`components/layout/NavIcons.tsx`):** replaced desaturated emoji
  with custom 1.65px geometric monochrome SVG stroke icons on a unified 24×24
  grid (matching the Direction 4A contour stroke grammar), so desktop dropdowns,
  the user menu, and the mobile drawer stay crisp and consistent across macOS,
  iOS, and Linux. `.emoji-mono` remains available for secondary source glyphs
  such as search results.
- **User-typed content:** left exactly as typed. Never filter a note's emoji.

## Links

Ink with a dotted underline, solid on hover
(`underline decoration-dotted underline-offset-2 hover:decoration-solid`). The
underline carries the affordance; colour doesn't have to. This is how the
reference site does it.

Done across the wiki. Other pages still have blue links — a deliberate pause,
not an oversight. Watch for link colour set in **CSS** as well as in classes
(`.diary-markdown a` hid a blue for several passes).

## Charts

Build from `components/charts/panelKit.tsx` — `Band`, `Swatch`, `PanelTooltip`,
`panelAxis`, `usePanelChrome`, `median`, `movingAverage`. Both stacked panels
share it so they can't drift apart. A chart on a dashboard card is a short band
from the same kit, two at most, on one axis (see **Dashboard cards**).

- Hairline axes: `tickLine={false} axisLine={false}`, `fontSize: 10`
- **A long date axis (weeks to years) uses `longAxis`** (HUD-227): at most
  five evenly spaced month starts, "Feb", with the year on the first tick and
  at January ("Jan '26"); past 13 months, year starts only ("2026"). Labels
  can't collide at 343px. Every tick printing "Mon 'YY" ran together on a
  phone ("Jan 26Feb 2…"). A tick within 30px of the left edge anchors its
  text at its start (HUD-276), so "Nov '25" isn't clipped to "ov '25".
- **A noisy daily score over months is faint dots plus its 7-day mean**
  (HUD-227, /mood's Daily mood): each day a 2px ink dot at 0.3 opacity, the
  mean an ink line that waits for 4 of its 7 days, on the scale's own domain
  (1–5), not from zero. The dots are a scatter, not dots on a line, so the
  no-dots rule still holds. A 30d / 90d / 365d `togglePillCls` row picks the
  window, 90d by default. The body page (/withings) uses the same idiom: one
  band per measure (weight, body fat, muscle mass), each on its own padded
  domain with a 3-unit minimum span, the date axis drawn once under the last
  band, and a 30d / 90d / 6 mo / 1 yr / All toggle (HUD-556). Never two y-axes on one band.
- No `CartesianGrid`
- **No dots on line series** — `dot={false}`, always. A dot per day turns a
  thirty-point trend into beads on a string and hides the shape, which is the
  only thing a trend line is for. `activeDot` stays: that's a hover affordance,
  not a data mark. Set it explicitly on every `<Line>`; recharts draws dots by
  default, so *omitting* the prop is not the same as turning them off — six
  lines on the Oura page were still drawing them for exactly that reason. The
  one exception is a series so sparse that the line is mostly interpolation
  (scale readings, a handful a month), where small `r: 2` dots mark what was
  actually measured
- Y-axes usually hidden; values labelled on the line, or in the band header
- Legend and medians live in the **band header**, not under the chart. A
  **colour scale needs a key** — a viridis ramp with no `sparse → dense` legend
  is decoration. For a line chart the key should be a stroke sample, not a dot:
  a dot can't show that two same-shade series are told apart by their dash
- **`Band` spaces itself with `pt-4 first:pt-0`.** A band placed in its own
  wrapper is that wrapper's `:first-child`, so `first:pt-0` fires and it sits
  flush against whatever is above. Zone 2 hugged HRV for exactly this reason.
  Append bands into the existing `divide-y` stack — give the parent a
  `children` slot if you have to — rather than wrapping them
- Bars: `radius`, `maxBarSize` ~14, on a faint `track` so an untracked day reads
  as an empty slot rather than absent. **An empty slot and a zero are
  different claims** — the alcohol week draws a day with nothing logged as
  bare track, because not logging is not the same as not drinking and a row
  of zeroes would say it was. That needs the API to say which it is; the
  count of rows for the day does it (`tracked` on `AlcoholDay`)
- **Scale a short bar series to its own peak, with a floor.** The alcohol week
  fits to the week's maximum but never below 2 drinks, so a single drink on a
  single day doesn't draw itself as a full-height bar and read as a heavy day
- Reference lines: neutral dashed, **labelled** — with one exception. A rule
  marking a *threshold you are judged against* is chrome and stays neutral. A
  pair marking the **edges of a healthy range**, as on the blood-test charts,
  is the point of the chart: those are solid, 1.5px, and green — `rangeRule`
  from `usePanelChrome()`, which resolves harmonized botanical green `#5FA88A`
  on black and `#2B6B54` on paper, since one is too light on white and the
  other sinks into black.
  Take it from there; don't restate the hexes. Do **not** fill between them: a
  tinted band was mud on
  black and washed out the whole panel, and it read as decoration rather than
  as a boundary. Meaning goes in the text, not
  the hue — four coloured rules behind four coloured lines is unreadable. Rules
  close together collide: the assessment chart drew `mild` at 5 and the ASRM
  cutoff at 6, one pixel apart, so both labels overlapped and neither could be
  read. If two thresholds land within a few percent of the axis, keep the one
  the chart is mostly about and put the other in the band's caption
- **A rule marking *now* is solid green as well** — `rangeRule`, 1.5px, drawn
  after the series so it reads over the line rather than under it. It is
  neither a threshold nor a range edge, so it is a third case, and it earns
  the colour on the same test the others pass: "where in the cycle are we" is
  the question the tide curve exists to answer, and a neutral dotted hairline
  answered it so quietly it was easy to miss entirely. A rule you are
  *judged* against stays neutral and dashed
- **Marks on a curve are named where they happen.** The tide highs and lows
  sat in a row of four boxes under the graph, which made the reader carry a
  time out of a box and find the place on the line it belonged to. They are
  annotated in place instead: a neutral hairline from the point to the edge of
  the plot, and `2.5ft, 6:31 AM` at the end of it. Labels alternate sides —
  highs above the curve, lows below — and that is what keeps them legible,
  because consecutive extremes then never compete for the same row. Put the
  text in HTML positioned over the SVG, not inside it: these plots stretch
  with `preserveAspectRatio="none"`, which would squash the type along with
  the box
- Pin an axis when the chart invites a **comparison** the axis could distort.
  Oura scores are not that case: every one sits above 50, so a pinned axis
  spends half its height on empty space and flattens the movement that is the
  whole point. The dashboard's Biometrics Scores band was pinned to `[0, 100]`
  until day-to-day moves were added; it now fits too,
  keeping the 85 optimal line in view and a 20-point minimum span so a flat
  week isn't drawn as swings. Scores are lines, never bars, because a fitted
  axis can't start at zero.
  Fit those to the data (`fitScoreDomain` in `panelKit`), snapped to round
  values and clamped to the scale's real bounds. **Fit to the data, not to the
  instrument's maximum** — the assessment chart was pinned to SHAPS's 42 while
  the scores sit in the low teens, so two thirds of the height was empty and
  every line was crushed into the bottom third. Where a chart has labelled
  rules, they bound the fit in both directions: the ceiling keeps the next
  threshold above the peak in frame, and rules at or beyond it aren't drawn, or
  you get a label with no line under it
- Bars need an honest zero. Plot change-from-baseline rather than truncating an
  axis, which makes bar length misstate the proportion it appears to encode
- **A visible y axis ticks on one round step** (1, 2, 2.5 or 5 × 10ⁿ), with
  the domain snapped to it: `labAxis` in `components/charts/labAxis.ts`.
  Recharts divides whatever domain it is handed into equal parts, so the lab
  chart's [0, 7] came out 0, 1.75, 3.5, 5.25, 7. A tick within 5% of a
  labelled rule is dropped, because the rule already says the number and the
  two read as one label printed twice
- **Draw only the bounds the source gave.** A lab range with a ceiling and no
  floor is one rule, labelled `max 3`, and the caption reads `< 3`. The lab
  chart once supplied a floor of 0 for these, which drew a rule nobody quoted
  and captioned it "Range 0–3". Don't swap a comparator either: show `≤` only
  where the lab printed it (`range_comparator` on each trend point; `<` when
  the lab's text wasn't kept).
  A rule's label sits on the side of it with more room, so a rule near the
  floor doesn't push its label into the date ticks; with two rules, the
  floor's label is at the left and the ceiling's at the right
  (`ruleLabelPositions`), so two rules in the same half can't stack their
  labels
- **A tick that is a month carries its year unambiguously**: `Nov ’25`, with a typographic apostrophe
  (`monthYear`), not `Nov 25`, which reads as the 25th
- **A moving average waits for its window to fill.** Over the first days the
  trailing mean is a day or two alone and the line opens on a spike. Pass
  `movingAverage` a floor (`minValues`) and draw nothing until it is met: the
  demo journal's 14-day mood average starts once 7 of the 14 days are in, the
  demo Overview's 7-day HRV once 4 of 7 are. On nutrition time-series charts
  (`CaltrackPanel`, `DeficitSurplusChart`, `lib/nutritionMovingAvg.ts`), each
  daily bar band overlays a **14-day trailing calendar moving average**
  (`minValues = 7`, unfinished today excluded) warmed by `displayDays + 13`
  fetched lookback days so Day 1 is never left-truncated, while card headers
  and finished-day counts remain strictly over the visible window. Daily bars
  step back in opacity once the 14-day curve is active so the crisp `2px` ink
  line (over a thin panel-ground halo) reads cleanly in both light and dark
  themes, keyed by a horizontal stroke sample in the band header.
- **A label on a scaled SVG is HTML over it.** A plot drawn in a fixed
  viewBox and stretched to its width scales its text too: the landing
  timeline's 11-unit label rendered at about 7px on a phone. Position a
  `text-[11px]` span over the SVG in percent of the viewBox instead, and flip
  it to the other side of its mark near the edge

### The concept map

`pages/WikiGraph.tsx`, at `/wiki/graph`. One plane holding two kinds of
relationship, and the drawing keeps them apart because they are different
claims:

- **Grouped** — church → religion → Faith & practice, from
  `wiki_concept_map`. A dotted hairline, `stroke-neutral-300` /
  `neutral-700`. This is a judgment, and the panel lets you change it.
- **Linked in the notes** — two concepts in one bullet, nested under one
  another, or one on the other's page. Solid and round-capped, width by count.
  Only the strongest (three or more shared bullets) show at rest; the rest
  appear when one end is selected, or the map is a hairball.

**No hue.** Themes are told apart by **position** — each top-level group
pulls toward its own spot on an ellipse — and by a large uppercase label at
its center, not by color. Eight categorical hues can't all be told apart
when every pair can sit side by side, and the label is doing the work anyway.
Selection is **ink**: the selected node and its neighbors fill
`neutral-900` / `white`, and everything not in play drops to 12% opacity.

Nodes: leaves `neutral-300` / `neutral-600`, groups `neutral-500` /
`neutral-400`, a group with no page and no mentions an **outlined ring** — it
exists only as a heading. Area grows with the number of bullets. Labels sit
in their own layer above every circle with a halo in the card's ground, or a
big node hides its neighbor's name; groups are always labelled, leaves only
past a mention count that drops as you zoom.

**On a page** (`components/wiki/ConceptContext.tsx`), the same two claims
head the Linked references card, in the side panel's order: *Grouped in*
(a `›` path, outermost first), *Grouped with it* / *Grouped under it* (outlined
pills, a `+N` to the map when there are more), then *Linked with* (dotted
links, the bullet count in small grey tabular figures after each). Row labels
are the panel's small uppercase; a group with no page links to the map at
that group (`/wiki/graph?c=`), everything else to its page. Rows with nothing
in them don't render, and a page that isn't a concept shows none of it.

### Collections

`components/wiki/Collection.tsx`. A wiki page that lists the pages grouped
under it as a table you work in — "business ideas" is the first. Each row is
still a page, with room to be thought through; the table is where they're
compared and kept up to date.

- **Edited in place, like a Notion database.** Click a cell to edit it:
  Enter or clicking away saves, Tab saves and moves on, Escape puts it back.
- **Text cells are the page's rich-text editor, inline** (`CellEditor`): the
  words stay where they were, wrap the same, and the caret lands where you
  clicked — bold, italic, links and `[[pages]]` work as on the page, stored
  as markdown. No input box appears; the cell gets a 1px ink outline. Both
  states share `.cell-doc` typography, and the editor uses `pre-wrap`, not
  ProseMirror's `break-spaces`, or a line-end space wraps a word early and
  the text jumps on click. Other types edit as borderless inputs in the same
  spot. Saving keys off an edit having happened, never off the text differing.
  Checkboxes toggle on click. A select opens a picker where Enter takes the
  first match and only an unmatched name becomes a new option. Editing a
  title renames the page.
- **Columns are managed from their header**: rename, retype, edit a select's
  options, sort, move, hide, delete. "+" at the end adds one. Retyping
  converts stored values where they fit and says the rest are cleared;
  renaming an option renames it on every row. Delete asks once, inline.
- **Rows**: "+ New idea" at the foot stays open for the next one. The ⠿
  handle drags to reorder (which switches the table to manual order — reset
  from the bar) and opens open / remove from table / delete page.
- **Menus float above the page** (portalled), placed under what opened them.
  The table scrolls sideways, and a scrolling box clips what overflows it.
- **Scrolls sideways at every width**, Notion-style, instead of collapsing to
  cards on a phone: a card can't be edited cell by cell. The page's grid
  track is `minmax(0, 1fr)` so the table scrolls inside its card rather than
  widening the page.
- Hairline rows, small-caps headers, no zebra, no fill. **A select's value is
  a word, not a colour**: ink and semibold, *parked* muted, *killed* muted and
  struck through. Selection and focus are ink.
- **Last mentioned** is a column type: the latest daily note linking the row,
  linked, with the count (`Oct 8 · 4×`).

A member page shows the same fields as a **ledger** above the writing: label
left, value right, `divide-y`, and a line saying which collection it's in.
Selects are pills (with "+ option"); text is borderless until hovered or
focused, saved on blur. No save button and no edit mode.

### Order progress

`components/genome/GenomeOrder.tsx` — a genome ordered through Genome
Computer, from checkout to imported. The stages are a **ledger**: a dot and a
line each, done in ink, the current one semibold, the rest muted; the
current stage's plain-language text is the card's heading. **No ETA** — none
is known, and an invented one is a promise. Staging shows "Test mode" in
small caps, so a pretend order can't be mistaken for a real one.

The offer to order is gated behind the `order-genome` feature flag (`ORDER_GENOME_ENABLED`,
default off). When on, it is one card with one ink pill ("Order a genome"),
shown only to someone with no genome — never a banner — and the whole component
renders nothing when it has nothing to say. When the flag is off, people
without whole-genome sequencing (no genome yet or chip array only) instead see
a quiet recommendation and external link to `genome.computer` (`NoGenome`,
`DNA` array header, `GenomeImport`, and `Connections`).

### The tide curve

Sleep's blue (`SCORE_COLORS.sleep`, `PALETTE[0]`), a 2px stroke, and a solid
green rule at now (`rangeRule`, 1.5px, drawn last). **No fill under the line**
— the area says nothing the line doesn't, and a shaded block is weight a
context module hasn't earned. Short — `h-16` on the web — because a tide is
context on a dashboard, not the subject of the page.

**The highs and lows are annotated on the curve, where they happen.** A
1.5px neutral rule runs from each extreme to the edge of the plot, with the
height and the time stacked at the end of it — `2.5ft` over `6:31 AM`, at
`text-[10px]`. Highs are named above the line and lows below: that is what
keeps four labels legible in a 64px-tall box, because tides alternate, so two
consecutive extremes never compete for the same row. The words "high" and
"low" are still not printed — the height and the side both say it, and 2.5
against 0.3 settles it anyway.

**The label stacks because one line does not fit, at any readable size.**
Sweep the M2 cycle (12h25m high to high) across a 280px phone column and
single-line labels collide somewhere in it even at 9px — the case that breaks
is an extreme within minutes of midnight, which has to be flush-aligned to
stay on the card and so is pushed a full label-width into its neighbour.
Split over two lines the widest line is the clock, eight characters, and 10px
clears with the card's own edge as the binding constraint. Align the text the
same way the block is shifted (`text-left` / `text-center` / `text-right`),
or the shorter line drifts off its own mark.

The labels are HTML positioned over the SVG, not `<text>` inside it. The plot
is `preserveAspectRatio="none"` so it stretches to the card, which would
squash the type along with the box. For the same reason the marks are plain
vertical lines and not dots: a stretched circle is an ellipse, a stretched
vertical line is still a vertical line.

These used to be a `MetricSlab` of four `Metric` cells under the graph. It
read as a separate table that happened to sit below a chart, and it made the
reader carry a time out of a box and go looking for the place on the line it
belonged to. If a mark can be named where it is, name it there.

Import the colour from `panelKit`; the widget extension restates the hex only
because a WidgetKit target cannot import the web palette, and that copy is
noted in place.

### Timelines

Spans of time are lanes of CSS bars, not a chart library — one lane per subject,
one bar per span, positioned in percent against a shared axis
(`SupplementTimeline` in `Supplements.tsx`). Recharts has nothing for this and
a Gantt built out of stacked bar series is a fight.

- **Current vs. past is distinct in both colour and style.** A span still
  running is solid active green (`bg-emerald-600 dark:bg-emerald-400`), while
  one that ended is a quiet outlined neutral bar (`bg-neutral-300
  dark:bg-neutral-700` with a `neutral-400/500` border) so active vs. past
  reads at a glance in both light and dark modes (neutral ink vs. mid-grey on
  a 6px bar was too close to tell apart).
- Bars sit on a faint track (`bg-neutral-100 dark:bg-neutral-900`), same
  reasoning as bar charts: an empty lane should read as an empty slot
- **Floor the width.** A three-day stint on a two-year axis rounds to nothing;
  `min-w-[6px]` keeps a short span a short bar, not a speck
- **Back to back is one bar.** A period that starts the day the last one of the
  same lane ended (a dose change) extends that bar, with a hairline tick where
  it changed, so a dose change doesn't read as a gap
- **An unknown start is a dashed lead-in.** A span whose start was never
  recorded begins at its first known date with a short dashed line before it,
  in the bar's tone. It was a gradient from the axis edge, which read as a
  rendering glitch (HUD-227)
- **Say what isn't drawn.** Rows with no dates at all can't be placed; name them
  under the chart. A timeline that silently drops a third of its subjects claims
  a completeness it hasn't got
- The axis is months thinned to five, or past 13 months year labels at each
  January with bare quarter ticks, so labels can't collide at phone width
- On a phone the lane name sits on its own line above a full-width track and
  wraps; from `sm` it is a wrapping side column. Names never truncate

## Widgets

`components/common/Metric.tsx` — `Metric` and `MetricSlab`. A slab is one
surface, hairline-divided; a metric is micro label, big figure, one line of
context, and **no border of its own**. Used by Daily Health, the Mood
assessment row, and the Food Log macros. Add to it rather than building a
lookalike.

**A slab belongs on a page, not on a dashboard card.** It gives every reading
equal weight, which is right where the page is about those readings and wrong
on a card whose job is one glance. The HUD-135 workouts card put a 2x2 slab on
the homepage and came out half again as tall as food's, with eight numbers
and no headline (HUD-141). See **Dashboard cards**.

**Slabs are 2-up on a phone by default.** The figure is `text-xl` and wants
about 60px of column; a phone at 375px gives a four-up row roughly 55px, so
`grid-cols-4` without help wraps its own numbers.

**`size="compact"`** is the exception, for a slab that has to stay four or more
across on a phone: the figure drops to `text-sm sm:text-lg` and goes
`whitespace-nowrap`, the gutters tighten to `px-1.5`, and `unit` shrinks to
10px. Measured down to 320px. Reach for it only when the row is a **sequence**
— tides across a day — where wrapping to a second line destroys information.
For an unordered set of readings, 2-up is still right, and shrinking the figure
to avoid it is a loss for nothing.

Anything that has to sit beside the figure and can't be part of it — a
meridiem, a unit — goes in `unit`, not concatenated into `value`. That's what
lets the two carry different sizes.

**A cell filled from a second source says so in one line under the slab, not
in the cell.** Daily Health is Oura and Withings by default; when Apple Health
fills a cell they left empty (HUD-25), the cell keeps its plain label ("Sleep",
"Steps", "HRV") and a single `text-[10px]` neutral-400 line under the slab names
the source and the devices: "Apple Health · sleep: Apple Watch · steps: iPhone,
Apple Watch". No badge, no icon, no colour, and no line at all when every cell
came from its usual source. A cell from another source has no `to` unless that
source has a page.

### Setup and empty states

**First-run setup is an inline wizard, not a set of banners.** `components/dashboard/SetupChecklist.tsx`
sits at the top of the homepage while core setup steps remain: one card with a
"N of M core done" header, a hairline completion bar, a numbered step strip
(check disc when done, half ring when in progress, filled ink pill for the
active step, outlined pill for upcoming core steps and dashed outline for
optional steps), a focused single-step workspace, and a footer with Back,
Skip for now, Next, and Finish setup controls. "Hide setup" lives in the
header. It renders nothing until every step's data has loaded, so it never
flashes "not done" at someone who is done, and nothing once everything is.

**A setup question is a step with two answers.** "Track a GLP-1 medicine?"
is an optional step in the wizard like any other: the outlined pill is the yes
("Yes"), and the no ("No") is an uppercase text button, set like Hide, to its
left, in `neutral-500` with `px-1 py-1.5` for a real tap target. While an
answer saves, both are disabled at half opacity with `aria-busy`. Either answer
is saved and the step leaves the wizard; it is never shown to someone who has
already turned the feature on. A step that says something about the
person's health just by being there is private: no `setup_step_clicked`
event, a generic step id, left out of the counts `setup_hidden` and
`setup_completed` carry, and never written to the `hh.setup-steps` cache
(`lib/setupCache.ts`).

**Questionnaires are setup, not alerts.** The first PHQ-9/GAD-7 is a checklist
step; later check-ins are a plain card with an outlined Start pill. No orange, no
clock icon — it was an emergency-colored prompt for a two-minute form.

**An empty module offers what fills it.** "No data yet" with no way forward is a
bug. The empty state is one sentence and the pills that fix it — Nutrition:
Log food (filled, the primary), Set food goals; Biometrics: Connect Withings
when there's no scale.

**Use `components/common/EmptyState.tsx`.** A title, at most one sentence of
body, and the actions — first one filled (`ACTION_PILL_CLS`), the rest
outlined (`SECONDARY_PILL_CLS`). An action marked `outline` stays outlined
in first place: "Try again" after a failed load is not the step that fills
the page. On its own card for an empty page; `bare`
inside a module that already has one. Show it only after the data has loaded,
and one per page: an empty page with five empty modules gets one empty state,
not five. A dashboard card's empty state is one line and at most one
outlined pill, beside its header "+" (see **Dashboard cards**).

### Adding data

`/upload` ("Add data", `pages/AddData.tsx`) is the one place files come in.
One drop target takes any supported file and names what it found before
anything replaces data; a file dropped anywhere on the page counts. Sources
are hairline rows that expand in place, lab report first, then what the
person said they track; connections are a second card; history is a third.
A row's second line is its help line until something is imported, then its
state ("3 reports · latest Aug 14, 2026"). Under the small-caps title goes
state only: "{n} sources · last import {date}".

- **A drop target is a 2px dashed hairline, `rounded-2xl`, ink on hover and
  drag** (`components/import/DropTarget.tsx`), and reads "Drop to add" while
  a file is over it. It works from the keyboard. On a coarse pointer it is a
  pill and a line of formats, with no dashed box and no "drop" wording.
- **Confirm before replacing.** A matching file on an open row starts at
  once; a file through the hub's target, a mismatch, or one that replaces
  data gets a "Detected" card: small-caps label, `label · size` semibold,
  the filename muted, the one line about what it replaces, then Import,
  Choose another file and Cancel.
- **Progress is a 4px ink fill on a `neutral-100`/`neutral-900` track** with
  a tabular figure under it (`components/import/ImportProgress.tsx`); a wait
  with no figure is the pulsing ink dot. The server's status line sits in the
  coverage micro-label.
- **Import states are small-caps words set by weight**: Imported, Partial,
  Running, Already imported, and **Not imported**, the only one in semibold
  ink. Never green or red, and no colored box.
- **Errors are fixed sentences keyed on a code** (`lib/importErrors.ts`, and
  `uploadFailureText` for lab reports); they never echo the file, an
  exception or an id, and carry no "Upload failed:" prefix.
- **A result says what was stored**, counts and provenance, and links to
  where it now lives as the filled pill ("Open in Blood tests", "Open DNA",
  "Open Food log", "Open Workouts"). No "Ask your AI" anywhere in an import.
- The lab result is `components/import/LabResult.tsx`, shared with first
  run; in the hub "Everything else" is a closed `<details>`.

### Settings

`components/settings/SettingsKit.tsx`. Settings is a handful of groups
(Account, Goals, Units, Claude, Devices, Training, Genome, Dashboard), each a small-caps title over
**one** card of hairline-divided items. An item is `Item` (the padding) with
an `ItemHead`: `text-sm` semibold title, one `text-xs` line, and the control
on the right — a `Switch`, a Save, a New. A control of two or more pills
(APOE's Show / Hide) passes `stack`: below `sm` it sits under the text instead
of squeezing it to a narrow column; from `sm` it is on the right like the rest
(HUD-235). No card inside a card, no colored
box for a notice. The groups are listed down the side on a wide screen and as
a pinned row of pills on a phone. A new setting joins an existing group as an
item before it earns a group of its own.

### Units (HUD-425)

Settings → Units (`components/settings/UnitsSection.tsx`) is its own group:
one item per type (Body weight, Lifting, Temperature, Distance, Height),
each an `ItemHead` with a one-line scope ("Loads, estimated 1RM and
volume.") and a `togglePillCls` one-of-N on the right, `role="radiogroup"`.
The pills read as the units are written, in lower case (`normal-case`):
kg / lb / st, °C / °F, km / mi, cm / ft in. On a phone each pill is 44px tall
(`min-h-[44px] sm:min-h-0`, as the dashboard Reset). A tap saves at once, with no
Save button; the pill moves before the request and moves back on a failed
save, with the group's usual "Couldn't save. Try again." The pills are
disabled until the stored values load; a load error is the item's
"Couldn't load." with a text Retry, never pills that would save over a
value nobody has seen. The group header has no caption.

Everywhere else, a figure in one of these types goes through `lib/units.ts`
with the unit from `useUnits()` (the demo uses the persona's,
`useDemoUnits()`). Never write "kg", "km" or a bare "°" beside a value;
`frontend/test_units.py` fails on it. The conventions:

- Stone is "15 st 3 lb", to the whole pound; in a `Metric` the figure is
  "15 st 3" and the unit "lb". A weekly rate for stone is in pounds.
- Changes carry a real minus and a plus ("−1.3 kg", "+2.6 lb").
- Rounding is half away from zero on the decimal value, as the backend
  (`backend/services/units_golden.json` pins both); never `toFixed`.
- A chart plots kg, or pounds for both lb and stone, so ticks land on whole
  pounds; a stone axis labels them "15 st 3" (`bodyWeightTick`). Band meta
  names the unit (`lb`, `st`, `k lb` for tonnage in pounds, `t` in kg).
- Temperatures name their scale once ("64°/52°F"). A temperature
  difference is ×1.8 with no +32.
- Pace and elevation follow the distance unit (/mi, ft).
- An input takes the chosen unit and saves canonical: stone is two fields
  (st, lb), feet and inches two fields (ft, in), and the placeholder or
  column header names the unit; a cell under that header is the bare
  figure (the logger's Prev reads "220.5 × 5"). A formula defined in kg keeps its kg figure
  and shows the chosen unit after it (Katch-McArdle on The Math).

### Ordering a short list: up and down, not a drag handle

`components/settings/DashboardModulesSection.tsx` (HUD-413). A list someone
orders in Settings (a dozen rows at most) is hairline rows: the label, a
chevron up, a chevron down, then the row's `Switch` if it has one. Chevrons
are bare 16px strokes in a 44px target (`h-11 w-11`), `neutral-500`, ink on
hover, 25% opacity at the ends of the list. A hidden row keeps its place and
its chevrons; its label goes `neutral-400` and the switch says the rest. Each
tap moves one place and saves at once, in order. There is no Save button and
no edit mode. When the rows on screen differ from the default, the item's
line states what differs ("Custom order · 2 hidden") and its head carries a
`SMALL_BTN_CLS` Reset (44px tall on a phone); at the default there is
neither. The rows are live only once the stored value has loaded, never on a
load error, which would save the default over it: until then the item is one
line, "Couldn't load." with a text Retry.

Not a drag handle: on a phone a drag inside a scrolling page fights the
scroll, needs a long-press nobody discovers, and has no keyboard or
VoiceOver path without a second set of controls. Two buttons work at every
width. The ⠿ handle stays in Collections tables, where rows are many and the
editor is a desktop one.

### Connecting a device

Every Connect for Oura or Withings goes through `lib/deviceConnect.ts`
`startConnect(device, { entry, returnTo })` — no button links to the device
page to find another button. Coming back, `components/devices/ConnectNotice`
says what happened, on one card: "<Device> connected." with the server's live
progress line ("Importing your history: sleep (1 of 9)"), then "Import
complete." or "Import stopped." with Sync now, or "<Device> wasn't connected"
with the reason. A pulsing ink dot marks the running state — no color. Errors
show only the server's known codes; anything else gets the generic sentence,
never the raw value. "Back to <where you started>" and Dismiss appear once
it's settled. While the setup checklist is visible, the step itself carries
the progress line and the notice drops it.

### Public forms

The waitlist (`pages/Waitlist.tsx`) is the pattern for a form strangers fill
in: one column on the landing page's ground, small-caps question labels,
answers as `togglePillCls` pills (multi-select uses `aria-pressed`, one-of-N
uses `role="radio"`), checkboxes only for yes/no facts. Nothing
preselected. **No typed email:** the person signs in with Google first
(HUD-54), and that account is shown read-only at the foot of the form with
"Use a different Google account". Errors appear under their question only
after a submit attempt, in red text — no banner. A confirmation replaces the
form rather than sitting above it.

The same page has four openings — "Continue with Google" (no sign-in yet),
the survey (signed in), an invitation to accept (one filled pill: Sign in
with Google), and an AI connector's front door (invite code field, then a
link to the survey). None is a dead end; each is a link or a sign-in away
from the survey. An invite code is a single
`FIELD_CLS` input in monospace capitals beside one pill; every problem with a
code reads the same, so the page never says whether a code exists.

### Operator tables

`pages/WaitlistAdmin.tsx` (Settings → Account → Access) is the pattern for
operator lists: tabs as `togglePillCls` pills beside the page title; filters
in one `FILTER_BAR_CLS` row inside the module, sent to the server; an action
row under it with "{n} selected" and the bulk actions. Ordinary actions are
pills on the left. **An action that ends someone's access sits apart on the
right, as a quiet text button, and asks first** — inline, with the count and
the consequence, a red-outlined confirm and a Keep beside it. No browser
`confirm()` dialogs.

**Agent avatars** (`frontend/public/agent-avatars/<role>.png`, drawn by
`frontend/scripts/agent_avatars.py`): 256px full-bleed squares, a two-letter
Geist Mono 700 monogram at 46% of the tile on `PALETTE` by `agentHueIndex`.
Ink or white text by contrast; no black tile.
`frontend/scripts/test_agent_avatars.py` holds the Python port to the
TypeScript.

### First run

There is no welcome screen (HUD-294; `/welcome` redirects to `/`). First run is
the dashboard's **Get set up** inline wizard (`components/dashboard/SetupChecklist.tsx`),
at the top of the page. Its first step is one question — what are you bringing
— answered inline; the steps are built by `buildSteps` in `lib/onboarding.ts`.
Steps someone can't do today are left out, not grayed. The wizard shows one
focused step at a time with a clickable numbered step strip at the top (any
completed or optional step can be revisited directly from the strip) and a
footer with **Back**, **Skip for now**, **Next**, and **Finish setup**. A result
appears in place rather than on another page. The blood-test and genome steps
embed Add data's own rows (`components/import/`), so setup and the hub import
and show a result the same way.

**Connect your AI** separates external MCP setup from optional in-app Claude
sign-in so ChatGPT and Codex users are never blocked or confused. Part 1
(primary, completes the step) presents a nested underline-tabbed MCP guide
(`Claude`, `Claude Code`, `ChatGPT`, `Codex`, keeping underline tabs distinct
from the outer pill step strip) defaulting to whichever AI the user picked in
Step 1, with copyable Server URL or CLI command, `.prose-body` numbered steps,
and live connection status; once an MCP grant exists it reads "Connected to
<client>" and offers copyable prompts drawn from the person's data. Part 2 sits
below as a clearly labeled optional disclosure ("In-app AI with your Claude
account") for powering Autome's in-app scanned PDF reading, meal estimates, and
insights.

**Every result card ends in a Next button** (`NextStepButton`): a filled pill
reading "Next: <step name>", or "Back to dashboard" when setup is complete or
hidden. The card's own links ("Open in Blood tests", "Import another file")
are outlined pills beside it. **Hide setup** is a text link in the module's
header; Settings → Dashboard → Show setup checklist brings it back.

### Third-party widgets bring their own styles

A library that renders its own DOM will style it, and rarely to match. The
ideogram on the Genome page injects a tooltip in pale grey on white —
unreadable on paper, invisible on black. Override it in `index.css`, and
because its own rules are specific, expect to need `!important`.

**Find the real selector in the bundle rather than guessing it.**
`grep`-ing `node_modules` gave `#_ideogramTooltip`; a guess would have produced
a rule that silently does nothing.

**Check the page you're editing is the one that renders.** The Mood page lived
in `Diary.tsx` while a stale `Mood.tsx` sat unimported behind a `/mood` →
`/diary` redirect; a whole restyle went into the dead one. `Diary.tsx` is now
`Mood.tsx`, `/mood` is canonical, and `/diary` redirects to it.

### Home-screen widgets

The iOS widgets (`FoodWidget.swift`: Food Log, Recovery; `TideWidget.swift`;
`AccessoryWidgets.swift` for the lock screen) follow the same contract, via a
private `Theme` enum at the top of FoodWidget.swift. Add to it rather
than restating a colour — it previously carried two palettes that had drifted
into blue, coral, violet and orange for things that meant nothing.

- **`Color.primary` / `.secondary` are the ink steps**, and invert with the
  system appearance on their own — no light/dark branching needed. The track
  behind a fill is `primary.opacity(0.12)`.
- **The home-screen background is a material, never opaque.**
  `widgetBackground()` gives every family `.fill.tertiary`, which picks up the
  wallpaper behind it. Food and Recovery painted `Color(.systemBackground)`
  until it was seen on a phone: a black wallpaper in light mode, and the
  widget was a stark white slab shouting beside Weather and Tides, which both
  sit *in* the wallpaper rather than on top of it. A widget should look like
  it belongs to the home screen, not to the app.
- **Same typeface as everything else.** Tides was drawing its times in
  `design: .rounded` and its labels in the default sans, so the two FullDNA
  widgets on one home screen did not read as one app. `Theme` and `MicroLabel`
  are shared across the bundle for this reason — reach for them rather than
  restating a font, the same rule as for colour.
- `GOOD` / `OK` / `BAD` are restated as the **same hex values** as `panelKit`,
  so a threshold is the same colour on the phone and on the web.
- What keeps colour: calories against the goal and the burn, the Oura score
  bands at their outer edges, and the direction of an overnight change. The
  macro bars and the "+" are ink — all four macros separate by shade, protein
  included.
- **Four macros go two-across on a widget**, not four. Four columns of
  "111/275g" is about 75pt each on a medium widget, and the carbs cell
  truncated to "111/27…" on the actual phone. It matches what the web does at
  phone width (`grid-cols-2 sm:grid-cols-4`).
- **The Food Log widget draws the app's meter, not its own.** It was a ring
  showing calories left, which had nowhere to put the burn, so the home screen
  and the app disagreed about the shape of the day. It is now the same
  three-band track on the same scale, with the same "consumed / goal (burn)"
  header. If one changes, change both.
- **The lock screen families are monochrome.** iOS renders them desaturated,
  so nothing there may encode meaning in colour — a threshold is carried by a
  gauge's fill or by a word. See the note at the top of AccessoryWidgets.swift.
- The "+" is the **ink pill inversion** used for every primary control: ink
  fill, `Color(.systemBackground)` glyph.
- **SF Mono, not Geist Mono** — `.system(design: .monospaced)`. `@fontsource`
  ships woff2 only and `UIFont` won't load it, so the real face would have to be
  converted and added to the extension target. This is the one deliberate
  departure from the typeface rule; don't "fix" it by reaching for the default
  proportional face.
- Units the label implies are dropped (`bpm`, `ms`) and SF Symbols standing in
  for labels are gone, per Type and Density below. `infinity` is the exception:
  in the empty and error states it's the app's own mark, not a pictogram.

`xcodebuild -target FoodWidget -sdk iphoneos CODE_SIGNING_ALLOWED=NO build`
compiles the extension on its own in about a minute. Note SourceKit will show
"cannot find type in scope" while editing `FoodWidget.swift` alone — the model
lives in the sibling file, and those are not real errors.

### The new-tab page (HUD-416)

`/newtab` is the one page with no app chrome: no header, no nav, no
footer. It is a fixed, near-black (`neutral-950`) full screen in both
themes, because it frames a painting, and a white mat changes how the
colors read. The painting is `object-contain`, never cropped, and has
everything above the label. The museum's label (title, then artist and
date, then medium and museum) sits bottom left in the usual mono sizes. One
outline button, "Another", sits bottom right. Nothing else goes on it: no
clock (removed, HUD-421), no widgets, no health numbers, no search.

The page is always dark, so its controls use fixed dark colors and a white
focus ring rather than the theme-aware pill classes. The button keeps the
outlined pill's shape. It reads "Loading…" while a piece is fetching and
"Try again" after a fetch fails. With nothing loaded, the label reads "No
artwork available". On a phone the title and byline wrap to two lines
instead of truncating.

## Mark

The **Direction 4A Minimal Biometric Contour** mark before the lowercase
`autome` wordmark (`AutomeMark` and `AutomeWordmark` in
`components/common/AutomeMark.tsx`, canonical assets in `docs/brand-kit/`).
Three concentric rounded-cap contour arcs exiting cleanly toward lower-left
(`~7:30`), drawn in a 24-unit coordinate box (`strokeWidth={1.3}`) and
inheriting `currentColor`. The wordmark is lowercase `autome` in Plus Jakarta
Sans (`font-brand`, weight `400`, tracking `-0.025em`) across `Layout.tsx`,
`Login.tsx`, `DemoLayout.tsx`, and `Waitlist.tsx` — replacing the legacy
older infinity lemniscate and uppercase lockup.

The favicon (`frontend/public/favicon.svg`, mirrored from
`docs/brand-kit/assets/svg/autome-favicon.svg`) is the same 4A contour mark at
optically boosted weight (`stroke-width="1.4"`). Two things a favicon gets wrong
easily, both hit while drawing a discarded eye-in-a-pyramid:

- **Set colour with presentation attributes, not CSS variables.** Several
  renderers ignore `var()` and draw nothing at all. Use `<style>` only to
  *override* for dark chrome (`#171918` default, `#F6F4EF` under
  `prefers-color-scheme: dark`), so a renderer that skips it still gets ink.
- **Line art needs interior left over after the stroke.** An eye 2.6 units tall
  at 1.5 stroke leaves ~1.1 of interior, which the pupil then fills — it reads
  as a blob rather than an eye.

Render marks and look at them before shipping. `rsvg-convert -h 20` catches
both of the above and verifies the three contour gaps stay open at tab size.

**On the public page the lockup is the same `autome` wordmark** (`pages/Login.tsx`,
the signed-out home). That page is the theme applied to marketing — warm
Alabaster & Obsidian, a "works with" grid (each source: name, how it connects,
what it brings), a hairline grid of features, Deep Pine (`bg-pine`) reserved for
the single primary hero CTA ("Join the waitlist"), ink pill for header sign-in —
with Google's button keeping Google's colors, since a third party's mark keeps
its identity.
The page sells **benefits, each with a product visual** (`pages/landing/Visuals.tsx`):
drawn components in the app's idiom with synthetic data, never screenshots —
a screenshot would publish a real person's health data, and an image of a
dashboard costs the page its speed. Inline SVG only: nothing on the landing
page may import a chart library, or it lands in the first bundle (that's why
`ALERT` and `RANGE_RULE` live in `charts/colors.ts`, re-exported by panelKit,
and `AutomeMark.tsx` has zero chart imports).

**The landing page is the whole first bundle.** Every other route is a lazy
chunk (`AppRoutes.tsx`), and pages suspend inside Layout's content area so the
header stays put. Check `dist/index.html`'s script after a build: it was
2.7 MB with everything in it, and is ~245 KB (~80 KB gzipped) without.

Partner names are set in type until their owners say otherwise: Oura's and
Withings' logos need written permission, and Apple's "Works with Apple Health"
badge is licensed artwork (white with an outline, unmodified, app pages only).

**The loading spinner is the mark.** `LoadingSpinner` draws the same 4A
biometric contour with a dash of ink travelling simultaneously across all three
contours in clockwise lockstep over a faint neutral track — no staggered delays
and no generic bordered circle. Each path is normalized with `pathLength=100`,
so the dash geometry and the `autome-contour-trace` keyframes in `index.css` are
independent of the curve's true length, and `.autome-spinner-dash` pauses under
`prefers-reduced-motion`. Don't hand-roll `animate-spin` circles; use the
component.

The **iOS app icon and launch screen** use the same 4A contour mark, generated
by `scripts/gen-ios-icons.sh` (full-bleed Deep Pine `#1C3D32` with Alabaster
`#F6F4EF` mark for the 1024² icon; Alabaster and Obsidian light/dark launch
screens) — run that rather than hand-editing the PNGs, which are otherwise
binaries nobody can reproduce. Three things that only bite on iOS:

- **An app icon may not carry an alpha channel at all** (nor baked rounded
  corners), even a fully-opaque one — the App Store rejects alpha channels and
  applies its own superellipse mask. The icon is flattened to opaque RGB by
  `scripts/png_drop_alpha.py`.
- **The launch image is drawn `scaleAspectFill`**, so a phone crops the square
  to roughly its middle 46%. The splash mark is therefore drawn much smaller
  relative to its canvas than the icon's — sized for the crop, not the file.
- The launch screen ships **light and dark variants** through `appearances` in
  the imageset's `Contents.json`. A single black splash would flash against a
  light-mode launch.

Nothing regenerates these during a build: `cap sync` doesn't touch
`Assets.xcassets` and `@capacitor/assets` isn't a dependency.

**Terminal & Omarchy brand assets (`docs/brand-kit/`):** `docs/brand-kit/`
also ships Omarchy-compatible `[autome-dark]` and `[autome-light]` palettes
(`colors.toml`) and half-block Unicode terminal marks (`assets/ascii/logo.txt`,
`assets/ascii/icon.txt`) for CLIs, MCP banners, and desktop themes.

## Addresses and other user facts

Facts the app behaves on live in the **database and Settings**, not in prose in
CLAUDE.md. Addresses were hardcoded in `weather_sync` *and* written into
CLAUDE.md; a house move left daily notes resolving weather to the old postcode,
because nothing derived it and neither copy was wired to anything. If a change
of fact should change behaviour, it belongs in a table with a UI.

## Pages

Headers earn their vertical space or go. State, window and controls belong on
one row — a title, a subhead listing the sections, a separate range row and a
full-width "Connected" card is four blocks before any data appears. A status
dot says "connected" without a sentence saying it; a sync time is more useful
as an age ("3h ago") than a timestamp.

**No descriptive subhead under a page title.** "Track your daily nutrition",
"Track your blood pressure measurements", "Levine PhenoAge — estimated from
blood markers" — every one of these was asked for and removed. The nav already
said where you are. What may sit under the title is *state*: a range, a latest
date, a count due. Not a description of the page.

**No coloured callout banners.** A bordered amber box explaining what a flag
means, or that assessments are due, is a block of chrome restating what the
content already shows. Three of these were removed. Use a quiet line of text,
or fold the signal into a control — "due" became an ink pill on the
assessments that need taking, which is both the notice and the action.

### One module, one idea

A module is a card with an uppercase label, and everything in it is about the
same thing. Two failures to watch for, both hit on the same page:

- **Don't stack unrelated ideas under one heading.** The Biological Age page
  had biological, chronological *and* cardiovascular age inside a card labelled
  "PhenoAge", with "Levine, from nine blood markers" in the corner describing a
  figure Levine has nothing to do with — and the marker-span caveat floating
  loose between modules. One estimate per module: its figures, its caveats, its
  inputs, its history, all inside its own card.
- **Don't put everything in one card either.** Blood Tests rendered every
  category into a single module and it read as an unbroken wall of black with
  nothing for the eye to land on. Each category is now its own card.

Order sections by what the page is *for*. Flagged results moved to the top of
Blood Tests because they were behind two clicks, then to the bottom once the
charts showed the same excursions in place — what stayed was the part the
charts can't do, a marker measured once with no line to leave.

Prefer one scrolling page of labelled sections to a tab bar. Tabs hide related
readings behind clicks — the Oura page had seven, so seeing one morning meant
seven of them. Each section is a card with an uppercase micro-label header;
stats inside go in a `MetricSlab`, not a gapped grid of bordered tiles.

Where a figure has a natural comparison (today vs the period average), put the
comparison in the metric's `sub` rather than repeating the whole row somewhere
else on the page.

### Show the derivation, not just the result

A figure the app computed from several inputs should be able to explain
itself somewhere on the page it appears. The Food page showed one calorie
target that reads as a setting when it is really Oura's measured burn minus a
deficit chosen in settings, under a mode that changes the formula — three
inputs and a branch, none of them visible.

The pattern is a **ledger**: label left, `tabular-nums` figure right, a
hairline rule under the line that is a sum, and the sum in `font-bold`.
Inputs are muted, results are ink. Sub-lines in `text-[11px]` carry the
provenance ("75.5 kg at 20% fat, weighed 1 Mar") rather than a legend
somewhere else.

Three rules learned building it:

- **A quantity keeps one name and one home.** Oura's total burn appeared in
  the burn column and again in the target column under a different label, and
  vanished entirely in two of the three goal modes — the same number blinking
  in and out depending on a setting. Name it once, show it in every branch.
- **Don't let a second estimate imply authority it doesn't have.** The
  Katch-McArdle BMR sits beside Oura's implied resting figure because the
  comparison is worth seeing, but only Oura's drives the target, and the
  module says so. A cross-check presented as an input is a lie about how the
  number was made.
- **What follows the sum is muted and not part of it.** Today in deficit mode
  the ledger adds up (burned so far, programmed deficit, today's goal); the End
  of Day Goal Estimate sits muted under the goal, with the End of Day Burn
  Estimate under it and how it is built as that row's note, so the
  subtraction holds. A goal still rising with the burn says so: "Left so far",
  "Over so far". A figure the goal isn't built from never sits above
  the rule (HUD-458).

### Say when AI read a record

Two provenance labels, both in `hooks/useBloodTests.ts`, built by
`reportProvenanceLabels()` so every surface gets the same words in the same
order:

- **Read by AI** (`AI_READ_LABEL`): the AI fallback read the report
  (`blood_test_reports.parser = 'ai'`, HUD-28).
- **Upload date, not the test date** (`UPLOAD_DATE_LABEL`): no usable test date
  was read, so the date shown is the upload date (`date_source = 'upload'` on
  the stored report, or `test_date_from_upload` / `date_source` on the upload
  response).

They sit in the muted micro-label line,
`text-[10px] uppercase tracking-[0.14em] text-neutral-400`, joined with ` · `
when both apply. It is provenance, so it gets the provenance treatment: no
badge, no icon, no color, and no sentence about checking it or how reliable it
is. Rule-read, report-dated reports carry nothing, and so do reports from
before these were recorded (`parser` / `date_source` null). Where each appears:

- **Blood tests history row** (`pages/BloodTests.tsx`): in the line under the
  date, between the lab name and the filename, from the stored report.
- **Upload result** (`components/import/LabResult.tsx`, shared by Add data's
  lab row and first run): its own line directly under the lab · date heading,
  from the upload response or the stored report, whichever says so. Never a
  list item.

**Rows read but not kept.** When an upload drops rows (`dropped_count > 0`),
the marker count line says so in the same ` · ` format:
"30 markers · 10 not read · 4 outside the lab's range" (`markerCountLine()`).
The names sit under it in a closed native `<details>` with a small-caps
"Not read" summary (`components/common/DroppedMarkers.tsx`), as one muted
comma-separated line, so the person can check them against the PDF. No
warning color and no sentence about what to do.
A partial report (`partial: true`: the rule parser stored what it read and
couldn't read the rest) has a count and no names, so it gets the count line
alone ("38 markers · 3 not read · 4 outside the lab's range") and no
`<details>`; `DroppedMarkers` renders nothing for an empty list.
Results the lab flagged abnormal or critical with no direction (flag `A`,
`abnormal_count`) may be inside the range, so they are not counted as outside
it: they get their own part at the end, "· 2 abnormal", only when above zero
("30 markers · 4 outside the lab's range · 2 abnormal"); the outside figure
still shows at 0 ("1 marker · 0 outside the lab's range · 1 abnormal"). Same
muted line, no color.
Results the lab marked critical or panic (`critical_count`, any direction) get
the last part, "· 1 of them critical", only when above zero ("30 markers · 4
outside the lab's range · 2 abnormal · 1 of them critical"). They are already
inside the outside and abnormal figures under their direction, so nothing is
subtracted for them, and "of them" says so: a bare "1 critical" reads as one
more on top. It stays last, after the figures it refers to. Same muted line,
no color.

**A missing date of birth is its own line.** When the upload response's
`phenoage_missing` includes `date_of_birth`, the upload result says
"Biological age also needs your date of birth. Add it in Health History.", with
"Health History" an ink link (dotted underline) to `/health-history`, where it
is edited. It is never folded into the "This report is missing …" marker list.

**Upload errors are the server's words.** The upload endpoint sends
`{detail, code}`; `uploadFailureText()` switches on `code`, then status, and
shows `detail` as the copy, with no "Upload failed:" prefix. A code it doesn't
know gets the generic "This PDF couldn't be read. Upload the original PDF from
your lab's portal."

### Notes attach to the thing, and show up where it's read

Free text about a record is written in place and saved on blur — no save
button, no modal. An empty one is a quiet `+ Add a note`, not a bordered box
holding space for something that usually isn't there. Fields use `FIELD_CLS`,
so there is no fill.

**AI notes are a section of the page, set apart.** A page can carry a
second section written by Claude over MCP (`AiNotesSection`): below the
human writing, with a 2px neutral hairline down its left edge, an "AI notes"
micro-label, and "Claude · Oct 8, 2026" on the right. No colour, no icon —
the label and the rule do it. This is the view for anyone but the operator,
and for the operator when a page has a legacy note with no per-note rows. It
edits in place like the page, so a wrong memory is corrected where it sits;
a page without AI notes shows nothing. The operator's "Show AI" view is
per-note rows in clay instead (see **Claude's notes**, below).
Backlinks from AI notes say "AI notes" above the snippet. Claude's text is
never merged into the human section anywhere it's shown or served.

**A page is its own editor.** Markdown wiki pages are edited where they're
read — `WikiDocEditor`, Tiptap over the same `.diary-markdown` styles — with
no Edit button, no Save, and no second "edit mode" that looks different from
the page. It saves on a short debounce and on blur, and the outliner's status
badge says so only when something is wrong or in flight. No toolbar: markdown
shortcuts (`# `, `- `, `> `, ⌘B, ⌘I) and `[[` do the formatting, as in the
outliner. An editor that rewrites the page just because it was opened is a
bug, not a formatting choice: saving is driven by an edit having happened,
never by the text differing from what was stored.

**A bare YouTube or Google Docs link shows the thing (HUD-562).** A link
alone on its line in a markdown page, or an outline block that is only the
link, becomes a frame (`components/wiki/WikiEmbed.tsx`). A link with words of
its own, or one inside a sentence, stays a link, and so do links in AI notes
and collection cells.
The frame is `max-w-2xl`, `rounded border border-neutral-200` /
`dark:border-neutral-800`: 16:9 for videos and Slides, a fixed
`h-[28rem] sm:h-[36rem]` for Docs and Sheets. Under it, one `text-xs`
neutral line: "YouTube video ↗" (or "Google Doc", …) opening the original,
and in the editor a "Remove" on the right. No provider colors or logos.
Stored as `<url>`, still plain markdown. Clicking the caption row beside
the link edits an outline block.

**Anything writable has to be readable somewhere.** Workouts carry notes at
three levels — session, exercise, set — and for a long time the logger wrote
per-exercise notes that no completed-workout view read back, while the session
note had a renderer and no editor, so the only two in nine hundred workouts
came in over MCP. If a field can be filled, some page has to show it filled.

Where a note explains a number, put it next to the number rather than only on
the record it belongs to: the exercise page lists its dated notes beside the
progress chart, because "first bench session in ~7 weeks, US gym, plate
weights" is the difference between reading a dip as detraining and reading it
as a different barbell. Tag the level (`exercise`, `set`) in a `text-[10px]`
micro-label only when it isn't the session's own note.

### Times on daily notes, and Claude AI notes (Oct 14, 2026; times narrowed Oct 15, HUD-261)

**Daily notes show when each block was written, on desktop only, and the time
takes the bullet's place.** Every other outline (wiki pages, supplement notes)
has bullets and no times, at every width. The outline gets `showTimes`
(`Outliner`) only on a daily page.
`BlockTime` (`components/wiki/AgentDiary.tsx`) is a fixed `w-16` gutter at the
start of the row: en-US ("9:41 AM"), the reader's own timezone, `text-[11px]
tabular-nums text-neutral-400`. It's `hidden sm:block`, so on a phone it isn't
there at all. A bullet and a time both marking the row was one marker too
many, so `BlockBullet` is `sm:hidden` wherever the times show: on desktop a
daily note's rows start with the time, and on a phone, with no time column,
they keep the dot. It sits outside the outliner's edit/read switch and keeps its
width when a block has no `created_at`, so a row doesn't shift as it opens.
The indent comes after the gutter, so the times line up in one column at every
depth.

**Claude's AI notes** (HUD-260). A
"Show AI" switch (`Switch`, ink) sits in the header of every page beside the
mode button, remembered per device in localStorage, off by default. When it's
on, Claude's notes are laid in among the **top-level** bullets by time
(`interleave` in `lib/agentDiary.ts`). The user's order never changes, and a
bullet's children stay with it. Entries are read-only: there's no editor and
no drag, and they are never part of the page's blocks.

An entry is set apart by treatment (`?agentStyle=a|b|c` picks one and is
remembered on this device):

- **a, rule (default):** a 2px left rule and the label "Claude", a small-caps
  micro-label before the text, both in Claude's clay hue.
- **b, band:** a background band in Claude's hue at about 12% alpha, with
  the name as an outlined chip.
- **c, glyph:** monochrome. A ◆ takes the bullet's place on a phone, with a
  muted name and muted text.

On a desktop daily note, where rows have no dot (HUD-261), an entry's
text starts in the same column as the user's, so it never reads as nested under
the block above: the glyph drops its ◆ (the muted name says who wrote it),
and the rule moves left into the gap (`sm:-ml-1.5 sm:pl-1`). The band is
left as it is; its fill reads as a container.

**Claude's notes** (HUD-260, same switch). Each AI note carries the label
"Claude" and the same treatment. Clay is Claude's
identity color, outside `PALETTE` so no agent shares it: `CLAUDE_HUE`
(`#cc785c`) for the rule and band, and for the name's text `#a8502f` in light
mode (5.4:1 on white; `#cc785c` is 3.3:1) and `#cc785c` in dark. It is
distinct from the palette's amber and pink. On a daily note the notes are laid
in among the top-level bullets by `created_at`, with the agents' lines and the
desktop time. On any other page they list in a section below the user's notes with
no times, which are for daily notes only. The one difference from an agent's
line: Edit and Delete beneath the text (`text-[10px]` uppercase, muted, 44px
tall on a phone). Edit opens a textarea with Save and Cancel; Cmd/Ctrl+Enter
saves, Esc cancels, and leaving the field saves nothing. Delete asks inline
("Delete this note?", red-outlined Delete, Keep). A failed change says "Not
saved" in red until the next one succeeds. `aiNotesView` decides what shows:
switch off, nothing; on, the rows, or the legacy section when there are no rows
but a note exists. Without the switch (anyone but the operator) the notes stay
a single "AI notes" section.

Agent text is escaped markdown: raw HTML shows as text, images are dropped,
and a link is followed only to allowlisted HTTPS hosts or an in-app wiki path. Anything else renders as plain
text. `[[slug/Title]]` opens `/wiki/agent/slug/Title` only when the slug is
an agent this screen knows of. In an agent's own text, a plain `[[Title]]`
is a page in that agent's wiki. An agent page is the same card as a wiki
page, with an "Agent · Name" micro-label over the title and nothing to edit.

## Dashboard cards (Oct 11, 2026)

The homepage is a stack of cards read at a glance, on a phone first. Each one
answers "where am I today" for one subject and links to the page that answers
everything else. Rules: avoid cluttered workouts cards ("too
big and has too many numbers in it", which the designer had reviewed and
accepted. Food's card was right; workouts' copied a page module instead.

- **Shell.** `rounded-2xl` hairline card, `p-3 sm:p-4`; small-caps title on
  the left linking to the subject's page; `mb-3` under the header row.
- **Adding is the header "+".** `CardAddButton` (food's ink square, `p-1.5
  rounded-lg`, 16px plus, 44px touch target), `aria-label` naming the action
  ("Add food", "New workout"). It opens the card's inline form in place, the
  way food's Describe / Quick add does. No worded pill in a card header, no
  "New ..." pill in an empty state when the "+" is right above it.
  **One exception: an add that needs setup first.** When there is nothing
  the inline form could add to yet (GLP-1 with no medicine set up), the "+"
  navigates to that setup page instead of opening inline. It is the same
  `CardAddButton` with an `aria-label` naming where it goes ("Set up GLP-1"),
  and once setup exists it opens inline like every other card. Setup is a
  page's job; a card that grows a setup form is a page module again.
- **One headline figure.** Figure and frame in one row, CalorieMeter's pair:
  `text-xl sm:text-2xl font-bold tabular-nums` and a `text-sm` muted frame
  ("1,840 / 2,200", "4 sessions this week"). The row is `flex flex-wrap
  items-baseline justify-between gap-x-3 gap-y-0.5`; when the frame doesn't
  fit, it drops to its own line, still right-aligned (`ml-auto text-right`),
  and breaks only between its " · " parts, each `whitespace-nowrap`. Never
  `whitespace-nowrap` the whole frame: one unbreakable span widened the entire
  dashboard past a 375px screen (HUD-275). Anything else is a frame, a goal
  or a recency, not a second figure.
- **CalorieMeter's frame, today in deficit mode.** When the server sends an
  estimate the left keeps `1,840 / 2,200 Goal (2,900 Total Burn)` whenever
  burn is present (the burn so far), and the right is `2,450 End of Day Goal
  Estimate · 612 Active`. On a phone (below `sm`) that frame always takes its
  own line, left-aligned under the goal (`basis-full text-left`), and the
  label shortens to `2,450 EOD Estimate · 612 Active`; the right-aligned wrap
  read as a stray fragment (HUD-479). Same frame row, on the food log and the
  dashboard card alike. Both figures are read from `/energy-balance`, never
  computed on the client. Every other case (a past day, too little history,
  fixed or activity mode) keeps `consumed / goal (burn)` and the "N to goal"
  or aside frame; today in deficit mode with no estimate the goal is still
  rising, so that frame reads "N to goal so far", "N over so far" or "N over
  burn so far" (HUD-458).
- **No `MetricSlab`, no grid of stats.** If a card wants four figures, it
  wants a page section, or a chart.
- **At most two charts, as short bands on one shared time axis**, and a chart
  replaces figures rather than adding to them: the weekly figures the
  workouts card dropped are what its bands draw. Build from `panelKit`
  (`Band`, `usePanelChrome`) like the Nutrition panel: bands as direct
  children of a `divide-y` stack, same rows, margins and `maxBarSize` so
  column N is the same week in both, the date axis drawn once, on the bottom
  band. Each plot is `h-14` (56px), the bottom one plus 16px of axis. Band
  metas carry the goal or a recency ("-- 150 min goal", "last 3 days ago"),
  not this period's number; the bar is that, and the tooltip has it exactly.
  A band with nothing to draw is omitted, not drawn empty.
- **Rows.** At most one, and none when the card has bands; the title link
  goes to the list.
- **Height budget, at 343px and on desktop:** a card without charts is no
  taller than food's collapsed card (~200px); a card with bands is at most
  ~300px. HUD-135's workouts card was 300px with no chart in it.
- **States are as compact as the card.** Loading keeps the loaded height with
  the header and "+" already live. An error is one line with a text Retry.
  An empty card is one line ("No workouts.") and at most one outlined pill
  for what fills it from elsewhere (Connect Oura), not the stacked
  `EmptyState`, which is for pages.
- **Color** follows the chart rules: green for a goal met, never for a
  series with no goal. A running session is a green dot, not a filled pill.
- **Row names wrap to two lines**, then clamp (`line-clamp-2`), never
  `truncate` to one: the habits card cut "Read before bed" to "Read befo…"
  beside its seven day boxes at 343px (HUD-235).

**Review checklist for a new or changed dashboard card**, in the design doc
and again in the PR review, measured in the browser at 343px:

1. Height against the budget, with the number.
2. Headline figures: one. Count every number on the card and name each one's
   job; a number with no job comes out.
3. Header "+" is `CardAddButton`, and its form opens inline.
4. No `MetricSlab`, no worded action pill, no `EmptyState`.
5. Charts: two at most, `panelKit` bands, one axis, each replacing a figure.
6. Loading, error, empty, partial and running states drawn at card size.
7. Light and dark; nothing wraps or scrolls sideways at 320px.

**Order and visibility are the person's** (HUD-413). Below the setup
checklist and the connect notices, cards render in the order saved in the
`dashboard.layout` preference, minus the hidden ones (Settings → Dashboard →
Cards). A new card joins `DASHBOARD_MODULES` in `lib/dashboardLayout.ts` at
its default place, labeled with its card title in sentence case, and marked
`private` if its being moved or hidden says something about the person's
health (it's never written to the device's copy). It then appears, shown,
for everyone, saved layouts included. The page ends with a centered
`Customize` link to `/settings#dashboard`: `text-[11px] uppercase
tracking-[0.14em]`, muted, 44px tall. It is also the way back when every
card is hidden.

**An optional card starts hidden** (HUD-420). A card marked `defaultHidden`
in `DASHBOARD_MODULES` (the Diary, today's daily note) is listed in
Settings with its switch off. It stays off in the default layout, in a
layout saved before it existed, and after Reset. Switched on, it counts in
the summary line as "added" ("1 added"), the way a hidden card counts as
"hidden". A card on the dashboard never takes focus when it loads. The Diary is a
writing surface, not a glance: it is exempt from the height budget, grows
with the note, and carries no figures. Its title links to the note; the
mood picker takes the right edge, where other cards keep their "+".

The GLP-1 card (HUD-140) and every card after it follow these. The workouts
card is the reference implementation (`docs/plans/hud-141-design.md`).

## Density

Prefer removing to shrinking. Things cut for being redundant rather than ugly:
Daily Health sparklines (the Biometrics panel plots the same numbers properly),
Sleep/Readiness date lines (the header already says the date), the Habits
summary row, "no rain" on dry days, `bpm`/`ms` units that their label implies.

**A row of fixed-width columns wraps on a phone.** Columns that add up to
more than a 375px screen leave the last, flexible column (the one carrying
the result and its micro-labels) with no width at all. Below `sm` the row is
`flex-wrap`, the result column is `basis-full` on a line of its own, and
identifiers are not truncated (there's no hover to read a `title`); from `sm`
up the columns stay as they were.

- **A short list of calls is one line per item on a phone** (the CPIC
  diplotypes, HUD-367): below `sm` a three-column grid, identifier · call ·
  result (`grid-cols-[4.5rem_minmax(0,6.5rem)_minmax(0,1fr)]`), the result
  wrapping in the last column, with the row's marks (call status,
  ref-filled count) on a line under the result, and its coverage labels
  under them, across the call and result columns.
- **A qualifier a phone can't hover is written out.** A CPIC row's
  ref-filled positions confirmed by read depth read "3 ref-filled", muted;
  unconfirmed ones read "3 filled as reference, not confirmed by read
  depth", semibold ink, darker than the "called" mark (absence is not
  reference without depth). Never a "?" whose meaning lives in a `title`.
- **One report control per list on a phone.** From `sm` every CPIC row keeps
  "Report a problem with this"; below `sm` the card has one native picker
  at its foot, "Report a problem with a call", listing the genes, which
  opens the same report form filed against the chosen row
  (`pharmcat_diplotypes`, its id). From `sm` the marks are columns of their own before the
  result. The marks' wrapper is `sm:contents`, so one element serves both
  widths and nothing is drawn twice. No mark is dropped at either width.
- **A short identifier breaks only where it reads.** A CPIC diplotype has a
  column of its own and may break only after its slash (`<wbr>`):
  "Reference/" then "Reference", never "Reference/Refer" "ence".
- **A virtualized browser stacks its row below the width its columns
  need** (PharmGKB: `lg`, since below 1024px the fixed columns leave Effect
  little or no width, none at all from 640 to about 700px). Its row height
  is a number, so the page picks the stacked row with `useNarrow('lg')` and a taller `rowHeight` (52px wide,
  92px stacked; `BrowserPage` re-measures when it changes). The stacked row
  is three lines: the identifying columns with the
  evidence at the right, the result on up to two lines, then category and
  the filing line. Every column of the wide row is still there. The header
  becomes the sort controls in one wrapping row, with no widths to align to.


## Evidence tiers and priors (Sep 26, 2026)

**Tier badge.** `frontend/src/components/common/TierBadge.tsx`. On Insights
rows and All scores (`variant="label"`), the tier is spelled out in plain words
("Strong evidence", "Moderate evidence", "Weak evidence") in `10px` uppercase
mono, weighted by ink rather than hue (T1 ink semibold, T2 mid-grey, T3
faintest grey). Tight table columns (Clinical Findings, Variant Detail, Cited
in) keep the compact bordered two-character mark (`variant="code"`: T1, T2,
T3). The title carries the tier's definition and the rule that assigned it.
There is no color per tier.

**Strong evidence first, T3 tucked behind a 1-click reveal.** Within each
domain card, T1/T2 insights lead; "Strong evidence only" (the `togglePillCls`
pill, ON by default and remembered per browser) sits as the last pill in the
domain row after a hairline, with "N early-research insights hidden. Show early
research" underneath the list. When T3 is revealed, a divider reading "Early
research — small studies, may not hold up" with the count separates the T3 rows
below (not dimmed as a whole: faint badge, "Early research" label, and
`preliminary` weight carry it). The first time the first divider scrolls into
view it carries a one-line explainer; after that, only the label (`localStorage`).

**Prior line.** `frontend/src/components/common/PriorPhenotype.tsx`. Under a
biomarker trend card and on a PRS tile: a small-caps "genetic prior" label,
the tier badge, the prior (percentile linked to the PRS page, or a variant's
genotype and read depth linked to the variant page), then the stage's status.
A discordance is set in ink (semibold); concordant and not-evaluable are
muted. "No genetic prior available" is written out, never left blank.

**Reference distribution.** The 24-bar histogram that used to sit on a PRS
tile is gone. The multi-score track replaced it, since the spread between
published scores says more than the shape of the reference.

**One PRS card per trait.** Scores group by ontology term. The strongest
leads: one with a percentile first, then evidence tier, then source-study
size, then variants read. The face carries only what a reader needs:
- the trait in the card label, with its ontology definition clamped to two lines
- the lead percentile as an ordinal (`17th`) with a muted "percentile" beside it
- the lead's evidence in words, as a small-caps weight step, not a T-code
- one 0–100 track for every score, with the lead as a tall ink mark, others
  as short grey ticks. No midpoint tick: it read as another score
- the other scores' percentiles as one line of small figures, each with a title
  naming its source

Author, study size, study-group count and PGS id live in a closed native
`<details>` ("Sources"), one line per score, in plain words. Method names,
z-scores, calibration method codes and superpopulation codes are not on the
page. The reference population is stated once in the page header in words
("Compared with people of European ancestry"). A caution that limits the lead
figure (coverage, portability) is one ink line on the face. The rest are in
the details.

The tier badge's codes meant nothing to a reader of this page, so PRS cards
say "Strong / Moderate / Weak evidence" instead, and the page intro says what
each word requires.

**Plain-language insight card.** Now a row in a `FindingCard`; see
**Genetic findings** below for its layout.

**QC card and gate banner.** The Upload page's genotype QC card is a
definition list of the report's figures; a failed QC is a bordered box in
ink on the Upload page and a one-line bordered banner on the insights page
linking to the report. Status words (pass / warn / fail) in small caps;
"fail" is the only one set semibold.

## Genetic findings (Oct 14, 2026)

`frontend/src/components/genome/FindingCard.tsx` (HUD-232). The DNA insights
page and the variant page had grown two idioms: insights were dense rows of
9-11px small caps stacked six deep, and the variant page was a blue SNPedia
box, coloured dots per source (blue ClinVar, teal PharmGKB, amber GWAS),
filled category and evidence capsules, sentence-case `text-lg` card titles,
and eight differently coloured outbound buttons. Both are now one pattern.

- **`FindingCard`** is the module: the card surface, the small-caps label,
  an optional right-hand aside (a count, or a "View on ClinVar" link), and
  hairline-divided `FindingRow`s. Each source on the variant page and each
  domain on the insights page is one. A source does not get its own colour,
  dot or box: the label names it.
- **`Fact` / `FactList`** are labelled facts: a `12rem` small-caps label
  column beside the value from `sm`, the label above the value on a phone.
  Review status, associated conditions, "What you can do", "Your data",
  "What would change this".
- **`OutLink`** is an outbound link: ink, dotted underline, a trailing `↗`.
  External resources are one wrapping row of these, not a grid of tinted
  buttons. With `to` instead of `href` it is a link to another page of the
  app from a row of in-page controls, in the same tab (a new tab goes
  nowhere in the iOS app): "Polygenic risk ↗" at the end of the Browse
  source pills, after a hairline (HUD-367). Not a pill, because it is not a
  source.
- **Stored calls sit beside the domain they belong to (HUD-367).**
  Medications and **Check a medication** (`DrugLookupCard`, standalone mode with
  its `"Can I take…"` drug/brand search, active-stack CPIC warnings, and
  printable 1-page `"Clinician PGx card"`) live on their own top-level
  **Medications** tab (`/dna?tab=medications`, also reached by legacy
  `?domain=medications` deep-links). **Medication genetics** (CPIC / PharmCAT,
  `components/genome/CpicDiplotypes.tsx`) sits directly under the Medications
  insights on that tab (with `hideSearch` so `"Check a medication"` handles
  medication search, and clean normal-metabolizer pharmacogenes collapse inside
  a native `<details>` disclosure); with no Medications insights in view it
  still follows `"Check a medication"`. On the **Insights** tab (`/dna`),
  non-medication domains render in `DOMAINS` server order (the frontend never
  re-sorts), and **APOE** (`components/genome/ApoeResult.tsx`) is its own card
  under **Brain & Nervous System**, under "All" and that pill only, never on
  the Medications tab and never inside the CPIC card, so it doesn't read as a
  drug-response gene. Under "All" it follows the Brain card, or the last domain
  card when that one isn't showing, or leads when no domain card is. They
  moved, rather than being copied, from Browse → Drugs and Browse → Clinical: a
  call drawn in one place can't disagree with itself. Browse → Drugs keeps the
  bundle's PGx and the PharmGKB browser. A failed fetch says so in the card
  ("CPIC diplotypes didn't load."); it is never an absent card.
- **Width.** The DNA insights tab uses the page's full width, like the rest
  of the app: a reading-width cap (`max-w-3xl` and `max-w-prose`) was tried in
  tried and reverted. The variant page keeps
  `max-w-3xl mx-auto`.
- **Collapsed finding row (HUD-367).** `components/dna/InsightRow.tsx`. An
  insight is a native `<details>`: its `<summary>` is the row, and opening it
  shows the rest in place. /dna is then an index of findings rather than
  80,000px of expanded text.
  - **Every mark that qualifies the verdict stays on the collapsed row**, and
    so does the lead. The marks are the tier badge, the confidence word and
    "Early research" on a T3 row. The **qualifier slot** under the verdict
    holds each cited call's quality label ("low confidence (in HLA, a
    low-mappability region)"), any confirmation note ("unconfirmed; needs
    clinical confirmation", "Array genotype · not clinically confirmed"),
    and the depth caveat ("shallowest call 12× · low depth, preliminary"),
    each said once (`rowQualifiers` drops a note another line already
    carries), the qualifying words in semibold ink at 11px. These were in
    the tier badge's hover title, which a phone never shows.
  - **The lead is on the row, whole, because leads carry hedges** the
    verdict doesn't: "a clinical test is needed to confirm the finding is
    real" under "variant present — one copy". Older insights can carry a
    qualifier only in the lead. Never truncate or line-clamp it. Collapsing never
    separates a verdict from what limits it.
    `frontend/test_insight_row.py` renders rows and fails if any qualifier,
    or the lead, appears only inside the disclosure.
  - **The row:** title (`text-[17px] leading-snug font-semibold`, mono, ink)
    with a `▸` beside it (turns when open); the marks on their own line under
    it (beside the title, "T3 · Early research · preliminary" squeezed a phone
    title to three lines); the verdict under them at `text-[15px]`, weighted
    by confidence (`CONFIDENCE_CLS`: `established` ink semibold, `likely`
    `neutral-600` medium, `preliminary` is `text-neutral-500
    dark:text-neutral-400` regular, a result and not a disabled control);
    the qualifier slot; then the lead at 15px Geist Sans regular in
    `text-neutral-700 dark:text-neutral-300` (so the 17px bold mono title
    leads cleanly over the deck). From `lg` it is columns,
    `grid-cols-[minmax(0,26rem)_minmax(0,1fr)_auto_auto]`: title · verdict ·
    marks · ▸, so verdicts scan down one column, with the qualifier slot
    under the verdict and the lead across the row under them. Not from
    `sm`: below `lg` a 26rem title column leaves the verdict no room.
  - **Opened, the rest reads as it always has:** the body at 15px; the
    facts; "Technical detail" closed; and a hairline above the citations,
    which **wrap rather than truncate** (a phone has no hover), with "Report
    a problem" under them. The depth figure without a caveat is filing and
    stays in the citations; with one it is on the row, said once.
  - `?highlight=` opens its row (set through the DOM, not a controlled
    `open`, so the reader can close it), scrolls its **top** into view under
    the sticky header (`block: 'start'` and `ROW_SCROLL_MT`; centring put a
    tall opened insight's title above the fold) and rings it. A highlight
    shows its insight through both filters: in another domain than
    `?domain=`, or early research under "Strong evidence only" (that one
    only; the rest stay hidden and counted). Changing either filter drops
    `highlight`. A stale or non-numeric id changes nothing
    (`visibleInsights`, `parseHighlight` in `lib/dnaInsights.ts`). Rows start
    closed otherwise; nothing about open rows is remembered.
  - **A heading per insight, outside the `<summary>`.** A summary is a
    button to assistive tech and a heading inside it is flattened away, so
    each row has an `sr-only` `<h3>` before its `<details>`; the visible
    title in the summary is a span, still what you tap.
- **The insights header is state, not controls (HUD-367).** The date the
  insights were generated ends the DNA page's coverage line on the Insights
  and Medications tabs ("… · GRCh38 · Insights Oct 14, 2026"), read from the
  section's own query; when the coverage line can't render (no source on record
  yet), the date stands alone on that line. The domain pills and "Strong evidence only" are one row that
  scrolls sideways on a phone. Regenerate is a quiet text button at the foot
  of the list (small caps, dotted underline, 32px tap area): rare and costly,
  so not a pill at the top. While a run goes, Cancel is in its progress
  card. With no insights, "Generate insights" is the empty state's filled
  action under "No insights yet" / "Generation takes a few minutes."
- **Title, verdict, lead: size follows importance (HUD-367).** The 17px bold
  mono title leads cleanly over the 15px Geist Sans lead and 15px mono
  verdict. Before this the 17px lead out-sized the 15px title and the 14px
  verdict, the reverse of their order.
- **Triage slab and All scores.** On `/dna` Insights (All view), a compact
  monochrome `MetricSlab` sits above the domain pills with strong findings,
  non-normal CPIC drug genes, 90th+ polygenic traits, and early-research
  count (tapping early research toggles "Strong evidence only", and each
  `EarlyResearchHeader` divider also carries an inline "Hide early research"
  action). On **All scores**, cards sit in a 2-column desktop grid (`lg:grid-cols-2`)
  with untruncated `13px` `.prose-body` trait descriptions (only collapsing ultra-long
  >340-char ontology definitions at 4 lines with an inline Show more/less toggle),
  default to **Notable** first (scores with elevated clinical context, then distance
  from the 50th percentile) with an **A–Z** toggle, and each `PercentileTrack` carries
  a quiet hairline tick at the 50th percentile. On **Ancestry**, a plain-English
  "Closest reference group" line sits above an equal-scale SVG PC1 × PC2 placement map
  (with collision-free label placement and a high-contrast "You" badge) paired beside
  an interactive ranked reference-distance ruler.
- **A detail page goes back where you came from** (`lib/backLink.ts`). The
  linking page passes `state={backState(path, label)}`; the detail page reads
  it with `readBackLink(location.state, fallback)` and shows `‹ {label}`.
  Only an in-app path is followed: one leading slash, no control
  characters, whitespace or backslash, and it must resolve to the same
  origin. Without state (a pasted link, a reload of an old entry) it falls
  back to the section root: the variant page's is "‹ DNA" → `/dna`. An
  insight's citations pass "Insights" and the same view with `highlight` set
  to that insight, so back lands on it. The SNPedia, Clinical and PharmGKB
  lists pass their own pill label ("‹ SNPedia", "‹ Clinical", "‹ Drugs",
  from `lib/dnaSources.ts`) and the current path and query (`useBackHere`),
  so back returns to the list you came from.
  **Back keeps its own way back (HUD-367).** A link out of a detail page
  passes the state that page arrived with as `backThen`, and its back link
  follows with `state={backThen(state)}`, so insight → variant → gene →
  back → back ends at "‹ Insights". The chain is checked hop by hop like
  one link and cut at four hops. A label that is an rsID keeps its case
  ("‹ rs1801133"); section names stay small caps.
- **The insights fetch failing is not "No insights yet".** `EmptyState
  bare`, "Insights didn't load.", one outlined "Try again" that refetches,
  disabled and reading "Loading…" while the refetch runs. A failed poll over
  data already loaded keeps the data.
- **A failed insights run is a fixed sentence keyed on `error_code`**
  (`components/common/RunErrorLine.tsx`, DNA and life insights alike). The
  API sends the code and never the run's `error_message`, which is exception
  text for the operator. `cancelled` shows nothing; `claude_signin_expired`
  reads "Your Claude sign-in expired. Reconnect Claude in Settings." with
  Settings linked to `/settings#claude`; `failed`, or any code the build
  doesn't know, reads "Generation didn't finish."
- **The variant page reads:** back link, rsID, one line `GENE · chrom:pos ·
  ref X · alt Y` (the old Genomic Information card, which only restated
  it; the gene is a link to `/dna/gene/:gene`, passing back state to this
  variant), the gnomAD and coverage micro-lines; then **Your genotype** as a
  `MetricSlab` (genotype with zygosity as its sub, read depth, quality,
  allele frequency: 2-up on a phone, 4-up from `sm`); then **Cited in**;
  then ClinVar, SNPedia,
  Drug interactions (PharmGKB), Trait associations (GWAS Catalog), External
  resources. Not-tested, not-found and APOE-hidden states keep the same
  header so they read as this page.
- **Two verdicts, nothing else in hue.** ClinVar significance is coloured
  small-caps text by ClinVar's convention through `significanceHue` (red
  pathogenic, amber likely pathogenic, green benign; ink for VUS,
  conflicting, risk factor, drug response). It is shared with the Clinical
  browser. SNPedia repute keeps its `ReputeBadge` colour beside the
  magnitude in the SNPedia card's header. PharmGKB category (Toxicity,
  Efficacy, Dosage) and evidence level ("Level 1A") are muted text: they
  are filing, not verdicts. A GWAS p-value past genome-wide significance is
  **weight** (ink, medium), not the green it was: it says how sure, not
  whether it is good.
- **Drug and trait rows are rows, not tables.** A five-column table on a
  phone truncated the effect sentence, which was the only part that said
  anything. A PharmGKB row is drug, tier and level; gene and category;
  then the full effect text. A GWAS row is tier and trait; mapped trait;
  effect allele and copies; then one muted line of effect, p, gene and
  PMID.

- **Evidence links back: "Cited in" (HUD-367).**
  `components/genome/CitedIn.tsx`. A variant page lists the person's
  insights whose sources cite its rsID, as a FindingCard "Cited in" with the
  count as its aside: one row per insight, its title and `TierBadge`, and a
  `›`. Never the verdict: the result is the insight's to say, on /insights?tab=dna, and
  is not restated on a second page. A row opens
  `/insights?tab=dna&domain=…&highlight=…` (or `/dna?tab=medications&highlight=…`
  for Medications, `insightPath`), so the insight
  opens and scrolls into view; its citations lead back with "‹ Insights".
  Nothing is drawn when nothing cites the variant. The API sends
  `cited_in` (id, title, domain, tier) under the same APOE disclosure as
  /api/dna/insights.
- **The gene page** (`/dna/gene/:gene`, reached from the variant header)
  has the variant page's frame: back link (fallback "‹ Body DNA"), the
  symbol as a small-caps `h1` (no emoji), its counts as one line, and each
  section a FindingCard with its count as the aside. Links are ink and
  dotted; ClinVar significance uses `significanceHue` and is written in
  words ("Uncertain significance"); the magnitude is ink, since a row has
  one colored field at most; its variant links bring you back here; ClinGen's
  classification and PharmGKB's level are weight and muted text, not
  colored capsules. Only a 404 reads "No variants found"; any other failure
  reads "{GENE} didn't load." with an outlined "Try again" under it. Its
  variant, GWAS and ClinGen-variant tables are tables from `sm`; below it
  each is a stacked list, one block per row with every column (rsID,
  genotype, magnitude, summary and the row's own ClinVar significance on
  their own lines), so nothing scrolls sideways on a phone. The variant
  header's gene links to this page when only ClinVar names the gene.

`Metric`'s `value` takes a node, so a genotype can sit in a slab.

## Coverage labels (Oct 10, 2026)

**One micro-label for "what this rests on."** `frontend/src/components/genome/CoverageLabel.tsx`.
A genotyping chip (23andMe, AncestryDNA) reads a few hundred thousand
positions, so every genome figure on a chip genome says how much of it was
read. The label is the band/micro style — `text-[11px] uppercase
tracking-[0.14em]`, muted — on its own line under the figure or the card
label. It carries counts and the source, nothing else:

- DNA page header: `23andMe v5 array · 629,890 sites assayed · GRCh37 → GRCh38`
- Pharmacogenomics per gene: `CYP2C19: 3 of 9 defining positions assayed`
- ClinVar: `2,114 of 1,203,000 ClinVar P/LP sites assayed`
- PRS: `Array · 41% of score sites assayed`

`tone="ink"` (semibold ink, still small caps) only where the label changes
what the figure means — a percentile withheld below the coverage gate, a gene
that can't be called from a chip. Weight, not hue: there is no "chip color."

**"Not tested by your chip" replaces every negative, blank and "—"** at a
position the chip doesn't read (`NotTested`, same micro style). It is never
"normal," "not carried" or an empty cell.

**Chip rows** in a ClinVar list carry `Array genotype · not clinically
confirmed` as a micro-label under the row, and so does a positive RYR1 or
CACNA1S row (malignant hyperthermia genes) in the CPIC diplotypes panel.
Rare chip calls that fail the frequency gate are a separate list under the
fixed header "Unconfirmed chip calls. …", set in the ordinary list style,
never red.

**The only upgrade line** is on the DNA page header of a chip genome:
"Whole-genome sequencing reads the positions this chip does not." followed by
the existing order/upload action as a text link. Nowhere else.

## A result behind a choice (Oct 10, 2026)

APOE is shown only to someone who has chosen to see it (HUD-66;
`frontend/src/components/genome/ApoeChoice.tsx`). Three pieces, and nothing
else draws this idea:

- **The choice** (`ApoeChoice`): one card, the small-caps title `APOE`, at
  most two factual sentences on what it is and what it concerns, one line
  saying it can be changed later, then **two equal outlined pills**
  (`SECONDARY_PILL_CLS`) — "Show my APOE result" and "Don't show it".
  Neither is filled, neither is focused first, nothing is preselected: a
  filled pill is a recommendation, and this is not one. No probabilities, no
  reassurance, no warning colour. It appears after a genome import (Upload,
  the top of the DNA page) and renders nothing once a choice is on
  record; until then the APOE card on /dna draws nothing, so the choice is
  never on the page twice. Never before a genome exists.
- **The saved choice is checked before the cache is drawn.** The APOE card
  draws a result only when the saved choice is "show" and the server sent
  one; "hide" draws the hidden line and an unmade choice draws nothing,
  whatever the cache still holds. With no genome it draws nothing under any
  choice. Every cached answer except
  `['preferences']` is reset when the choice changes, with no list of keys
  (a list missed search, health actions, stats, the wiki and support
  references). **Hide is consent withdrawn:** the preference cache says
  "hide" and every answer is emptied before the save request goes out,
  then what's on screen refetches; a failed save rolls the preference
  back. Show waits for the save (`apoeChoiceMutation`).
- **The hidden state** (`ApoeHidden`): one muted `text-xs` line, "Hidden by
  your APOE preference.", and a text link to Settings → Genome. It stands
  where the result would be — the APOE card on /dna, a variant page at rs429358 or
  rs7412, the APOE gene page, a search that names APOE — and looks the same
  whether or not there is data behind it. It is never "not determined" or
  "not tested", and never an empty card.
- **The setting** (`ApoeSetting`, Settings → Genome): an `ItemHead`-style item
  with Show / Hide as `togglePillCls` pills. Hide takes effect on the tap.
  Show asks once more inline — "Show your APOE result?" with "Show it" and
  "Cancel" as outlined pills — never a browser `confirm()`.

## Email (Oct 10, 2026)

**Email follows the app's monochrome, with what email clients allow.**
Templates live in `backend/services/mail/templates/`; every message wraps its
body in `layout.html`. Inline styles only (clients strip `<style>` blocks
unevenly), one column, `max-width: 560px`.

- Type: `'Geist Mono', ui-monospace, SFMono-Regular, Menlo, Consolas,
  monospace` at 14px, line-height 1.75. Nothing is loaded to get Geist Mono:
  most recipients see the system monospace, and that's fine.
- Greys, as hex because email has no Tailwind: page `#fafafa` (neutral-50),
  panel `#ffffff` with a `#e5e5e5` (neutral-200) border, ink `#171717`,
  secondary copy `#525252`, footer `#737373`. No dark-mode variant
  (`color-scheme: light`); clients that force dark invert the greys.
- No color, no images, no logo, no remote anything (CLAUDE.md, "Email": a
  remote image is a read receipt). The wordmark is the text "Autome"
  in semibold.
- Links are ink and underlined. The one primary action in a message is a
  bordered button: `1px solid #171717`, 8px 16px padding, no fill, no radius.
- Every HTML part has a plain-text twin with the same words and the bare URL.

## Planned workouts (Oct 20, 2026, HUD-355)

A workout that came from a plan (`has_plan`) puts a checkbox on every set row;
a workout logged by hand never does. The box is a 24px rounded square inside a
44px tap target at the row's right edge, empty in `neutral-300/700`, filled ink
with a check when done (ink, not green: a set is done, not a verdict). The
"Prev" and "Vol" columns give way to it on a plan row; the targets sit in the
weight and reps boxes as placeholders, and RPE and distance targets as a
10px line under the row. Today's plans lead the dashboard workouts card as
"Today's plan: {name}" with an ink Start pill; future plans get a "Planned"
section above the log, soonest first, with no duration or tonnage.

## Add Exercise sheet (Oct 18, 2026)

The workout logger's exercise picker (HUD-289) is full height on phones, not
a bottom sheet, because it holds a search field and the iOS keyboard would
cover a short sheet's results. Below `sm` it is anchored at the top and sized
from `visualViewport` (height and offset, `100dvh` as fallback), so its bottom
edge sits on the keyboard; the page behind it is scroll-locked. Order: header
(top safe-area padded), 16px search, one line of category chips that scrolls
sideways, a compact warmup row, then the results, which scroll alone. "New
exercise" ends the list on phones and is a footer on desktop. From `sm` up it
is the same centered 80vh card as before.

## Support threads (Oct 11, 2026)

Support and feedback (HUD-68) is one composer, one thread and one inbox, all
drawn from `components/support/SupportKit.tsx` with the words in
`lib/support.ts`. Nothing else draws a kind, a status or a message.

- **The composer** (`FeedbackComposer`) is a sheet: from the bottom on a
  phone (`rounded-t-2xl`, `max-h-[92dvh]`, safe-area padding), a centered
  card above that. Small-caps title — "Send feedback", or "Report a problem"
  when it came from a record. Then, in order: **Kind** as four
  `togglePillCls` radios (none preselected from a menu; "Something's wrong"
  preselected from a record), **Message** as a `FIELD_CLS` textarea with a
  tabular `0 / 5,000` counter that turns red past the limit, **Screenshot**
  as a `Switch` that is off until turned on and then asks for an image and
  shows it, with one muted line under it ("Support sees everything in the
  image. Crop out anything you don't want to send."), and **Sent with it**.
  Directly above Send, one muted line: "Read by the Autome team."
  Those two are the only captions, and both are disclosures, not commentary. Errors are red text under their field after
  a submit attempt, as on public forms; a refusal from the server shows the
  server's own sentence (rate limits included). Send is the filled pill,
  Cancel the outlined one. A confirmation replaces the form: "Sent",
  "Request #123", Open request — the header's Close is the only close.
- **Sent with it** (`SentWithList`) is a hairline-divided `dl` in a
  `rounded-xl` hairline box: a muted label column (`w-24`) and the value in
  ink. App, Platform, Page, then Record when there is one, then Screenshot.
  It is the same rows wherever a request is shown — composer, thread, draft,
  inbox — so what the person was told would be sent is what support sees.
- **Status is a small-caps word set by weight**, like an import state. For
  the person, "Waiting on you" is semibold ink, "Open" ink, "Resolved" muted.
  In the inbox the weights turn round: "Open" is the one asking for
  something. No color, no capsule.
- **Messages are text.** `MessageText`: `.prose-body text-[15px]
  whitespace-pre-wrap break-words`, a React text node. No markdown, no HTML,
  no auto-linking — a support message is something a person typed about
  their health, not a document. A message has a micro-label line (author left
  in semibold, time right, muted) and the text under it. **Support's
  messages carry a 2px neutral hairline down the left edge**, the AI-notes
  rule; the person's don't. The person reads "You" and "Support"; an
  operator reads "User {id}" and "Support" — never a name or an address.
- **"Report a problem with this"** (`ReportProblem`) is a quiet text link on
  a record's filing line, not a pill: `text-[10px]` small caps, muted, dotted
  underline. It sits under the provenance line of a blood test, a result, a
  variant, a workout and an insight, and in a food entry's nutrition label.
  It carries a table and an id; the label it shows in the composer is never
  sent.
- **Access** is its own module in the thread. The scope is the button's
  text, written by the server: an outlined pill reading "Let support see
  Ferritin on Aug 14, 2026", or for an import "Let support see the whole
  upload it came from (a blood test report, 46 results)". **The grant pill
  shrinks and wraps** (`max-w-full`, `whitespace-normal`, left-aligned): its
  label is a sentence, and the ordinary `shrink-0` pill ran past a phone
  window. Under it, the disclosure, word for word: "An operator
  Health will see it, only to answer this request. Access ends after 7 days,
  when the request is resolved, or when you revoke it. Each time they open
  it, it's listed below." While a grant is live the module reads
  "Support can see … until …" with **Revoke** as a quiet text button on the
  right, which acts on the tap. Under it, "Reads by support": each read as a
  row — time, what, row count — or "None."
- **The person's list** is one card of hairline rows: kind and status
  word, a one-line preview of the opening message (truncated text), then
  "Request #123 · Opened … · n messages" in the micro-label. A thread has a
  quiet **Close** beside its status, which asks once inline ("Close this
  request?" — Close it / Keep open). On iOS a draft from the person's AI
  says "Send this from the web app." with Open in browser (filled) and
  Discard, since a draft is sent only from the web session.
- **The inbox** (`pages/SupportInbox.tsx`, `/operator/support`) follows Operator tables: status
  pills beside the title, rows hairline-divided in one card ("#123 · User
  79", status word, a one-line preview, kind and dates in the micro-label).
  A request has Status and Kind as `togglePillCls` rows, the thread, a reply
  box (Send reply, or Send and mark waiting), and a Record module where **View record** (outlined) reads the granted
  rows only when pressed, as a label / value `dl` per row. Anyone the inbox
  refuses is sent home; the Settings item that leads there isn't drawn for
  them.

## Privacy & terms (Nov 25, 2026)

Two standalone public pages in `App.tsx` (lazy chunks outside `<ProtectedRoute>`):
`/privacy` (`pages/PrivacyPolicy.tsx`) and `/terms` (`pages/TermsOfService.tsx`),
governed by the laws of England & Wales, with UK GDPR Article 9 / US consumer
health disclosures, an upfront non-medical-advice notice, a `← Back` + wordmark
header, and safe-area-cleared footers (`pb-[calc(1.5rem+env(safe-area-inset-bottom))]`).
Legacy `/privacy/:version` and `/terms/:version` redirect to `/privacy` and
`/terms` directly in `App.tsx`.

- **Footers carry two links**, "Privacy" and "Terms", small caps and muted.
  The demo, landing, waitlist, and signed-in footers all match.
- **Settings** has a "Privacy & terms" item with dotted links to both
  "Privacy policy" and "Terms of service".
- **Non-medical-advice notices** sit quietly beneath the landing hero preview,
  landing footer, `GenesVsRealityCard`, and `DrugLookupCard` (including the
  printable Clinician PGx card).

## Print (Oct 11, 2026)

One page is built to be printed: the doctor summary (HUD-40,
`pages/DoctorSummary.tsx`, `/summary/doctor`, opened from an outlined
"Doctor summary" pill beside the Health History title). It is the pattern
for anything else that has to go on paper.

- **The sheet is the page.** On screen it is an ordinary card
  (`print-sheet`): a header line (title left; name, date of birth and
  "Prepared {date}" right), then sections with the usual small-caps labels,
  then one quiet line, "From records in Autome". Controls (the Print
  pill, the page title) sit above the card with `print:hidden`.
- **Full size on paper.** Body 12px (about 9pt), labels 10px (about 7.5pt);
  nothing is zoomed. `@page { size: auto; margin: 12mm }` leaves the paper to
  the print dialog, so US Letter and A4 both work. A long record runs to a
  clean second page: section headings stay with what follows
  (`print-heading`, `break-after: avoid`), and table rows and list items
  never split.
- **Name and date of birth on every page.** The sheet's content sits in one
  table cell, and the table's `<tfoot>` (`hidden print:table-footer-group`)
  holds "{name} · Born {date}" left and "From records in Autome ·
  {date}" right. Browsers repeat a table footer on each printed page; a
  `position: fixed` footer printed once in Chrome, at the top of page 2, so
  it isn't used. The table is `table-fixed`, or it would size itself to the
  widest inner table and push the page sideways on a phone.
- **The app's chrome doesn't print.** Layout's header and footer carry
  `print:hidden`, and `main` drops its padding under `print:`. The ground
  behind the page is `print-ground`.
- **Ink on paper, whatever the theme.** `dark:` classes outrank a `print:`
  variant, so `index.css` resets `.print-sheet` under `@media print`: black
  text, transparent fills, `#d4d4d4` hairlines, and the muted greys
  (`neutral-400/500/600`) as `#525252`. No colour reaches paper. Lab flags
  are red on screen (semantic, as on Blood tests) and semibold in print, so
  the weight carries the flag in greyscale.
- **An empty section is left off paper.** On screen it says so in one muted
  line ("No lab reports recorded.", "No genome on record.", "No sleep or
  activity data in this period."); the section carries `print:hidden`.
  Medication notes, allergies and supplements are printed even when empty,
  as "None recorded in Autome.", because their absence is
  something a doctor reads.
- **Dense, not cramped.** The sheet is `leading-snug`; table cells are
  `py-0.5`; a value's date sits beside it as an en-US numeric date
  (`8/14/2026`), the one place numeric dates are used, because a column of
  them has to stay narrow. Everything else on the sheet uses "Aug 14, 2026".
- **Tables scroll on a phone, not the page.** The labs table sits in an
  `overflow-x-auto` wrapper with a `min-w`; print removes both. The
  PharmCAT table becomes stacked rows under `sm` (gene, diplotype and tier on
  one line, phenotype under it, guidance under that) and stays a table on
  paper.
- **PharmCAT rows follow the Pharmacogenomics page.** A single-variant
  gene's genotype stands where the phenotype would be, unweighted, with the
  strand note under it in 10px; a chip's positive RYR1/CACNA1S call carries
  "Array genotype · not clinically confirmed" under the phenotype and after
  each guidance group resting on it, and its Evidence cell reads
  "Unconfirmed". The section's meta line is its provenance ("PharmCAT · Whole
  genome · Sep 26, 2026"), and the footnote states the tiers for that assay.
- **iOS.** The app's web view has no print, so on native the Print pill is
  "Open in browser" (`@capacitor/browser`). Signing in there comes back to
  the page: ProtectedRoute keeps the requested path in sessionStorage and
  returns to it once after sign-in (`lib/returnPath.ts`; same-origin relative
  paths only, 15 minutes).

## The demo (Oct 11, 2026)

`/demo` (HUD-30, `frontend/src/demo/`) is a made-up person's data, open to
anyone. It is the app's own idiom with one addition, the frame:

- **The banner is an ink strip under the header**, full width, inverted
  (`bg-neutral-900 dark:bg-white`, text the other way), small caps:
  "Sample data for a made-up person." on the left and the persona's name on
  the right; on a phone the two join: "Sample data for a made-up person:
  Robin." It is sticky with the header, on every
  screen, and has no close control. It is ink rather than a colored callout
  because it isn't a warning; it is the one fact that has to be impossible to
  miss, so it gets the app's heaviest neutral, not a hue.
- The header is the public page's 4A biometric contour mark and lowercase
  `autome` wordmark (`AutomeWordmark`), then
  "Join the waitlist" as the ink pill at every width and "Sign in" as a
  dotted-underline text link (off on a phone). Both are plain anchors, so
  leaving the demo is a full page load.
- Genome: a phenotype that changes guidance is semibold, normal results
  regular (weight, not hue). Statins get their own card, one row per statin
  with the gene or genes its guidance keys on, because CPIC keys rosuvastatin
  and fluvastatin on two genes at once.
- Screens are `togglePillCls` pills under the banner (Overview, Labs, Genome,
  AI answers, Training, Journal); content uses the ordinary cards, slabs,
  bands and ledgers.
- **Pre-run AI answers use the AI-notes rule**: a 2px neutral hairline down
  the left edge, "Claude" in the micro-label, the answer's sources on the
  right. No question box anywhere.
- No theme toggle: the demo follows the system and writes no storage.

The lab chart on the Labs screen is the real page's, moved to
`components/charts/LabTrendChart.tsx` (with `deriveRange`, `formatRange` and
`BiomarkerBlurb`) so both pages draw the same thing.

## GLP-1 tracking (Oct 11, 2026)

`/glp1` (HUD-140, `pages/Glp1.tsx`, `components/glp1/`) is the pattern for a
health feature someone switches on for themselves, and for marking a
medicine on the person's own data.

- **Off is absent, not greyed.** The switch is an item in Settings →
  Dashboard (`components/settings/Glp1Section.tsx`) with one disclosure line
  under it, and the setup checklist asks once, "Track a GLP-1 medicine?"
  (HUD-143; see Setup and empty states). While it's off there is no nav item, no dashboard card, and
  `/glp1` redirects home; while preferences are loading nothing is drawn, so
  the card never flashes in. Only a confirmed 404 from the API means "off";
  any other failure says it failed, with a Retry link.
- **The dashboard card** follows Dashboard cards (HUD-141): the header "+"
  (food's ink square) logs a dose inline, or, with no medicine yet, opens
  `/glp1` on the medicine form. One headline, "Next dose" muted beside the
  figure ("Today", "Mon, Oct 12"), one muted line under it: "Ozempic
  injection 1 mg · last Oct 5", with "+1 more" for a second medicine (the
  card is private to its person, so it names the medicine), and under that
  one weight band (HUD-145): the
  page's 7-day mean over the page's default 90 days (one shared query),
  `h-14` plus the axis, meta "kg, 7-day mean", dose rules unlabeled (the
  tooltip names them). No weigh-in in range is no band; a lone point is a
  dot, since a line needs two. While the series loads the band's height is
  held. About 215px tall with the band, about 120px without. Empty is one line, "No medicine added."; an error is one line
  with Retry; loading keeps the loaded height. On the page, the buttons that
  open the medicine form say **New medicine** and the form's submit says
  **Add medicine**. The card never shows a prompt.
- **Safety prompts** are a plain card at the top of the page, each prompt a
  `text-sm` semibold ink sentence: no label, no color, no icon, no box
  inside the card. The words are fixed (`PROMPT_TEXT` in `lib/glp1.ts`); the
  server decides which show. The pregnancy line is not a prompt: it is fixed
  muted text beside the "Prescribing information" link at the foot of the
  Medicine card.
- **A soft warning** (an off-label step, above the labeled maximum) is a
  `text-xs` semibold ink line under the dose. It warns and the form still
  saves. After saving it stays on the medicine's row as a muted line. Never
  red, never a callout.
- **Units resolve to mg in place**: "= 0.5 mg" in semibold beside the units
  and concentration fields, once both are filled in.
- **Sites are listed, never ranked.** The last injections with a site,
  newest first, as hairline rows. Nothing marks one site as next.
- **Dose changes are marked on every chart** by a neutral dashed vertical
  rule (`REFERENCE`, `3 3`), labeled `10px` in `ink2` at its top on the first
  band of each card ("0.5 → 1 mg"; a new medicine's start names it,
  "Ozempic injection 0.5 mg"). Other bands carry the rule without the label.
  The label sits right of its rule in the left half of the axis and left of
  it in the right half, so it never runs off the end; a label that would
  overlap one already placed (widths estimated at phone width) is dropped,
  and the tooltip on that day still names it (`placeMarkers` in
  `lib/glp1.ts`).
  **Injection days** are a 6px ink tick rising from the baseline, for weekly
  and every-N regimens only (a daily one would tick every day).
- **Nothing on these charts is colored.** Calories, protein and drinks are
  ink bars on the track; weight, fat mass and fat-free mass are ink lines,
  each in its own band on its own scale (fat-free mass is several times fat
  mass, so on one axis the smaller series flattened). No green for a
  low-intake day and no color for a falling weight: here color would be a
  verdict on a medicine. The protein goal (1.2 g/kg, this page only; labeled "goal", never "floor") is a
  neutral dashed line that moves day by day with that day's 7-day mean
  weight, and it breaks where there is no weight. Its legend is the same
  stroke-sample `Legend` as the dose rule's, and its text is its provenance:
  "1.2 g/kg at 75.5 kg, 7-day mean to Mar 1".
- **Side effects** (HUD-145) are one compact band per symptom with any
  entry in range, in the form's order, on the page's date axis; a symptom
  with no entries has no band. Severity is ink opacity (mild 0.3, moderate
  0.6, severe 1; `SEVERITY_OPACITY`), never a hue. A logged "None" is a 2px
  baseline mark in `ink2`; a day with no entry draws nothing, with no track
  behind it, so blank is never read as 0. Each band carries the dose rules
  (labeled on the first) and the injection tick, which hangs from the top
  here because the baseline is the bars'. The key (None, Mild, Moderate,
  Severe as marks) sits right of the section title. The axis is drawn once,
  under the last band.
- **By day since dose** (HUD-452) is one card after the charts: a grid of
  days 0 to 6 (day 0 is the dose day), one row per symptom with any entry,
  then Calories and Protein. Each cell is a mean in ink opacity (symptoms by
  severity, 0 to 3; intake against its own row's largest cell) with its n
  beneath in `text-[10px]`. A cell under the minimum n (3) draws a dashed
  empty outline and its n, never a value; a day with no entry is not
  counted; intake counts days with at least 500 kcal logged, never today. The
  caption says so. No hue, no coefficient, no verdict.
- **Heart** is one card: Resting heart rate, then HRV, each a band with the
  dose rules, units and source in the band meta ("bpm · Oura", "ms · Apple
  Health"). HRV is drawn, never summarized. One source per range, from the
  server (`hrv_source`): Oura when it has any HRV in range, else Apple
  Health. Never mixed day by day, since Oura's RMSSD and Apple's SDNN aren't
  one series. Gaps stay gaps.
- **Per-dose periods** are stacked rows, not a table: title and dates, then
  a `text-sm` semibold headline when the period has two different weigh-ins,
  "−3.1 kg over 35 days · 72% fat mass" (7-day means at its first and last
  weighed day; the share is left off without a body-fat reading at both
  ends, or when weight and fat mass moved in opposite directions), and one
  caption under the list naming the source, "Withings, 7-day means". Then
  a three-up `dl` (days with food logged, protein g/kg with "over 35 days"
  under it, days under goal), then the gap counts in the micro line
  ("4 without food logged · 2 without a weigh-in").
- **Quiet row actions have a tap area.** Change dose, Stop and Delete are
  small-caps text, but each is a 32px-tall padded target, with a negative
  margin so the word sits where it would without it. Destructive ones go red
  only on hover, in both themes.
- **Errors are fixed sentences keyed on the server's code**
  (`ERROR_SENTENCES` in `lib/glp1.ts`), never its `detail`: "This medicine
  already has a dose from that date. Choose a later date." and the like.
- **A form that holds unsaved picks locks what would discard them.** The
  side-effects day picker is disabled while there are unsaved severities,
  with Discard beside Save.
- **Analytics never sees it.** No event from any GLP-1 screen (so no
  `EmptyState`, which sends one naming the page), and `/glp1` is in
  `lib/unrecordedPaths.ts`: `trackPageview` skips it and `scrub` drops any
  event on it and strips it from referrers. A page whose mere address says
  something about a person's health goes there.

- **Modeled level curve** (HUD-147). A *modeled* quantity is a **dashed ink
  line**, 1.5px, `4 3`, with a ±30% band of ink at 8% opacity behind it; a
  measured one is solid. That is the rule for any estimate drawn as a line,
  here and elsewhere: dashed says "estimated, not measured". The unit is
  percent of steady state, never a concentration. The line ends at now (no
  projection, no next-dose overlay, no threshold) and breaks where the level
  is effectively gone. A missed dose is a dotted neutral rule on its date.
  Caption: "Estimated from label half-life · not measured · half-life about
  1 week", then the label's missed-dose rule as text; a compounded product
  adds "Strength not verified" in the band meta. One band per drug, never
  summed. A drug without a label half-life gets a strip of seven cells
  (days since the last dose) instead. On the dashboard card it is one compact
  band, `h-[4.5rem]`, above the weight band.

- **Labs against dose periods** (HUD-150, `Glp1Labs.tsx`) are mini bands
  under one "Labs" header: ink points (one result is a point, two or more
  join with a thin `ink2` line), the lab's own printed reference range as a
  light `REFERENCE` band (a bound the lab didn't print is open, never
  guessed), and dose periods as alternating track-grey columns. Values are
  as stored, or in US units when Settings → Units asks for them; the chart drawing only the
  newest result's unit and saying how many earlier ones it left off; a band is
  drawn only when the printed ranges agree, and shown as printed ("<5.7");
  no color, no verdict. HbA1c is
  never charted against dose timing: two rows, "Before first dose" and
  "After · N weeks in", each the latest result with its date and unit, and
  never a difference.
- **Fat-free mass by week** is one more Body band: weekly means (three or more weighed days) as
  `ink` dots joined by a line, dose markers as on the other bands, with the
  device and "bioimpedance (BIA)" named in the caption. No lean-loss score.
- **The injection-site map** (HUD-150, `Glp1Sites.tsx`) is a front-view
  outline in neutral strokes with one ink dot per taken or late injection.
  A dot fades with age (full today, down to 15% opacity after eight weeks);
  repeats at one site step aside so each stays visible. No count, rank,
  highlight, or "next" marker, ever. Sites the map doesn't know are listed
  by name under it. "Left" is the person's left (the viewer's right).

## Body composition panels (HUD-249)

Weight, body fat (%), fat mass and lean mass (kg) are four panels, each a stat
tile over a chart with its own date axis (HUD-273: every panel is labeled, not
only the last). The trend line is the primary mark: a time-aware EWMA with a
5-day half-life on every panel, about a 14-day moving average (see
it was 7 days for weight and 21 for fat and lean), 2.25px, round caps, in `ink`: each chart
has one series, so no accent (HUD-271; it was `PALETTE[0]` purple). The line
is continuous, interpolated across gaps; the EWMA restarts after a gap over 10
days, but the line doesn't break there. Raw readings are 2px dots at 50%
opacity in `ink3` behind it. The noise band is ± the trailing-365-day residual
standard deviation at 12% opacity in `ink`. The tooltip (HUD-474, mono, above the
plot at a fixed offset so it never covers the marker or line) lists the day,
then Trend, Reading ("No reading" when none) and Range, labels muted and values
in ink, every day reachable; inside a gap Trend is the interpolated value the
line draws. One
y-axis on the right, fixed range, faint horizontal gridlines only. A tile's
4-week delta is colored only when it exceeds the noise band; inside it, muted
gray. Body fat's delta is in percentage points ("pts").

### Body comp page: one chart (HUD-556, simplified HUD-557, Dec 11 2026; drivers HUD-560)

/scales is one custom-SVG chart (`components/body/BodyCompCharts.tsx`, math in
`lib/bodyDaily.ts`), not Recharts. The first rebuild — 7- and
30-day mean lines, noise band, change bars, a stats strip, a weekly table —
"Napoleon's march": too many marks answering the same question. So:

- **Two lanes, one plot, one date axis:** weight on top (ink), body fat under
  it (`PALETTE[1]`), each with its own y ticks in a dedicated right-hand gutter
  (`AXIS_W = 36`) so labels never collide with the curves. Each lane is faint
  daily readings (28% dots, with subtle edge carets for clipped spikes) and
  **one** trend line, 2.25px: the 5-day half-life EWMA the Dashboard shows
  (post-gap step capped at `halfLife` / `alpha <= 0.5` and >4 robust-SD guest
  outliers held at the prior trend). Body fat frames raw scatter at ±1.5 SD so
  BIA hydration jitter doesn't crush the curve; `niceTicks` guarantees at least
  two round 1/2/5 ticks per lane.
- One sticky scrubber: a dashed crosshair through every lane; the header bar
  reserves fixed height on mobile (zero layout jump) and shows the day, hovered
  week + its weight-trend delta, each reading and its trend, derived lean mass,
  and a photo jump link on photo dates. Subtle ticks/circles mark progress photo
  dates along the bottom spine.
- Headline slab: Weight (trend, with compact `1w · 4w` sub-line), Body fat
  (trend, 4w pts), Lean mass (trend, 4w delta), and Est. maint. (~kcal/d from
  the trailing 8-week intake + trend, linking to `/food/goals`).
- Ranges 30d / 90d (default) / 6 mo / 1 yr / All, deep-linked as `?range=`.
  On mobile, `Sync` sits top-right beside the page title so it doesn't blend
  into the range pills.
- **What moves the scale (HUD-560, Dec 12 2026):** under body fat, calm spaced
  weekly bar lanes for calorie balance against estimated maintenance, protein,
  steps, zone 2+ minutes and lifted tonnage. They share the date axis and the
  scrubber.
  - **Calories against maintenance:** each week's maintenance is estimated
    from the person's own intake and weight trend over the 8 weeks ending
    that Sunday (fetching `365 + 56` days so the 1 yr range has warm-up): mean
    intake minus 7,700 kcal/kg (3,500/lb) of trend change.
    - It needs 14 logged days spanning 28. A week without an estimate gets no
      bar.
    - The same week gets the same figure at every range.
    - The lane is labeled "Calorie balance · est." ("Calories vs maint." on
      phones) so scrubbing ("+250 kcal of 2,250 · 5/7d") never collides at 375px.
    - Device estimates can suggest a deficit even when weight is stable.
    - Bars go up for surplus (outlined monochrome) and down for deficit (filled
      monochrome), symmetric about a visible zero rule with `+`/`−` markers.
      Outlier weeks past 1.75× P90 are visually clamped with an ink cap so one
      travel week doesn't flatten the year.
  - **No color & quiet reference hairlines:** the bars are light neutral grey
    so the top trend lines own visual hierarchy; non-balance lanes carry one
    faint dashed reference hairline (protein goal, step/lifting median, 150m
    Zone 2+).
  - **A bar per Monday week at every range.** Balance, protein and steps are
    the daily average over measured days (at least 3 needed, today left out);
    Zone 2 and tonnage are the week's total. Partial or lightly logged weeks
    note their day count on hover.
  - **Progress Photos:** cards show short dates (`Dec 13`) and scale weight
    trend alongside the BF range, open from chart markers, support delete and
    always-available library upload + date picker, render `claude_analysis`,
    and compare any two dates in Side-by-side or Slider mode with the scale
    trend delta in the header.

### Questionnaire progress

`QuestionnaireForm` in `pages/Mood.tsx` — PHQ-9, GAD-7, ASRM and SHAPS share
it. **One indicator: a row of numbered dots**, filled ink once answered, an
empty outline while not, a ring on the current one, each tappable to jump.
There is no bar and no n/9 counter beside it. Submit is never disabled for
gaps: tapping it with items open jumps to the first and shows "Answer
questions 3 and 5 to submit" in red — the one use of color, because the
message is an error — with the open dots outlined red. Each answer saves as
it's chosen; a failed save says so on that item with a Retry.

**Body DNA dashboard card and the Advanced link (HUD-328).** The dashboard's
Body DNA card is the standard card (`rounded-2xl`, hairline border, small-caps
heading) and its whole header row is the link to `/dna`. It leads with trait
findings only: an allow-list of domains in `lib/dnaInsights.ts`, never a risk
domain. The raw variant browser is reached by "Advanced", a quiet underlined
`text-xs` text link after the Insights and Ancestry pills, not a pill.

## Navigation chrome, Blood Tests filter, and Landing CTA hierarchy

- **Header menus, mobile drawer & native TestFlight bottom bar (`components/layout/Layout.tsx`, `components/auth/UserMenu.tsx`, `components/layout/NavIcons.tsx`).**
  `GlobalSearch` is mounted once at the `Layout` root so `⌘K` and mobile search
  share the same dialog. Desktop nav triggers use rounded ink pills
  (`rounded-full`), opening flat zero-shadow `rounded-2xl` hairline menus with
  an uppercase group micro-header, bespoke 1.65px stroke SVG icons
  (`NavIcons.tsx`), ink-inverted active rows, and `Escape` dismissal.
  `UserMenu` shares the same flat hairline surface and monochrome avatar
  fallback (no blue fill, no drop shadow). On mobile (`< md`), the drawer
  organizes destinations into compact 2-column hairline tile grids per group
  (`Daily`, `Body`, `Desk`, `Team`, `Account`), and the top bar always carries
  the search trigger (`data-mobile-search-btn`). Within `Body`, the `/dna`
  entry is labeled **DNA Browser** (`bodyItems`, shared by both the desktop
  dropdown and mobile drawer), and `/dna` orders its four top-level tabs
  `Polygenic Scores | Medications | Ancestry | Browser` with **Polygenic
  Scores** first and default (HUD-547). Menu chrome splits cleanly by
  platform so there is never a duplicate hamburger:
  - **Native iOS / TestFlight (`IS_NATIVE`):** no top-right hamburger; a fixed
    monochrome bottom bar (`data-mobile-bottom-bar`, `md:hidden print:hidden`,
    safe-area bottom padded) gives one-tap access to **Home**, **Food**, **Wiki**,
    **Workouts**, and **Menu** with bespoke redrawn 22px stroke icons
    (`TabIcon`: architectural home, fork & knife, open notebook, Olympic
    barbell, 2×2 grid morphing to `×` when open), a crisp 2px ink top indicator
    bar, firmer stroke (`1.9` vs `1.55`), and subtle tonal fill on the active
    tab; inactive tabs stay muted with zero accent color. Matching bottom
    clearance stays on the footer and drawer.
    Anything else `fixed`/`sticky` at the bottom rises above the bar on native
    only, through an `IS_NATIVE` branch with its own `md:bottom-*` (the rest
    timer: `bottom-[calc(4.5rem+env(safe-area-inset-bottom))] md:bottom-4`; the
    Settings save bar: `bottom-[calc(3.5rem+env(safe-area-inset-bottom))]
    md:bottom-0`). `frontend/test_bottom_bar_clearance.py` enforces it.
  - **Mobile web (`!IS_NATIVE`):** top-right hamburger menu beside the search
    button, and no bottom bar.
- **Desk menu & Books (`components/layout/Layout.tsx`, `AppRoutes.tsx`).** Every
  item in `Desk` (including `Books`, gated via `mike_only` on both client and
  `/api/books`) is operator-only. When `visibleDesk` is empty, the `Desk` dropdown
  on desktop and `Desk` section in the mobile menu are omitted entirely rather
  than showing an empty menu.
- **Signed-out landing page (`pages/Login.tsx`).** Omarchy-inspired architectural
  layout: sticky translucent hairline header with section jump-links and live
  light/dark theme toggle (also bound to `T`), centered dot-grid hero featuring
  the monumental Direction 4A contour + lowercase `autome` lockup (no eyebrow
  badge above the mark), Deep Pine primary `Join the waitlist` CTA, secondary
  `Explore a demo` anchor (`!IS_NATIVE`), quiet `Have an invite? Sign in with
  Google` link, and a single unified `AnswerVisual` prose Q&A carousel
  (Gilbert's syndrome labs + DNA, 700 kcal deficit vs HRV, ribeyes vs
  cholesterol, sleep vs mood; unbolded prose answers in `.prose-body`, smooth
  horizontal side-to-side slide animation with flanking optical SVG chevron
  arrows and pagination dots outside the card box, rotates every 10.5s, resets
  on manual selection, and pauses on hover/focus or under
  `prefers-reduced-motion`). Below the hero: a direct builder-voice manifesto
  (`#about`) on pure white/black, an open 4-column doctrine ledger on Warm
  Stone / Graphite, a full-width two-panel MCP technical showcase (`#ai`,
  showing the real `claude mcp add` command, sample cross-domain trace, and
  read/write tool catalog including `query_sql`), a split `Timeline` band on
  Warm Stone / Graphite, a 2-up `Genome` + `Labs` editorial showcase on pure
  white/black, a split Roam-inspired `Diary` band on Warm Stone / Graphite, a
  combined `Apple Health` bidirectional sync + `Integrations` matrix on pure
  white/black, a numbered 2-column `Also tracks` ledger on Warm Stone /
  Graphite, and a quiet closing CTA band (zero chart libraries in the first
  bundle, alternating pure white/black and Warm Stone / Graphite across every
  band).
- **Workouts Fitness Brief (`pages/Workouts.tsx`, `components/workouts/FitnessBriefCard.tsx`, `components/workouts/WorkoutsVisuals.tsx`, `components/workouts/WorkoutsDrawer.tsx`, `components/workouts/MuscleHeatmap.tsx`, `components/workouts/muscleAnatomyPaths.ts`, `lib/workoutsBrief.ts`).**
  Matches the DNA Clinical Brief and Labs Calm Brief warm-monochrome hierarchy:
  `font-body` `Workouts` heading with 1-line provenance and `WorkoutSessionPill`,
  zero-scrollbar underline tabs (**Overview**, **Strength**, **Muscles**,
  **Cardio & Aging**, **Log** — `after:border-b-2`, `overflow-y-hidden
  no-scrollbar [scrollbar-width:none]`, `min-h-[44px] sm:min-h-0` on mobile,
  synced via `?tab=`; legacy `/workouts?tab=insights` links redirect via
  `buildWorkoutsInsightsRedirect` to `/insights?tab=fitness`), and semantic green/red reserved
  strictly for clear progression, readiness calls, and under-dosed gaps.
  **Overview** leads with a single-row Oura/vitals *Today's training readiness*
  bar, followed by *Are you getting fitter?* (3 tappable pillars — Strength,
  Cardiovascular, Aging trajectory — with feather-light `88×22` sparklines),
  *What needs attention* (weekly muscle-group balance gaps, missing Zone 4–5
  vigorous cardio, and stalled lifts), and *From your DNA & Labs* (strictly
  T1/T2 genetic priors and linked training labs, omitting weak T3 traits).
  **Fitness Brief** (`/insights?tab=fitness`, lazy-loaded via `React.lazy` with
  hover/focus and boot chunk prefetch on `/insights`) renders `FitnessBriefCard` in the exact calm
  editorial format of `GenomeLabsBriefCard`: `rounded-2xl` white/black shell,
  `FITNESS BRIEF` eyebrow with an amber `Update available` pill when stale,
  proportional `font-body` title (*Your Fitness Brief*), `en-US` updated date,
  monochrome `ACTION_PILL_CLS` / `SECONDARY_PILL_CLS` controls (and no engine
  badge pill), breathable `.prose-body` `SafeMarkdownBody` sections (*Where You
  Stand*, *What's Working*, *Gaps & Friction*, *Ideas for the Next 2–4 Weeks*)
  with inline clickable `#insight:<slug>` triggers opening `BriefInsightDialog`,
  a 2-column *Key Takeaways* hairline card grid, `safeHref`-validated quick-jump
  pills (`/workouts?tab=strength|muscles|cardio`, `/scales`, `/food`, `/oura`),
  a subtle 4-domain *Data synthesized* coverage strip (linking gracefully to
  missing domains), and an informational disclaimer footer.
  **Strength** pairs key lifts (`Rows` / `Charts` toggle + `FocusLiftsModal`)
  with 28-day movement-pattern hard-set balance bars. **Muscles**
  (`/workouts?tab=muscles`, lazy-loaded via `React.lazy`) renders bespoke
  bilaterally symmetric **male** and **female** anatomical Front & Back SVG
  figures (`0 0 200 440` viewBox, architectural `1.2px` neutral contour over
  Alabaster `#F6F4EF` / Obsidian `#111312` body fill) alongside a rolling
  `7 days` / `14 days` `togglePillCls` switcher, a `Male` / `Female` figure
  toggle defaulting to profile biological sex (with a quiet `/health-history`
  link when unset), an interactive selected-muscle inspector (effective sets,
  direct/secondary split, user-unit volume via `useUnits()`, last-worked date,
  and linked contributing exercises), and a ranked worked/unworked breakdown
  list. Muscle load uses a **5-step warm terracotta-clay sequential luminance
  ramp** (`MUSCLE_HEATMAP_PALETTE`) that moves monotonically away from the panel
  ground in both themes — Light (`#FFFFFF` panel): `none` `#EAE6DC`, `light`
  `#E9C9B3`, `moderate` `#D98D6B`, `high` `#BF5137`, `peak` `#852519`; Dark
  (`#000000` panel): `none` `#222624`, `light` `#543227`, `moderate` `#924835`,
  `high` `#CC6349`, `peak` `#EE907B` — paired with crisp ink selection strokes
  (`#171918` / `#F6F4EF`) and explicit text labels so color is never the sole
  indicator. **Cardio & Aging** renders the VO2 max age-to-90 projection curve,
  PhenoAge/Vascular Age/Lean Mass strip, and 12-week Zone 2 + Zone 4–5 bar
  chart; **Log** keeps planned workouts, searchable sessions,
  `WorkoutDetailSheet`, and `WalkingDayModal`. Clicking any pillar, gap, lift,
  or context row opens a flush native `<dialog closedby="any">` slide-over
  drawer (`WorkoutsSlideOver`).
- **Labs Calm Brief (`pages/BloodTests.tsx`, `components/labs/LabsVisuals.tsx`, `components/labs/LabsDrawer.tsx`, `lib/labsBrief.ts`).**
  Matches the DNA Clinical Brief's calm warm-monochrome hierarchy: `font-body`
  `Labs` heading with a 1-line provenance subtitle and `Upload PDF` pill,
  underline tabs (**Overview**, **All markers**, **Reports**), and zero colored
  status pills or chrome clutter — muted red appears only on active out-of-range
  values, critical labels, and dots. **Overview** surfaces *Needs attention*
  (critical flags sorted first, active out-of-range markers, and direction-aware
  in-range drift), *Flagged, with context* (strictly gated UGT1A1 bilirubin and
  single mild `< 500 U/L` CK context), an ephemeral *For your next blood draw*
  checklist with copyable plain text, and grouped *In range* rows. **All
  markers** carries `data-blood-filter-bar` (search matching name, plain-English
  role, category, or canonical ID, `?biomarker=` / `?q=` deep-links, `All` /
  `Flagged / watch` / `With DNA` pills, and a `Rows` / `Charts` view toggle).
  Rows include a feather-light borderless `88×22` inline sparkline-in-band
  (`InlineRangeSpark`, `1.1px` neutral stroke, `2.1px` dot, red only on active
  flags) and `Charts` renders 2-column `CalmTrendChart` cards. Clicking any
  marker or report opens a flush native `<dialog closedby="any">` slide-over
  drawer (`LabsSlideOver`) explaining *What this is & why you care*, *What your
  result means*, optional *From your DNA* context, *What to do* (`+ Track in
  Actions`), and *Past readings*.
- **DNA insights triage, dedicated Medications tab, Genes vs. Reality & action loop (`pages/DNA.tsx`, `components/dna/Insights.tsx`, `DrugLookupCard.tsx`, `GenesVsRealityCard.tsx`, `InsightRow.tsx`, `CpicDiplotypes.tsx`).**
  Default `Strong evidence only` (`T1`/`T2`) triage hides `T3` early research
  behind a 1-click *"Show early research"* reveal (domain pill counts reflect
  the active strong-only state). **Medications** (`/dna?tab=medications`) is
  its own top-level tab alongside **Insights**, **All scores**, and **Ancestry**
  (with legacy `?domain=medications` deep-links routed there automatically):
  standalone `DrugLookupCard` (**Check a medication**) leads with its `"Can I
  take…"` brand-alias drug search, active-stack CPIC warnings, and print-isolated
  `.print-sheet` 1-page `Clinician PGx card`, followed by synthesized
  **Medications** insights and `CpicDiplotypes` (`hideSearch`, with clean
  normal-metabolizer genes collapsed inside a native `<details>` disclosure).
  On **Insights**, the `DnaOverviewSlab` links `Drug genes` to
  `/dna?tab=medications`; one monochrome command bar (`data-dna-filter-bar`)
  searches non-medication findings, genes, and rsIDs alongside `Has action`,
  `Linked to labs`, `Technical mode` (imperatively toggles `Technical detail`
  via ref), and `Hide reviewed`. Above the list on `All` — and in compact form
  (`limit={4}`) inside Dashboard `BodyDnaCard` once the APOE choice is made,
  paired with quiet links to `Check a medication →` and `Doctor summary →` —
  `GenesVsRealityCard` contrasts genetic priors against current measurements
  (`Actionable · check med`, `Not the genes`, `Confirmed · monitor`,
  `Explains lab`, `Not expressed`, `Outperforming genes`,
  `Untested · high prior` with `Check: <test>` and `Upload lab PDF →`), showing
  carried alleles or zygosity rather than raw VCF `0/1` genotypes. Users
  can switch between **`By domain`** and **`By priority`** (`Needs action`,
  `Monitor with labs`, `Background & traits`, `Reviewed`). Collapsed
  `InsightRow` summaries surface non-interactive live-lab chips
  (`formatResultValue` + `flagLabel`), tracked-action/next-step chips, and
  reviewed badges; expanded rows wire 1-click **`+ Track action`** / **`Mark
  done`** directly to `/api/actions`, **`Mark reviewed`** synced via opaque
  16-hex title hashes in `user_preferences` (`dna.reviewed_insights`), and
  `Latest labs` deep-linked to `/blood?biomarker=...` (deduplicated from `Your
  data`).
- **Landing hero CTA hierarchy (`pages/Login.tsx`).** One filled primary button
  (**Join the waitlist**), one outlined secondary button (**Explore a demo** on
  web), and a quiet dotted-underline inline link (**Have an invite? Sign in with
  Google**). Keeps the waitlist as the single filled primary action while keeping
  invited sign-in one click away.
- **Imports v2 Global Activity Tray, destination strips & streamlined `/upload` hub (`contexts/UploadContext.tsx`, `components/import/ImportActivityTray.tsx`, `components/import/DomainImportStrip.tsx`, `pages/AddData.tsx`, `index.css`).**
  All 6 import domains (Genome, SNP array, Lab PDF, Imaging DICOM/report, Food
  export, Strong CSV, Read depth) upload and process asynchronously behind a
  persistent monochrome nav pill (`ImportActivityTray`): visible only while jobs
  are active, awaiting confirmation, or recently finished. On desktop it opens a
  border-framed popover (`rounded-2xl`, `bg-white dark:bg-black`, no shadow); on
  mobile a `44×44` (`w-11 h-11`) header trigger opens a native `<ModalDialog
  mobileSheet>` bottom sheet hosted outside `md:hidden` (`ImportOverlayHost`),
  alongside the Food Review confirmation `<ModalDialog mobileSheet>`. Each job
  renders a stage ledger (done in ink, current semibold with pulsing
  `RunningDot`, remaining muted), live elapsed time, native `<progress
  class="import-progress-bar">` (`appearance: none`, hairline track, ink fill,
  smooth `translate`/`cqi` indeterminate sweep slowed under
  `prefers-reduced-motion: reduce`), early `"Open DNA"` link as soon as
  `data_ready_at` is set, and `Cancel` / `Retry` / `Review & confirm` actions.
  Destination pages (`/dna`, `/blood`, `/imaging`, `/food`, `/workouts`) surface
  a compact monochrome `<DomainImportStrip />` while an import for that domain is
  in flight or awaiting review. `/upload` leads with a multi-file dropzone that
  auto-starts safe additive uploads immediately (prompting only for destructive
  replacements, paired DICOM+PDF studies, or ambiguous radiology PDFs), followed
  by collapsible source rows, Connections, and unified `ImportHistory`.
- **Consolidated `/insights` 4-tab shell & unified Findings feed (`pages/Insights.tsx`, `pages/LifeInsights.tsx`, `components/insights/UnifiedFindingCard.tsx`, `lib/insightsNav.ts`, `lib/unifiedFindings.ts`, HUD-539 / HUD-545).**
  `/insights` hosts four tabs (`Narrative`, `Genome & Labs Brief`, `Fitness
  Brief`, `DNA Insights`). Legacy `/correlations` and `/insights?tab=correlations`
  links resolve into the default `Narrative` tab, pre-select the matching
  statistical/category filter and window, and smoothly scroll to `#findings`
  (respecting `prefers-reduced-motion`); legacy `/workouts?tab=insights` links
  redirect cleanly to `/insights?tab=fitness`. Below the two-column **Daily narrative**
  card (which scopes `Regenerate` / `Cancel`), one monochrome **Findings**
  surface unifies synthesized `life_insights` and live statistical correlations
  using the same card anatomy (proportional `font-body` headline, `.prose-body`
  15px paragraphs, full-width Recharts-free `ScatterVisual` / `GroupBarVisual`,
  `Do` action box, `Figures` evidence toggle, and unified `Pin` / `Dismiss`
  actions). Matched `correlation_keys` fold inline into their parent synthesized
  card and are deduplicated from the unclaimed statistical list; pinned items
  sort first across both kinds; a single-row horizontally scrollable filter rail
  (`All`, `Actionable`, `Statistical`, `Labs & Interventions`, `Genetics × Record`,
  and `Pinned` when non-empty) pairs with a live `90d / 180d / 365d` window
  toggle, `Refresh stats`, and combined `Show dismissed (N)` toggle.

---

## Mobile contract (`390×844` first-class)

Phone portrait (`390×844`, iPhone 15) is a primary design target — the Capacitor
iOS app ships this exact bundle, and collapsing a desktop grid with `grid-cols-1`
/ `flex-wrap` is not a mobile design. Every new screen or UI edit must satisfy
these rules and be visually verified at `390×844` via `node scripts/snap-ui.mjs`:

- **Page gutters (`Layout.tsx`).** `<main>` uses `px-3 sm:px-6 lg:px-8` so cards
  keep breathing room on 390px screens without losing width to double gutters.
- **Touch targets (`controls.ts`, `Layout.tsx`, `ModalDialog.tsx`).** Header icon
  buttons (`Search`, `Menu`), sheet actions, and primary form controls use at
  least `44×44px` (`w-11 h-11` / `min-h-[44px]`). Shared action and toggle pills
  (`ACTION_PILL_CLS`, `SECONDARY_PILL_CLS`, `togglePillCls`) expand to a
  comfortable `min-h-[36px]–[38px]` on `< sm` while staying compact on `sm:+`.
- **Bottom-sheet modals on phone (`ModalDialog.tsx`).** Forms, confirmations, and
  action menus pass `mobileSheet` to `<ModalDialog>`: docked flush to the bottom
  edge on `< sm` (`bottom-0 top-auto w-full rounded-t-2xl` with a subtle `36×4px`
  grab handle and `pb-[max(1.25rem,env(safe-area-inset-bottom))]`), centered
  `sm:inset-0 sm:m-auto sm:rounded-2xl` on desktop. Footer buttons stack/stretch cleanly
  (`flex-1 min-h-[44px] sm:flex-none sm:min-h-0`).
- **Single-rail filter bars.** Never let filter controls wrap into 3+ stacked
  rows on `< sm`. Put full-width search on row 1 and a single horizontally
  scrollable pill rail (`flex-nowrap overflow-x-auto no-scrollbar`) on row 2.
- **Full-width list rows & overflow action sheets (`Supplements.tsx`, `SupplementDetail.tsx`).**
  On `< sm`, thumbnails sit beside only the title/subtitle header — badges, DNA
  callouts, notes, and actions use the full card width underneath. Never wrap 4+
  action pills per row on phone: keep at most 1–2 primary inline actions plus a
  `···` button opening a bottom action sheet (`min-h-[48px]` rows) for secondary
  and destructive items; desktop (`sm:+`) can display all pills inline.
- **Compact mobile KPI strips (`WorkoutsCard.tsx`, `DailyHealthSection.tsx`).**
  Never collapse a 3-metric strip into `grid-cols-1` vertical stacks with dead
  whitespace on the right. Use 2-up grids (with a full-width progress bar row
  below when needed) or 3-up slabs, and keep subtitles concise so 3-column cells
  do not truncate with `…`. Wrapped card header subtitles align left on mobile
  (`text-left sm:text-right`).
- **Zero horizontal overflow & hover-free charts.** `scrollWidth <= innerWidth`
  at `390px` on every route. Key figures, deltas, and compact sparklines remain
  visible without requiring mouse hover.
- **Segmental Body Composition 3D body & regional training overlay (`components/body/HumanBody3D.tsx`, `assets/body3d/`, `components/body/SegmentalBodyComp.tsx`, `lib/segmentalComp.ts`, HUD-565 / HUD-566 / HUD-567).**
  Renders a lazy-loaded Three.js WebGL artist-sculpted CC0 MakeHuman 3D human
  body (`body-mesh.bin`, male/female proportions auto-selected from profile sex
  with no manual M/F toggle on either Body Comp or Workouts → Muscles) with a
  matte editorial anatomical shader (zero plastic clearcoat/specular) and
  1024×1024 opaque RGB UV masks delineating all 15 muscle groups inside Withings'
  5 segments (`torso` 12, `left_arm` 3, `right_arm` 2, `left_leg` 10, `right_leg`
  11) with crisp ink boundaries, subtle worked-muscle richness, inertial 360°
  orbit + pitch tilt, and surface raycasting. Colors use red for muscle mass and
  yellow/gold for fat % / fat mass (diverging gain/loss ramps in `Change` mode).
  Date-range controls are attached directly to each module (`BodyCompCharts`
  Trends & Drivers card; `SegmentalBodyComp` header with `Last scan / 7d avg /
  14d avg / Change` + `30d / 90d / 6mo / 1yr / All`), and the trend SVG pairs
  segmental lines with a calendar-synced rolling 7d regional training load
  sub-band mapped from Workouts → Muscles.
