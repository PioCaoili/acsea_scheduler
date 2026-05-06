import { useEffect, useMemo, useRef, useState } from 'react'
import DataTable, { Column } from '../components/DataTable'
import FormModal, { FormField } from '../components/FormModal'
import { departmentAPI, professorAPI, timeslotAPI } from '../api/endpoints'
import { Department, Professor, Timeslot } from '../api/types'
import { AlertCircle, Check, Clock, Eraser, Grid3X3, Users, X } from 'lucide-react'
import { useUIStore } from '../store'
import { getChairModeDepartmentIdsFromDepartments, getDefaultDepartmentIdForChairMode } from '../utils/chairMode'
import { formatMinutes12, formatTimeRange12 } from '../utils/timeFormat'

type BrushType = 'preferred' | 'fixed' | 'forbidden' | 'clear'
type ConstraintType = 'fixed' | 'preferred' | 'forbidden'

type ProfessorTimeslotRow = {
  id: number
  professor_id: number
  timeslot_id: number
  constraint_type: ConstraintType
  created_at: string
}

type DayFilter = 'ALL' | 'MW' | 'TTH' | 'FSA' | Timeslot['day_of_week']

const dayFilterToDays = (filter: DayFilter): Array<Timeslot['day_of_week']> | null => {
  if (!filter || filter === 'ALL') return null
  if (filter === 'MW') return ['Monday', 'Wednesday']
  if (filter === 'TTH') return ['Tuesday', 'Thursday']
  if (filter === 'FSA') return ['Friday', 'Saturday']
  return [filter]
}

const pairingCodeFromDayFilter = (filter: DayFilter): 'ALL' | 'MW' | 'TTH' | 'FSA' => {
  if (!filter || filter === 'ALL') return 'ALL'
  if (filter === 'MW' || filter === 'TTH' || filter === 'FSA') return filter
  if (filter === 'Monday' || filter === 'Wednesday') return 'MW'
  if (filter === 'Tuesday' || filter === 'Thursday') return 'TTH'
  if (filter === 'Friday' || filter === 'Saturday') return 'FSA'
  return 'ALL'
}

const pairingGroupLabel = (daysKey: string): string => {
  // daysKey format: "Monday__Wednesday"
  const [a, b] = String(daysKey || '').split('__')
  if (!a || !b) return 'Other'
  const short = (d: string) => String(d).slice(0, 3)
  return `${short(a)}/${short(b)}`
}

