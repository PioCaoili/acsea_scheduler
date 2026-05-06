import { useEffect, useMemo, useState, type FormEvent } from 'react'
import { Plus, Trash2 } from 'lucide-react'
import type { Timeslot } from '../api/types'
import TimeSuggestionInput from './TimeSuggestionInput'
import { useUIStore } from '../store'

type DayOfWeek = Timeslot['day_of_week']

type TimeRange = {
  start_time: string
  end_time: string
}

export type BulkTimeslotCreateInput = {
  days: DayOfWeek[]
  ranges: TimeRange[]
  is_blocked: boolean
}

export type BulkTimeslotCreateResult = {
  created: Timeslot[]
  failures: string[]
}

interface TimeslotBulkAddModalProps {
  title: string
  isOpen: boolean
  onClose: () => void
  onSubmit: (input: BulkTimeslotCreateInput) => Promise<BulkTimeslotCreateResult>
}

const ALL_DAYS: Array<{ key: DayOfWeek; short: string }> = [
  { key: 'Monday', short: 'M' },
  { key: 'Tuesday', short: 'Tu' },
  { key: 'Wednesday', short: 'W' },
  { key: 'Thursday', short: 'Th' },
  { key: 'Friday', short: 'F' },
  { key: 'Saturday', short: 'Sa' },
]

const PRESETS: Array<{ label: string; days: DayOfWeek[] }> = [
  { label: 'MW', days: ['Monday', 'Wednesday'] },
  { label: 'TTh', days: ['Tuesday', 'Thursday'] },
  { label: 'FSa', days: ['Friday', 'Saturday'] },
]

const isValidHHMM = (v: string) => /^([01]\d|2[0-3]):[0-5]\d$/.test(v)

const toMinutes = (hhmm: string) => {
  const [h, m] = hhmm.split(':').map((x) => parseInt(x, 10))
  return h * 60 + m
}

