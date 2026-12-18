/**
 * The one filter-control style, shared by every genome browser.
 *
 * These pages each had their own inline copy: a native select or input on a
 * `neutral-700` fill with a blue focus ring, sitting under a stacked
 * `block text-xs font-medium` label. Six copies of a control style is how six
 * pages end up looking like six different apps — the same way the palette
 * hexes drifted before `PALETTE` existed.
 *
 * The convention that goes with it: **no label beside the control.** The
 * options or the placeholder name the field, so a label is the same word
 * twice. "All Zygosity", "Any Mag", "Search by rsID or description text".
 */
export const CONTROL_CLS =
  'min-h-[36px] sm:min-h-0 px-3 sm:px-2.5 py-1.5 sm:py-1 rounded-full text-[10px] uppercase tracking-[0.12em] ' +
  'border border-neutral-200 dark:border-neutral-800 ' +
  'bg-white dark:bg-black text-neutral-700 dark:text-neutral-200 ' +
  'hover:border-neutral-900 dark:hover:border-white transition-colors'

/** Same control, for free text: sentence case rather than small caps. */
export const SEARCH_CLS = `${CONTROL_CLS} normal-case tracking-normal placeholder:text-neutral-400`

/**
 * The bar they sit in: one row, scrolls sideways rather than wrapping.
 *
 * No border or radius of its own — the filters live *inside* the module with
 * the list they filter, separated from it by a rule. A filter bar in its own
 * box reads as a second, unrelated thing, and one idea shouldn't be split
 * across two modules.
 */
export const FILTER_BAR_CLS =
  'flex items-center gap-3 p-2.5 overflow-x-auto ' +
  'border-b border-neutral-100 dark:border-neutral-800'

/**
 * The primary action pill: "New workout", "New supplement", "New habit",
 * "New condition". One shape for one job.
 *
 * It existed four times as an inline copy before it lived here, and had
 * already drifted — a rounded-lg button with a plus glyph on Supplements, a
 * full-width dashed box at the foot of Habits, a small-caps pill on Workouts.
 * The wording is house style too: **New**, not Add.
 */
export const ACTION_PILL_CLS =
  'inline-flex items-center justify-center min-h-[38px] sm:min-h-0 px-3.5 sm:px-3 py-2 sm:py-1.5 rounded-full text-[10px] uppercase tracking-[0.12em] font-medium ' +
  'transition-opacity shrink-0 bg-neutral-900 dark:bg-white text-white dark:text-black ' +
  'hover:opacity-80'

/**
 * The secondary action pill: same dimensions and typography as ACTION_PILL_CLS,
 * outlined in a hairline instead of ink-filled ("Sync", "Share", "Recalculate",
 * "Doctor summary", "Cancel"). Import it from here rather than restating a
 * local pill string.
 */
export const SECONDARY_PILL_CLS =
  'inline-flex items-center justify-center min-h-[38px] sm:min-h-0 px-3.5 sm:px-3 py-2 sm:py-1.5 rounded-full text-[10px] uppercase tracking-[0.12em] font-medium shrink-0 ' +
  'border border-neutral-200 dark:border-neutral-800 text-neutral-700 dark:text-neutral-200 ' +
  'hover:border-neutral-900 dark:hover:border-white transition-colors'

/**
 * A segmented choice — tabs, ranges, any one-of-N. Selected is ink filled;
 * the rest are hairline outlines. No grey trough behind them: the row of
 * pills is the control, and a filled track is a second surface for one idea.
 */
export function togglePillCls(active: boolean): string {
  return (
    'inline-flex items-center justify-center min-h-[36px] sm:min-h-0 px-3 sm:px-2.5 py-1.5 sm:py-1 rounded-full text-[10px] uppercase tracking-[0.12em] ' +
    'whitespace-nowrap transition-colors ' +
    (active
      ? 'bg-neutral-900 dark:bg-white text-white dark:text-black'
      : 'border border-neutral-200 dark:border-neutral-800 ' +
        'text-neutral-500 dark:text-neutral-400 ' +
        'hover:border-neutral-900 dark:hover:border-white')
  )
}

/**
 * A form field — text input, select, textarea.
 *
 * No fill. Fields were `bg-white dark:bg-neutral-700` inside forms that were
 * themselves `bg-neutral-50 dark:bg-neutral-800`, so a form was two greys
 * stacked on a black module: three surfaces deep for one row of typing. The
 * field sits on the module's own ground and a hairline says where it is,
 * which is what every other border in the app does.
 */
export const FIELD_CLS =
  'px-3 py-2 rounded-xl bg-transparent ' +
  'border border-neutral-200 dark:border-neutral-800 ' +
  'text-neutral-900 dark:text-white placeholder:text-neutral-400 ' +
  'focus:border-neutral-900 dark:focus:border-white focus:outline-none transition-colors'

/** The inline form the field sits in: hairlines, no fill. */
export const INLINE_FORM_CLS =
  'rounded-xl border border-neutral-200 dark:border-neutral-800 p-4 space-y-3'
