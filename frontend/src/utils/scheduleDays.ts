const DAY_ORDER: Record<string, number> = {
  monday: 1,
  tuesday: 2,
  wednesday: 3,
  thursday: 4,
  friday: 5,
  saturday: 6,
  sunday: 7,
}

const DAY_ABBR: Record<string, string> = {
  monday: 'Mon',
  tuesday: 'Tue',
  wednesday: 'Wed',
  thursday: 'Thu',
  friday: 'Fri',
  saturday: 'Sat',
  sunday: 'Sun',
}

const normalizeDay = (d: string) => String(d || '').trim().toLowerCase()

/**
 * Formats an array of day names into a short, ordered label (e.g., ['Wednesday','Monday'] -> 'Mon/Wed').
 */
export function formatDayPairing(days: string[] | string): string {
  const list = Array.isArray(days) ? days : [days]
  const cleaned = list
    .map((d) => normalizeDay(d))
    .filter((d) => Boolean(d))

  if (cleaned.length === 0) return ''

  // de-dupe
  const uniq = Array.from(new Set(cleaned))
  uniq.sort((a, b) => (DAY_ORDER[a] ?? 999) - (DAY_ORDER[b] ?? 999) || a.localeCompare(b))

  return uniq.map((d) => DAY_ABBR[d] ?? d).join('/')
}
