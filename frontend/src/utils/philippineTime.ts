const PH_TIME_ZONE = 'Asia/Manila'

function hasExplicitTimezone(value: string): boolean {
  // Covers ISO strings like: 2026-01-19T08:28:38Z, 2026-01-19T16:28:38+08:00
  return /([zZ]|[+-]\d{2}:?\d{2})$/.test(value)
}

function parseBackendTimestamp(value: string | Date): Date {
  if (value instanceof Date) return value
  const raw = String(value || '').trim()
  if (!raw) return new Date(NaN)

  // If the backend already included TZ info, trust the native parser.
  if (hasExplicitTimezone(raw)) {
    return new Date(raw)
  }

  // If the backend sends a timestamp without TZ info (e.g. "YYYY-MM-DD HH:mm:ss" or
  // "YYYY-MM-DDTHH:mm:ss"), treat it as UTC. The UI then renders it in Asia/Manila.
  const m =
    /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,3}))?)?$/.exec(raw)

  if (m) {
    const year = Number(m[1])
    const monthIndex = Number(m[2]) - 1
    const day = Number(m[3])
    const hour = Number(m[4])
    const minute = Number(m[5])
    const second = m[6] ? Number(m[6]) : 0
    const ms = m[7] ? Number(m[7].padEnd(3, '0')) : 0

    // Convert "naive UTC" to a real UTC instant.
    return new Date(Date.UTC(year, monthIndex, day, hour, minute, second, ms))
  }

  // Fallback: best-effort parse.
  return new Date(raw)
}

export function formatPhilippineDateTime(value: string | Date): string {
  const date = parseBackendTimestamp(value)
  if (Number.isNaN(date.getTime())) return ''

  return new Intl.DateTimeFormat('en-PH', {
    timeZone: PH_TIME_ZONE,
    year: 'numeric',
    month: 'short',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: true,
  }).format(date)
}

export function formatPhilippineDate(value: string | Date): string {
  const date = parseBackendTimestamp(value)
  if (Number.isNaN(date.getTime())) return ''

  return new Intl.DateTimeFormat('en-PH', {
    timeZone: PH_TIME_ZONE,
    year: 'numeric',
    month: 'short',
    day: '2-digit',
  }).format(date)
}
