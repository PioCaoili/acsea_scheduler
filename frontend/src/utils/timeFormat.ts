export type ParsedClockTime = {
  hours24: number
  minutes: number
}

const parseClockTime = (value: unknown): ParsedClockTime | null => {
  const raw = String(value ?? '').trim()
  if (!raw) return null

  // Accept:
  // - "HH:MM" / "HH:MM:SS" (24-hour)
  // - "H:MM" / "H:MM:SS" (24-hour)
  // - optional AM/PM suffix ("7:30 PM", "7:30PM", "7:30:00am")
  const upper = raw.toUpperCase()
  const ampmMatch = upper.match(/\s*(AM|PM)\s*$/)

  const timeMatch = upper.match(/(\d{1,2})\s*:\s*(\d{2})(?:\s*:\s*(\d{2}))?/) // seconds ignored
  if (!timeMatch) return null

  let hours = Number(timeMatch[1])
  const minutes = Number(timeMatch[2])

  if (!Number.isFinite(hours) || !Number.isFinite(minutes)) return null
  if (minutes < 0 || minutes >= 60) return null

  if (ampmMatch) {
    const ampm = ampmMatch[1]
    // In 12-hour time, hours should be 1..12.
    if (hours < 1 || hours > 12) return null
    // 12 AM -> 00, 12 PM -> 12
    if (hours === 12) hours = 0
    if (ampm === 'PM') hours += 12
  } else {
    if (hours < 0 || hours > 23) return null
  }

  return { hours24: hours, minutes }
}

export const parseTimeTo24HHMM = (value: unknown): string | null => {
  const parsed = parseClockTime(value)
  if (!parsed) return null
  return `${String(parsed.hours24).padStart(2, '0')}:${String(parsed.minutes).padStart(2, '0')}`
}

export const formatTime12 = (value: unknown): string => {
  const parsed = parseClockTime(value)
  if (!parsed) {
    const s = String(value ?? '').trim()
    return s
  }

  const { hours24, minutes } = parsed
  const suffix = hours24 < 12 ? 'AM' : 'PM'
  let hour12 = hours24 % 12
  if (hour12 === 0) hour12 = 12

  return `${String(hour12).padStart(2, '0')}:${String(minutes).padStart(2, '0')} ${suffix}`
}

export const formatTimeRange12 = (start: unknown, end: unknown, separator = ' - '): string => {
  const a = formatTime12(start)
  const b = formatTime12(end)

  if (!String(a || '').trim() && !String(b || '').trim()) return ''
  if (!String(a || '').trim()) return b
  if (!String(b || '').trim()) return a
  return `${a}${separator}${b}`
}

export const formatMinutes12 = (mins: number): string => {
  if (!Number.isFinite(mins)) return ''
  const clamped = Math.max(0, Math.floor(mins))
  const hours24 = Math.floor(clamped / 60) % 24
  const minutes = clamped % 60
  return formatTime12(`${String(hours24).padStart(2, '0')}:${String(minutes).padStart(2, '0')}`)
}
