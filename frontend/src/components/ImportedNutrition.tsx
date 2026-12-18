import type { ImportedNutritionItem } from '../hooks/useFood'

const fmt = (n: number) => Math.round(n).toLocaleString('en-US')

/** "2,140 kcal, 160 g protein": the nutrients the app wrote, in order. */
export function importedLine(i: ImportedNutritionItem): string {
  const parts: string[] = []
  if (i.calories != null) parts.push(`${fmt(i.calories)} kcal`)
  if (i.protein_g != null) parts.push(`${fmt(i.protein_g)} g protein`)
  if (i.carbs_g != null) parts.push(`${fmt(i.carbs_g)} g carbs`)
  if (i.fat_g != null) parts.push(`${fmt(i.fat_g)} g fat`)
  if (i.fiber_g != null) parts.push(`${fmt(i.fiber_g)} g fiber`)
  if (i.sugar_g != null) parts.push(`${fmt(i.sugar_g)} g sugar`)
  if (i.sodium_mg != null) parts.push(`${fmt(i.sodium_mg)} mg sodium`)
  if (i.caffeine_mg != null) parts.push(`${fmt(i.caffeine_mg)} mg caffeine`)
  if (i.alcohol_drinks != null) parts.push(`${Math.round(i.alcohol_drinks * 10) / 10} drinks`)
  return parts.join(', ')
}

/** Day totals other apps wrote to Apple Health, by app. Read-only: no edit or
 *  delete, because the phone owns them and the next sync would put them back. */
export function ImportedNutrition({ items, bothSources }: { items?: ImportedNutritionItem[]; bothSources?: boolean }) {
  if (!items?.length) return null
  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-5">
      <h2 className="text-[11px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-3">
        Other apps
      </h2>
      <ul className="space-y-1.5">
        {items.map((i) => (
          <li key={i.source_bundle} className="text-sm text-neutral-900 dark:text-white">
            From {i.source_name}: {importedLine(i)}
          </li>
        ))}
      </ul>
      {bothSources && (
        <p className="mt-3 text-xs text-neutral-500 dark:text-neutral-400">
          This day has entries in Autome and from other apps. Totals include both.
        </p>
      )}
    </div>
  )
}
