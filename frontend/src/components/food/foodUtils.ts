// Shared formatting helpers for Food log & modals.

// Convert ALL CAPS to Title Case for better display
export function toTitleCase(str: string): string {
  if (!str) return str
  // Only convert if the string is mostly uppercase (>80% caps)
  const upperCount = (str.match(/[A-Z]/g) || []).length
  const letterCount = (str.match(/[a-zA-Z]/g) || []).length
  if (letterCount > 0 && upperCount / letterCount > 0.8) {
    return str.toLowerCase().replace(/\b\w/g, (c) => c.toUpperCase())
  }
  return str
}

/** Naive-UTC timestamp → local "HH:MM" for a <input type="time">. */
export function timeOfDay(iso: string | null | undefined): string {
  if (!iso) return ''
  const hasTz = /[zZ]|[+-]\d\d:?\d\d$/.test(iso)
  const d = new Date(hasTz ? iso : iso + 'Z')
  if (isNaN(d.getTime())) return ''
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

export function formatLogTime(iso: string): string {
  if (!iso) return ''
  // Backend timestamps are naive UTC (no tz suffix) — treat as UTC so the
  // displayed time is correct in the user's local zone.
  const hasTz = /[zZ]|[+-]\d\d:?\d\d$/.test(iso)
  const d = new Date(hasTz ? iso : iso + 'Z')
  if (isNaN(d.getTime())) return ''
  return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
}