export default function TimeslotBulkAddModal({
  title,
  isOpen,
  onClose,
  onSubmit,
}: TimeslotBulkAddModalProps) {
  const sidebarOpen = useUIStore((s) => s.sidebarOpen)

  const [mode, setMode] = useState<'default' | 'custom'>('default')
  const [selectedDays, setSelectedDays] = useState<Set<DayOfWeek>>(new Set(['Monday', 'Wednesday']))
  const [ranges, setRanges] = useState<TimeRange[]>([{ start_time: '', end_time: '' }])
  const [isBlocked, setIsBlocked] = useState(false)
  const [isLoading, setIsLoading] = useState(false)
  const [error, setError] = useState<string>('')
  const [partialFailures, setPartialFailures] = useState<string[]>([])

  useEffect(() => {
    if (!isOpen) return

    // Fresh start each time the modal opens.
    setMode('default')
    setSelectedDays(new Set(['Monday', 'Wednesday']))
    setRanges([{ start_time: '', end_time: '' }])
    setIsBlocked(false)
    setIsLoading(false)
    setError('')
    setPartialFailures([])
  }, [isOpen])

  const selectedLabel = useMemo(() => {
    const shorts = ALL_DAYS.filter((d) => selectedDays.has(d.key)).map((d) => d.short)
    return shorts.length ? shorts.join(' ') : 'No days selected'
  }, [selectedDays])

  if (!isOpen) return null

  const toggleDay = (day: DayOfWeek) => {
    setSelectedDays((prev) => {
      const next = new Set(prev)
      if (next.has(day)) next.delete(day)
      else next.add(day)
      return next
    })
  }

  const togglePreset = (presetDays: DayOfWeek[]) => {
    setSelectedDays((prev) => {
      const next = new Set(prev)
      const allSelected = presetDays.every((d) => next.has(d))
      for (const d of presetDays) {
        if (allSelected) next.delete(d)
        else next.add(d)
      }
      return next
    })
  }

  const addRange = () => {
    setRanges((prev) => [...prev, { start_time: '', end_time: '' }])
  }

  const removeRange = (idx: number) => {
    setRanges((prev) => prev.filter((_, i) => i !== idx))
  }

  const updateRange = (idx: number, patch: Partial<TimeRange>) => {
    setRanges((prev) => prev.map((r, i) => (i === idx ? { ...r, ...patch } : r)))
  }

  const validate = (): string | null => {
    if (selectedDays.size === 0) return 'Select at least one day.'
    if (ranges.length === 0) return 'Add at least one time range.'

    for (let i = 0; i < ranges.length; i++) {
      const r = ranges[i]
      if (!isValidHHMM(r.start_time) || !isValidHHMM(r.end_time)) {
        return `Time range ${i + 1}: use HH:MM AM/PM format.`
      }
      const start = toMinutes(r.start_time)
      const end = toMinutes(r.end_time)
      if (end <= start) return `Time range ${i + 1}: end time must be after start time.`
    }

    return null
  }

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault()

    setError('')
    setPartialFailures([])

    const validationError = validate()
    if (validationError) {
      setError(validationError)
      return
    }

    try {
      setIsLoading(true)
      const result = await onSubmit({
        days: Array.from(selectedDays),
        ranges,
        is_blocked: isBlocked,
      })

      if (result.failures.length > 0) {
        setPartialFailures(result.failures)
        setError(`Created ${result.created.length} timeslot(s), but some failed.`)
        return
      }

      onClose()
    } catch (err: any) {
      setError(err?.message || 'Failed to create timeslots')
    } finally {
      setIsLoading(false)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex">
      {sidebarOpen ? <div className="hidden md:block w-72" /> : null}
      <div className="flex-1 bg-black/45 backdrop-blur-[2px] flex items-center justify-center p-4">
        <div className="bg-white rounded-lg shadow-lg w-full max-w-lg max-h-[90vh] overflow-y-auto">
        <div className="flex items-center justify-between p-6 border-b border-gray-200 sticky top-0 bg-white">
          <h2 className="text-xl font-bold text-gray-900">{title}</h2>
        </div>

        <form onSubmit={handleSubmit} className="p-6 space-y-4">
          {error && (
            <div className="p-3 bg-red-50 border border-red-200 text-red-700 rounded-lg text-sm">{error}</div>
          )}

          {partialFailures.length > 0 && (
            <div className="p-3 bg-amber-50 border border-amber-200 text-amber-800 rounded-lg text-sm">
              <div className="font-semibold mb-1">Failures</div>
              <div className="max-h-28 overflow-y-auto space-y-1">
                {partialFailures.slice(0, 20).map((m, idx) => (
                  <div key={idx}>- {m}</div>
                ))}
                {partialFailures.length > 20 ? <div>…and {partialFailures.length - 20} more</div> : null}
              </div>
            </div>
          )}

          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <div className="text-sm font-medium text-gray-700">Days</div>
              <div className="text-xs text-gray-500">Selected: {selectedLabel}</div>
            </div>

            <div className="inline-flex rounded-lg border border-gray-300 overflow-hidden">
              <button
                type="button"
                onClick={() => setMode('default')}
                className={
                  mode === 'default'
                    ? 'px-3 py-2 text-sm bg-[#bfa545] text-white hover:opacity-90'
                    : 'px-3 py-2 text-sm bg-white text-gray-700 hover:bg-[#bfa545]/10'
                }
              >
                Use default days
              </button>
              <button
                type="button"
                onClick={() => setMode('custom')}
                className={
                  mode === 'custom'
                    ? 'px-3 py-2 text-sm bg-[#bfa545] text-white hover:opacity-90'
                    : 'px-3 py-2 text-sm bg-white text-gray-700 hover:bg-[#bfa545]/10'
                }
              >
                Use custom days
              </button>
            </div>

            {mode === 'default' ? (
              <div className="grid grid-cols-3 gap-2">
                {PRESETS.map((p) => {
                  const selected = p.days.every((d) => selectedDays.has(d))
                  return (
                    <button
                      key={p.label}
                      type="button"
                      onClick={() => togglePreset(p.days)}
                      className={
                        selected
                          ? 'px-3 py-2 rounded-lg border-2 border-blue-500 bg-blue-50 text-blue-800 font-semibold'
                          : 'px-3 py-2 rounded-lg border border-gray-300 bg-white hover:bg-gray-50 text-gray-700 font-semibold'
                      }
                    >
                      {p.label}
                    </button>
                  )
                })}
              </div>
            ) : (
              <div className="grid grid-cols-6 gap-2">
                {ALL_DAYS.map((d) => {
                  const selected = selectedDays.has(d.key)
                  return (
                    <button
                      key={d.key}
                      type="button"
                      onClick={() => toggleDay(d.key)}
                      className={
                        selected
                          ? 'w-full px-2 py-2 rounded-lg border-2 border-blue-500 bg-blue-50 text-blue-800 font-semibold'
                          : 'w-full px-2 py-2 rounded-lg border border-gray-300 bg-white hover:bg-gray-50 text-gray-700 font-semibold'
                      }
                    >
                      {d.short}
                    </button>
                  )
                })}
              </div>
            )}
          </div>

          <div className="space-y-2">
            <div className="text-sm font-medium text-gray-700">Time ranges</div>

            <div className="space-y-2">
              {ranges.map((r, idx) => (
                <div key={idx} className="grid grid-cols-[1fr_1fr_auto] gap-2 items-center">
                  <TimeSuggestionInput
                    value={r.start_time}
                    onChange={(v) => updateRange(idx, { start_time: v })}
                    placeholder="Starts (HH:MM)"
                  />
                  <TimeSuggestionInput
                    value={r.end_time}
                    onChange={(v) => updateRange(idx, { end_time: v })}
                    placeholder="Ends (HH:MM)"
                  />
                  <button
                    type="button"
                    onClick={() => removeRange(idx)}
                    disabled={ranges.length === 1}
                    className={
                      ranges.length === 1
                        ? 'p-2 rounded-lg border border-gray-200 text-gray-300 cursor-not-allowed'
                        : 'p-2 rounded-lg border border-gray-300 text-[var(--color-error)] hover:bg-gray-50'
                    }
                    title={ranges.length === 1 ? 'Add another range before removing' : 'Remove'}
                  >
                    <Trash2 size={18} />
                  </button>
                </div>
              ))}
            </div>

            <button
              type="button"
              onClick={addRange}
              className="w-full btn btn-primary flex items-center justify-center gap-2"
            >
              <Plus size={18} />
              Add another time
            </button>
          </div>

          <label className="flex items-center gap-2 text-sm text-gray-700">
            <input
              type="checkbox"
              checked={isBlocked}
              onChange={(e) => setIsBlocked(e.target.checked)}
              className="w-4 h-4 border border-gray-300 rounded focus:ring-2 focus:ring-blue-500"
            />
            Blocked
          </label>

          <div className="flex items-center justify-end gap-3 mt-6 pt-4 border-t border-gray-200">
            <button type="button" onClick={onClose} className="px-5 py-2.5 text-sm font-medium text-gray-600 hover:text-gray-800 hover:bg-gray-200 rounded-lg transition-colors disabled:opacity-50 disabled:cursor-not-allowed" disabled={isLoading}>
              Cancel
            </button>
            <button type="submit" className="px-5 py-2.5 text-sm font-medium text-white bg-[color:var(--color-primary)] hover:opacity-90 disabled:opacity-50 disabled:cursor-not-allowed rounded-lg shadow-sm transition-all" disabled={isLoading}>
              {isLoading ? 'Saving…' : 'Save'}
            </button>
          </div>
        </form>
        </div>
      </div>
    </div>
  )
}
