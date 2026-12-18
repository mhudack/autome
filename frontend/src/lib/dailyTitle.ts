/** Daily notes are titled with an ISO date; show it the way the dashboard
 * header does. Parsed from the parts rather than Date(iso) — the string form
 * is treated as UTC midnight, which renders as the previous day anywhere west
 * of Greenwich. */
export function formatDailyTitle(title: string): string | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(title)
  if (!m) return null
  const d = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]))
  if (Number.isNaN(d.getTime())) return null
  return d.toLocaleDateString('en-US', {
    weekday: 'long',
    year: 'numeric',
    month: 'long',
    day: 'numeric',
  })
}