export default function ProfessorTimeslots() {
  const chairMode = useUIStore((s) => s.chairMode)

  const [departments, setDepartments] = useState<Department[]>([])
  const [professors, setProfessors] = useState<Professor[]>([])
  const [timeslots, setTimeslots] = useState<Timeslot[]>([])

  const allowedDepartmentIds = useMemo(
    () => getChairModeDepartmentIdsFromDepartments(chairMode, departments),
    [chairMode, departments]
  )
  const [selectedProfessorId, setSelectedProfessorId] = useState<number | ''>('')
  const selectedProfessorIdRef = useRef<number | ''>('')
  const [selectedDepartmentId, setSelectedDepartmentId] = useState<string | ''>('')
  const selectedDepartmentIdRef = useRef<string | ''>('')
  const constraintsLoadSeqRef = useRef(0)

  const [_rows, _setRows] = useState<ProfessorTimeslotRow[]>([])
  const rowsRef = useRef<ProfessorTimeslotRow[]>([])
  // Wrapper: updates both React state and ref synchronously so queued async
  // closures always see the latest rows without waiting for a render cycle.
  const setRows = (next: ProfessorTimeslotRow[] | ((prev: ProfessorTimeslotRow[]) => ProfessorTimeslotRow[])) => {
    if (typeof next === 'function') {
      const computed = next(rowsRef.current)
      rowsRef.current = computed
      _setRows(computed)
    } else {
      rowsRef.current = next
      _setRows(next)
    }
  }
  const rows = _rows
  const [isLoading, setIsLoading] = useState(false)
  const [error, setError] = useState('')

  const [showModal, setShowModal] = useState(false)
  const [editingId, setEditingId] = useState<number | null>(null)
  const [formValues, setFormValues] = useState<Record<string, any>>({})
  const [formError, setFormError] = useState('')

  const [brush, setBrush] = useState<BrushType>('preferred')

  const [constraintsDayFilter, setConstraintsDayFilter] = useState<Timeslot['day_of_week'] | 'ALL'>('ALL')
  const [constraintsTypeFilter, setConstraintsTypeFilter] = useState<ConstraintType | 'ALL'>('ALL')
  const [isSaving, setIsSaving] = useState(false)
  const [speedWarning, setSpeedWarning] = useState('')
  const isPaintingRef = useRef(false)
  const draggedCellKeysRef = useRef<Set<string>>(new Set())
  const pendingPaintRef = useRef<Record<number, ConstraintType | null>>({})
  const isSavingRef = useRef(false)
  const saveQueueRef = useRef<Promise<boolean>>(Promise.resolve(true))
  const saveCounterRef = useRef(0)
  const speedWarningTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  const normalizeList = (data: any): any[] => {
    if (!data) return []
    if (Array.isArray(data)) return data
    if (Array.isArray(data.items)) return data.items
    return []
  }

  const getApiErrorDetail = (err: any): string => {
    const raw = err?.response?.data?.detail
    return String(raw || err?.message || '').trim()
  }

  const isAlreadyExistsError = (err: any): boolean => {
    const status = Number(err?.response?.status)
    if (status !== 400 && status !== 409) return false
    const detail = getApiErrorDetail(err).toLowerCase()
    return detail.includes('already exists') || detail.includes('constraint already exists')
  }

  const isConstraintMissingError = (err: any): boolean => {
    const status = Number(err?.response?.status)
    if (status === 404) return true
    const detail = getApiErrorDetail(err).toLowerCase()
    return detail.includes('no constraint found') || detail.includes('not found')
  }

  useEffect(() => {
    void loadLookups()
  }, [])

  useEffect(() => {
    setSelectedDepartmentId((previous) => {
      if (chairMode === 'all') return previous
      if (previous && allowedDepartmentIds.includes(previous)) return previous
      const defaultDepartmentId = getDefaultDepartmentIdForChairMode(chairMode, departments)
      return defaultDepartmentId ?? ''
    })
  }, [allowedDepartmentIds, chairMode, departments])

  useEffect(() => {
    if (chairMode === 'all') return
    if (!selectedProfessorId) return
    const prof = (professors || []).find((p) => p.id === Number(selectedProfessorId))
    if (!prof) {
      setSelectedProfessorId('')
      return
    }
    if (allowedDepartmentIds.length === 0) return
    const ids = Array.isArray((prof as any).department_ids) && (prof as any).department_ids.length > 0
      ? (prof as any).department_ids.map((id: any) => String(id))
      : (prof.department_id ? [String(prof.department_id)] : [])
    if (!ids.some((id: string) => allowedDepartmentIds.includes(id))) setSelectedProfessorId('')
  }, [allowedDepartmentIds, chairMode, professors, selectedProfessorId])

  useEffect(() => {
    selectedProfessorIdRef.current = selectedProfessorId
  }, [selectedProfessorId])

  useEffect(() => {
    selectedDepartmentIdRef.current = selectedDepartmentId
  }, [selectedDepartmentId])

  useEffect(() => {
    if (!selectedProfessorId) {
      void loadAllConstraints(selectedDepartmentId ? String(selectedDepartmentId) : undefined)
      return
    }
    void loadProfessorConstraints(Number(selectedProfessorId))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedProfessorId])

  useEffect(() => {
    // Keep the summary table in sync when filtering by department and no professor is selected.
    if (selectedProfessorId) return
    void loadAllConstraints(selectedDepartmentId ? String(selectedDepartmentId) : undefined)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedDepartmentId])

  useEffect(() => {
    return () => {
      if (speedWarningTimerRef.current) {
        clearTimeout(speedWarningTimerRef.current)
      }
    }
  }, [])

  const loadLookups = async () => {
    try {
      setIsLoading(true)
      setError('')

      const [deps, profs, tss] = await Promise.all([
        departmentAPI.list(0, 5000),
        professorAPI.list(0, 5000),
        timeslotAPI.list(0, 5000),
      ])

      setDepartments(normalizeList(deps) as Department[])
      setProfessors(normalizeList(profs) as Professor[])
      setTimeslots(normalizeList(tss) as Timeslot[])
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to load professors/timeslots'
      setError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const timeslotsById = useMemo(() => {
    return Object.fromEntries((timeslots || []).map((t) => [t.id, t])) as Record<number, Timeslot>
  }, [timeslots])

  const rowByTimeslotId = useMemo(() => {
    const map = new Map<number, ProfessorTimeslotRow>()
    for (const r of rows || []) {
      map.set(Number(r.timeslot_id), r)
    }
    return map
  }, [rows])

  const constraintRowKey = (row: Pick<ProfessorTimeslotRow, 'professor_id' | 'timeslot_id'>) => {
    return `${Number(row.professor_id)}::${Number(row.timeslot_id)}`
  }

  const mergeConstraintRows = (current: ProfessorTimeslotRow[], incoming: ProfessorTimeslotRow[]) => {
    const next = new Map<string, ProfessorTimeslotRow>()
    for (const row of current) {
      next.set(constraintRowKey(row), row)
    }
    for (const row of incoming) {
      next.set(constraintRowKey(row), row)
    }
    return Array.from(next.values())
  }

  const durationSortKey = (hours: number | null | undefined): number => {
    if (hours === null || hours === undefined || !Number.isFinite(hours)) return 10_000
    const preferred = [1.5, 3, 2, 1]
    const idx = preferred.findIndex((x) => Math.abs(x - Number(hours)) <= 0.01)
    if (idx >= 0) return idx
    return 100 + Number(hours)
  }

  const days = useMemo(() => ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'] as const, [])

  const CALENDAR_START_MIN = 7 * 60 + 30
  const CALENDAR_END_MIN = 21 * 60
  const CALENDAR_STEP_MIN = 30

  const dayFilterOptions: Array<{ value: DayFilter; label: string }> = useMemo(
    () => [
      { value: 'ALL', label: 'All days' },
      { value: 'Monday', label: 'Monday' },
      { value: 'Tuesday', label: 'Tuesday' },
      { value: 'Wednesday', label: 'Wednesday' },
      { value: 'Thursday', label: 'Thursday' },
      { value: 'Friday', label: 'Friday' },
      { value: 'Saturday', label: 'Saturday' },
      { value: 'MW', label: 'MW (Mon/Wed)' },
      { value: 'TTH', label: 'TTH (Tue/Thu)' },
      { value: 'FSA', label: 'FSA (Fri/Sat)' },
    ],
    []
  )

  function parseStartMinutes(t: string): number {
    const raw = String(t || '').trim()
    // Accept HH:MM or HH:MM:SS
    const [hhRaw, mmRaw] = raw.split(':')
    const hh = Number(hhRaw)
    const mm = Number(mmRaw)
    if (!Number.isFinite(hh) || !Number.isFinite(mm)) return 0
    return hh * 60 + mm
  }

  const alwaysBlockedWindowsByDay = useMemo(() => {
    // All ranges are [start, end) in minutes.
    return {
      Monday: [[16 * 60 + 30, 18 * 60]],
      Wednesday: [[16 * 60 + 30, 18 * 60]],
      Friday: [[15 * 60, 18 * 60]],
    } as const
  }, [])

  const overlaps = (aStart: number, aEnd: number, bStart: number, bEnd: number): boolean => {
    return aStart < bEnd && aEnd > bStart
  }

  const calendarTimeRows = useMemo(() => {
    const rows: Array<{ startMin: number; label: string }> = []
    for (let m = CALENDAR_START_MIN; m < CALENDAR_END_MIN; m += CALENDAR_STEP_MIN) {
      rows.push({ startMin: m, label: formatMinutes12(m) })
    }
    return rows
  }, [CALENDAR_START_MIN, CALENDAR_END_MIN, CALENDAR_STEP_MIN])

  const blockedRangesByDay = useMemo(() => {
    const map = new Map<Timeslot['day_of_week'], Array<[number, number]>>()
    const add = (day: Timeslot['day_of_week'], startMin: number, endMin: number) => {
      if (!map.has(day)) map.set(day, [])
      map.get(day)!.push([startMin, endMin])
    }

    for (const ts of timeslots || []) {
      if (!ts.is_blocked) continue
      add(ts.day_of_week, parseStartMinutes(ts.start_time), parseStartMinutes(ts.end_time))
    }

    for (const [day, windows] of Object.entries(alwaysBlockedWindowsByDay as any)) {
      for (const [s, e] of windows as Array<[number, number]>) add(day as any, s, e)
    }

    return map
  }, [timeslots, alwaysBlockedWindowsByDay])

  const isBlockedSegment = (day: Timeslot['day_of_week'], startMin: number, endMin: number): boolean => {
    const ranges = blockedRangesByDay.get(day) || []
    return ranges.some(([s, e]) => overlaps(startMin, endMin, s, e))
  }

  const durationOptions = useMemo(() => {
    const mins = new Set<number>()
    for (const ts of timeslots || []) {
      if (ts.is_blocked) continue
      const startMin = parseStartMinutes(ts.start_time)
      const endMin = parseStartMinutes(ts.end_time)
      const dur = endMin - startMin
      if (!Number.isFinite(dur) || dur <= 0) continue
      if (dur % CALENDAR_STEP_MIN !== 0) continue
      mins.add(dur)
    }
    const sorted = Array.from(mins.values()).sort((a, b) => a - b)
    return sorted.map((m) => {
      const hours = m / 60
      const label = Number.isInteger(hours) ? `${hours}h` : `${hours.toFixed(1)}h`
      return { value: m, label }
    })
  }, [timeslots, CALENDAR_STEP_MIN])

  // 0 => All durations
  const [selectedDurationMin, setSelectedDurationMin] = useState<number>(0)

  useEffect(() => {
    if (!durationOptions || durationOptions.length === 0) return
    if (selectedDurationMin === 0) return
    const values = new Set(durationOptions.map((o) => o.value))
    if (values.has(selectedDurationMin)) return
    setSelectedDurationMin(0)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [durationOptions])

  const startTimeslotByDayStart = useMemo(() => {
    const map = new Map<string, Timeslot>()
    if (selectedDurationMin === 0) return map
    for (const ts of timeslots || []) {
      const day = ts.day_of_week
      if (!(days as readonly string[]).includes(day)) continue
      if (ts.is_blocked) continue

      const startMin = parseStartMinutes(ts.start_time)
      const endMin = parseStartMinutes(ts.end_time)
      const dur = endMin - startMin
      if (dur !== selectedDurationMin) continue
      if (startMin < CALENDAR_START_MIN) continue
      if (endMin > CALENDAR_END_MIN) continue

      map.set(`${day}__${startMin}`, ts)
    }
    return map
  }, [timeslots, days, selectedDurationMin, CALENDAR_START_MIN, CALENDAR_END_MIN])

  const validTimeslotIdsByDayStartAllDurations = useMemo(() => {
    const map = new Map<string, number[]>()

    for (const ts of timeslots || []) {
      const day = ts.day_of_week
      if (!(days as readonly string[]).includes(day)) continue
      if (ts.is_blocked) continue

      const startMin = parseStartMinutes(ts.start_time)
      const endMin = parseStartMinutes(ts.end_time)
      if (startMin < CALENDAR_START_MIN) continue
      if (endMin > CALENDAR_END_MIN) continue
      if (endMin <= startMin) continue

      // Exclude timeslots whose duration overlaps any blocked window.
      if (overlapsBlockedWindow(day, startMin, endMin)) continue

      const key = `${day}__${startMin}`
      if (!map.has(key)) map.set(key, [])
      map.get(key)!.push(Number(ts.id))
    }

    return map
  }, [timeslots, days, CALENDAR_START_MIN, CALENDAR_END_MIN, overlapsBlockedWindow])

  const mergedConstraintByDayStartAllDurations = useMemo(() => {
    // Aggregation rules for All view:
    // - If all durations match (including all-null), show that value.
    // - If there is exactly one non-null type present (others may be null), show that type (marked mixed).
    // - If there are conflicting non-null types, keep value as null but surface *all* present types.
    const merged = new Map<
      string,
      {
        value: ConstraintType | null
        isMixed: boolean
        present: ConstraintType[]
      }
    >()

    const presentOrder: ConstraintType[] = ['preferred', 'fixed', 'forbidden']

    for (const [key, ids] of validTimeslotIdsByDayStartAllDurations.entries()) {
      const values = ids.map((id) => rowByTimeslotId.get(id)?.constraint_type ?? null)
      const first = values[0] ?? null
      const allSame = values.every((v) => v === first)

      const nonNull = values.filter((v): v is ConstraintType => v !== null)
      const distinct = new Set<ConstraintType>(nonNull)
      const present = presentOrder.filter((t) => distinct.has(t))

      if (allSame) {
        merged.set(key, { value: first, isMixed: false, present })
        continue
      }

      if (distinct.size === 1) {
        merged.set(key, { value: nonNull[0], isMixed: true, present })
      } else {
        merged.set(key, { value: null, isMixed: true, present })
      }
    }
    return merged
  }, [validTimeslotIdsByDayStartAllDurations, rowByTimeslotId])

  function overlapsBlockedWindow(day: Timeslot['day_of_week'], startMin: number, endMin: number): boolean {
    for (let m = startMin; m < endMin; m += CALENDAR_STEP_MIN) {
      if (isBlockedSegment(day, m, m + CALENDAR_STEP_MIN)) return true
    }
    return false
  }

  const paintClassFor = (t: ConstraintType | null): string => {
    // Block “chips” inside each 30-min cell.
    if (t === 'forbidden') return 'bg-red-100 border-red-300 text-red-800'
    if (t === 'fixed') return 'bg-blue-100 border-blue-300 text-blue-800'
    if (t === 'preferred') return 'bg-green-100 border-green-300 text-green-800'
    return 'bg-white border-gray-300 text-gray-400'
  }

  const buildDesiredForCell = (day: Timeslot['day_of_week'], startMin: number): Record<number, ConstraintType | null> => {
    const desiredByTimeslotId: Record<number, ConstraintType | null> = {}
    const resolveDesired = (timeslotId: number): ConstraintType | null => {
      const desired = nextTypeFromBrush(brush)
      if (desired === null) return null
      const existing = rowByTimeslotId.get(Number(timeslotId))
      // Toggle behavior: if cell already has this type, clear it; otherwise set it.
      if (existing?.constraint_type === desired) {
        return null
      }
      return desired
    }

    if (selectedDurationMin === 0) {
      // “All” is the master synchronized view: apply to all non-blocked
      // timeslots that share the same day + start time (across all durations).
      for (const ts of timeslots || []) {
        if (ts.day_of_week !== day) continue
        if (ts.is_blocked) continue

        const tsStart = parseStartMinutes(ts.start_time)
        if (tsStart !== startMin) continue

        const tsEnd = parseStartMinutes(ts.end_time)
        if (tsStart < CALENDAR_START_MIN) continue
        if (tsEnd > CALENDAR_END_MIN) continue

        if (overlapsBlockedWindow(day, tsStart, tsEnd)) continue
        desiredByTimeslotId[Number(ts.id)] = resolveDesired(Number(ts.id))
      }
    } else {
      // Duration-specific views are independent: only update the selected duration.
      const key = `${day}__${startMin}`
      const ts = startTimeslotByDayStart.get(key)
      if (!ts) return desiredByTimeslotId

      const tsStart = parseStartMinutes(ts.start_time)
      const tsEnd = parseStartMinutes(ts.end_time)
      if (tsStart < CALENDAR_START_MIN) return desiredByTimeslotId
      if (tsEnd > CALENDAR_END_MIN) return desiredByTimeslotId
      if (overlapsBlockedWindow(day, tsStart, tsEnd)) return desiredByTimeslotId

      desiredByTimeslotId[Number(ts.id)] = resolveDesired(Number(ts.id))
    }

    return desiredByTimeslotId
  }

  const beginPaint = (day: Timeslot['day_of_week'], startMin: number) => {
    if (!selectedProfessorId) return
    if (isSavingRef.current) {
      showSpeedWarning()
      return
    }
    isPaintingRef.current = true
    draggedCellKeysRef.current = new Set()
    pendingPaintRef.current = {}
    updatePaintSelection(day, startMin)
  }

  const updatePaintSelection = (day: Timeslot['day_of_week'], startMin: number) => {
    if (!isPaintingRef.current || !selectedProfessorId) return
    const key = `${day}__${startMin}`
    if (draggedCellKeysRef.current.has(key)) return
    draggedCellKeysRef.current.add(key)

    const desired = buildDesiredForCell(day, startMin)
    pendingPaintRef.current = { ...pendingPaintRef.current, ...desired }
  }

  const endPaint = async () => {
    if (!isPaintingRef.current) return
    isPaintingRef.current = false
    const desired = pendingPaintRef.current
    pendingPaintRef.current = {}
    draggedCellKeysRef.current = new Set()
    if (Object.keys(desired).length === 0) return
    await commitChanges(desired)
  }

  const brushLabel = (b: BrushType): string => {
    if (b === 'clear') return 'Clear'
    if (b === 'fixed') return 'Required'
    if (b === 'forbidden') return 'Unavailable'
    return 'Preferred'
  }

  const brushButtonClass = (b: BrushType): string => {
    const base =
      'px-3 py-1.5 rounded-lg border text-sm font-semibold transition-colors transition-opacity disabled:opacity-50 disabled:cursor-not-allowed'
    const isActive = brush === b
    const opacity = isActive ? ' opacity-100' : ' opacity-60 hover:opacity-100'

    // Keep fills light/pastel but still solid.
    if (b === 'preferred') {
      return (
        base +
        opacity +
        (isActive
          ? ' bg-green-300 border-green-400 text-green-900 hover:bg-green-400'
          : ' bg-green-200 border-green-300 text-green-900 hover:bg-green-300')
      )
    }
    if (b === 'fixed') {
      return (
        base +
        opacity +
        (isActive
          ? ' bg-blue-300 border-blue-400 text-blue-900 hover:bg-blue-400'
          : ' bg-blue-200 border-blue-300 text-blue-900 hover:bg-blue-300')
      )
    }
    if (b === 'clear') {
      return (
        base +
        opacity +
        (isActive
          ? ' bg-gray-300 border-gray-400 text-gray-900 hover:bg-gray-400'
          : ' bg-gray-100 border-gray-300 text-gray-800 hover:bg-gray-200')
      )
    }
    // forbidden (last remaining case)
    return (
      base +
      opacity +
      (isActive
        ? ' bg-red-300 border-red-400 text-red-900 hover:bg-red-400'
        : ' bg-red-200 border-red-300 text-red-900 hover:bg-red-300')
    )
  }

  const commonActionButtonClass = (variant: 'neutral' | 'danger'): string => {
    const base =
      'px-2.5 py-1.5 rounded-md border text-xs font-semibold transition-colors disabled:opacity-50 disabled:cursor-not-allowed'
    if (variant === 'danger') {
      return base + ' bg-red-50 text-red-700 border-red-200 hover:bg-red-100'
    }
    return base + ' bg-white text-gray-700 border-gray-300 hover:bg-gray-50'
  }

  const showSpeedWarning = () => {
    setSpeedWarning('Changes are still saving. Please wait a moment before clicking again.')
    if (speedWarningTimerRef.current) {
      clearTimeout(speedWarningTimerRef.current)
    }
    speedWarningTimerRef.current = setTimeout(() => {
      setSpeedWarning('')
      speedWarningTimerRef.current = null
    }, 2500)
  }

  const nextTypeFromBrush = (b: BrushType): ConstraintType | null => {
    if (b === 'clear') return null
    return b
  }

  const commitChanges = (
    desiredByTimeslotId: Record<number, ConstraintType | null>,
  ): Promise<boolean> => {
    const promise = saveQueueRef.current.then(() =>
      _doCommit(desiredByTimeslotId),
    )
    saveQueueRef.current = promise.catch(() => false)
    return promise
  }

  const _doCommit = async (
    desiredByTimeslotId: Record<number, ConstraintType | null>,
  ): Promise<boolean> => {
    if (!selectedProfessorId) return false
    const professorId = Number(selectedProfessorId)
    const entries = Object.entries(desiredByTimeslotId)
      .map(([k, v]) => [Number(k), v] as const)
      .filter(([k]) => Number.isFinite(k))

    if (entries.length === 0) return true

    // Track this save so we can skip stale server responses.
    const mySave = ++saveCounterRef.current

    try {
      setError('')
      isSavingRef.current = true
      setIsSaving(true)
      setSpeedWarning('')

      // Optimistic UI update — always read from rowsRef for latest state.
      const nextByTimeslotId = new Map<number, ProfessorTimeslotRow>()
      for (const r of rowsRef.current) {
        nextByTimeslotId.set(Number(r.timeslot_id), r)
      }

      for (const [timeslotId, desiredType] of entries) {
        const existing = nextByTimeslotId.get(timeslotId)
        if (desiredType === null) {
          if (existing) nextByTimeslotId.delete(timeslotId)
          continue
        }
        if (existing) {
          nextByTimeslotId.set(timeslotId, { ...existing, constraint_type: desiredType })
        } else {
          nextByTimeslotId.set(timeslotId, {
            id: -timeslotId,
            professor_id: professorId,
            timeslot_id: timeslotId,
            constraint_type: desiredType,
            created_at: '',
          })
        }
      }
      const optimistic = Array.from(nextByTimeslotId.values())
      setRows(optimistic)

      // Single bulk request.
      const items = entries.map(([timeslotId, desiredType]) => ({
        timeslot_id: timeslotId,
        constraint_type: desiredType,
      }))
      const freshRows = await professorAPI.bulkSyncTimeslotConstraints(professorId, items)

      // Only apply server state if this is still the latest save and same professor.
      if (saveCounterRef.current === mySave && Number(selectedProfessorIdRef.current) === professorId) {
        setRows(freshRows as ProfessorTimeslotRow[])
      }

      return true
    } catch (err: any) {
      const message = err?.response?.data?.detail || 'Failed to save timeslot preferences'
      setError(message)
      try {
        await loadProfessorConstraints(professorId)
      } catch {
        // Keep the original error.
      }
      return false
    } finally {
      isSavingRef.current = false
      setIsSaving(false)
    }
  }

  const collectDayTimeslotIds = (day: Timeslot['day_of_week']): number[] => {
    const overlapsBlockedWindowForDay = (startMin: number, endMin: number) => {
      for (let m = startMin; m < endMin; m += CALENDAR_STEP_MIN) {
        if (isBlockedSegment(day, m, m + CALENDAR_STEP_MIN)) return true
      }
      return false
    }

    const targetTimeslotIds: number[] = []
    for (const ts of timeslots || []) {
      if (ts.day_of_week !== day) continue
      if (ts.is_blocked) continue

      const startMin = parseStartMinutes(ts.start_time)
      const endMin = parseStartMinutes(ts.end_time)
      if (startMin < CALENDAR_START_MIN) continue
      if (endMin > CALENDAR_END_MIN) continue
      if (overlapsBlockedWindowForDay(startMin, endMin)) continue

      targetTimeslotIds.push(Number(ts.id))
    }

    return targetTimeslotIds
  }

  const applyQuickAction = async (
    action:
      | 'clear_all'
      | 'forbid_friday'
      | 'clear_friday'
      | 'forbid_saturday'
      | 'clear_saturday',
  ) => {
    if (!selectedProfessorId) {
      setError('Select a professor first')
      return
    }
    if (isSavingRef.current) {
      showSpeedWarning()
      return
    }

    if (action === 'clear_all') {
      const desired: Record<number, ConstraintType | null> = {}
      for (const r of rowsRef.current || []) desired[Number(r.timeslot_id)] = null
      await commitChanges(desired)
      return
    }

    const day: Timeslot['day_of_week'] =
      action === 'forbid_friday' || action === 'clear_friday'
        ? 'Friday'
        : 'Saturday'
    const desiredType: ConstraintType | null =
      action === 'forbid_friday' || action === 'forbid_saturday'
        ? 'forbidden'
        : null
    const targetTimeslotIds = collectDayTimeslotIds(day)

    if (targetTimeslotIds.length === 0) return

    const desired: Record<number, ConstraintType | null> = {}
    for (const id of targetTimeslotIds) {
      desired[id] = desiredType
    }

    await commitChanges(desired)
  }

  const pairedTimeslotOptions = useMemo(() => {
    type PairSpec = { a: Timeslot['day_of_week']; b: Timeslot['day_of_week'] }
    const pairSpecs: PairSpec[] = [
      { a: 'Monday', b: 'Wednesday' },
      { a: 'Tuesday', b: 'Thursday' },
      { a: 'Friday', b: 'Saturday' },
    ]

    const byTime = new Map<string, Map<Timeslot['day_of_week'], Timeslot>>()
    for (const ts of timeslots || []) {
      const timeKey = `${ts.start_time}__${ts.end_time}`
      if (!byTime.has(timeKey)) byTime.set(timeKey, new Map())
      byTime.get(timeKey)!.set(ts.day_of_week, ts)
    }

    const options: Array<{
      value: string
      label: string
      timeslotIds: [number, number]
      durationHours: number | null
      daysKey: string
      group: string
    }> = []
    for (const [timeKey, byDay] of byTime.entries()) {
      for (const spec of pairSpecs) {
        const a = byDay.get(spec.a)
        const b = byDay.get(spec.b)
        if (!a || !b) continue
        const durA = Number((a as any).duration_hours)
        const value = `${spec.a}__${spec.b}__${timeKey}`
        const daysKey = `${spec.a}__${spec.b}`
        const group = pairingGroupLabel(daysKey)
        const timeLabel = formatTimeRange12(a.start_time, a.end_time, '-')
        options.push({
          value,
          label: `${spec.a}/${spec.b} ${timeLabel}`,
          timeslotIds: [a.id, b.id],
          durationHours: Number.isFinite(durA) ? durA : null,
          daysKey,
          group,
        })
      }
    }

    options.sort((x, y) => {
      const kx = durationSortKey(x.durationHours)
      const ky = durationSortKey(y.durationHours)
      if (kx !== ky) return kx - ky
      return x.label.localeCompare(y.label)
    })

    return options.map((o) => {
      const durLabel = o.durationHours !== null ? `${o.durationHours}h ` : ''
      return {
        value: o.value,
        label: `${durLabel}${o.label}`,
        timeslotIds: o.timeslotIds,
        durationHours: o.durationHours,
        daysKey: o.daysKey,
        group: o.group,
      }
    })
  }, [timeslots])

  const pairedDurationOptions = useMemo(() => {
    return pairedTimeslotOptions.filter((o) => o.durationHours !== null && Number(o.durationHours) > 0)
  }, [pairedTimeslotOptions])

  const filteredPairedDurationOptions = useMemo(() => {
    const filter = (String(formValues.day_filter || 'ALL') as DayFilter) || 'ALL'
    const pairingFilter = pairingCodeFromDayFilter(filter)
    if (pairingFilter === 'ALL') return pairedDurationOptions

    return pairedDurationOptions.filter((o: any) => {
      const daysKey = String((o as any).daysKey || '')
      if (pairingFilter === 'MW') return daysKey === 'Monday__Wednesday'
      if (pairingFilter === 'TTH') return daysKey === 'Tuesday__Thursday'
      if (pairingFilter === 'FSA') return daysKey === 'Friday__Saturday'
      return true
    })
  }, [pairedDurationOptions, formValues.day_filter])

  const pairedTimeslotIdsByKey = useMemo(() => {
    return new Map(pairedDurationOptions.map((o) => [o.value, o.timeslotIds] as const))
  }, [pairedDurationOptions])

  const professorOptions = useMemo(() => {
    const seen = new Set<string>()
    const list = [...(professors || [])]
      .filter((p) => {
        if (selectedDepartmentId) {
          const ids = Array.isArray((p as any).department_ids) && (p as any).department_ids.length > 0
            ? (p as any).department_ids.map((id: any) => String(id))
            : (p.department_id ? [String(p.department_id)] : [])
          return ids.includes(String(selectedDepartmentId))
        }
        if (allowedDepartmentIds.length === 0) return true
        const ids = Array.isArray((p as any).department_ids) && (p as any).department_ids.length > 0
          ? (p as any).department_ids.map((id: any) => String(id))
          : (p.department_id ? [String(p.department_id)] : [])
        return ids.some((id: string) => allowedDepartmentIds.includes(id))
      })
      .filter((p) => {
        const name = (p.professor_name || '').trim()
        if (!name) return false
        const key = name.toLowerCase()
        if (seen.has(key)) return false
        seen.add(key)
        return true
      })
    list.sort((a, b) => a.professor_name.localeCompare(b.professor_name))
    return list
  }, [allowedDepartmentIds, professors, selectedDepartmentId])

  const departmentsSorted = useMemo(() => {
    const list = [...(departments || [])]
      .filter((d) => allowedDepartmentIds.length === 0 || allowedDepartmentIds.includes(String(d.id)))
    list.sort((a, b) => a.department_code.localeCompare(b.department_code))
    return list
  }, [allowedDepartmentIds, departments])

  const timeslotOptions = useMemo(() => {
    const list = [...(timeslots || [])]
    list.sort((a, b) => {
      const da = Number((a as any).duration_hours)
      const db = Number((b as any).duration_hours)
      const ka = durationSortKey(Number.isFinite(da) ? da : null)
      const kb = durationSortKey(Number.isFinite(db) ? db : null)
      if (ka !== kb) return ka - kb
      const la = `${a.day_of_week} ${a.start_time}-${a.end_time}`
      const lb = `${b.day_of_week} ${b.start_time}-${b.end_time}`
      return la.localeCompare(lb)
    })

    return list.map((t) => {
      const dur = Number((t as any).duration_hours)
      const durLabel = Number.isFinite(dur) ? `${dur}h ` : ''
      return {
        value: t.id,
        label: `${durLabel}${t.day_of_week} ${formatTimeRange12(t.start_time, t.end_time, '-')}`,
        group: String(t.day_of_week || '').trim() || 'Other',
      }
    })
  }, [timeslots])

  const filteredTimeslotOptions = useMemo(() => {
    const filter = (String(formValues.day_filter || 'ALL') as DayFilter) || 'ALL'
    const allowedDays = dayFilterToDays(filter)
    if (!allowedDays) return timeslotOptions

    const allowed = new Set(allowedDays)
    return timeslotOptions.filter((o) => {
      const ts = timeslotsById[Number(o.value)]
      if (!ts) return false
      return allowed.has(ts.day_of_week)
    })
  }, [timeslotOptions, formValues.day_filter, timeslotsById])

  const loadProfessorConstraints = async (professorId: number) => {
    const loadSeq = ++constraintsLoadSeqRef.current
    try {
      setIsLoading(true)
      setError('')
      const data = await professorAPI.getTimeslotConstraints(professorId)
      if (loadSeq !== constraintsLoadSeqRef.current) return
      if (Number(selectedProfessorIdRef.current) !== professorId) return
      setRows(normalizeList(data) as ProfessorTimeslotRow[])
    } catch (err: any) {
      if (loadSeq !== constraintsLoadSeqRef.current) return
      const message = err.response?.data?.detail || 'Failed to load professor timeslot constraints'
      setError(message)
    } finally {
      if (loadSeq === constraintsLoadSeqRef.current) {
        setIsLoading(false)
      }
    }
  }

  const loadAllConstraints = async (departmentId?: string) => {
    const normalizedDepartmentId = String(departmentId || '')
    const loadSeq = ++constraintsLoadSeqRef.current
    try {
      setIsLoading(true)
      setError('')
      const scopedIds = allowedDepartmentIds
      const idsToFetch = departmentId
        ? [departmentId]
        : (scopedIds.length > 0 ? scopedIds : [undefined])

      const results = await Promise.all(idsToFetch.map((id) => professorAPI.listTimeslotConstraints(id)))
      const merged = results.flatMap((res) => normalizeList(res) as ProfessorTimeslotRow[])
      const byId = new Map<number, ProfessorTimeslotRow>()
      for (const r of merged) {
        if (!r || !Number.isFinite(Number(r.id))) continue
        byId.set(Number(r.id), r)
      }
      if (loadSeq !== constraintsLoadSeqRef.current) return
      if (selectedProfessorIdRef.current) return
      if (String(selectedDepartmentIdRef.current || '') !== normalizedDepartmentId) return
      setRows(Array.from(byId.values()))
    } catch (err: any) {
      if (loadSeq !== constraintsLoadSeqRef.current) return
      const message = err.response?.data?.detail || 'Failed to load professor timeslot constraints'
      setError(message)
      if (!selectedProfessorIdRef.current && String(selectedDepartmentIdRef.current || '') === normalizedDepartmentId) {
        setRows([])
      }
    } finally {
      if (loadSeq === constraintsLoadSeqRef.current) {
        setIsLoading(false)
      }
    }
  }

  const handleAdd = () => {
    if (!selectedProfessorId) {
      setError('Select a professor first')
      return
    }
    setEditingId(null)
    setFormValues({
      entry_mode: 'single',
      day_filter: 'ALL',
      timeslot_id: '',
      paired_timeslot_key: '',
      constraint_type: 'preferred',
    })
    setFormError('')
    setShowModal(true)
  }

  const handleDelete = async (id: number) => {
    const row = rowsRef.current.find((r) => r.id === id)
    if (!row) return

    const professorId = selectedProfessorId ? Number(selectedProfessorId) : Number(row.professor_id)
    if (!Number.isFinite(professorId)) return

    try {
      setIsLoading(true)
      setError('')
      try {
        await professorAPI.removeTimeslotConstraint(professorId, row.timeslot_id)
      } catch (err: any) {
        if (!isConstraintMissingError(err)) throw err
      }
      setRows((prev) => prev.filter((r) => r.id !== id))
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to delete constraint'
      setError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const handleBulkDelete = async (ids: Array<number | string>) => {
    try {
      setIsLoading(true)
      setError('')

      const normalized = ids.map((x) => Number(x)).filter((x) => Number.isFinite(x))
      const targets = rowsRef.current.filter((r) => normalized.includes(r.id))
      const itemsByProfessorId = new Map<number, Array<{ timeslot_id: number; constraint_type: null }>>()

      for (const row of targets) {
        const professorId = selectedProfessorId ? Number(selectedProfessorId) : Number(row.professor_id)
        if (!Number.isFinite(professorId) || professorId <= 0) continue

        if (!itemsByProfessorId.has(professorId)) itemsByProfessorId.set(professorId, [])
        itemsByProfessorId.get(professorId)!.push({
          timeslot_id: Number(row.timeslot_id),
          constraint_type: null,
        })
      }

      await Promise.all(
        Array.from(itemsByProfessorId.entries()).map(async ([professorId, items]) => {
          try {
            await professorAPI.bulkSyncTimeslotConstraints(professorId, items)
          } catch (err: any) {
            if (!isConstraintMissingError(err)) throw err
          }
        })
      )

      setRows((prev) => prev.filter((r) => !normalized.includes(r.id)))
    } catch (err: any) {
      const message = err?.response?.data?.detail || 'Failed to delete all constraints'
      setError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const handleSubmit = async (values: Record<string, any>) => {
    if (isSavingRef.current) {
      showSpeedWarning()
      return
    }
    try {
      setIsLoading(true)
      setFormError('')

      const mode = String(values.entry_mode || 'single')

      if (editingId) {
        const existing = rowsRef.current.find((r) => r.id === editingId)
        if (!existing) throw new Error('Selected row not found')
        const professorId = selectedProfessorId
          ? Number(selectedProfessorId)
          : Number(existing.professor_id)
        if (!Number.isFinite(professorId) || professorId <= 0) {
          throw new Error('Select a professor first')
        }

        const payload = {
          timeslot_id: Number(values.timeslot_id),
          constraint_type: values.constraint_type,
        }

        // Backend identity is (professor_id, timeslot_id). If timeslot changes, recreate.
        if (Number(values.timeslot_id) !== existing.timeslot_id) {
          try {
            await professorAPI.removeTimeslotConstraint(professorId, existing.timeslot_id)
          } catch (err: any) {
            if (!isConstraintMissingError(err)) throw err
          }
          let createdRaw: any
          try {
            createdRaw = await professorAPI.addTimeslotConstraint(professorId, payload)
          } catch (err: any) {
            if (isAlreadyExistsError(err)) {
              createdRaw = await professorAPI.updateTimeslotConstraint(professorId, Number(values.timeslot_id), {
                constraint_type: values.constraint_type,
              })
            } else {
              throw err
            }
          }
          const created: ProfessorTimeslotRow = {
            id: createdRaw.professor_timeslot_id,
            professor_id: createdRaw.professor_id,
            timeslot_id: createdRaw.timeslot_id,
            constraint_type: createdRaw.constraint_type,
            created_at: createdRaw.created_at,
          }
          setRows((prev) => {
            const remaining = prev.filter((r) => r.id !== editingId)
            return mergeConstraintRows(remaining, [created])
          })
        } else {
          const updatedRaw = await professorAPI.updateTimeslotConstraint(
            professorId,
            existing.timeslot_id,
            { constraint_type: values.constraint_type }
          )
          const updated: ProfessorTimeslotRow = {
            id: updatedRaw.professor_timeslot_id,
            professor_id: updatedRaw.professor_id,
            timeslot_id: updatedRaw.timeslot_id,
            constraint_type: updatedRaw.constraint_type,
            created_at: updatedRaw.created_at,
          }
          setRows((prev) => prev.map((r) => (r.id === editingId ? updated : r)))
        }
      } else {
        if (!selectedProfessorId) throw new Error('Select a professor first')
        if (mode === 'paired') {
          const key = String(values.paired_timeslot_key || '')
          const pair = pairedTimeslotIdsByKey.get(key)
          if (!pair) {
            throw new Error('Select a paired-days timeslot')
          }

          const createdRaw = await Promise.all(
            pair.map((timeslotId) =>
              professorAPI
                .addTimeslotConstraint(Number(selectedProfessorId), {
                  timeslot_id: timeslotId,
                  constraint_type: values.constraint_type,
                })
                .catch(async (err: any) => {
                  if (isAlreadyExistsError(err)) {
                    return await professorAPI.updateTimeslotConstraint(Number(selectedProfessorId), Number(timeslotId), {
                      constraint_type: values.constraint_type,
                    })
                  }
                  throw err
                })
            )
          )

          const created: ProfessorTimeslotRow[] = createdRaw.map((r: any) => ({
            id: r.professor_timeslot_id,
            professor_id: r.professor_id,
            timeslot_id: r.timeslot_id,
            constraint_type: r.constraint_type,
            created_at: r.created_at,
          }))

          setRows((prev) => mergeConstraintRows(prev, created))
        } else {
          const payload = {
            timeslot_id: Number(values.timeslot_id),
            constraint_type: values.constraint_type,
          }
          let createdRaw: any
          try {
            createdRaw = await professorAPI.addTimeslotConstraint(Number(selectedProfessorId), payload)
          } catch (err: any) {
            if (isAlreadyExistsError(err)) {
              createdRaw = await professorAPI.updateTimeslotConstraint(Number(selectedProfessorId), Number(values.timeslot_id), {
                constraint_type: values.constraint_type,
              })
            } else {
              throw err
            }
          }
          const created: ProfessorTimeslotRow = {
            id: createdRaw.professor_timeslot_id,
            professor_id: createdRaw.professor_id,
            timeslot_id: createdRaw.timeslot_id,
            constraint_type: createdRaw.constraint_type,
            created_at: createdRaw.created_at,
          }
          setRows((prev) => mergeConstraintRows(prev, [created]))
        }
      }

      setShowModal(false)
    } catch (err: any) {
      const message = err.response?.data?.detail || err?.message || 'Failed to save constraint'
      setFormError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const profNameById = useMemo(() => {
    const map = new Map<number, string>()
    for (const p of professors || []) {
      map.set(Number(p.id), String(p.professor_name || '').trim() || `#${String(p.id)}`)
    }
    return map
  }, [professors])

  const columns: Column<ProfessorTimeslotRow>[] = [
    {
      header: 'Professor',
      key: 'professor_id',
      width: '260px',
      render: (v) => profNameById.get(Number(v)) ?? `#${String(v)}`,
    },
    {
      header: 'Timeslot',
      key: 'timeslot_id',
      render: (v) => {
        const ts = timeslotsById[Number(v)]
        return ts ? `${ts.day_of_week} ${formatTimeRange12(ts.start_time, ts.end_time, '-')}` : `#${String(v)}`
      },
    },
    {
      header: 'Type',
      key: 'constraint_type',
      width: '130px',
      render: (v) => {
        const s = String(v)
        if (s === 'fixed') return 'Required'
        if (s === 'forbidden') return 'Unavailable'
        return 'Preferred'
      },
    },
  ]

  const filteredConstraintRows = useMemo(() => {
    return (rows || []).filter((r) => {
      if (constraintsTypeFilter !== 'ALL' && r.constraint_type !== constraintsTypeFilter) return false
      if (constraintsDayFilter === 'ALL') return true
      const ts = timeslotsById[Number(r.timeslot_id)]
      if (!ts) return false
      return ts.day_of_week === constraintsDayFilter
    })
  }, [rows, constraintsDayFilter, constraintsTypeFilter, timeslotsById])

  const fields: FormField[] = editingId
    ? [
        { name: 'day_filter', label: 'Day', type: 'select', options: dayFilterOptions },
        { name: 'timeslot_id', label: 'Timeslot', type: 'select', required: true, options: filteredTimeslotOptions },
        {
          name: 'constraint_type',
          label: 'Constraint Type',
          type: 'select',
          required: true,
          options: [
            { value: 'fixed', label: 'Required' },
            { value: 'preferred', label: 'Preferred' },
            { value: 'forbidden', label: 'Unavailable' },
          ],
        },
      ]
    : [
        {
          name: 'entry_mode',
          label: 'Entry Mode',
          type: 'select',
          required: true,
          options: [
            { value: 'single', label: 'Single Timeslot' },
            { value: 'paired', label: 'Paired Days' },
          ],
        },
        { name: 'day_filter', label: 'Day', type: 'select', options: dayFilterOptions },
        ...(String(formValues.entry_mode || 'single') === 'paired'
          ? [
              {
                name: 'paired_timeslot_key',
                label: 'Paired Days Timeslot',
                type: 'select',
                required: true,
                options: filteredPairedDurationOptions.map((o: any) => ({
                  value: o.value,
                  label: o.label,
                  group: pairingGroupLabel((o as any).daysKey),
                })),
              } as FormField,
            ]
          : ([
              { name: 'timeslot_id', label: 'Timeslot', type: 'select', required: true, options: filteredTimeslotOptions },
            ] as FormField[])),
        {
          name: 'constraint_type',
          label: 'Constraint Type',
          type: 'select',
          required: true,
          options: [
            { value: 'fixed', label: 'Required' },
            { value: 'preferred', label: 'Preferred' },
            { value: 'forbidden', label: 'Unavailable' },
          ],
        },
      ]

  return (
    <div className="space-y-6">
      {error && (
        <div className="p-4 bg-red-50 border border-red-200 text-red-700 rounded-lg">{error}</div>
      )}

      <div className="card">
        <h2 className="text-2xl font-bold mb-4 flex items-center gap-2">
          <span className="inline-flex h-10 w-10 items-center justify-center rounded-xl border border-purple-100 bg-purple-50 text-purple-700">
            <Users size={20} />
          </span>
          <span>Professor Timeslot Constraints</span>
        </h2>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          <div className="grid grid-cols-[auto,1fr] items-center gap-3">
            <label className="text-sm font-medium text-gray-700 whitespace-nowrap">Program</label>
            <select
              value={selectedDepartmentId}
              onChange={(e) => {
                setSelectedDepartmentId(e.target.value || '')
                setSelectedProfessorId('')
              }}
              className="w-full px-4 py-2 border border-gray-300 rounded-lg"
            >
              <option value="">All Programs</option>
              {departmentsSorted.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.department_code} - {d.department_name}
                </option>
              ))}
            </select>
          </div>

          <div className="grid grid-cols-[auto,1fr] items-center gap-3">
            <label className="text-sm font-medium text-gray-700 whitespace-nowrap">Professor</label>
            <select
              value={selectedProfessorId}
              onChange={(e) => setSelectedProfessorId(e.target.value ? Number(e.target.value) : '')}
              className="w-full px-4 py-2 border border-gray-300 rounded-lg"
            >
              <option value="">Select Professor</option>
              {professorOptions.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.professor_name}
                </option>
              ))}
            </select>
          </div>
        </div>
      </div>

      {/* DataTable marker */}

      <div className="card">
        <div className="space-y-4">
          <div>
            <h3 className="text-xl font-semibold text-gray-700 flex items-center gap-2">
              <Grid3X3 size={18} className="text-blue-700" />
              <span>Time Preferences</span>
            </h3>
            <div className="mt-1 text-sm text-gray-600">
              Choose a professor to set their schedule preferences. "All" duration applies to all time durations, and `Clear` removes one marked cell without relying on toggle behavior.
            </div>
          </div>

          {(isSaving || speedWarning) && (
            <div className={`rounded-lg border px-3 py-2 text-sm ${
              speedWarning
                ? 'border-amber-200 bg-amber-50 text-amber-800'
                : 'border-blue-200 bg-blue-50 text-blue-800'
            }`}>
              {speedWarning || 'Saving timeslot changes...'}
            </div>
          )}

          <div className="space-y-3">
            <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
              <div className="text-sm font-semibold text-gray-700 sm:w-32">Mark Time As:</div>
              <div className="flex flex-wrap gap-2">
                {(['preferred', 'fixed', 'forbidden', 'clear'] as const).map((b) => (
                  <button
                    key={b}
                    type="button"
                    disabled={!selectedProfessorId || isLoading}
                    onClick={() => setBrush(b)}
                    className={brushButtonClass(b)}
                  >
                    <span className="inline-flex items-center gap-1.5">
                      {b === 'clear' ? <Eraser size={14} /> : null}
                      <span>{brushLabel(b)}</span>
                    </span>
                  </button>
                ))}
              </div>

              <div className="sm:ml-auto flex items-center gap-2">
                <div className="text-sm font-semibold text-gray-700">Duration:</div>
                <select
                  value={selectedDurationMin}
                  onChange={(e) => setSelectedDurationMin(Number(e.target.value))}
                  disabled={durationOptions.length === 0}
                  className="px-3 py-1.5 rounded-lg border border-gray-300 text-sm font-medium text-gray-700 bg-white"
                >
                  <option value={0}>All</option>
                  {durationOptions.map((o) => (
                    <option key={o.value} value={o.value}>
                      {o.label}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
              <div className="text-sm font-semibold text-gray-700 sm:w-32">Common Actions:</div>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  disabled={!selectedProfessorId || isLoading}
                  onClick={() => void applyQuickAction('clear_all')}
                  className={commonActionButtonClass('neutral')}
                >
                  Clear All
                </button>
                <button
                  type="button"
                  disabled={!selectedProfessorId || isLoading}
                  onClick={() => void applyQuickAction('forbid_friday')}
                  className={commonActionButtonClass('danger')}
                >
                  Block Friday
                </button>
                <button
                  type="button"
                  disabled={!selectedProfessorId || isLoading}
                  onClick={() => void applyQuickAction('clear_friday')}
                  className={commonActionButtonClass('neutral')}
                >
                  Clear Friday
                </button>
                <button
                  type="button"
                  disabled={!selectedProfessorId || isLoading}
                  onClick={() => void applyQuickAction('forbid_saturday')}
                  className={commonActionButtonClass('danger')}
                >
                  Block Saturday
                </button>
                <button
                  type="button"
                  disabled={!selectedProfessorId || isLoading}
                  onClick={() => void applyQuickAction('clear_saturday')}
                  className={commonActionButtonClass('neutral')}
                >
                  Clear Saturday
                </button>

              </div>
            </div>
          </div>
        </div>

        {!selectedProfessorId ? (
          <div className="mt-4 text-sm text-gray-600">Choose a professor to set their schedule preferences.</div>
        ) : (
          <div className="mt-4 overflow-auto border border-gray-200 rounded-lg" onMouseLeave={() => { void endPaint() }}>
            <table className="min-w-full text-sm border-collapse">
              <thead className="bg-gray-50">
                <tr>
                  <th className="sticky left-0 z-10 bg-gray-50 text-left px-3 py-2 border-b border-r border-gray-200 whitespace-nowrap">
                    Time
                  </th>
                  {days.map((d) => (
                    <th key={d} className="text-center px-2 py-2 border-b border-l border-gray-200 whitespace-nowrap">
                      {d}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {calendarTimeRows.map((tr) => (
                  <tr key={tr.startMin}>
                    <td className="sticky left-0 z-10 bg-white px-3 py-2 border-b border-r border-gray-200 whitespace-nowrap text-gray-700">
                      {tr.label}
                    </td>
                    {days.map((d, idx) => {
                      const key = `${d}__${tr.startMin}`
                      const startMin = tr.startMin
                      const endMin = startMin + selectedDurationMin

                      const cellBorder =
                        'border-b border-l border-gray-100' + (idx === days.length - 1 ? ' border-r border-gray-100' : '')

                      if (isBlockedSegment(d, startMin, startMin + CALENDAR_STEP_MIN)) {
                        return (
                          <td key={d} className={'p-0 ' + cellBorder}>
                            <div className="h-10 w-full bg-gray-300" />
                          </td>
                        )
                      }

                      if (selectedDurationMin === 0) {
                        const ids = validTimeslotIdsByDayStartAllDurations.get(key) || []
                        if (ids.length === 0) {
                          return (
                            <td key={d} className={'p-0 ' + cellBorder}>
                              <div className="h-10 w-full bg-gray-50" />
                            </td>
                          )
                        }

                        const merged =
                          mergedConstraintByDayStartAllDurations.get(key) ?? ({ value: null, isMixed: false, present: [] as ConstraintType[] })

                        const effective = merged.value
                        const cls = paintClassFor(effective)

                        const icon =
                          effective === 'preferred' ? (
                            <Check size={16} className="opacity-70" />
                          ) : effective === 'fixed' ? (
                            <AlertCircle size={16} className="opacity-70" />
                          ) : effective === 'forbidden' ? (
                            <X size={16} className="opacity-70" />
                          ) : merged.present.length > 0 ? (
                            <span className="flex items-center justify-center gap-1">
                              {merged.present.includes('preferred') ? (
                                <span className="text-green-700">
                                  <Check size={16} className="opacity-70" />
                                </span>
                              ) : null}
                              {merged.present.includes('fixed') ? (
                                <span className="text-blue-700">
                                  <AlertCircle size={16} className="opacity-70" />
                                </span>
                              ) : null}
                              {merged.present.includes('forbidden') ? (
                                <span className="text-red-700">
                                  <X size={16} className="opacity-70" />
                                </span>
                              ) : null}
                            </span>
                          ) : null

                        const titleParts: string[] = []
                        titleParts.push(formatMinutes12(startMin))
                        titleParts.push(merged.isMixed ? 'Mixed across durations' : 'All durations')
                        if (merged.isMixed && merged.present.length > 0) {
                          titleParts.push(`Present: ${merged.present.join(', ')}`)
                        }
                        const title = titleParts.join(' — ')

                        return (
                          <td key={d} className={'p-0 ' + cellBorder}>
                            <div className="h-10 w-full p-0.5">
                              <button
                                type="button"
                                onMouseDown={() => beginPaint(d, startMin)}
                                onMouseEnter={() => updatePaintSelection(d, startMin)}
                                onMouseUp={() => { void endPaint() }}
                                className={
                                  'w-full h-full rounded-md border flex items-center justify-center select-none transition-colors ' +
                                  cls +
                                  (effective ? ' hover:brightness-95' : ' hover:bg-gray-50 hover:border-gray-400')
                                }
                                aria-label={`${d} ${formatMinutes12(startMin)} all durations ${effective ?? (merged.present.length > 0 ? merged.present.join(' + ') : merged.isMixed ? 'mixed' : 'unset')}`}
                                title={title}
                              >
                                {icon}
                              </button>
                            </div>
                          </td>
                        )
                      }

                      const ts = startTimeslotByDayStart.get(key)
                      if (!ts) {
                        return (
                          <td key={d} className={'p-0 ' + cellBorder}>
                            <div className="h-10 w-full bg-gray-50" />
                          </td>
                        )
                      }

                      // If starting here would overlap any blocked window, show it as blocked/uneditable.
                      if (overlapsBlockedWindow(d, startMin, endMin)) {
                        return (
                          <td key={d} className={'p-0 ' + cellBorder}>
                            <div className="h-10 w-full bg-gray-300" title="Blocked" />
                          </td>
                        )
                      }

                      const current = rowByTimeslotId.get(Number(ts.id))?.constraint_type ?? null
                      const cls = paintClassFor(current)
                      const icon =
                        current === 'preferred' ? (
                          <Check size={16} className="opacity-70" />
                        ) : current === 'fixed' ? (
                          <AlertCircle size={16} className="opacity-70" />
                        ) : current === 'forbidden' ? (
                          <X size={16} className="opacity-70" />
                        ) : null

                      return (
                        <td key={d} className={'p-0 ' + cellBorder}>
                          <div className="h-10 w-full p-0.5">
                            <button
                              type="button"
                              onMouseDown={() => beginPaint(d, startMin)}
                              onMouseEnter={() => updatePaintSelection(d, startMin)}
                              onMouseUp={() => { void endPaint() }}
                              className={
                                'w-full h-full rounded-md border flex items-center justify-center select-none transition-colors ' +
                                cls +
                                (current ? ' hover:brightness-95' : ' hover:bg-gray-50 hover:border-gray-400')
                              }
                              aria-label={`${d} ${formatMinutes12(startMin)}-${formatMinutes12(endMin)} ${current ?? 'unset'}`}
                              title={`${formatMinutes12(startMin)}-${formatMinutes12(endMin)}`}
                            >
                              {icon}
                            </button>
                          </div>
                        </td>
                      )
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        <div className="mt-3 flex flex-wrap gap-2 text-xs text-gray-700">
          <div className="flex items-center gap-2">
            <span className="inline-block w-4 h-4 rounded border border-gray-300 bg-gray-300" />
            Blocked
          </div>
          <div className="flex items-center gap-2">
            <span className="inline-block w-4 h-4 rounded border border-gray-200 bg-white" />
            Unset
          </div>
          <div className="flex items-center gap-2">
            <span className="inline-flex w-4 h-4 rounded border border-green-200 bg-green-50 items-center justify-center text-green-700">
              <Check size={12} className="opacity-70" />
            </span>
            Preferred
          </div>
          <div className="flex items-center gap-2">
            <span className="inline-flex w-4 h-4 rounded border border-blue-200 bg-blue-50 items-center justify-center text-blue-700">
              <AlertCircle size={12} className="opacity-70" />
            </span>
            Required
          </div>
          <div className="flex items-center gap-2">
            <span className="inline-flex w-4 h-4 rounded border border-red-200 bg-red-50 items-center justify-center text-red-700">
              <X size={12} className="opacity-70" />
            </span>
            Unavailable
          </div>
        </div>
      </div>

      <DataTable
        title={(
          <span className="text-xl font-semibold text-gray-700 flex items-center gap-2">
            <Clock size={18} className="text-indigo-700" />
            <span>Timeslot Constraints</span>
          </span>
        )}
        data={filteredConstraintRows}
        columns={columns}
        onAdd={handleAdd}
        onDelete={(id) => handleDelete(Number(id))}
        rowActionsIconOnly
        onBulkDelete={handleBulkDelete}
        isLoading={isLoading}
        headerExtra={(
          <div className="flex items-center gap-2">
            <select
              value={constraintsDayFilter}
              onChange={(e) => setConstraintsDayFilter((e.target.value as any) || 'ALL')}
              className="px-3 py-2 border border-gray-300 rounded-lg text-sm bg-white text-gray-700"
              aria-label="Filter constraints by day"
              title="Filter by day"
            >
              <option value="ALL">All days</option>
              {days.map((d) => (
                <option key={d} value={d}>
                  {d}
                </option>
              ))}
            </select>

            <select
              value={constraintsTypeFilter}
              onChange={(e) => setConstraintsTypeFilter((e.target.value as any) || 'ALL')}
              className="px-3 py-2 border border-gray-300 rounded-lg text-sm bg-white text-gray-700"
              aria-label="Filter constraints by type"
              title="Filter by type"
            >
              <option value="ALL">All types</option>
              <option value="preferred">Preferred</option>
              <option value="fixed">Required</option>
              <option value="forbidden">Unavailable</option>
            </select>
          </div>
        )}
      />

      <FormModal
        title={editingId ? 'Edit Constraint' : 'Add Constraint'}
        isOpen={showModal}
        fields={fields}
        values={formValues}
        onClose={() => setShowModal(false)}
        onSubmit={handleSubmit}
        isLoading={isLoading}
        error={formError}
        onValueChange={(name, value) => setFormValues({ ...formValues, [name]: value })}
      />
    </div>
  )
}
