import { useEffect, useMemo, useRef, useState } from 'react'
import { Clock, Plus, Timer } from 'lucide-react'
import { timeslotAPI } from '../api/endpoints'
import { Timeslot } from '../api/types'
import DataTable, { Column } from '../components/DataTable'
import FormModal, { FormField } from '../components/FormModal'
import BulkEditModal from '../components/BulkEditModal'
import TimeslotBulkAddModal from '../components/TimeslotBulkAddModal'
import { formatTime12, formatTimeRange12 } from '../utils/timeFormat'

export default function Timeslots() {
  const [timeslots, setTimeslots] = useState<Timeslot[]>([])
  const [isLoading, setIsLoading] = useState(false)
  const [error, setError] = useState('')
  const [showModal, setShowModal] = useState(false)
  const [showBulkAddModal, setShowBulkAddModal] = useState(false)
  const [showBlocked, setShowBlocked] = useState(true)
  type DayFilter = 'ALL' | 'MW' | 'TTH' | 'FSA' | 'Monday' | 'Tuesday' | 'Wednesday' | 'Thursday' | 'Friday' | 'Saturday'
  const [dayFilter, setDayFilter] = useState<DayFilter>('ALL')
  const [bucketDayFilters, setBucketDayFilters] = useState<Record<string, DayFilter>>({})
  const prevDayFilterRef = useRef<DayFilter>(dayFilter)
  const [editingId, setEditingId] = useState<number | null>(null)
  const [formValues, setFormValues] = useState<Record<string, any>>({})
  const [formError, setFormError] = useState('')

  const [bulkShowModal, setBulkShowModal] = useState(false)
  const [bulkIds, setBulkIds] = useState<number[]>([])
  const [bulkError, setBulkError] = useState('')

  const days = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']

  const dayFilterToDays = (filter: DayFilter): Array<Timeslot['day_of_week']> | null => {
    if (filter === 'ALL') return null
    if (filter === 'MW') return ['Monday', 'Wednesday']
    if (filter === 'TTH') return ['Tuesday', 'Thursday']
    if (filter === 'FSA') return ['Friday', 'Saturday']
    return [filter]
  }

  const dayFilterLabel = (filter: DayFilter): string => {
    if (filter === 'ALL') return 'All days'
    if (filter === 'MW') return 'MW (Mon/Wed)'
    if (filter === 'TTH') return 'TTH (Tue/Thu)'
    if (filter === 'FSA') return 'FSA (Fri/Sat)'
    return filter
  }

  const durationSortKey = (hours: number | null | undefined): number => {
    if (hours === null || hours === undefined || !Number.isFinite(hours)) return 10_000
    const preferred = [1.5, 3, 2, 1]
    const idx = preferred.findIndex((x) => Math.abs(x - Number(hours)) <= 0.01)
    if (idx >= 0) return idx
    return 100 + Number(hours)
  }

  const daySortKey = (day: string): number => {
    const idx = days.indexOf(day)
    return idx >= 0 ? idx : 999
  }

  const groupedTimeslots = useMemo(() => {
    const allowedDays = dayFilterToDays(dayFilter)

    const items = [...(timeslots || [])].filter((t) => {
      if (!showBlocked && t.is_blocked) return false
      if (allowedDays && !allowedDays.includes(t.day_of_week)) return false
      return true
    })

    // Sort within a bucket for stable display.
    items.sort((a, b) => {
      const da = Number(a.duration_hours)
      const db = Number(b.duration_hours)
      const ka = durationSortKey(Number.isFinite(da) ? da : null)
      const kb = durationSortKey(Number.isFinite(db) ? db : null)
      if (ka !== kb) return ka - kb

      const dayA = daySortKey(String(a.day_of_week))
      const dayB = daySortKey(String(b.day_of_week))
      if (dayA !== dayB) return dayA - dayB

      const startCmp = String(a.start_time).localeCompare(String(b.start_time))
      if (startCmp !== 0) return startCmp
      return String(a.end_time).localeCompare(String(b.end_time))
    })

    const byDuration = new Map<string, { key: string; durationHours: number | null; label: string; rows: Timeslot[] }>()
    for (const ts of items) {
      const dur = Number(ts.duration_hours)
      const durationHours = Number.isFinite(dur) ? dur : null
      const key = durationHours === null ? 'unknown' : String(durationHours)
      if (!byDuration.has(key)) {
        const label = durationHours === null ? 'Unknown duration' : `${durationHours}h`
        byDuration.set(key, { key, durationHours, label, rows: [] })
      }
      byDuration.get(key)!.rows.push(ts)
    }

    const buckets = Array.from(byDuration.values())
    buckets.sort((a, b) => {
      const ka = durationSortKey(a.durationHours)
      const kb = durationSortKey(b.durationHours)
      if (ka !== kb) return ka - kb
      const da = a.durationHours
      const db = b.durationHours
      if (da === null && db !== null) return 1
      if (da !== null && db === null) return -1
      if (da !== null && db !== null && Math.abs(da - db) > 0.01) return da - db
      return a.label.localeCompare(b.label)
    })

    return buckets.filter((b) => b.rows.length > 0)
  }, [timeslots, showBlocked, dayFilter])

  useEffect(() => {
    // Keep per-duration filters in sync with the global Day filter.
    // Only apply when the global filter actually changes (so loading data doesn't overwrite per-bucket overrides).
    if (prevDayFilterRef.current === dayFilter) return
    prevDayFilterRef.current = dayFilter

    setBucketDayFilters((prev) => {
      const next: Record<string, DayFilter> = { ...prev }
      for (const bucket of groupedTimeslots) {
        next[bucket.key] = dayFilter
      }
      return next
    })
  }, [dayFilter, groupedTimeslots])

  useEffect(() => {
    loadTimeslots()
  }, [])

  const loadTimeslots = async (silent = false) => {
    try {
      if (!silent) setIsLoading(true)
      if (!silent) setError('')
      // The backend endpoint is paginated (skip/limit). With mixed-duration timeslots,
      // the total count can easily exceed 100, so fetch all pages.
      const pageSize = 250
      let skip = 0
      let rows: Timeslot[] = []

      for (let i = 0; i < 200; i++) {
        const page = await timeslotAPI.list(skip, pageSize)
        const pageRows = (page as any)?.items || page || []
        rows = rows.concat(pageRows)

        if (!Array.isArray(pageRows) || pageRows.length < pageSize) break
        skip += pageSize
      }

      setTimeslots(rows)
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to load timeslots'
      setError(message)
    } finally {
      if (!silent) setIsLoading(false)
    }
  }

  const simplifyTimeslotCreateError = (msg: string): string => {
    const raw = String(msg || '')
    if (raw.startsWith('Timeslot already exists')) return 'Timeslot already exists'

    // Strip noisy enum/time suffixes sometimes returned by the backend.
    // e.g. "Timeslot already exists for DayOfWeek.MONDAY 20:00:00-21:00:00"
    return raw.replace(/\s+for\s+DayOf(?:The)?Week\.[A-Z_]+\s+\d{2}:\d{2}:\d{2}-\d{2}:\d{2}:\d{2}\s*$/i, '')
  }

  const handleAdd = () => {
    setEditingId(null)
    setFormError('')
    setShowBulkAddModal(true)
  }

  const handleEdit = (timeslot: Timeslot) => {
    setEditingId(timeslot.id)
    setFormValues({
      day_of_week: timeslot.day_of_week,
      start_time: timeslot.start_time,
      end_time: timeslot.end_time,
      is_blocked: timeslot.is_blocked,
    })
    setFormError('')
    setShowModal(true)
  }

  const handleDelete = async (id: number) => {
    try {
      setIsLoading(true)
      await timeslotAPI.delete(id)
      setTimeslots(timeslots.filter((t) => t.id !== id))
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to delete timeslot'
      setError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const handleSubmit = async (values: Record<string, any>) => {
    try {
      setIsLoading(true)
      setFormError('')
      if (editingId) {
        const updated = await timeslotAPI.update(editingId, values)
        setTimeslots(timeslots.map((t) => (t.id === editingId ? updated : t)))
      } else {
        const created = await timeslotAPI.create(values)
        setTimeslots([...timeslots, created])
      }
      setShowModal(false)
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to save timeslot'
      setFormError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const handleBulkAddSubmit = async (input: { days: Timeslot['day_of_week'][]; ranges: Array<{ start_time: string; end_time: string }>; is_blocked: boolean }) => {
    const planned = input.days.flatMap((day) =>
      input.ranges.map((r) => ({
        day_of_week: day,
        start_time: r.start_time,
        end_time: r.end_time,
        is_blocked: input.is_blocked,
      }))
    )

    setIsLoading(true)
    try {
      const results = await Promise.allSettled(planned.map((p) => timeslotAPI.create(p)))
      const created: Timeslot[] = []
      const failures: string[] = []

      for (let i = 0; i < results.length; i++) {
        const res = results[i]
        const p = planned[i]
        if (res.status === 'fulfilled') {
          created.push(res.value as any)
        } else {
          const msg = (res.reason as any)?.response?.data?.detail || (res.reason as any)?.message || 'Failed'
          failures.push(`${p.day_of_week} ${formatTimeRange12(p.start_time, p.end_time)}: ${simplifyTimeslotCreateError(msg)}`)
        }
      }

      if (created.length > 0) {
        setTimeslots((prev) => prev.concat(created))
      }

      // Keep UI consistent even on partial failures (e.g., duplicates that already exist).
      // Run silently to avoid extra spinners.
      void loadTimeslots(true)

      return { created, failures }
    } finally {
      setIsLoading(false)
    }
  }

  const openBulkEdit = async (ids: Array<number | string>) => {
    setBulkIds(ids.map((x) => Number(x)).filter((x) => Number.isFinite(x)))
    setBulkError('')
    setBulkShowModal(true)
  }

  const handleBulkDelete = async (ids: Array<number | string>) => {
    try {
      setIsLoading(true)
      setError('')
      const normalized = ids.map((x) => Number(x)).filter((x) => Number.isFinite(x))
      await Promise.all(normalized.map((id) => timeslotAPI.delete(id)))
      setTimeslots((prev) => prev.filter((t) => !normalized.includes(t.id)))
    } catch (err: any) {
      const message = err?.response?.data?.detail || 'Failed to delete all timeslots'
      setError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const handleBulkSubmit = async (updatedRows: Array<{ id: string | number } & Record<string, any>>) => {
    try {
      setIsLoading(true)
      setBulkError('')

      const updated = await Promise.all(
        updatedRows.map((r) =>
          timeslotAPI.update(Number(r.id), {
            day_of_week: r.day_of_week,
            start_time: r.start_time,
            end_time: r.end_time,
            is_blocked: Boolean(r.is_blocked),
          })
        )
      )
      const updatedById = new Map(updated.map((u: any) => [u.id, u]))
      setTimeslots((prev) => prev.map((t) => updatedById.get(t.id) ?? t))
      setBulkShowModal(false)
    } catch (err: any) {
      const message = err?.response?.data?.detail || 'Failed to edit all timeslots'
      setBulkError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const columns: Column<Timeslot>[] = [
    {
      header: 'Day',
      key: 'day_of_week',
    },
    {
      header: 'Start Time',
      key: 'start_time',
      render: (v) => formatTime12(v),
    },
    {
      header: 'End Time',
      key: 'end_time',
      render: (v) => formatTime12(v),
    },
    {
      header: 'Duration (hours)',
      key: 'duration_hours',
    },
    {
      header: 'Blocked',
      key: 'is_blocked',
      render: (value) => (value ? 'Yes' : 'No'),
    },
  ]

  const fields: FormField[] = [
    {
      name: 'day_of_week',
      label: 'Day of Week',
      type: 'select',
      options: days.map((day) => ({ value: day, label: day })),
      required: true,
    },
    {
      name: 'start_time',
      label: 'Start Time',
      type: 'time',
      placeholder: 'HH:MM AM/PM',
      required: true,
    },
    {
      name: 'end_time',
      label: 'End Time',
      type: 'time',
      placeholder: 'HH:MM AM/PM',
      required: true,
    },
    {
      name: 'is_blocked',
      label: 'Blocked',
      type: 'checkbox',
      inlineLabel: true,
    },
  ]

  return (
    <div className="space-y-6">
      {error && (
        <div className="p-4 bg-red-50 border border-red-200 text-red-700 rounded-lg">
          {error}
        </div>
      )}

      <div className="card">
        <div className="flex items-start justify-between gap-3 mb-1">
          <h2 className="text-2xl font-bold flex items-center gap-2">
            <span className="inline-flex h-10 w-10 items-center justify-center rounded-xl border border-indigo-100 bg-indigo-50 text-indigo-700">
              <Clock size={20} />
            </span>
            <span>Timeslots</span>
          </h2>
          <div className="flex items-center gap-2">
            <button onClick={handleAdd} className="btn btn-primary flex items-center gap-2">
              <Plus size={20} />
              Add New
            </button>
          </div>
        </div>

        <div className="text-sm text-gray-600">Organized by duration (hours) • {dayFilterLabel(dayFilter)}</div>
      </div>

      <div className="bg-gray-50 border border-gray-200 rounded-lg px-4 py-3 flex items-center justify-between gap-4">
        <div className="flex items-center gap-2">
          <label htmlFor="timeslotDayFilter" className="text-sm text-gray-700 select-none font-medium">
            Day
          </label>
          <select
            id="timeslotDayFilter"
            value={dayFilter}
            onChange={(e) => setDayFilter(e.target.value as DayFilter)}
            className="px-3 py-2 bg-white border border-gray-200 rounded-lg text-sm focus:ring-2 focus:ring-blue-500 focus:border-blue-500 transition-all"
          >
            <option value="ALL">All days</option>
            <optgroup label="Single day">
              {days.map((d) => (
                <option key={d} value={d}>
                  {d}
                </option>
              ))}
            </optgroup>
            <optgroup label="Day pairing">
              <option value="MW">MW (Mon/Wed)</option>
              <option value="TTH">TTH (Tue/Thu)</option>
              <option value="FSA">FSA (Fri/Sat)</option>
            </optgroup>
          </select>
        </div>

        <label className="flex items-center gap-2 text-sm text-gray-700 select-none">
          <input
            type="checkbox"
            checked={showBlocked}
            onChange={(e) => setShowBlocked(e.target.checked)}
            className="w-4 h-4 border border-gray-300 rounded focus:ring-2 focus:ring-blue-500"
          />
          Show blocked
        </label>
      </div>

      {groupedTimeslots.map((bucket) => {
        const bucketFilter = bucketDayFilters[bucket.key] ?? 'ALL'
        const bucketAllowedDays = dayFilterToDays(bucketFilter)
        const bucketRows = bucketAllowedDays ? bucket.rows.filter((t) => bucketAllowedDays.includes(t.day_of_week)) : bucket.rows

        return (
          <DataTable
            key={bucket.key}
            title={(
              <span className="text-xl font-semibold text-gray-700 flex items-center gap-2">
                <Timer size={18} className="text-indigo-700" />
                <span>{bucket.label}</span>
              </span>
            )}
            toolbarExtra={
              <select
                aria-label="Select days"
                value={bucketFilter}
                onChange={(e) =>
                  setBucketDayFilters((prev) => ({
                    ...prev,
                    [bucket.key]: e.target.value as DayFilter,
                  }))
                }
                className="px-3 py-2 bg-white border border-gray-200 rounded-lg text-sm focus:ring-2 focus:ring-blue-500 focus:border-blue-500 transition-all"
              >
                <option value="ALL">All days</option>
                <optgroup label="Single day">
                  {days.map((d) => (
                    <option key={d} value={d}>
                      {d}
                    </option>
                  ))}
                </optgroup>
                <optgroup label="Day pairing">
                  <option value="MW">MW (Mon/Wed)</option>
                  <option value="TTH">TTH (Tue/Thu)</option>
                  <option value="FSA">FSA (Fri/Sat)</option>
                </optgroup>
              </select>
            }
            data={bucketRows}
            columns={columns}
            onEdit={handleEdit}
            onDelete={handleDelete}
            rowActionsIconOnly
            onBulkEdit={openBulkEdit}
            onBulkDelete={handleBulkDelete}
            isLoading={isLoading}
          />
        )
      })}

      <FormModal
        title={editingId ? 'Edit Timeslot' : 'Add Timeslot'}
        isOpen={showModal}
        fields={fields}
        values={formValues}
        onClose={() => setShowModal(false)}
        onSubmit={handleSubmit}
        isLoading={isLoading}
        error={formError}
        onValueChange={(name, value) =>
          setFormValues({ ...formValues, [name]: value })
        }
      />

      <TimeslotBulkAddModal
        title="Add Timeslots"
        isOpen={showBulkAddModal}
        onClose={() => setShowBulkAddModal(false)}
        onSubmit={handleBulkAddSubmit}
      />

      <BulkEditModal
        title={bulkIds.length > 0 ? `Edit All Timeslots (${bulkIds.length})` : 'Edit All Timeslots'}
        isOpen={bulkShowModal}
        fields={fields}
        rows={timeslots.filter((t) => bulkIds.includes(t.id)) as any}
        onClose={() => setBulkShowModal(false)}
        onSubmit={handleBulkSubmit as any}
        isLoading={isLoading}
        error={bulkError}
        rowLabel={(r: any) => `${r.day_of_week} ${formatTimeRange12(r.start_time, r.end_time)}`}
      />
    </div>
  )
}
