const PILL_BASE =
  'inline-flex items-center rounded-full px-2.5 py-0.5 text-[10px] font-semibold uppercase tracking-[0.12em] border'

export function tonePillCls(tone: 'red' | 'amber' | 'pine' | 'blue' | 'neutral' | 'muted'): string {
  switch (tone) {
    case 'red':
      return `${PILL_BASE} border-red-200 dark:border-red-900/60 bg-red-50/70 dark:bg-red-950/30 text-red-700 dark:text-red-400`
    case 'amber':
      return `${PILL_BASE} border-amber-200 dark:border-amber-900/60 bg-amber-50/70 dark:bg-amber-950/30 text-amber-800 dark:text-amber-300`
    case 'pine':
      return `${PILL_BASE} border-emerald-200 dark:border-emerald-900/60 bg-emerald-50/70 dark:bg-emerald-950/30 text-emerald-800 dark:text-emerald-300`
    case 'blue':
      return `${PILL_BASE} border-[#29536E]/25 bg-[#E8F0F5] text-[#29536E] dark:border-[#7CB3D4]/25 dark:bg-[#11212B] dark:text-[#7CB3D4]`
    default:
      return `${PILL_BASE} border-neutral-200 dark:border-neutral-800 bg-neutral-50 dark:bg-neutral-950 text-neutral-600 dark:text-neutral-400`
  }
}
