import { Fragment, useMemo, useState, useEffect, useRef } from 'react'
import type { MouseEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { useSchedulerStore, useUIStore } from '../store'
import { courseAPI, departmentAPI, offeringAPI, professorAPI, roomAPI, schedulerAPI, scheduleAPI } from '../api/endpoints'
import {
  AlertTriangle,
  Calendar,
  ChevronDown,
  ChevronRight,
  Download,
  Eye,
  GraduationCap,
  Landmark,
  Play,
  Trash2,
  TrendingDown,
  Award,
  Shapes,
} from 'lucide-react'
import SolverProgress from '../components/SolverProgress'
import { formatDayPairing } from '../utils/scheduleDays'
import { formatPhilippineDate } from '../utils/philippineTime'
import { formatTime12, formatTimeRange12 } from '../utils/timeFormat'
import { chooseSaveTarget, saveBlobToTarget } from '../utils/saveAs'
import { getSolverErrorDisplay } from '../utils/solverError'
import {
  CHAIR_MODE_LABELS,
  getChairModeDepartmentIdsFromDepartments,
  getDefaultDepartmentIdForChairMode,
} from '../utils/chairMode'

const CHAIR_SCOPE_VALUE = '__chair_scope__'
const DEFAULT_ACADEMIC_YEAR = 2025
const DEFAULT_TIME_LIMIT_SECONDS = 600
const RUN_HISTORY_LIMIT = 500
const VIOLATION_SORT_OPTIONS = [
  { value: 'rule', label: 'Rule' },
  { value: 'course', label: 'Course' },
  { value: 'day_time', label: 'Day & time' },
  { value: 'points_desc', label: 'Highest points' },
] as const

type ViolationSortValue = (typeof VIOLATION_SORT_OPTIONS)[number]['value']

const VIOLATION_DAY_ORDER: Record<string, number> = {
  mon: 1,
  monday: 1,
  tue: 2,
  tues: 2,
  tuesday: 2,
  wed: 3,
  wednesday: 3,
  thu: 4,
  thur: 4,
  thurs: 4,
  thursday: 4,
  fri: 5,
  friday: 5,
  sat: 6,
  saturday: 6,
  sun: 7,
  sunday: 7,
}

const compareViolationText = (left: unknown, right: unknown) =>
  String(left ?? '').localeCompare(String(right ?? ''), undefined, {
    numeric: true,
    sensitivity: 'base',
  })

const getViolationDayOrder = (day: unknown): number => {
  const normalized = String(day ?? '').trim().toLowerCase()
  return VIOLATION_DAY_ORDER[normalized] ?? 999
}

const getViolationTimeOrder = (value: unknown): number => {
  const text = String(value ?? '').trim()
  const match = text.match(/^(\d{1,2}):(\d{2})(?::(\d{2}))?$/)
  if (!match) return Number.MAX_SAFE_INTEGER

  const hours = Number(match[1])
  const minutes = Number(match[2])
  const seconds = Number(match[3] ?? 0)

  if (!Number.isFinite(hours) || !Number.isFinite(minutes) || !Number.isFinite(seconds)) {
    return Number.MAX_SAFE_INTEGER
  }

  return (hours * 60 * 60) + (minutes * 60) + seconds
}

type RunScheduleRow = {
  schedule_id: number
  offering_id: number
  room_id: number
  day_of_week: string
  start_time: string
  end_time: string
  timeslot_id?: number | null
  meeting_type?: string
  schedule_source?: string
  section_id_snapshot?: string | null
  course_code_snapshot?: string | null
  course_name_snapshot?: string | null
}

type EnrichedRunScheduleRow = RunScheduleRow & {
  department: string
  year_level: number | null
  course_code: string
  course_name: string
  pay_units: number | null
  section: string
  professor: string
  room: string
  academic_year: number | null
  semester: number | null
}

type CollapsedRunScheduleRow = Omit<EnrichedRunScheduleRow, 'day_of_week'> & {
  day_of_week: string
}

const inferYearLevel = (course: any, section: unknown, courseCode: unknown): number | null => {
  const direct = Number(course?.year_level)
  if (Number.isFinite(direct) && direct > 0) return direct

  const sectionToken = String(section || '').trim().toUpperCase()
  const sectionMatch = sectionToken.match(/(^|[^0-9])([1-5])(?=[A-Z]|[^0-9]|$)/)
  if (sectionMatch) {
    const parsed = Number(sectionMatch[2])
    if (Number.isFinite(parsed) && parsed > 0) return parsed
  }

  const codeToken = String(courseCode || '').trim().toUpperCase()
  const codeMatch = codeToken.match(/(\d{3,4})/)
  if (codeMatch) {
    const n = Number(codeMatch[1])
    if (Number.isFinite(n) && n >= 100) {
      const lvl = Math.floor(n / 100)
      if (lvl >= 1 && lvl <= 5) return lvl
    }
  }

  const compactCodeMatch = codeToken.match(/(^|[^0-9])([1-5])(?=[A-Z]|[^0-9]|$)/)
  if (compactCodeMatch) {
    const parsed = Number(compactCodeMatch[2])
    if (Number.isFinite(parsed) && parsed > 0) return parsed
  }

  return null
}

export default function Scheduler() {
  const [expandedErrorRunIds, setExpandedErrorRunIds] = useState<Set<number>>(new Set())
  const [technicalErrorRunIds, setTechnicalErrorRunIds] = useState<Set<number>>(new Set())
  const navigate = useNavigate()
  const sidebarOpen = useUIStore((s) => s.sidebarOpen)
  const authUser = useUIStore((s) => s.authUser)
  const uiChairMode = useUIStore((s) => s.chairMode)
  const isAdminView = authUser?.role === 'admin'
  const chairMode = isAdminView ? 'all' : uiChairMode
  const academicYear = DEFAULT_ACADEMIC_YEAR
  const [semester, setSemester] = useState(1)
  const [selectedDepartmentId, setSelectedDepartmentId] = useState<string>('all')
  const [solverType, setSolverType] = useState<'asp' | 'lp'>('lp')
  const [timeLimitSeconds, setTimeLimitSeconds] = useState(DEFAULT_TIME_LIMIT_SECONDS)
  const [timeLimitInput, setTimeLimitInput] = useState(String(DEFAULT_TIME_LIMIT_SECONDS))
  const [selectedRun, setSelectedRun] = useState<number | null>(null)
  const [didAutoSelectRun, setDidAutoSelectRun] = useState(false)
  const [selectedRunIds, setSelectedRunIds] = useState<Set<number>>(new Set())
  const [runSchedules, setRunSchedules] = useState<RunScheduleRow[]>([])
  const [schedulesLoading, setSchedulesLoading] = useState(false)
  const [schedulesError, setSchedulesError] = useState<string | null>(null)

  // Violations modal state
  const [showViolationsModal, setShowViolationsModal] = useState(false)
  const [violationsModalMode, setViolationsModalMode] = useState<'violations' | 'penalty'>('violations')
  const [violationsData, setViolationsData] = useState<any>(null)
  const [violationsLoading, setViolationsLoading] = useState(false)
  const [penaltyProgramFilter, setPenaltyProgramFilter] = useState<string>('all')
  const [penaltyCourseSearch, setPenaltyCourseSearch] = useState<string>('')
  const [penaltyProgramByScheduleId, setPenaltyProgramByScheduleId] = useState<Record<number, string>>({})
  const [violationSearch, setViolationSearch] = useState<string>('')
  const [violationRuleFilter, setViolationRuleFilter] = useState<string>('all')
  const [violationDayFilter, setViolationDayFilter] = useState<string>('all')
  const [violationSort, setViolationSort] = useState<ViolationSortValue>('rule')

  const [lookupLoading, setLookupLoading] = useState(false)
  const [lookupError, setLookupError] = useState<string | null>(null)
  const [availableDepartments, setAvailableDepartments] = useState<any[]>([])
  const [departmentsById, setDepartmentsById] = useState<Record<string, any>>({})
  const [professorsById, setProfessorsById] = useState<Record<number, any>>({})
  const [roomsById, setRoomsById] = useState<Record<number, any>>({})
  const [coursesById, setCoursesById] = useState<Record<number, any>>({})
  const [offeringsById, setOfferingsById] = useState<Record<number, any>>({})

  const [expandedPreviewGroups, setExpandedPreviewGroups] = useState<Record<string, boolean>>({})
  const allowedDepartmentIds = useMemo(
    () => getChairModeDepartmentIdsFromDepartments(chairMode, availableDepartments),
    [chairMode, availableDepartments]
  )
  const canGenerateChairScope = chairMode !== 'all' && allowedDepartmentIds.length > 1

  const {
    runs,
    currentRun,
    isLoading,
    error,
    setRuns,
    setCurrentRun,
    setIsLoading,
    setError,
    addRun,
    updateRun,
    removeRun,
  } = useSchedulerStore()

  const { addNotification } = useUIStore()
  const knownRunIdsRef = useRef<Set<number>>(new Set())

  const visibleDepartments = useMemo(() => {
    if (chairMode === 'all') return availableDepartments
    return availableDepartments.filter((department: any) => allowedDepartmentIds.includes(String(department.id)))
  }, [allowedDepartmentIds, availableDepartments, chairMode])

  useEffect(() => {
    setSelectedDepartmentId((previous) => {
      if (chairMode === 'all') return previous === CHAIR_SCOPE_VALUE ? 'all' : previous
      if (previous === 'all') {
        if (canGenerateChairScope) return CHAIR_SCOPE_VALUE
        return getDefaultDepartmentIdForChairMode(chairMode, availableDepartments) ?? allowedDepartmentIds[0] ?? 'all'
      }
      if (previous === CHAIR_SCOPE_VALUE && canGenerateChairScope) return previous
      if (previous !== 'all' && allowedDepartmentIds.includes(previous)) return previous
      if (canGenerateChairScope) return CHAIR_SCOPE_VALUE
      return getDefaultDepartmentIdForChairMode(chairMode, availableDepartments) ?? allowedDepartmentIds[0] ?? 'all'
    })
  }, [allowedDepartmentIds, availableDepartments, canGenerateChairScope, chairMode])

  useEffect(() => {
    setTimeLimitInput(String(timeLimitSeconds))
  }, [timeLimitSeconds])

  const selectedDepartment = useMemo(
    () => visibleDepartments.find((department: any) => String(department.id) === selectedDepartmentId) ?? null,
    [selectedDepartmentId, visibleDepartments]
  )

  const selectedChairDepartments = useMemo(() => {
    return visibleDepartments.filter((department: any) => allowedDepartmentIds.includes(String(department.id)))
  }, [allowedDepartmentIds, visibleDepartments])

  const selectedChairDepartmentLabel = useMemo(() => {
    if (selectedChairDepartments.length === 0) return CHAIR_MODE_LABELS[chairMode]
    return selectedChairDepartments.map((department: any) => department.department_code).join('/')
  }, [chairMode, selectedChairDepartments])

  const formatRunScope = (run: { department_id?: string | null; department_ids?: string[] | null }) => {
    if (Array.isArray(run.department_ids) && run.department_ids.length > 0) {
      const labels = run.department_ids
        .map((departmentId) => availableDepartments.find((item: any) => String(item.id) === String(departmentId)))
        .filter(Boolean)
        .map((department: any) => department.department_code)
      if (labels.length > 0) return labels.join('/')
      return run.department_ids.join('/')
    }
    if (!run.department_id) return 'All Departments'
    const department = availableDepartments.find((item: any) => String(item.id) === String(run.department_id))
    if (!department) return run.department_id
    return `${department.department_code} - ${department.department_name}`
  }

  const visibleRuns = useMemo(() => {
    if (isAdminView) return runs
    if (allowedDepartmentIds.length === 0) return runs
    return runs.filter((run: any) => {
      if (Array.isArray(run.department_ids) && run.department_ids.length > 0) {
        return run.department_ids.some((departmentId: string) => allowedDepartmentIds.includes(String(departmentId)))
      }
      return !run.department_id || allowedDepartmentIds.includes(String(run.department_id))
    })
  }, [allowedDepartmentIds, isAdminView, runs])

  useEffect(() => {
    // Auto-open preview by selecting the latest visible run.
    // This prevents the page from looking "blank" even when schedules already exist.
    if (selectedRun != null) return
    if (didAutoSelectRun) return
    if (isLoading) return
    if (!visibleRuns || visibleRuns.length === 0) return

    const visibleById = new Map<number, any>(visibleRuns.map((r: any) => [Number(r.id), r]))
    const currentId = Number((currentRun as any)?.id)
    const preferred = Number.isFinite(currentId) && visibleById.has(currentId) ? currentId : null

    const sorted = (visibleRuns as any[])
      .slice()
      .sort((a, b) => Number(b?.id ?? 0) - Number(a?.id ?? 0))

    const latestCompleted = sorted.find((r) => String(r?.status) === 'completed')
    const latest = sorted[0]

    const chosenId = preferred ?? Number(latestCompleted?.id ?? latest?.id)
    if (!Number.isFinite(chosenId) || chosenId <= 0) return

    setSelectedRun(chosenId)
    const chosenRun = visibleById.get(chosenId)
    if (chosenRun) setCurrentRun(chosenRun)
    setDidAutoSelectRun(true)
  }, [currentRun, didAutoSelectRun, isLoading, selectedRun, setCurrentRun, visibleRuns])

  const visibleSelectedRunCount = useMemo(
    () => visibleRuns.filter((run) => selectedRunIds.has(run.id)).length,
    [selectedRunIds, visibleRuns]
  )

  useEffect(() => {
    const visibleRunIds = new Set(visibleRuns.map((run) => run.id))
    setSelectedRunIds((previous) => {
      const next = new Set(Array.from(previous).filter((id) => visibleRunIds.has(id)))
      if (next.size === previous.size) return previous
      return next
    })
    setExpandedErrorRunIds((previous) => {
      const next = new Set(Array.from(previous).filter((id) => visibleRunIds.has(id)))
      if (next.size === previous.size) return previous
      return next
    })
    setTechnicalErrorRunIds((previous) => {
      const next = new Set(Array.from(previous).filter((id) => visibleRunIds.has(id)))
      if (next.size === previous.size) return previous
      return next
    })
  }, [visibleRuns])

  const toggleRunSelection = (runId: number) => {
    setSelectedRunIds((prev) => {
      const next = new Set(prev)
      if (next.has(runId)) next.delete(runId)
      else next.add(runId)
      return next
    })
  }

  const toggleErrorRow = (runId: number) => {
    setExpandedErrorRunIds((prev) => {
      const next = new Set(prev)
      if (next.has(runId)) next.delete(runId)
      else next.add(runId)
      return next
    })
  }

  const toggleTechnicalError = (runId: number) => {
    setTechnicalErrorRunIds((prev) => {
      const next = new Set(prev)
      if (next.has(runId)) next.delete(runId)
      else next.add(runId)
      return next
    })
  }

  const toggleSelectAllRuns = () => {
    setSelectedRunIds((prev) => {
      const next = new Set(prev)
      const shouldSelectAll = visibleRuns.length > 0 && visibleRuns.some((r) => !next.has(r.id))
      if (shouldSelectAll) {
        for (const r of visibleRuns) next.add(r.id)
      } else {
        next.clear()
      }
      return next
    })
  }

  const bulkDeleteRuns = async () => {
    const visibleRunIds = new Set(visibleRuns.map((run) => run.id))
    const ids = Array.from(selectedRunIds).filter((id) => visibleRunIds.has(id))
    if (ids.length === 0) {
      addNotification('error', 'Select schedules to delete first.')
      return
    }

    const ok = window.confirm(
      `Delete ${ids.length} selected schedule(s)? This also deletes their generated schedules and violations.`
    )
    if (!ok) return

    try {
      setIsLoading(true)
      const results = await Promise.allSettled(ids.map((id) => schedulerAPI.deleteRun(id)))
      const succeeded: number[] = []
      const failed: number[] = []
      results.forEach((r, i) => {
        if (r.status === 'fulfilled') succeeded.push(ids[i])
        else failed.push(ids[i])
      })

      for (const id of succeeded) {
        removeRun(id)
      }

      if (selectedRun != null && succeeded.includes(selectedRun)) {
        setSelectedRun(null)
        setCurrentRun(null)
      }

      setSelectedRunIds(new Set())

      if (failed.length > 0) {
        addNotification('error', `Deleted ${succeeded.length} run(s), failed to delete ${failed.length}.`)
      } else {
        addNotification('success', `Deleted ${succeeded.length} schedule(s).`)
      }
    } catch (err: any) {
      const message = err?.response?.data?.detail || 'Failed to delete all runs'
      addNotification('error', message)
    } finally {
      setIsLoading(false)
    }
  }

  // Fetch runs on mount
  useEffect(() => {
    loadRuns()
  }, [])

  useEffect(() => {
    void loadDepartments()
  }, [])

  // Poll for updates
  useEffect(() => {
    if (currentRun?.status === 'running' || currentRun?.status === 'pending') {
      const interval = setInterval(() => {
        loadRunDetails(currentRun.id)
      }, 2000) // Poll every 2 seconds

      return () => clearInterval(interval)
    }
  }, [currentRun])

  useEffect(() => {
    const interval = setInterval(async () => {
      try {
        const response = await schedulerAPI.listRuns(0, RUN_HISTORY_LIMIT)
        const nextRuns = ((response as any).items || response || []) as any[]
        const nextIds = new Set<number>(nextRuns.map((r) => Number(r.id)).filter((n) => Number.isFinite(n) && n > 0))

        if (knownRunIdsRef.current.size > 0) {
          for (const run of nextRuns) {
            const rid = Number(run?.id)
            if (!Number.isFinite(rid) || rid <= 0) continue
            if (!knownRunIdsRef.current.has(rid) && (run.status === 'running' || run.status === 'pending')) {
              const by = run.triggered_by_display_name || 'another user'
              if (!authUser || Number(run.triggered_by_user_id) !== Number(authUser.user_id)) {
                addNotification('info', `New solver run started by ${by}: ${formatRunScope(run)}`)
              }
            }
          }
        }

        knownRunIdsRef.current = nextIds
        setRuns(nextRuns)
      } catch {
      }
    }, 5000)
    return () => clearInterval(interval)
  }, [addNotification, authUser, setRuns])

  // Load schedules when a run is selected
  useEffect(() => {
    if (!selectedRun) {
      setRunSchedules([])
      setSchedulesError(null)
      return
    }
    loadRunSchedules(selectedRun)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedRun])

  const selectedRunStatus = useMemo(() => {
    if (!selectedRun) return null
    const selected = runs.find((r) => r.id === selectedRun)
    return selected?.status ?? (currentRun?.id === selectedRun ? currentRun.status : null)
  }, [currentRun, runs, selectedRun])

  const canOpenSelectedRunInSchedules = useMemo(() => {
    if (!selectedRun) return false
    if ((runSchedules || []).length > 0) return true
    return selectedRunStatus === 'completed'
  }, [runSchedules, selectedRun, selectedRunStatus])

  useEffect(() => {
    // If preview was loaded while the run was still pending/running,
    // fetch again once it completes so generated schedules appear automatically.
    if (!selectedRun) return
    if (selectedRunStatus !== 'completed') return
    loadRunSchedules(selectedRun)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedRun, selectedRunStatus])

  const normalizeList = (data: any): any[] => {
    if (!data) return []
    if (Array.isArray(data)) return data
    if (Array.isArray(data.items)) return data.items
    return []
  }

  const loadLookupsForRun = async (
    academic_year: number,
    semesterVal: number,
    departmentId?: string | null,
    departmentIds?: string[] | null,
  ) => {
    try {
      setLookupLoading(true)
      setLookupError(null)

      const [deps, profs, rooms, courses, offs] = await Promise.all([
        departmentAPI.list(0, 500),
        professorAPI.list(0, 5000),
        roomAPI.list(0, 5000),
        courseAPI.list(0, 5000),
        offeringAPI.list(0, 10000, {
          academic_year,
          semester: semesterVal,
          ...(departmentId ? { department_id: departmentId } : {}),
          ...(departmentIds && departmentIds.length > 0 ? { department_ids: departmentIds } : {}),
        }),
      ])

      const depList = normalizeList(deps)
      const profList = normalizeList(profs)
      const roomList = normalizeList(rooms)
      const courseList = normalizeList(courses)
      const offList = normalizeList(offs).filter((offering: any) => {
        if (Array.isArray(departmentIds) && departmentIds.length > 0) {
          return departmentIds.includes(String(offering.department_id))
        }
        if (departmentId) return String(offering.department_id) === String(departmentId)
        return true
      })

      setDepartmentsById(Object.fromEntries(depList.map((d: any) => [String(d.id), d])))
      setProfessorsById(Object.fromEntries(profList.map((p: any) => [p.id, p])))
      setRoomsById(Object.fromEntries(roomList.map((r: any) => [r.id, r])))
      setCoursesById(Object.fromEntries(courseList.map((c: any) => [c.id, c])))
      setOfferingsById(Object.fromEntries(offList.map((o: any) => [o.offering_id ?? o.id, o])))
    } catch (e: any) {
      setLookupError(e?.response?.data?.detail || 'Failed to load schedule reference data')
    } finally {
      setLookupLoading(false)
    }
  }

  const loadDepartments = async () => {
    try {
      const response = await departmentAPI.list(0, 500)
      setAvailableDepartments(normalizeList(response))
    } catch {
      setAvailableDepartments([])
    }
  }

  const loadPenaltyProgramMapForRun = async (runId: number) => {
    const run = runs.find((r) => r.id === runId) || (currentRun?.id === runId ? currentRun : null)
    if (!run?.academic_year || !run?.semester) {
      setPenaltyProgramByScheduleId({})
      return
    }

    try {
      const [deps, offs, sched] = await Promise.all([
        departmentAPI.list(0, 500),
        offeringAPI.list(0, 10000, {
          academic_year: run.academic_year,
          semester: run.semester,
          ...(run.department_id ? { department_id: run.department_id } : {}),
          ...((run as any).department_ids && (run as any).department_ids.length > 0 ? { department_ids: (run as any).department_ids } : {}),
        }),
        schedulerAPI.getSchedules(runId),
      ])

      const depList = normalizeList(deps)
      const offList = normalizeList(offs)
      const scheduleList = Array.isArray(sched) ? sched : []

      const depsById = Object.fromEntries(depList.map((d: any) => [String(d.id), d])) as Record<string, any>
      const offsById = Object.fromEntries(offList.map((o: any) => [o.offering_id ?? o.id, o])) as Record<number, any>

      const next: Record<number, string> = {}
      for (const s of scheduleList) {
        const sid = Number(s?.schedule_id)
        const oid = Number(s?.offering_id)
        if (!Number.isFinite(sid) || sid <= 0) continue
        if (!Number.isFinite(oid) || oid <= 0) continue

        const offering = offsById[oid]
        const dep = offering?.department_id ? depsById[String(offering.department_id)] : null
        next[sid] = dep
          ? `${dep.department_code} - ${dep.department_name}`
          : 'Unknown Program'
      }
      setPenaltyProgramByScheduleId(next)
    } catch {
      setPenaltyProgramByScheduleId({})
    }
  }

  const loadRuns = async () => {
    try {
      setIsLoading(true)
      const response = await schedulerAPI.listRuns(0, RUN_HISTORY_LIMIT)
      setRuns((response as any).items || response || [])
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to load schedules'
      setError(message)
      addNotification('error', message)
    } finally {
      setIsLoading(false)
    }
  }

  const loadRunDetails = async (runId: number) => {
    try {
      const run = await schedulerAPI.getRun(runId)
      setCurrentRun(run)
      // Keep run history in sync while polling.
      updateRun(run)
    } catch (err: any) {
      console.error('Failed to load run details:', err)
    }
  }

  // Load lookup data for the selected run (used to display names instead of IDs)
  useEffect(() => {
    if (!selectedRun) return
    const run = runs.find((r) => r.id === selectedRun) || currentRun
    if (!run) return
    loadLookupsForRun(run.academic_year, run.semester, run.department_id, (run as any).department_ids)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedRun])

  const loadRunSchedules = async (runId: number) => {
    try {
      setSchedulesLoading(true)
      setSchedulesError(null)
      const data = await schedulerAPI.getSchedules(runId)
      const mapped: RunScheduleRow[] = (data || []).map((s: any) => ({
        schedule_id: s.schedule_id,
        offering_id: s.offering_id,
        room_id: s.room_id,
        day_of_week: s.day_of_week,
        start_time: s.start_time,
        end_time: s.end_time,
        timeslot_id: s.timeslot_id,
        meeting_type: s.meeting_type,
        schedule_source: s.schedule_source,
      }))
      setRunSchedules(mapped)
    } catch (err: any) {
      if (err?.response?.status === 404) {
        setRunSchedules([])
        setSchedulesError(null)
        return
      }
      const message = err?.response?.data?.detail || 'Failed to load schedules for selected run'
      setSchedulesError(message)
    } finally {
      setSchedulesLoading(false)
    }
  }

  const handleTriggerSolver = async () => {
    try {
      setIsLoading(true)
      setError(null)
      const safeTimeLimitSeconds = Math.min(7200, Math.max(5, timeLimitSeconds))
      if (safeTimeLimitSeconds !== timeLimitSeconds) setTimeLimitSeconds(safeTimeLimitSeconds)
      const effectiveSelectedDepartmentId = chairMode !== 'all' && selectedDepartmentId === 'all'
        ? (canGenerateChairScope ? CHAIR_SCOPE_VALUE : (allowedDepartmentIds[0] ?? 'all'))
        : selectedDepartmentId
      const scope = effectiveSelectedDepartmentId === CHAIR_SCOPE_VALUE
        ? { department_ids: allowedDepartmentIds }
        : effectiveSelectedDepartmentId !== 'all'
        ? { department_id: effectiveSelectedDepartmentId }
        : undefined
      const solverName = solverType === 'asp' ? 'ASP' : 'LP'
      const semesterLabel = semester === 2 ? '2nd Semester' : '1st Semester'
      const scopeLabel = effectiveSelectedDepartmentId === CHAIR_SCOPE_VALUE
        ? `${CHAIR_MODE_LABELS[chairMode]} department draft`
        : scope?.department_id && selectedDepartment?.department_code
        ? `${selectedDepartment.department_code} draft`
        : 'all departments'
        const newRun = await schedulerAPI.triggerRun(
          academicYear,
          semester,
          solverType,
          safeTimeLimitSeconds,
          scope,
        )
      const normalizedRunId = Number((newRun as any)?.id)
      if (newRun) {
        addRun(newRun)
        setCurrentRun(newRun)
      }
      if (Number.isFinite(normalizedRunId) && normalizedRunId > 0) {
        setSelectedRun(normalizedRunId)
      }
      if ((newRun as any)?.status === 'failed') {
		const msg = (newRun as any)?.simplified_error_message || (newRun as any)?.error_message || `${solverName} Solver failed for ${semesterLabel} (${scopeLabel})`
        addNotification('error', msg)
      } else if ((newRun as any)?.status === 'completed') {
  		addNotification('success', `${solverName} Solver completed for ${semesterLabel} (${scopeLabel})`)
      } else {
  		addNotification('success', `${solverName} Solver started for ${semesterLabel} (${scopeLabel})`)
      }
    } catch (err: any) {
      if (err?.response?.status === 409) {
        const detail = String(err?.response?.data?.detail || 'Another overlapping run is active.')
        const confirmed = window.confirm(`${detail}\n\nCancel the overlapping run and start yours?`)
        if (confirmed) {
          try {
            const safeTimeLimitSeconds = Math.min(7200, Math.max(5, timeLimitSeconds))
            const effectiveSelectedDepartmentId = chairMode !== 'all' && selectedDepartmentId === 'all'
              ? (canGenerateChairScope ? CHAIR_SCOPE_VALUE : (allowedDepartmentIds[0] ?? 'all'))
              : selectedDepartmentId
            const scope = effectiveSelectedDepartmentId === CHAIR_SCOPE_VALUE
              ? { department_ids: allowedDepartmentIds }
              : effectiveSelectedDepartmentId !== 'all'
              ? { department_id: effectiveSelectedDepartmentId }
              : undefined
            const forcedRun = await schedulerAPI.triggerRun(
              academicYear,
              semester,
              solverType,
              safeTimeLimitSeconds,
              scope,
              { force: true },
            )
            if (forcedRun) {
              addRun(forcedRun)
              setCurrentRun(forcedRun)
              if (Number.isFinite(Number((forcedRun as any)?.id))) {
                setSelectedRun(Number((forcedRun as any).id))
              }
            }
            addNotification('warning', 'Overlapping run was cancelled and replaced.')
            return
          } catch (forceErr: any) {
            const msg = forceErr?.response?.data?.detail || 'Failed to start forced run'
            setError(msg)
            addNotification('error', msg)
            return
          }
        }
      }
      const message =
        err?.response?.data?.detail || err?.message || 'Failed to generate schedule'
      setError(message)
      addNotification('error', message)
    } finally {
      setIsLoading(false)
    }
  }

  const handleShowViolations = async (
    runId: number,
    e?: MouseEvent,
    mode: 'violations' | 'penalty' = 'violations'
  ) => {
    if (e) e.stopPropagation()
    try {
      setViolationsModalMode(mode)
      setViolationsLoading(true)
      const data = await schedulerAPI.getViolations(runId)
      setViolationsData(data)
      setShowViolationsModal(true)
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to load violations'
      addNotification('error', message)
    } finally {
      setViolationsLoading(false)
    }
  }

  useEffect(() => {
    if (!showViolationsModal) return
    if (violationsModalMode !== 'penalty') return
    setPenaltyProgramFilter('all')
    setPenaltyCourseSearch('')
    setPenaltyProgramByScheduleId({})

    const runId = Number((violationsData as any)?.solver_run_id)
    if (!Number.isFinite(runId) || runId <= 0) return
    void loadPenaltyProgramMapForRun(runId)
  }, [showViolationsModal, violationsModalMode, (violationsData as any)?.solver_run_id])

  useEffect(() => {
    if (!showViolationsModal) return
    if (violationsModalMode !== 'violations') return
    setViolationSearch('')
    setViolationRuleFilter('all')
    setViolationDayFilter('all')
    setViolationSort('rule')
  }, [showViolationsModal, violationsModalMode, (violationsData as any)?.solver_run_id])

  const handleDeleteRun = async (runId: number) => {
    if (!window.confirm('Are you sure you want to delete this schedule?')) return

    try {
      await schedulerAPI.deleteRun(runId)
      removeRun(runId)
      if (selectedRun === runId) {
        setSelectedRun(null)
        setCurrentRun(null)
      }
      addNotification('success', 'Schedule deleted')
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to delete schedule'
      addNotification('error', message)
    }
  }

  const downloadExcel = async () => {
    try {
      const params: any = {}

      if (!selectedRun) {
        addNotification('error', 'Select a schedule first.')
        return
      }

      const target = await chooseSaveTarget({
        suggestedName: 'schedules.xlsx',
        types: [{ description: 'Excel', accept: { 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': ['.xlsx'] } }],
      })
      if (!target) return

      addNotification('info', 'Note: Excel exports use 24-hour (military) time format.')

      params.solver_run_id = selectedRun

      setSchedulesLoading(true)
      const { blob } = await scheduleAPI.exportExcel(params)
      await saveBlobToTarget(blob, target)
      addNotification('success', 'Excel downloaded')
    } catch (err: any) {
      const message = err?.response?.data?.detail || 'Failed to download Excel'
      addNotification('error', message)
    } finally {
      setSchedulesLoading(false)
    }
  }

  const handleCancelRun = async () => {
    if (!currentRun?.id) return
    if (!window.confirm('Cancel the running solver?')) return

    try {
      setIsLoading(true)
      const updated = await schedulerAPI.cancelRun(currentRun.id)
      setCurrentRun(updated)
      setRuns(runs.map((r) => (r.id === updated.id ? updated : r)))
      addNotification('success', 'Schedule generation cancelled')
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to cancel schedule generation'
      addNotification('error', message)
    } finally {
      setIsLoading(false)
    }
  }

  useEffect(() => {
    // Reset preview collapse state when switching selected schedule.
    setExpandedPreviewGroups({})
  }, [selectedRun])

  type PreviewRow = CollapsedRunScheduleRow

  type PreviewYearGroup = {
    key: string
    year_level: number | null
    offering_count: number
    items: PreviewRow[]
  }

  type PreviewDepartmentGroup = {
    key: string
    department: string
    offering_count: number
    years: PreviewYearGroup[]
    total_schedules: number
  }

  const previewGrouped = useMemo(() => {
    if (!selectedRun) return [] as PreviewDepartmentGroup[]
    if (!runSchedules || runSchedules.length === 0) return [] as PreviewDepartmentGroup[]

    const enriched: EnrichedRunScheduleRow[] = runSchedules.map((s) => {
      const offering = offeringsById[s.offering_id]
      const course = offering ? coursesById[offering.course_id] : null
      const professor = offering ? professorsById[offering.professor_id] : null
      const department = offering?.department_id ? departmentsById[String(offering.department_id)] : null
      const room = roomsById[s.room_id]
      const fallbackSection = (s.section_id_snapshot || '').trim()
      const fallbackCourseCode = (s.course_code_snapshot || '').trim()
      const fallbackCourseName = (s.course_name_snapshot || '').trim()

      const deptLabel = department
        ? `${department.department_code} - ${department.department_name}`
        : 'Unknown Program'

      return {
        ...s,
        department: deptLabel,
        year_level: inferYearLevel(course, offering?.section_id ?? fallbackSection, course?.course_code ?? fallbackCourseCode),
        course_code: course?.course_code ?? fallbackCourseCode ?? `COURSE#${offering?.course_id ?? '?'}`,
        course_name: course?.course_name ?? fallbackCourseName ?? '',
        pay_units: (course as any)?.pay_units ?? (course as any)?.units ?? null,
        section: offering?.section_id ?? fallbackSection ?? '',
        professor: professor?.professor_name ?? `PROF#${offering?.professor_id ?? '?'}`,
        room: room?.room_code ?? `ROOM#${s.room_id}`,
        academic_year: offering?.academic_year ?? null,
        semester: offering?.semester ?? null,
      }
    })

    // Collapse duplicates that only differ by day_of_week (e.g., M + W same time)
    const collapsedMap = new Map<string, { base: EnrichedRunScheduleRow; days: string[] }>()
    for (const row of enriched) {
      const key = [
        row.offering_id,
        row.room,
        row.start_time,
        row.end_time,
        row.meeting_type ?? '',
      ].join('||')

      if (!collapsedMap.has(key)) {
        collapsedMap.set(key, { base: row, days: [row.day_of_week] })
      } else {
        collapsedMap.get(key)!.days.push(row.day_of_week)
      }
    }

    const collapsed: PreviewRow[] = Array.from(collapsedMap.values()).map((b) => ({
      ...b.base,
      day_of_week: formatDayPairing(b.days),
    }))

    // Group by Department -> Year Level
    const deptMap = new Map<string, Map<string, PreviewRow[]>>()
    for (const row of collapsed) {
      const dept = row.department || 'Unknown Program'
      const year = row.year_level ?? null
      const yearKey = year == null ? 'NA' : String(year)

      if (!deptMap.has(dept)) deptMap.set(dept, new Map())
      const yearMap = deptMap.get(dept)!
      if (!yearMap.has(yearKey)) yearMap.set(yearKey, [])
      yearMap.get(yearKey)!.push(row)
    }

    const departments: PreviewDepartmentGroup[] = []
    for (const [dept, yearMap] of deptMap.entries()) {
      const years: PreviewYearGroup[] = []
      for (const [yearKey, items] of yearMap.entries()) {
        const uniqueOfferings = new Set<number>()
        for (const it of items) {
          const oid = Number((it as any)?.offering_id)
          if (Number.isFinite(oid) && oid > 0) uniqueOfferings.add(oid)
        }
        years.push({
          key: `preview::year::${dept}||${yearKey}`,
          year_level: yearKey === 'NA' ? null : Number(yearKey),
          offering_count: uniqueOfferings.size,
          items,
        })
      }
      years.sort((a, b) => (a.year_level ?? 999) - (b.year_level ?? 999))

      const deptOfferings = new Set<number>()
      let totalSchedules = 0
      for (const yr of years) {
        totalSchedules += yr.items.length
        for (const it of yr.items) {
          const oid = Number((it as any)?.offering_id)
          if (Number.isFinite(oid) && oid > 0) deptOfferings.add(oid)
        }
      }

      departments.push({
        key: `preview::dept::${dept}`,
        department: dept,
        offering_count: deptOfferings.size,
        years,
        total_schedules: totalSchedules,
      })
    }
    departments.sort((a, b) => a.department.localeCompare(b.department))
    return departments
  }, [coursesById, departmentsById, offeringsById, professorsById, roomsById, runSchedules, selectedRun])

  useEffect(() => {
    if (!selectedRun) return
    if (!previewGrouped || previewGrouped.length === 0) return

    setExpandedPreviewGroups((prev) => {
      let changed = false
      const next: Record<string, boolean> = { ...prev }

      for (const dept of previewGrouped) {
        if (next[dept.key] === undefined) {
          next[dept.key] = true
          changed = true
        }
        for (const yr of dept.years) {
          if (next[yr.key] === undefined) {
            next[yr.key] = true
            changed = true
          }
        }
      }

      return changed ? next : prev
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [previewGrouped, selectedRun])

  const togglePreviewGroup = (key: string, defaultExpanded = false) => {
    setExpandedPreviewGroups((prev) => {
      const current = prev[key] ?? defaultExpanded
      return { ...prev, [key]: !current }
    })
  }

  return (
    <div className="space-y-6">
      <div className="card">
        <h2 className="text-2xl font-bold mb-6 flex items-center gap-2">
          <span className="inline-flex h-10 w-10 items-center justify-center rounded-xl border border-blue-100 bg-blue-50 text-blue-700">
            <Calendar size={20} />
          </span>
          <span>Automated Class Scheduling System</span>
        </h2>

        {/* Trigger Panel */}
        <div className="mb-6 rounded-2xl border border-blue-200 bg-gradient-to-b from-blue-50 to-slate-50 p-6">
          <div className="mb-5 flex flex-col gap-2 md:flex-row md:items-end md:justify-between">
            <div>
              <h3 className="text-lg font-semibold text-gray-900">Generate New Schedule</h3>
              <p className="text-sm text-gray-600">Choose the term, scope, and solver configuration before launching a run.</p>
            </div>
          </div>

          <div className="grid gap-4 lg:grid-cols-[minmax(0,1.6fr)_minmax(280px,0.9fr)]">
            <div className="rounded-2xl border border-white/80 bg-white/90 p-5 shadow-sm">
              <div className="mb-4 flex items-center gap-2">
                <div className="h-2 w-2 rounded-full bg-blue-500" />
                <h4 className="text-sm font-semibold uppercase tracking-[0.16em] text-gray-500">Scheduling Setup</h4>
              </div>

              <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">

                <div>
                  <label className="mb-2 block text-sm font-medium text-gray-700">
                    Semester
                  </label>
                  <select
                    value={semester}
                    onChange={(e) => setSemester(parseInt(e.target.value))}
                    className="w-full rounded-xl border border-gray-200 bg-gray-50 px-3 py-2.5 text-sm text-gray-900 focus:outline-none focus:ring-2 focus:ring-blue-500"
                  >
                    <option value={1}>First Semester</option>
                    <option value={2}>Second Semester</option>
                  </select>
                </div>

                <div className="xl:col-span-2">
                  <label className="mb-2 block text-sm font-medium text-gray-700">
                    Scheduling Scope
                  </label>
                  <select
                    value={selectedDepartmentId}
                    onChange={(e) => setSelectedDepartmentId(e.target.value)}
                    className="w-full rounded-xl border border-gray-200 bg-gray-50 px-3 py-2.5 text-sm text-gray-900 focus:outline-none focus:ring-2 focus:ring-blue-500"
                  >
                    {chairMode === 'all' && <option value="all">All Departments</option>}
                    {canGenerateChairScope && <option value={CHAIR_SCOPE_VALUE}>Whole {CHAIR_MODE_LABELS[chairMode]} Department</option>}
                    {visibleDepartments.map((department: any) => (
                      <option key={department.id} value={department.id}>
                        {department.department_code} - {department.department_name}
                      </option>
                    ))}
                  </select>
                </div>
              </div>
            </div>

            <div className="rounded-2xl border border-blue-100 bg-white p-5 shadow-sm">
              <div className="mb-4 flex items-center gap-2">
                <div className="h-2 w-2 rounded-full bg-emerald-500" />
                <h4 className="text-sm font-semibold uppercase tracking-[0.16em] text-gray-500">Execution</h4>
              </div>

              <div className="space-y-4">
                <div>
                  <label className="mb-2 block text-sm font-medium text-gray-700">
                    Solver Type
                  </label>
                  <select
                    value={solverType}
                    onChange={(e) => setSolverType(e.target.value as 'asp' | 'lp')}
                    className="w-full rounded-xl border border-gray-200 bg-gray-50 px-3 py-2.5 text-sm text-gray-900 focus:outline-none focus:ring-2 focus:ring-blue-500"
                  >
                    <option value="lp">Linear Programming (LP)</option>
                    <option value="asp">Answer Set Programming (ASP)</option>
                  </select>
                </div>

                <div>
                  <label className="mb-2 block text-sm font-medium text-gray-700">
                    Time Limit
                  </label>
                  <div className="rounded-xl border border-blue-200 bg-blue-50/70 px-4 py-3">
                    <div className="flex items-baseline gap-2">
                      <input
                        type="number"
                        min={5}
                        max={7200}
                        step={1}
                        value={timeLimitInput}
                        onChange={(e) => {
                          setTimeLimitInput(e.target.value)
                        }}
                        onBlur={() => {
                          const raw = Number(timeLimitInput)
                          if (!Number.isFinite(raw)) {
                            setTimeLimitInput(String(timeLimitSeconds))
                            return
                          }
                          const clamped = Math.min(7200, Math.max(5, Math.round(raw)))
                          setTimeLimitSeconds(clamped)
                          setTimeLimitInput(String(clamped))
                        }}
                        className="w-24 border-0 bg-transparent p-0 text-2xl font-semibold text-gray-900 focus:outline-none focus:ring-0"
                      />
                      <span className="text-sm text-gray-500">seconds</span>
                    </div>
                    <div className="mt-1 text-xs text-gray-500">Allowed range: 5 to 7200</div>
                  </div>
                </div>

                <button
                  onClick={handleTriggerSolver}
                  disabled={isLoading}
                  className="inline-flex w-full items-center justify-center gap-2 rounded-xl bg-blue-600 px-5 py-3 text-sm font-semibold text-white shadow-sm transition hover:bg-blue-700 disabled:cursor-not-allowed disabled:bg-blue-300"
                >
                  <Play size={18} />
                  {isLoading ? 'Starting...' : selectedDepartmentId === 'all' ? 'Generate All Schedules' : selectedDepartmentId === CHAIR_SCOPE_VALUE ? 'Generate Department Draft' : 'Generate Program Draft'}
                </button>
              </div>
            </div>
          </div>

          <div className="mt-4 space-y-3">
            {selectedDepartmentId === CHAIR_SCOPE_VALUE && canGenerateChairScope && (
              <div className="rounded-xl border border-blue-200 bg-blue-50 px-4 py-3 text-sm text-blue-900">
                This run will solve the whole {selectedChairDepartmentLabel} department while keeping the current all-departments schedule unchanged.
              </div>
            )}

            {selectedDepartmentId !== 'all' && selectedDepartment && (
              <div className="rounded-xl border border-blue-200 bg-blue-50 px-4 py-3 text-sm text-blue-900">
                This run will create a schedule for the {selectedDepartment.department_code} program while keeping the current all-departments schedule unchanged.
              </div>
            )}

            {selectedDepartmentId === 'all' && chairMode !== 'all' && (
              <div className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
                The system is currently in {CHAIR_MODE_LABELS[chairMode]} view. Running All DEPARTMENTS will still generate the complete CSEA DEPARTMENTS schedule. This view only affects default selections and page filtering.
              </div>
            )}
          </div>

          {currentRun?.status === 'running' && (
            <div className="flex justify-end">
              <button
                onClick={handleCancelRun}
                disabled={isLoading}
                className="btn btn-secondary"
              >
                Cancel
              </button>
            </div>
          )}

          {error && (
            <div className="bg-red-50 border border-red-200 text-red-700 px-4 py-3 rounded-lg">
              {error}
            </div>
          )}
        </div>

        {/* Current Run Status */}
        {currentRun && <SolverProgress run={currentRun} />}

        {/* Runs History */}
        <div className="mt-8">
          <h3 className="text-lg font-semibold mb-4 flex items-center gap-2">
            <TrendingDown size={20} />
            Generated Schedules History
          </h3>

          {visibleRuns.length === 0 ? (
            <p className="text-gray-500 text-center py-8">No schedules yet</p>
          ) : (
            <>
              <div className="flex items-center justify-between gap-3 mb-3">
                <div className="text-sm text-gray-600">
                  {visibleSelectedRunCount > 0
                    ? `${visibleSelectedRunCount} selected`
                    : 'Select schedules to delete all'}
                </div>
                <button
                  type="button"
                  onClick={() => void bulkDeleteRuns()}
                  disabled={isLoading || visibleSelectedRunCount === 0}
                  className="btn btn-sm btn-danger btn-bulk-action flex items-center gap-2"
                  title="Delete all selected schedules"
                >
                  <Trash2 size={16} />
                  Delete All
                </button>
              </div>

              <div className="overflow-x-auto">
              <table className="w-full">
                <thead className="bg-gray-100">
                  <tr>
                    <th className="px-4 py-2 text-left">
                      <input
                        type="checkbox"
                        checked={visibleRuns.length > 0 && visibleRuns.every((run) => selectedRunIds.has(run.id))}
                        onChange={toggleSelectAllRuns}
                        aria-label="Select all runs"
                        className="w-4 h-4 border border-gray-300 rounded"
                      />
                    </th>
                    <th className="px-4 py-2 text-left">Schedule #</th>
                    <th className="px-4 py-2 text-left">Semester</th>
                    <th className="px-4 py-2 text-left">Scope</th>
                    <th className="px-4 py-2 text-left">Solver</th>
                    <th className="px-4 py-2 text-left">Status</th>
                    <th className="px-4 py-2 text-left">Violations</th>
                    <th className="px-4 py-2 text-left">Penalty Points</th>
                    <th className="px-4 py-2 text-left">Time (sec)</th>
                    <th className="px-4 py-2 text-left">Created</th>
                    <th className="px-4 py-2 text-right"></th>
                  </tr>
                </thead>
                <tbody>
                  {visibleRuns.map((run) => {
                    const hasSolverError = run.status === 'failed' && Boolean(run.error_message?.trim())
                    const isErrorExpanded = expandedErrorRunIds.has(run.id)
                    const showTechnicalError = technicalErrorRunIds.has(run.id)
                    const errorDisplay = getSolverErrorDisplay(run)

                    return (
                      <Fragment key={run.id}>
                        <tr
                          className={`border-t cursor-pointer transition ${
                            selectedRun === run.id
                              ? 'bg-blue-50'
                              : 'hover:bg-gray-50'
                          }`}
                          onClick={() => {
                            setSelectedRun(run.id)
                            setCurrentRun(run)
                          }}
                        >
                          <td className="px-4 py-2">
                            <input
                              type="checkbox"
                              checked={selectedRunIds.has(run.id)}
                              onClick={(e) => e.stopPropagation()}
                              onChange={() => toggleRunSelection(run.id)}
                              aria-label={`Select schedule ${run.id}`}
                              className="w-4 h-4 border border-gray-300 rounded"
                            />
                          </td>
                          <td className="px-4 py-2 font-mono text-sm">Schedule #{run.id}</td>
                          <td className="px-4 py-2">{run.semester}</td>
                          <td className="px-4 py-2">{formatRunScope(run)}</td>
                          <td className="px-4 py-2">
                            <SolverBadge type={run.solver_type} />
                          </td>
                          <td className="px-4 py-2">
                            <div className="flex flex-col items-start gap-2">
                              <StatusBadge status={run.status} />
                              {hasSolverError && (
                                <button
                                  type="button"
                                  onClick={(e) => {
                                    e.stopPropagation()
                                    toggleErrorRow(run.id)
                                  }}
                                  className="inline-flex items-center gap-1 text-sm font-medium text-red-700 hover:text-red-900 hover:underline"
                                  aria-expanded={isErrorExpanded}
                                  aria-controls={`solver-error-${run.id}`}
                                >
                                  {isErrorExpanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                                  Solver Error
                                </button>
                              )}
                            </div>
                          </td>
                          <td className="px-4 py-2">
                            {run.status === 'completed' && run.total_violations ? (
                              <button
                                onClick={(e) => handleShowViolations(run.id, e, 'violations')}
                                className="text-blue-600 hover:text-blue-800 hover:underline font-medium"
                                title="Click to view violations"
                              >
                                {run.total_violations}
                              </button>
                            ) : (
                              '-'
                            )}
                          </td>
                          <td className="px-4 py-2">
                            {(() => {
                              const points = Number((run as any)?.total_penalty_points)
                              if (run.status !== 'completed') return '-'
                              if (!Number.isFinite(points) || points <= 0) return '-'
                              return (
                                <button
                                  onClick={(e) => handleShowViolations(run.id, e, 'penalty')}
                                  className="text-blue-600 hover:text-blue-800 hover:underline font-medium"
                                  title="Click to view penalty points breakdown"
                                >
                                  {points}
                                </button>
                              )
                            })()}
                          </td>
                          <td className="px-4 py-2">
                            {run.solver_time_seconds?.toFixed(2) || '-'}
                          </td>
                          <td className="px-4 py-2 text-sm text-gray-600">
                            {formatPhilippineDate(run.created_at)}
                          </td>
                          <td className="px-4 py-2 text-right">
                            <button
                              onClick={(e) => {
                                e.stopPropagation()
                                handleDeleteRun(run.id)
                              }}
                              className="text-[color:var(--color-error)] hover:opacity-80 transition"
                              title="Delete schedule"
                            >
                              <Trash2 size={18} />
                            </button>
                          </td>
                        </tr>
                        {hasSolverError && isErrorExpanded && (
                          <tr id={`solver-error-${run.id}`} className="border-t bg-red-50/60">
                            <td colSpan={11} className="px-4 py-4">
                              <div className="rounded-lg border border-red-200 bg-white p-4">
                                <div className="mb-3 flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
                                  <div>
                                    <p className="font-semibold text-red-800">
                                      {showTechnicalError ? 'Technical solver error' : errorDisplay.title}
                                    </p>
                                    <p className="text-sm text-red-700">
                                      {showTechnicalError
                                        ? 'Raw backend message for admin troubleshooting.'
                                        : 'Simplified explanation for normal users.'}
                                    </p>
                                  </div>
                                  {isAdminView && (
                                    <button
                                      type="button"
                                      onClick={(e) => {
                                        e.stopPropagation()
                                        toggleTechnicalError(run.id)
                                      }}
                                      className="inline-flex items-center justify-center rounded-md border border-red-200 px-3 py-2 text-sm font-medium text-red-700 hover:bg-red-50"
                                    >
                                      {showTechnicalError ? 'Show Simplified View' : 'Show Technical Details'}
                                    </button>
                                  )}
                                </div>
                                <p className="whitespace-pre-wrap text-sm leading-6 text-gray-800">
                                  {showTechnicalError ? run.error_message : errorDisplay.message}
                                </p>
                                {!showTechnicalError && errorDisplay.causes.length > 0 && (
                                  <ul className="mt-3 list-disc space-y-1 pl-5 text-sm text-gray-700">
                                    {errorDisplay.causes.map((cause) => (
                                      <li key={cause}>{cause}</li>
                                    ))}
                                  </ul>
                                )}
                              </div>
                            </td>
                          </tr>
                        )}
                      </Fragment>
                    )
                  })}
                </tbody>
              </table>
              </div>
            </>
          )}
        </div>

        {/* Selected Run Schedules */}
        {selectedRun && (
          <div className="mt-8">
            <div className="flex flex-col md:flex-row md:items-center md:justify-between gap-3 mb-4">
              <div className="flex items-center gap-2">
                <span className="inline-flex h-9 w-9 items-center justify-center rounded-xl border border-blue-100 bg-blue-50 text-blue-700">
                  <Eye size={18} />
                </span>
                <h3 className="text-lg font-semibold">Schedule Preview (Schedule #{selectedRun})</h3>
              </div>
              <div className="self-end flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => navigate(`/dashboard/schedules?runId=${selectedRun}`)}
                  disabled={schedulesLoading || !canOpenSelectedRunInSchedules}
                  className="btn btn-view-schedule flex items-center gap-2"
                  title={
                    canOpenSelectedRunInSchedules
                      ? 'Open this schedule in the full schedules page'
                      : 'This run does not have a full schedule view yet'
                  }
                >
                  <Eye size={18} />
                  View Schedule
                </button>
                <button
                  type="button"
                  onClick={() => void downloadExcel()}
                  disabled={schedulesLoading}
                  className="inline-flex h-9 w-9 items-center justify-center rounded-md border border-transparent text-blue-600 transition hover:border-blue-200 hover:bg-blue-50 hover:text-blue-700 disabled:cursor-not-allowed disabled:opacity-50"
                  aria-label="Download Excel"
                  title="Download Excel"
                >
                  <Download size={18} />
                </button>
              </div>
            </div>

            {lookupError && (
              <div className="bg-red-50 border border-red-200 text-red-700 px-4 py-3 rounded-lg mb-4">
                {lookupError}
              </div>
            )}

            {schedulesError && (
              <div className="bg-red-50 border border-red-200 text-red-700 px-4 py-3 rounded-lg mb-4">
                {schedulesError}
              </div>
            )}

            {schedulesLoading || lookupLoading ? (
              <p className="text-gray-500">Loading schedules…</p>
            ) : runSchedules.length === 0 ? (
              <p className="text-gray-500">No schedules found for this schedule.</p>
            ) : (
              <div className="space-y-4">
                {previewGrouped.map((dept) => {
                  const deptExpanded = expandedPreviewGroups[dept.key] ?? false
                  return (
                    <div key={dept.key} className="rounded-lg border border-gray-200 bg-white px-4 py-3">
                      <button
                        type="button"
                        onClick={() => togglePreviewGroup(dept.key, false)}
                        className="w-full text-left"
                      >
                        <div className="flex items-center justify-between gap-3">
                          <div className="flex items-center gap-3">
                            {deptExpanded ? (
                              <ChevronDown size={20} className="text-gray-500" />
                            ) : (
                              <ChevronRight size={20} className="text-gray-500" />
                            )}
                            <Landmark size={20} className="text-blue-600" />
                            <div>
                              <div className="text-base font-semibold text-gray-800">{dept.department}</div>
                              <div className="text-xs text-gray-500">
                                {dept.years.length} year level(s) • {dept.offering_count} offering(s) • {dept.total_schedules} schedule(s)
                              </div>
                            </div>
                          </div>
                        </div>
                      </button>

                      {deptExpanded && (
                        <div className="mt-4 ml-6 space-y-4">
                          {dept.years.map((yr) => {
                            const yrExpanded = expandedPreviewGroups[yr.key] ?? false
                            return (
                              <div key={yr.key} className="border-l-2 border-l-purple-300 pl-4">
                                <button
                                  type="button"
                                  onClick={() => togglePreviewGroup(yr.key, false)}
                                  className="w-full text-left mb-3"
                                >
                                  <div className="flex items-center gap-2">
                                    {yrExpanded ? (
                                      <ChevronDown size={16} className="text-gray-400" />
                                    ) : (
                                      <ChevronRight size={16} className="text-gray-400" />
                                    )}
                                    <GraduationCap size={18} className="text-purple-600" />
                                    <span className="font-medium text-gray-700">Year {yr.year_level ?? 'N/A'}</span>
                                    <span className="text-xs text-gray-500">({yr.offering_count} offerings • {yr.items.length} schedules)</span>
                                  </div>
                                </button>

                                {yrExpanded && (
                                  <div className="overflow-x-auto rounded-lg border border-gray-200 bg-gray-50">
                                    <table className="w-full text-sm">
                                      <thead className="bg-gray-100">
                                        <tr>
                                          <th className="px-3 py-2 text-left">Course</th>
                                          <th className="px-3 py-2 text-left">Course Name</th>
                                          <th className="px-3 py-2 text-left">Pay Units</th>
                                          <th className="px-3 py-2 text-left">Section</th>
                                          <th className="px-3 py-2 text-left">Professor</th>
                                          <th className="px-3 py-2 text-left">Room</th>
                                          <th className="px-3 py-2 text-left">Sem</th>
                                          <th className="px-3 py-2 text-left">Day(s)</th>
                                          <th className="px-3 py-2 text-left">Start</th>
                                          <th className="px-3 py-2 text-left">End</th>
                                          <th className="px-3 py-2 text-left">Type</th>
                                          <th className="px-3 py-2 text-left">Source</th>
                                        </tr>
                                      </thead>
                                      <tbody>
                                        {yr.items.map((r) => (
                                          <tr key={r.schedule_id} className="border-t bg-white">
                                            <td className="px-3 py-2 font-mono text-xs text-slate-900">{r.course_code}</td>
                                            <td className="px-3 py-2">{r.course_name || '-'}</td>
                                            <td className="px-3 py-2">{r.pay_units ?? '-'}</td>
                                            <td className="px-3 py-2">{r.section || '-'}</td>
                                            <td className="px-3 py-2">{r.professor}</td>
                                            <td className="px-3 py-2">{r.room}</td>
                                            <td className="px-3 py-2">{r.semester ?? '-'}</td>
                                            <td className="px-3 py-2">{r.day_of_week}</td>
                                            <td className="px-3 py-2 font-mono text-xs whitespace-nowrap">{formatTime12(r.start_time)}</td>
                                            <td className="px-3 py-2 font-mono text-xs whitespace-nowrap">{formatTime12(r.end_time)}</td>
                                            <td className="px-3 py-2">{r.meeting_type || '-'}</td>
                                            <td className="px-3 py-2">{r.schedule_source || '-'}</td>
                                          </tr>
                                        ))}
                                      </tbody>
                                    </table>
                                  </div>
                                )}
                              </div>
                            )
                          })}
                        </div>
                      )}
                    </div>
                  )
                })}
              </div>
            )}
          </div>
        )}
      </div>

      {/* Violations Modal */}
      {showViolationsModal && (
        <div className="fixed inset-0 z-50 flex">
          {sidebarOpen ? <div className="hidden md:block w-72" /> : null}
          <div className="flex-1 bg-black/45 backdrop-blur-[2px] flex items-center justify-center">
            <div className="bg-white rounded-lg shadow-xl max-w-4xl w-full mx-4 max-h-[80vh] flex flex-col">
            <div className="flex items-center p-4 border-b">
              <div className="flex items-center gap-2">
                {violationsModalMode === 'penalty' ? (
                  <TrendingDown size={18} className="text-blue-600" aria-hidden="true" />
                ) : (
                  <AlertTriangle size={18} className="text-red-600" aria-hidden="true" />
                )}
                <h3 className="text-lg font-semibold">
                  {violationsModalMode === 'penalty' ? 'Penalty Points' : 'Violations'} for Schedule #{violationsData?.solver_run_id}
                </h3>
              </div>
            </div>

            <div className="p-4 overflow-y-auto flex-1">
              {violationsLoading ? (
                <div className="text-center py-8 text-gray-500">Loading details...</div>
              ) : (
                <>
                  {(!violationsData || !Array.isArray(violationsData?.violations)) && (
                    <div className="text-center py-8 text-gray-500">No data.</div>
                  )}

                  {violationsModalMode === 'penalty' && (
                    <div className="mb-6">
                      <div className="flex items-center gap-2 mb-3">
                        <Award size={16} className="text-amber-700" aria-hidden="true" />
                        <h4 className="font-semibold">Overall Points</h4>
                      </div>
                      <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
                        <div className="p-3 rounded-lg border border-amber-200 bg-amber-50">
                          <div className="text-sm text-amber-900">Maximum Points</div>
                          <div className="text-lg font-bold text-amber-900">
                            {Number(violationsData?.overall_max_penalty_points ?? 0) || 0}
                          </div>
                        </div>
                        <div className="p-3 rounded-lg border border-red-200 bg-red-50">
                          <div className="text-sm text-red-900">Penalty Points</div>
                          <div className="text-lg font-bold text-red-900">
                            {Number(violationsData?.overall_total_penalty_points ?? 0) || 0}
                          </div>
                        </div>
                      </div>
                    </div>
                  )}

                  {violationsModalMode === 'penalty' && (
                    <div className="mb-6">
                      {Array.isArray(violationsData?.course_reports) ? (() => {
                        const reports: any[] = Array.isArray(violationsData?.course_reports) ? violationsData.course_reports : []
                        const normalizedSearch = penaltyCourseSearch.trim().toLowerCase()

                        const programOptions: string[] = Array.from(
                          new Set<string>(
                            reports
                              .map((r: any) => {
                                const sid = Number(r?.schedule_id)
                                return penaltyProgramByScheduleId[sid] || 'Unknown Program'
                              })
                              .filter((v: string) => Boolean(v))
                          )
                        )
                        programOptions.sort((a, b) => a.localeCompare(b))

                        const filtered = reports.filter((r: any) => {
                          const courseCode = String(r?.course_code || '').trim()
                          const sid = Number(r?.schedule_id)
                          const program = penaltyProgramByScheduleId[sid] || 'Unknown Program'

                          const matchSearch = !normalizedSearch || courseCode.toLowerCase().includes(normalizedSearch)
                          const matchProgram = penaltyProgramFilter === 'all' || program === penaltyProgramFilter
                          return matchSearch && matchProgram
                        })

                        const join = (arr: any[]) => arr.map(String).join(', ')

                        return (
                          <>
                            <div className="mb-3 flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
                              <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:gap-3">
                                <input
                                  value={penaltyCourseSearch}
                                  onChange={(e) => setPenaltyCourseSearch(e.target.value)}
                                  placeholder="Search course…"
                                  className="w-full sm:w-[220px] px-3 py-2 border border-gray-300 rounded-lg text-sm"
                                />
                                <div className="flex items-center gap-2">
                                  <label className="text-sm text-gray-700 whitespace-nowrap">Program:</label>
                                  <select
                                    value={penaltyProgramFilter}
                                    onChange={(e) => setPenaltyProgramFilter(e.target.value)}
                                    className="px-3 py-2 border border-gray-300 rounded-lg text-sm min-w-[240px]"
                                  >
                                    <option value="all">All programs</option>
                                    {programOptions.map((p) => (
                                      <option key={`penalty-program-${p}`} value={p}>{p}</option>
                                    ))}
                                  </select>
                                </div>
                              </div>
                              <div className="text-xs text-gray-500">
                                {filtered.length} entr{filtered.length === 1 ? 'y' : 'ies'}
                              </div>
                            </div>

                            {filtered.length === 0 ? (
                              <div className="text-sm text-gray-500">No entries for the selected course.</div>
                            ) : (
                              <div className="border rounded-lg overflow-hidden">
                                <div className="overflow-x-auto">
                                  <table className="w-full table-fixed text-sm">
                                    <thead className="bg-gray-100">
                                      <tr>
                                        <th className="px-3 py-2 text-left w-[110px]">Course</th>
                                        <th className="px-3 py-2 text-left w-[120px]">Day</th>
                                        <th className="px-3 py-2 text-left w-[140px]">Time</th>
                                        <th className="px-3 py-2 text-left w-[80px]">Type</th>
                                        <th className="px-3 py-2 text-left w-[180px]">HC Violations</th>
                                        <th className="px-3 py-2 text-left w-[180px]">SC Violations</th>
                                        <th className="px-3 py-2 text-left w-[80px]">Points</th>
                                      </tr>
                                    </thead>
                                    <tbody>
                                      {filtered.map((r: any) => {
                                        const vHC = Array.isArray(r?.violated_hc) ? r.violated_hc : []
                                        const vSC = Array.isArray(r?.violated_sc) ? r.violated_sc : []
                                        const points = Number(r?.total_penalty_points ?? 0)
                                        const hcText = vHC.length ? join(vHC) : '-'
                                        const scText = vSC.length ? join(vSC) : '-'

                                        const hasViolations = (vHC.length + vSC.length) > 0 || (Number.isFinite(points) && points > 0)

                                        const dayText = String(r?.day_of_week || '')
                                        const timeText = formatTimeRange12(r?.start_time, r?.end_time)
                                        const typeText = String(r?.meeting_type || '-')

                                        return (
                                          <tr
                                            key={String(r?.schedule_id || '')}
                                            className={
                                              `border-t hover:bg-gray-50 ` +
                                              (hasViolations ? 'bg-red-100 border-l-4 border-l-red-500' : '')
                                            }
                                          >
                                            <td className="px-3 py-2 font-mono text-xs truncate" title={String(r?.course_code || '')}>{String(r?.course_code || '')}</td>
                                            <td className="px-3 py-2 whitespace-nowrap" title={dayText}>{dayText}</td>
                                            <td className="px-3 py-2 font-mono text-xs whitespace-nowrap" title={timeText}>{timeText}</td>
                                            <td className="px-3 py-2 whitespace-nowrap" title={typeText}>{typeText}</td>
                                            <td className="px-3 py-2 font-mono text-xs text-red-700 truncate" title={hcText}>{hcText}</td>
                                            <td className="px-3 py-2 font-mono text-xs text-yellow-800 truncate" title={scText}>{scText}</td>
                                            <td className="px-3 py-2">
                                              <span
                                                className={
                                                  'inline-flex min-w-[3rem] justify-center rounded-md border px-2 py-0.5 text-xs font-semibold ' +
                                                  (Number.isFinite(points) && points > 0
                                                    ? 'border-red-300 bg-red-200 text-red-800'
                                                    : 'border-green-200 bg-green-50 text-green-700')
                                                }
                                              >
                                                {isNaN(points) ? 0 : points}
                                              </span>
                                            </td>
                                          </tr>
                                        )
                                      })}
                                    </tbody>
                                  </table>
                                </div>
                              </div>
                            )}
                          </>
                        )
                      })() : (
                        <div className="text-sm text-gray-500">Backend didn&apos;t return per-course constraint report.</div>
                      )}
                    </div>
                  )}

                  {violationsModalMode === 'violations' && (() => {
                    const allViolations = Array.isArray(violationsData?.violations) ? violationsData.violations : []
                    if (!allViolations.length) {
                      return <div className="text-center py-4 text-gray-500">No violations found.</div>
                    }
                    const allSummary = Array.isArray(violationsData?.summary) ? violationsData.summary : []
                    const isHard = (constraintType: any, ruleCode?: any) => {
                      const ct = String(constraintType || '').trim().toLowerCase()
                      if (ct === 'hard') return true
                      if (ct === 'soft') return false
                      // Fallback for legacy/missing constraint_type payloads.
                      return /^hc\d+$/i.test(String(ruleCode || '').trim())
                    }

                    const normalizedSearch = violationSearch.trim().toLowerCase()
                    const summaryByRule = new Map<string, any>(
                      allSummary.map((s: any) => [String(s?.rule_code || '').trim(), s])
                    )

                    const ruleOptions: Array<{ rule_code: string; rule_name: string }> = Array.from(
                      new Map<string, { rule_code: string; rule_name: string }>(
                        allViolations
                          .map((v: any) => {
                            const ruleCode = String(v?.rule_code || '').trim()
                            if (!ruleCode) return null
                            return [
                              ruleCode,
                              {
                                rule_code: ruleCode,
                                rule_name: String(v?.rule_name || '').trim(),
                              },
                            ] as const
                          })
                          .filter(Boolean) as Array<readonly [string, { rule_code: string; rule_name: string }]>
                      ).values()
                    ).sort((a, b) => compareViolationText(a.rule_code, b.rule_code))

                    const dayOptions: string[] = Array.from(
                      new Set<string>(
                        allViolations
                          .map((v: any) => String(v?.day_of_week || '').trim())
                          .filter(Boolean)
                      )
                    ).sort((a, b) => {
                      const orderDelta = getViolationDayOrder(a) - getViolationDayOrder(b)
                      if (orderDelta !== 0) return orderDelta
                      return compareViolationText(a, b)
                    })

                    const filteredViolations = allViolations.filter((v: any) => {
                      const ruleCode = String(v?.rule_code || '').trim()
                      const ruleName = String(v?.rule_name || '').trim()
                      const courseCode = String(v?.course_code || '').trim()
                      const dayText = String(v?.day_of_week || '').trim()
                      const details = String(v?.violation_details || '').trim()

                      const matchSearch =
                        !normalizedSearch ||
                        [ruleCode, ruleName, courseCode, dayText, details].some((value) =>
                          value.toLowerCase().includes(normalizedSearch)
                        )

                      const matchRule = violationRuleFilter === 'all' || ruleCode === violationRuleFilter
                      const matchDay = violationDayFilter === 'all' || dayText === violationDayFilter

                      return matchSearch && matchRule && matchDay
                    })

                    const sortedViolations = [...filteredViolations].sort((left: any, right: any) => {
                      if (violationSort === 'course') {
                        return (
                          compareViolationText(left?.course_code, right?.course_code) ||
                          compareViolationText(left?.rule_code, right?.rule_code) ||
                          (getViolationDayOrder(left?.day_of_week) - getViolationDayOrder(right?.day_of_week)) ||
                          (getViolationTimeOrder(left?.violation_start_time ?? left?.start_time) - getViolationTimeOrder(right?.violation_start_time ?? right?.start_time))
                        )
                      }

                      if (violationSort === 'day_time') {
                        return (
                          (getViolationDayOrder(left?.day_of_week) - getViolationDayOrder(right?.day_of_week)) ||
                          (getViolationTimeOrder(left?.violation_start_time ?? left?.start_time) - getViolationTimeOrder(right?.violation_start_time ?? right?.start_time)) ||
                          compareViolationText(left?.course_code, right?.course_code) ||
                          compareViolationText(left?.rule_code, right?.rule_code)
                        )
                      }

                      if (violationSort === 'points_desc') {
                        return (
                          (Number(right?.penalty_points ?? 0) - Number(left?.penalty_points ?? 0)) ||
                          compareViolationText(left?.rule_code, right?.rule_code) ||
                          compareViolationText(left?.course_code, right?.course_code) ||
                          (getViolationDayOrder(left?.day_of_week) - getViolationDayOrder(right?.day_of_week)) ||
                          (getViolationTimeOrder(left?.violation_start_time ?? left?.start_time) - getViolationTimeOrder(right?.violation_start_time ?? right?.start_time))
                        )
                      }

                      return (
                        compareViolationText(left?.rule_code, right?.rule_code) ||
                        compareViolationText(left?.course_code, right?.course_code) ||
                        (getViolationDayOrder(left?.day_of_week) - getViolationDayOrder(right?.day_of_week)) ||
                        (getViolationTimeOrder(left?.violation_start_time ?? left?.start_time) - getViolationTimeOrder(right?.violation_start_time ?? right?.start_time))
                      )
                    })

                    const buildSummary = (items: any[]) =>
                      Array.from(
                        items.reduce((grouped: Map<string, any>, violation: any) => {
                          const ruleCode = String(violation?.rule_code || '').trim() || 'Unknown'
                          const existing = grouped.get(ruleCode)
                          if (existing) {
                            existing.count += 1
                            return grouped
                          }

                          const summaryMatch = summaryByRule.get(ruleCode)
                          grouped.set(ruleCode, {
                            rule_code: ruleCode,
                            rule_name: String(violation?.rule_name || summaryMatch?.rule_name || '').trim() || 'Unknown rule',
                            constraint_type: violation?.constraint_type ?? summaryMatch?.constraint_type,
                            penalty_points: Number(summaryMatch?.penalty_points ?? violation?.penalty_points ?? 0) || 0,
                            count: 1,
                          })
                          return grouped
                        }, new Map<string, any>()).values()
                      ).sort((a: any, b: any) =>
                        (Number(b?.count ?? 0) - Number(a?.count ?? 0)) ||
                        compareViolationText(a?.rule_code, b?.rule_code)
                      )

                    const hardViolations = sortedViolations.filter((v: any) => isHard(v.constraint_type, v.rule_code))
                    const softViolations = sortedViolations.filter((v: any) => !isHard(v.constraint_type, v.rule_code))
                    const hardSummary = buildSummary(hardViolations)
                    const softSummary = buildSummary(softViolations)
                    const hasActiveFilters =
                      Boolean(normalizedSearch) ||
                      violationRuleFilter !== 'all' ||
                      violationDayFilter !== 'all' ||
                      violationSort !== 'rule'

                    return (
                      <>
                        <div className="mb-4 flex flex-col gap-3 xl:flex-row xl:items-center xl:justify-between">
                          <div className="flex flex-col gap-2 lg:flex-row lg:flex-wrap lg:items-center lg:gap-3">
                            <input
                              value={violationSearch}
                              onChange={(e) => setViolationSearch(e.target.value)}
                              placeholder="Search rule, course, details..."
                              className="w-full lg:w-[260px] px-3 py-2 border border-gray-300 rounded-lg text-sm"
                            />
                            <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap sm:items-center sm:gap-3">
                              <div className="flex items-center gap-2">
                                <label className="text-sm text-gray-700 whitespace-nowrap">Rule:</label>
                                <select
                                  value={violationRuleFilter}
                                  onChange={(e) => setViolationRuleFilter(e.target.value)}
                                  className="px-3 py-2 border border-gray-300 rounded-lg text-sm min-w-[170px]"
                                >
                                  <option value="all">All rules</option>
                                  {ruleOptions.map((rule) => (
                                    <option key={`violation-rule-${rule.rule_code}`} value={rule.rule_code}>
                                      {rule.rule_code}
                                    </option>
                                  ))}
                                </select>
                              </div>
                              <div className="flex items-center gap-2">
                                <label className="text-sm text-gray-700 whitespace-nowrap">Day:</label>
                                <select
                                  value={violationDayFilter}
                                  onChange={(e) => setViolationDayFilter(e.target.value)}
                                  className="px-3 py-2 border border-gray-300 rounded-lg text-sm min-w-[150px]"
                                >
                                  <option value="all">All days</option>
                                  {dayOptions.map((day) => (
                                    <option key={`violation-day-${day}`} value={day}>
                                      {day}
                                    </option>
                                  ))}
                                </select>
                              </div>
                              <div className="flex items-center gap-2">
                                <label className="text-sm text-gray-700 whitespace-nowrap">Sort:</label>
                                <select
                                  value={violationSort}
                                  onChange={(e) => setViolationSort(e.target.value as ViolationSortValue)}
                                  className="px-3 py-2 border border-gray-300 rounded-lg text-sm min-w-[170px]"
                                >
                                  {VIOLATION_SORT_OPTIONS.map((option) => (
                                    <option key={`violation-sort-${option.value}`} value={option.value}>
                                      {option.label}
                                    </option>
                                  ))}
                                </select>
                              </div>
                            </div>
                          </div>
                          <div className="flex items-center justify-between gap-3 sm:justify-end">
                            <div className="text-xs text-gray-500">
                              {sortedViolations.length} of {allViolations.length} violation(s)
                            </div>
                            <button
                              type="button"
                              onClick={() => {
                                setViolationSearch('')
                                setViolationRuleFilter('all')
                                setViolationDayFilter('all')
                                setViolationSort('rule')
                              }}
                              disabled={!hasActiveFilters}
                              className="px-3 py-2 text-sm font-medium text-gray-700 border border-gray-300 rounded-lg disabled:opacity-50 disabled:cursor-not-allowed hover:bg-gray-50"
                            >
                              Clear filters
                            </button>
                          </div>
                        </div>

                        {sortedViolations.length === 0 && (
                          <div className="mb-6 rounded-lg border border-dashed border-gray-300 bg-gray-50 px-4 py-6 text-center text-sm text-gray-500">
                            No violations match the current filters.
                          </div>
                        )}

                        <div className="mb-6">
                          <div className="flex items-center justify-between mb-3">
                            <div className="flex items-center gap-2">
                              <Shapes size={16} className="text-red-700" aria-hidden="true" />
                              <h4 className="font-semibold text-red-700">Hard Constraints</h4>
                            </div>
                            <span className="text-xs text-gray-500">{hardViolations.length} violation(s)</span>
                          </div>

                          {hardSummary.length > 0 && (
                            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-2 mb-3">
                              {hardSummary.map((s: any) => (
                                <div key={s.rule_code} className="p-3 rounded-lg border bg-red-50 border-red-200">
                                  <div className="font-mono text-sm font-semibold">
                                    {s.rule_code}
                                    <span className="ml-2 px-2 py-0.5 rounded text-xs bg-red-200 text-red-800">hard</span>
                                  </div>
                                  <div className="text-sm text-gray-700">{s.rule_name}</div>
                                  <div className="text-lg font-bold mt-1">{s.count} violation(s)</div>
                                </div>
                              ))}
                            </div>
                          )}

                          {hardViolations.length > 0 ? (
                            <div className="overflow-x-auto border rounded-lg">
                              <table className="w-full text-sm">
                                <thead className="bg-gray-100">
                                  <tr>
                                    <th className="px-3 py-2 text-left">Rule</th>
                                    <th className="px-3 py-2 text-left">Course</th>
                                    <th className="px-3 py-2 text-left">Day</th>
                                    <th className="px-3 py-2 text-left">Time</th>
                                    <th className="px-3 py-2 text-left">Points</th>
                                    <th className="px-3 py-2 text-left">Details</th>
                                  </tr>
                                </thead>
                                <tbody>
                                  {hardViolations.map((v: any, idx: number) => (
                                    <tr key={`hard-${String(v?.violation_id ?? idx)}`} className="border-t hover:bg-gray-50">
                                      <td className="px-3 py-2">
                                        <div className="font-mono">{v.rule_code}</div>
                                        {String(v.rule_name || '').trim() && (
                                          <div className="text-xs text-gray-500">{v.rule_name}</div>
                                        )}
                                      </td>
                                      <td className="px-3 py-2">{v.course_code}</td>
                                      <td className="px-3 py-2">{v.day_of_week}</td>
                                      <td className="px-3 py-2 font-mono text-xs">
                                        {formatTimeRange12(v.violation_start_time ?? v.start_time, v.violation_end_time ?? v.end_time)}
                                      </td>
                                      <td className="px-3 py-2 font-mono text-xs">{Number(v.penalty_points ?? 0) || 0}</td>
                                      <td className="px-3 py-2 text-gray-600 max-w-xs truncate" title={v.violation_details}>
                                        {v.violation_details}
                                      </td>
                                    </tr>
                                  ))}
                                </tbody>
                              </table>
                            </div>
                          ) : (
                            <div className="text-sm text-gray-500">No hard-constraint violations.</div>
                          )}
                        </div>

                        <div>
                          <div className="flex items-center justify-between mb-3">
                            <div className="flex items-center gap-2">
                              <Shapes size={16} className="text-yellow-800" aria-hidden="true" />
                              <h4 className="font-semibold text-yellow-800">Soft Constraints</h4>
                            </div>
                            <span className="text-xs text-gray-500">{softViolations.length} violation(s)</span>
                          </div>

                          {softSummary.length > 0 && (
                            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-2 mb-3">
                              {softSummary.map((s: any) => (
                                <div key={s.rule_code} className="p-3 rounded-lg border bg-yellow-50 border-yellow-200">
                                  <div className="font-mono text-sm font-semibold">
                                    {s.rule_code}
                                    <span className="ml-2 px-2 py-0.5 rounded text-xs bg-yellow-200 text-yellow-800">soft</span>
                                  </div>
                                  <div className="text-sm text-gray-700">{s.rule_name}</div>
                                  <div className="text-lg font-bold mt-1">{s.count} violation(s)</div>
                                </div>
                              ))}
                            </div>
                          )}

                          {softViolations.length > 0 ? (
                            <div className="overflow-x-auto border rounded-lg">
                              <table className="w-full text-sm">
                                <thead className="bg-gray-100">
                                  <tr>
                                    <th className="px-3 py-2 text-left">Rule</th>
                                    <th className="px-3 py-2 text-left">Course</th>
                                    <th className="px-3 py-2 text-left">Day</th>
                                    <th className="px-3 py-2 text-left">Time</th>
                                    <th className="px-3 py-2 text-left">Points</th>
                                    <th className="px-3 py-2 text-left">Details</th>
                                  </tr>
                                </thead>
                                <tbody>
                                  {softViolations.map((v: any, idx: number) => (
                                    <tr key={`soft-${String(v?.violation_id ?? idx)}`} className="border-t hover:bg-gray-50">
                                      <td className="px-3 py-2">
                                        <div className="font-mono">{v.rule_code}</div>
                                        {String(v.rule_name || '').trim() && (
                                          <div className="text-xs text-gray-500">{v.rule_name}</div>
                                        )}
                                      </td>
                                      <td className="px-3 py-2">{v.course_code}</td>
                                      <td className="px-3 py-2">{v.day_of_week}</td>
                                      <td className="px-3 py-2 font-mono text-xs">
                                        {formatTimeRange12(v.violation_start_time ?? v.start_time, v.violation_end_time ?? v.end_time)}
                                      </td>
                                      <td className="px-3 py-2 font-mono text-xs">{Number(v.penalty_points ?? 0) || 0}</td>
                                      <td className="px-3 py-2 text-gray-600 max-w-xs truncate" title={v.violation_details}>
                                        {v.violation_details}
                                      </td>
                                    </tr>
                                  ))}
                                </tbody>
                              </table>
                            </div>
                          ) : (
                            <div className="text-sm text-gray-500">No soft-constraint violations.</div>
                          )}
                        </div>
                      </>
                    )
                  })()}
                </>
              )}
            </div>

            <div className="p-4 border-t flex justify-end">
              <button
                onClick={() => setShowViolationsModal(false)}
                className="btn btn-secondary"
              >
                Close
              </button>
            </div>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

// Helper component for solver type badge
function SolverBadge({ type }: { type?: string }) {
  const typeConfig: Record<string, { bg: string; text: string; label: string }> = {
    asp: { bg: 'bg-purple-100', text: 'text-purple-800', label: 'ASP' },
    lp: { bg: 'bg-green-100', text: 'text-green-800', label: 'LP' },
  }

  const config = typeConfig[type || 'lp'] || typeConfig.lp

  return (
    <span className={`px-3 py-1 rounded-full text-sm font-medium ${config.bg} ${config.text}`}>
      {config.label}
    </span>
  )
}
function StatusBadge({ status }: { status: string }) {
  const statusConfig: Record<string, { bg: string; text: string }> = {
    pending: { bg: 'bg-yellow-100', text: 'text-yellow-800' },
    running: { bg: 'bg-blue-100', text: 'text-blue-800' },
    completed: { bg: 'bg-green-100', text: 'text-green-800' },
    failed: { bg: 'bg-red-100', text: 'text-red-800' },
  }

  const config = statusConfig[status] || statusConfig.pending

  return (
    <span className={`px-3 py-1 rounded-full text-sm font-medium ${config.bg} ${config.text}`}>
      {status.charAt(0).toUpperCase() + status.slice(1)}
    </span>
  )
}
