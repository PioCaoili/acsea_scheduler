import { useEffect, useMemo, useState } from 'react'
import DataTable, { Column } from '../components/DataTable'
import FormModal, { FormField } from '../components/FormModal'
import BulkEditModal from '../components/BulkEditModal'
import { courseAPI, departmentAPI, offeringAPI, professorAPI, timeslotAPI } from '../api/endpoints'
import { Course, Department, Professor, Timeslot } from '../api/types'
import { BookOpen, Clock } from 'lucide-react'
import { useUIStore } from '../store'
import { getChairModeDepartmentIdsFromDepartments, getDefaultDepartmentIdForChairMode } from '../utils/chairMode'
import { formatTimeRange12 } from '../utils/timeFormat'

type CourseTimeslotRow = {
  id: number
  timeslot_id: number
  meeting_type: 'lecture' | 'lab'
  is_required: boolean
  created_at: string
}

type PatternKey = 'standard' | 'three' | 'paired' | 'block'
type AddMeetingType = 'lecture' | 'lab' | 'combined'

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

export default function CourseTimeslots() {
  const chairMode = useUIStore((s) => s.chairMode)
  const [courses, setCourses] = useState<Course[]>([])
  const [departments, setDepartments] = useState<Department[]>([])
  const [professors, setProfessors] = useState<Professor[]>([])
  const [timeslots, setTimeslots] = useState<Timeslot[]>([])
  const [courseSearch, setCourseSearch] = useState('')

  const allowedDepartmentIds = useMemo(
    () => getChairModeDepartmentIdsFromDepartments(chairMode, departments),
    [chairMode, departments]
  )
  const [selectedCourseId, setSelectedCourseId] = useState<number | ''>('')
  const [selectedDepartmentId, setSelectedDepartmentId] = useState<string | ''>('')
  const [selectedYearLevel, setSelectedYearLevel] = useState<number | ''>('')

  const [academicYear, setAcademicYear] = useState<number>(new Date().getFullYear())
  const [semester, setSemester] = useState<'all' | 1 | 2>('all')
  const [isDetectingAcademicYear, setIsDetectingAcademicYear] = useState(false)
  const [teachingProfessorNames, setTeachingProfessorNames] = useState<string[]>([])
  const [departmentCourseIds, setDepartmentCourseIds] = useState<Set<number> | null>(null)

  const [termOfferings, setTermOfferings] = useState<any[]>([])
  const [termOfferingCourseIds, setTermOfferingCourseIds] = useState<Set<number> | null>(null)

  const [rows, setRows] = useState<CourseTimeslotRow[]>([])
  const [isLoading, setIsLoading] = useState(false)
  const [error, setError] = useState('')

  const [showModal, setShowModal] = useState(false)
  const [editingId, setEditingId] = useState<number | null>(null)
  const [formValues, setFormValues] = useState<Record<string, any>>({})
  const [formError, setFormError] = useState('')

  const [bulkShowModal, setBulkShowModal] = useState(false)
  const [bulkIds, setBulkIds] = useState<number[]>([])
  const [bulkError, setBulkError] = useState('')

  const normalizeList = (data: any): any[] => {
    if (!data) return []
    if (Array.isArray(data)) return data
    if (Array.isArray(data.items)) return data.items
    return []
  }

  useEffect(() => {
    void loadLookups()
  }, [])

  useEffect(() => {
    setSelectedDepartmentId((previous) => {
      if (chairMode === 'all') return previous
      if (previous && allowedDepartmentIds.includes(previous)) return previous
      const defaultDepartmentId = getDefaultDepartmentIdForChairMode(chairMode, departments)
      // Use "All Programs" (scoped) when role covers multiple departments.
      return defaultDepartmentId ?? ''
    })
    // If a previous course selection is now out-of-scope, clear it.
    setSelectedCourseId('')
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [allowedDepartmentIds, chairMode, departments])

  const durationSortKey = (hours: number | null | undefined): number => {
    if (hours === null || hours === undefined || !Number.isFinite(hours)) return 10_000
    // Prefer common buckets first (matches how users think about meeting blocks).
    const preferred = [1.5, 3, 2, 1]
    const idx = preferred.findIndex((x) => Math.abs(x - Number(hours)) <= 0.01)
    if (idx >= 0) return idx
    // Then by ascending duration.
    return 100 + Number(hours)
  }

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
  useEffect(() => {
    void loadTermOfferings(academicYear, semester)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [academicYear, semester, selectedDepartmentId, allowedDepartmentIds])

  useEffect(() => {
    void detectAcademicYearFromOfferings()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedDepartmentId, allowedDepartmentIds])

  useEffect(() => {
    void loadDepartmentCourseIds(selectedDepartmentId)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedDepartmentId])

  useEffect(() => {
    if (!selectedCourseId) {
      setRows([])
      setTeachingProfessorNames([])
      return
    }
    void loadCourseRequirements(Number(selectedCourseId))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedCourseId])

  useEffect(() => {
    if (!selectedCourseId) {
      setTeachingProfessorNames([])
      return
    }
    void loadTeachingProfessors(Number(selectedCourseId), academicYear, semester)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedCourseId, academicYear, semester, professors])

  const semesterLabel = (sem: 'all' | 1 | 2): string => {
    if (sem === 'all') return 'All Semesters'
    return sem === 1 ? 'First Semester' : 'Second Semester'
  }

  const loadLookups = async () => {
    try {
      setIsLoading(true)
      setError('')
      const [cs, tss] = await Promise.all([
        courseAPI.list(0, 5000),
        timeslotAPI.list(0, 5000),
      ])

      const [deps, profs] = await Promise.all([
        departmentAPI.list(0, 5000),
        professorAPI.list(0, 5000),
      ])

      setCourses(normalizeList(cs) as Course[])
      setTimeslots(normalizeList(tss) as Timeslot[])
      setDepartments(normalizeList(deps) as Department[])
      setProfessors(normalizeList(profs) as Professor[])
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to load courses/timeslots'
      setError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const detectAcademicYearFromOfferings = async () => {
    try {
      setIsDetectingAcademicYear(true)
      // No server-side ordering; pull a bounded set and pick max academic_year.
      const filters: any = {}
      if (selectedDepartmentId) {
        filters.department_id = selectedDepartmentId
      } else if (allowedDepartmentIds.length > 0) {
        filters.department_ids = allowedDepartmentIds
      }
      const data = await offeringAPI.list(0, 20000, filters)
      const items = normalizeList(data)
      const years = items
        .map((o: any) => Number(o?.academic_year))
        .filter((x: any) => Number.isFinite(x) && x > 0) as number[]
      if (years.length === 0) {
        return
      }

      // Prefer the most recent year found in-scope.
      const maxAy = Math.max(...years)
      setAcademicYear((prev) => {
        if (prev === maxAy) return prev

        // If the selected course no longer matches the detected term scope, clear it.
        setSelectedCourseId('')
        setTeachingProfessorNames([])
        setRows([])
        return maxAy
      })
    } catch {
      // Fall back to local year; keep UI functional.
    } finally {
      setIsDetectingAcademicYear(false)
    }
  }

  const loadTermOfferings = async (ay: number, sem: 'all' | 1 | 2) => {
    try {
      // Offerings are the "basis" for scheduling; course-timeslot restrictions only
      // matter when the course is actually offered in the selected term.
      const filters: any = { academic_year: ay }
      if (sem !== 'all') filters.semester = sem

      if (selectedDepartmentId) {
        filters.department_id = selectedDepartmentId
      } else if (allowedDepartmentIds.length > 0) {
        filters.department_ids = allowedDepartmentIds
      }

      const data = await offeringAPI.list(0, 20000, filters)
      const items = normalizeList(data)

      // If there are no offerings for the selected term, don't hide all courses.
      // (An empty Set would filter out everything and make the Course dropdown look broken.)
      if (items.length === 0) {
        setTermOfferings([])
        setTermOfferingCourseIds(null)
        return
      }

      setTermOfferings(items)
      setTermOfferingCourseIds(
        new Set(items.map((o: any) => Number(o?.course_id)).filter((x: any) => Number.isFinite(x)))
      )
    } catch {
      // Don't block the page; fall back to showing all courses.
      setTermOfferings([])
      setTermOfferingCourseIds(null)
    }
  }

  const loadDepartmentCourseIds = async (departmentId: string | '') => {
    const effectiveDepartmentIds = departmentId
      ? [departmentId]
      : (allowedDepartmentIds.length > 0 ? allowedDepartmentIds : [])

    if (effectiveDepartmentIds.length === 0) {
      setDepartmentCourseIds(null)
      return
    }

    try {
      setIsLoading(true)
      setError('')

      const results = await Promise.all(effectiveDepartmentIds.map((id) => departmentAPI.getCourses(id)))
      const ids = new Set<number>()
      for (const res of results) {
        const items = normalizeList(res)
        for (const c of items) {
          const courseId = Number((c as any).course_id ?? (c as any).id)
          if (Number.isFinite(courseId)) ids.add(courseId)
        }
      }

      setDepartmentCourseIds(ids)
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to load program courses'
      setError(message)
      setDepartmentCourseIds(null)
    } finally {
      setIsLoading(false)
    }
  }

  const loadTeachingProfessors = async (courseId: number, ay: number, sem: 'all' | 1 | 2) => {
    try {
      const filters: any = { academic_year: ay, course_id: courseId }
      if (sem !== 'all') filters.semester = sem
      if (selectedDepartmentId) {
        filters.department_id = selectedDepartmentId
      } else if (allowedDepartmentIds.length > 0) {
        filters.department_ids = allowedDepartmentIds
      }
      const data = await offeringAPI.list(0, 10000, filters)
      const offerings = normalizeList(data)
      const ids = Array.from(
        new Set(
          offerings
            .map((o: any) => (o?.professor_id === null || o?.professor_id === undefined ? null : Number(o.professor_id)))
            .filter((x: any) => Number.isFinite(x))
        )
      ) as number[]

      if (ids.length === 0) {
        setTeachingProfessorNames([])
        return
      }

      const profById = new Map<number, string>((professors || []).map((p) => [p.id, p.professor_name]))
      setTeachingProfessorNames(ids.map((id) => profById.get(id) || `Professor #${id}`))
    } catch {
      // Keep UI resilient: instructor display is contextual and should not block timeslot CRUD.
      setTeachingProfessorNames([])
    }
  }

  const departmentsSorted = useMemo(() => {
    const list = [...(departments || [])]
      .filter((d) => allowedDepartmentIds.length === 0 || allowedDepartmentIds.includes(String(d.id)))
    list.sort((a, b) => a.department_code.localeCompare(b.department_code))
    return list
  }, [allowedDepartmentIds, departments])

  const filteredCourses = useMemo(() => {
    const list = [...(courses || [])]
      .filter((c) => {
        if (departmentCourseIds && !departmentCourseIds.has(c.id)) return false
        if (termOfferingCourseIds && !termOfferingCourseIds.has(c.id)) return false
        if (selectedYearLevel && c.year_level !== Number(selectedYearLevel)) return false
        return true
      })

    list.sort((a, b) => a.course_code.localeCompare(b.course_code))
    return list
  }, [courses, departmentCourseIds, termOfferingCourseIds, selectedYearLevel])

  const searchedCourses = useMemo(() => {
    const query = String(courseSearch || '').trim().toLowerCase()
    if (!query) return filteredCourses

    const selectedId = Number(selectedCourseId)
    return filteredCourses.filter((course) => {
      if (Number.isFinite(selectedId) && course.id === selectedId) return true
      return (
        String(course.course_code || '').toLowerCase().includes(query) ||
        String(course.course_name || '').toLowerCase().includes(query)
      )
    })
  }, [courseSearch, filteredCourses, selectedCourseId])

  const selectedCourse = useMemo(() => {
    if (!selectedCourseId) return null
    const id = Number(selectedCourseId)
    return courses.find((c) => c.id === id) || null
  }, [courses, selectedCourseId])

  const isThreePlusThreeCourse = useMemo(() => {
    return Number(selectedCourse?.lecture_hours || 0) === 3 && Number(selectedCourse?.lab_hours || 0) === 3
  }, [selectedCourse])

  const termOfferingsForSelectedCourse = useMemo(() => {
    if (!selectedCourseId) return []
    const id = Number(selectedCourseId)
    return (termOfferings || []).filter((o: any) => Number(o?.course_id) === id)
  }, [termOfferings, selectedCourseId])

  const baseSlotHours = useMemo(() => {
    const ds = (timeslots || [])
      .map((t) => Number((t as any).duration_hours))
      .filter((x) => Number.isFinite(x) && x > 0)
    if (ds.length === 0) return null
    return Math.min(...ds)
  }, [timeslots])

  const effectiveLectureHours = useMemo(() => {
    const c = selectedCourse
    if (!c) return 0
    const units = Number((c as any).units ?? 0) || 0
    const payUnits = Number((c as any).pay_units ?? 0) || 0
    const basisUnits = payUnits > 0 ? payUnits : units
    const lectureHours = Number(c.lecture_hours ?? 0) || 0
    const labHours = Number(c.lab_hours ?? 0) || 0

    // Prefer the explicit course lecture-hours definition when present so the
    // UI can expose patterns like 6h -> 3h + 3h paired meetings correctly.
    // Only fall back to pay_units/units when lecture hours are not seeded.
    if (lectureHours <= 0) {
      if (labHours > 0) return 0
      return basisUnits
    }

    return lectureHours
  }, [selectedCourse])

  const meetingTypeOptionsForSelectedCourse = useMemo(() => {
    const c = selectedCourse
    if (!c) {
      return [
        { value: 'lecture', label: 'Lecture' },
        { value: 'lab', label: 'Lab' },
      ]
    }

    const lectureOk = Number(effectiveLectureHours) > 0
    const labOk = Number(c.lab_hours || 0) > 0

    if (Number(c.lecture_hours || 0) === 3 && Number(c.lab_hours || 0) === 3) {
      return [{ value: 'combined' as const, label: 'Lecture + Lab Pair (3h + 3h)' }]
    }

    const opts: Array<{ value: AddMeetingType; label: string }> = []
    if (lectureOk) opts.push({ value: 'lecture', label: 'Lecture' })
    if (labOk) opts.push({ value: 'lab', label: 'Lab' })
    return opts.length ? opts : [{ value: 'lecture', label: 'Lecture' }]
  }, [selectedCourse, effectiveLectureHours])

  const lectureNeedsDouble = useMemo(() => {
    if (!baseSlotHours) return false
    return Number(effectiveLectureHours) >= 2 * Number(baseSlotHours) - 1e-6
  }, [effectiveLectureHours, baseSlotHours])

  const coursesByYearLevel = useMemo(() => {
    const groups = new Map<number, Course[]>()
    for (const c of searchedCourses) {
      const y = Number(c.year_level || 0)
      if (!groups.has(y)) groups.set(y, [])
      groups.get(y)!.push(c)
    }
    return Array.from(groups.entries()).sort((a, b) => a[0] - b[0])
  }, [searchedCourses])

  const timeslotsById = useMemo(() => {
    return Object.fromEntries((timeslots || []).map((t) => [t.id, t])) as Record<number, Timeslot>
  }, [timeslots])

  const pairedTimeslotOptions = useMemo((): Array<{
    value: string
    label: string
    timeslotIds: [number, number]
    durationHours: number | null
    daysKey: string
  }> => {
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
    }> = []
    for (const [timeKey, byDay] of byTime.entries()) {
      for (const spec of pairSpecs) {
        const a = byDay.get(spec.a)
        const b = byDay.get(spec.b)
        if (!a || !b) continue
        const durA = Number((a as any).duration_hours)
        const value = `${spec.a}__${spec.b}__${timeKey}`
        const daysKey = `${spec.a}__${spec.b}`
        options.push({
          value,
          label: `${spec.a}/${spec.b} ${formatTimeRange12(a.start_time, a.end_time, '-')}`,
          timeslotIds: [a.id, b.id],
          durationHours: Number.isFinite(durA) ? durA : null,
          daysKey,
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
      }
    })
  }, [timeslots])

  const mwfTimeslotOptions = useMemo(() => {
    type TripleSpec = { days: [Timeslot['day_of_week'], Timeslot['day_of_week'], Timeslot['day_of_week']] }
    const triple: TripleSpec = { days: ['Monday', 'Wednesday', 'Friday'] }

    const byTime = new Map<string, Map<Timeslot['day_of_week'], Timeslot>>()
    for (const ts of timeslots || []) {
      const timeKey = `${ts.start_time}__${ts.end_time}`
      if (!byTime.has(timeKey)) byTime.set(timeKey, new Map())
      byTime.get(timeKey)!.set(ts.day_of_week, ts)
    }

    const options: Array<{ value: string; label: string; timeslotIds: [number, number, number]; durationHours: number | null }> = []
    for (const [timeKey, byDay] of byTime.entries()) {
      const a = byDay.get(triple.days[0])
      const b = byDay.get(triple.days[1])
      const c = byDay.get(triple.days[2])
      if (!a || !b || !c) continue
      const dur = Number((a as any).duration_hours)
      const durHours = Number.isFinite(dur) ? dur : null
      const value = `MWF__${timeKey}`
      options.push({
        value,
        label: `Mon/Wed/Fri ${formatTimeRange12(a.start_time, a.end_time, '-')}`,
        timeslotIds: [a.id, b.id, c.id],
        durationHours: durHours,
      })
    }

    options.sort((x, y) => {
      const kx = durationSortKey(x.durationHours)
      const ky = durationSortKey(y.durationHours)
      if (kx !== ky) return kx - ky
      return x.label.localeCompare(y.label)
    })

    return options.map((o) => {
      const durLabel = o.durationHours !== null ? `${o.durationHours}h ` : ''
      return { value: o.value, label: `${durLabel}${o.label}`, timeslotIds: o.timeslotIds, durationHours: o.durationHours }
    })
  }, [timeslots])

  const mwfTimeslotIdsByKey = useMemo(() => {
    return new Map(mwfTimeslotOptions.map((o) => [o.value, o.timeslotIds] as const))
  }, [mwfTimeslotOptions])

  const single2hTimeslotOptions = useMemo(() => {
    const list = (timeslots || [])
      .filter((t) => {
        const dur = Number((t as any).duration_hours)
        return Number.isFinite(dur) && Math.abs(dur - 2) <= 0.01
      })
      .slice()

    list.sort((a, b) => {
      const la = `${a.day_of_week} ${a.start_time}-${a.end_time}`
      const lb = `${b.day_of_week} ${b.start_time}-${b.end_time}`
      return la.localeCompare(lb)
    })

    return list.map((t) => ({
      value: t.id,
      label: `${t.day_of_week} ${formatTimeRange12(t.start_time, t.end_time, '-')}`,
    }))
  }, [timeslots])

  const normalizedRequiredHoursForModal = useMemo(() => {
    // Used to drive pattern messaging/availability inside the modal.
    const mt = String(formValues.meeting_type || 'lecture')
    if (!selectedCourse) return 0
    if (mt === 'combined') {
      return (Number(selectedCourse.lecture_hours || 0) || 0) + (Number(selectedCourse.lab_hours || 0) || 0)
    }
    if (mt === 'lab') return Number(selectedCourse.lab_hours || 0) || 0
    return Number(effectiveLectureHours) || 0
  }, [formValues.meeting_type, selectedCourse, effectiveLectureHours])

  const pairedOptionsForModal = useMemo(() => {
    const req = Number(normalizedRequiredHoursForModal) || 0
    if (req <= 0) return []
    const half = req / 2
    return pairedTimeslotOptions.filter((o) => o.durationHours !== null && Math.abs(Number(o.durationHours) - half) <= 0.01)
  }, [pairedTimeslotOptions, normalizedRequiredHoursForModal])

  const paired15hOptions = useMemo(() => {
    // Used by the 5h lecture split (1.5 + 1.5 + 2.0).
    return pairedTimeslotOptions.filter((o) => o.durationHours !== null && Math.abs(Number(o.durationHours) - 1.5) <= 0.01)
  }, [pairedTimeslotOptions])

  const filteredPairedOptionsForModal = useMemo(() => {
    const filter = (String(formValues.day_filter || 'ALL') as DayFilter) || 'ALL'
    const pairingFilter = pairingCodeFromDayFilter(filter)
    if (pairingFilter === 'ALL') return pairedOptionsForModal

    return pairedOptionsForModal.filter((o) => {
      const daysKey = String((o as any).daysKey || '')
      if (pairingFilter === 'MW') return daysKey === 'Monday__Wednesday'
      if (pairingFilter === 'TTH') return daysKey === 'Tuesday__Thursday'
      if (pairingFilter === 'FSA') return daysKey === 'Friday__Saturday'
      return true
    })
  }, [pairedOptionsForModal, formValues.day_filter])

  const filteredPaired15hOptions = useMemo(() => {
    const filter = (String(formValues.day_filter || 'ALL') as DayFilter) || 'ALL'
    const pairingFilter = pairingCodeFromDayFilter(filter)
    if (pairingFilter === 'ALL') return paired15hOptions

    return paired15hOptions.filter((o) => {
      const daysKey = String((o as any).daysKey || '')
      if (pairingFilter === 'MW') return daysKey === 'Monday__Wednesday'
      if (pairingFilter === 'TTH') return daysKey === 'Tuesday__Thursday'
      if (pairingFilter === 'FSA') return daysKey === 'Friday__Saturday'
      return true
    })
  }, [paired15hOptions, formValues.day_filter])

  const allowedDaysForModal = useMemo(() => {
    const filter = (String(formValues.day_filter || 'ALL') as DayFilter) || 'ALL'
    return dayFilterToDays(filter)
  }, [formValues.day_filter])

  const pairingGroupLabel = (daysKey: string): string => {
    // daysKey format: "Monday__Wednesday"
    const [a, b] = String(daysKey || '').split('__')
    if (!a || !b) return 'Other'
    const short = (d: string) => String(d).slice(0, 3)
    return `${short(a)}/${short(b)}`
  }

  const dayGroupLabel = (day: any): string => {
    const d = String(day || '').trim()
    return d || 'Other'
  }

  const pairedTimeslotIdsByKey = useMemo(() => {
    return new Map(pairedOptionsForModal.map((o) => [o.value, o.timeslotIds] as const))
  }, [pairedOptionsForModal])

  const paired15hTimeslotIdsByKey = useMemo(() => {
    return new Map(paired15hOptions.map((o) => [o.value, o.timeslotIds] as const))
  }, [paired15hOptions])

  const timeslotOptionsForDuration = useMemo(() => {
    // Build a quick index by duration_hours (rounded to 2 decimals).
    const byDur = new Map<string, Array<{ value: number; label: string; group: string }>>()
    for (const t of timeslots || []) {
      const dur = Number((t as any).duration_hours)
      if (!Number.isFinite(dur) || dur <= 0) continue
      const key = dur.toFixed(2)
      if (!byDur.has(key)) byDur.set(key, [])
      byDur.get(key)!.push({
        value: t.id,
        label: `${t.day_of_week} ${formatTimeRange12(t.start_time, t.end_time, '-')}`,
        group: dayGroupLabel(t.day_of_week),
      })
    }
    for (const list of byDur.values()) {
      list.sort((a, b) => a.label.localeCompare(b.label))
    }
    return byDur
  }, [timeslots])

  const isApprox = (a: number, b: number) => Math.abs(Number(a) - Number(b)) <= 0.01

  const supportedPatterns = useMemo(() => {
    const req = Number(normalizedRequiredHoursForModal) || 0
    const set = new Set<PatternKey>()
    set.add('standard')

    if (req <= 0) return set

    const mt = String(formValues.meeting_type || 'lecture')
    const isLabMeeting = mt === 'lab'
    const isCombinedMeeting = mt === 'combined'

    // Only offer explicit patterns when they match the course hours and the
    // configured timeslots can support them.
    const hasPairedHalf = pairedOptionsForModal.length > 0
    const hasSingleBlock = (timeslotOptionsForDuration.get(req.toFixed(2)) || []).length > 0
    const has2Single = single2hTimeslotOptions.length > 0

    // Paired Days: 2 equal meetings (req/2 each).
    if (hasPairedHalf) set.add('paired')

    if (isCombinedMeeting) return set

    // Once a Week: one meeting of duration=req.
    if (hasSingleBlock) set.add('block')

    // For labs: keep UI focused on the two common patterns.
    if (isLabMeeting) return set

    // Three Meetings / Week: 3 equal meetings (req/3 each).
    const target = req / 3
    const hasThree = mwfTimeslotOptions.some((o) => o.durationHours !== null && isApprox(o.durationHours, target))
    if (hasThree) set.add('three')

    // 5.0h lecture split: 1.5 + 1.5 + 2.0 (three meetings mixed).
    if (isApprox(req, 5)) {
      if (paired15hOptions.length > 0 && has2Single) set.add('three')
    }

    return set
  }, [normalizedRequiredHoursForModal, pairedOptionsForModal.length, timeslotOptionsForDuration, single2hTimeslotOptions.length, mwfTimeslotOptions, formValues.meeting_type])

  const patternTileOptions = useMemo(() => {
    const req = Number(normalizedRequiredHoursForModal) || 0
    const meetingType = String(formValues.meeting_type || 'lecture')
    const isCombinedMeeting = meetingType === 'combined'

    const threeExample = isApprox(req, 5)
      ? 'e.g., 1.5h + 1.5h + 2h'
      : isApprox(req, 3)
        ? 'e.g., 1h + 1h + 1h'
        : 'based on this course'

    const pairedExample = isCombinedMeeting
      ? '3h lecture on the first paired day + 3h lab on the second paired day'
      : req > 0 ? `e.g., ${(req / 2).toFixed(1).replace(/\.0$/, '')}h + ${(req / 2).toFixed(1).replace(/\.0$/, '')}h` : 'based on this course'
    const blockExample = (() => {
      if (isThreePlusThreeCourse && req === 3) {
        return meetingType === 'lab'
          ? '3h lab block for the lab half of this 3+3 course'
          : '3h lecture block for the lecture half of this 3+3 course'
      }
      return req > 0 ? `e.g., ${req.toFixed(1).replace(/\.0$/, '')}h block` : 'based on this course'
    })()

    return [
      {
        value: 'standard',
        label: 'Standard (Auto-Assign)',
        subtext: 'No fixed days/time; solver chooses (best default)',
        icon: '▮─▮─▮\n▮──▮',
      },
      {
        value: 'three',
        label: 'Three Meetings / Week',
        subtext: threeExample,
        icon: '▮─▮─▮',
      },
      {
        value: 'paired',
        label: 'Paired Days',
        subtext: pairedExample,
        icon: '▮──▮',
      },
      {
        value: 'block',
        label: 'Once a Week',
        subtext: blockExample,
        icon: '▮──────▮',
      },
    ].filter((o) => supportedPatterns.has(o.value as PatternKey))
  }, [formValues.meeting_type, isThreePlusThreeCourse, normalizedRequiredHoursForModal, selectedCourse, supportedPatterns])

  const loadCourseRequirements = async (courseId: number) => {
    try {
      setIsLoading(true)
      setError('')
      const data = await courseAPI.getTimeslotRequirements(courseId)
      setRows(normalizeList(data) as CourseTimeslotRow[])
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to load course timeslot requirements'
      setError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const handleAdd = () => {
    if (!selectedCourseId) {
      setError('Select a course first')
      return
    }

    if (termOfferingsForSelectedCourse.length === 0) {
      setError('No offerings found for the selected term. Create an offering first.')
      return
    }

    setEditingId(null)

    const defaultMeetingType = (meetingTypeOptionsForSelectedCourse[0]?.value || 'lecture') as AddMeetingType
    setFormValues({
      pattern: isThreePlusThreeCourse ? ('paired' as PatternKey) : ('standard' as PatternKey),
      day_filter: 'ALL',
      timeslot_id: '',
      pattern_timeslot_key: '',
      extra_timeslot_id: '',
      meeting_type: defaultMeetingType,
      is_required: true,
    })
    setFormError('')
    setShowModal(true)
  }

  const handleEdit = (row: CourseTimeslotRow) => {
    setEditingId(row.id)
    const ts = timeslotsById[Number(row.timeslot_id)]
    setFormValues({
      day_filter: (ts?.day_of_week as DayFilter) || 'ALL',
      timeslot_id: row.timeslot_id,
      meeting_type: row.meeting_type,
      is_required: row.is_required,
    })
    setFormError('')
    setShowModal(true)
  }

  const handleDelete = async (id: number) => {
    if (!selectedCourseId) return
    const row = rows.find((r) => r.id === id)
    if (!row) return

    try {
      setIsLoading(true)
      setError('')
      await courseAPI.removeTimeslotRequirement(Number(selectedCourseId), row.timeslot_id, row.meeting_type)
      setRows(rows.filter((r) => r.id !== id))
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to delete requirement'
      setError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const handleBulkDelete = async (ids: Array<number | string>) => {
    if (!selectedCourseId) return
    try {
      setIsLoading(true)
      setError('')

      const normalized = ids.map((x) => Number(x)).filter((x) => Number.isFinite(x))
      const targets = rows.filter((r) => normalized.includes(r.id))
      const updated = await courseAPI.bulkSyncTimeslotRequirements(Number(selectedCourseId), targets.map((r) => ({
        course_timeslot_id: Number(r.id),
        delete: true,
      })))
      setRows(normalizeList(updated) as CourseTimeslotRow[])
    } catch (err: any) {
      const message = err?.response?.data?.detail || 'Failed to delete all requirements'
      setError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const openBulkEdit = async (ids: Array<number | string>) => {
    setBulkIds(ids.map((x) => Number(x)).filter((x) => Number.isFinite(x)))
    setBulkError('')
    setBulkShowModal(true)
  }

  const handleBulkSubmit = async (updatedRows: Array<{ id: string | number } & Record<string, any>>) => {
    if (!selectedCourseId) return
    const courseId = Number(selectedCourseId)
    try {
      setIsLoading(true)
      setBulkError('')

      const payload = updatedRows.map((r) => {
        const existing = rows.find((x) => x.id === Number(r.id))
        if (!existing) {
          throw new Error(`Requirement #${String(r.id)} was not found`)
        }

        const nextTimeslotId = Number(r.timeslot_id ?? existing.timeslot_id)
        const nextMeetingType = (r.meeting_type ?? existing.meeting_type) as 'lecture' | 'lab'
        const nextRequired = Boolean(r.is_required ?? existing.is_required)

        if (!Number.isFinite(nextTimeslotId) || nextTimeslotId <= 0) {
          throw new Error(`Requirement #${String(r.id)} is missing a valid timeslot`)
        }

        return {
          course_timeslot_id: Number(existing.id),
          timeslot_id: nextTimeslotId,
          meeting_type: nextMeetingType,
          is_required: nextRequired,
        }
      })

      const updated = await courseAPI.bulkSyncTimeslotRequirements(courseId, payload)
      setRows(normalizeList(updated) as CourseTimeslotRow[])
      setBulkShowModal(false)
    } catch (err: any) {
      const message = err?.response?.data?.detail || err?.message || 'Failed to edit all requirements'
      setBulkError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const handleSubmit = async (values: Record<string, any>) => {
    if (!selectedCourseId) return

    try {
      setIsLoading(true)
      setFormError('')
      if (editingId) {
        const existing = rows.find((r) => r.id === editingId)
        if (!existing) throw new Error('Selected row not found')

        const nextTimeslotId = Number(values.timeslot_id ?? existing.timeslot_id)
        const nextMeetingType = (values.meeting_type ?? existing.meeting_type) as 'lecture' | 'lab'
        const nextRequired = Boolean(values.is_required ?? existing.is_required)

        if (!Number.isFinite(nextTimeslotId) || nextTimeslotId <= 0) {
          throw new Error('Select a timeslot')
        }

        await courseAPI.updateTimeslotRequirement(
          Number(selectedCourseId),
          existing.timeslot_id,
          existing.meeting_type,
          {
            timeslot_id: nextTimeslotId,
            meeting_type: nextMeetingType,
            is_required: nextRequired,
          }
        )

        const refreshed = await courseAPI.getTimeslotRequirements(Number(selectedCourseId))
        setRows(normalizeList(refreshed) as CourseTimeslotRow[])
        setEditingId(null)
      } else {
        if (termOfferingsForSelectedCourse.length === 0) {
          throw new Error('No offerings found for the selected term. Create an offering first.')
        }

        const pattern = String(values.pattern || 'standard') as PatternKey

        const meetingType = String(values.meeting_type || 'lecture') as AddMeetingType
        const isRequired = Boolean(values.is_required)

        const getDurationHours = (timeslotId: number): number | null => {
          const ts = timeslotsById[Number(timeslotId)]
          if (!ts) return null
          const dur = Number((ts as any).duration_hours)
          if (!Number.isFinite(dur) || dur <= 0) return null
          return dur
        }

        const assertDuration = (timeslotId: number, expected: number, label: string) => {
          if (!isRequired) return
          const dur = getDurationHours(timeslotId)
          if (dur === null) return
          if (Math.abs(dur - expected) > 0.01) {
            throw new Error(`${label} requires ${expected}h, but selected timeslot is ${dur}h.`)
          }
        }

        const lectureReq = Number(effectiveLectureHours) || 0
        const labReq = Number(selectedCourse?.lab_hours || 0) || 0
        const isCombinedMeeting = meetingType === 'combined'

        // "Standard" means: no explicit restriction saved (solver can auto-assign).
        if (pattern === 'standard') {
          setShowModal(false)
          return
        }

        const basePayload = {
          meeting_type: meetingType,
          is_required: isRequired,
        }

        if (!supportedPatterns.has(pattern)) {
          throw new Error('Selected pattern does not match this course. Choose a different pattern.')
        }

        if (isCombinedMeeting) {
          if (pattern !== 'paired') {
            throw new Error('A 3lec + 3lab course must use Paired Days so lecture and lab share a paired time block.')
          }

          const key = String(values.pattern_timeslot_key || '')
          const pair = pairedTimeslotIdsByKey.get(key)
          if (!pair) throw new Error('Select a paired-days 3h timeslot')

          const combinedReq = lectureReq + labReq
          if (combinedReq > 0) {
            assertDuration(pair[0], combinedReq / 2, 'Lecture/Lab pair')
            assertDuration(pair[1], combinedReq / 2, 'Lecture/Lab pair')
          }

          const [lectureTimeslotId, labTimeslotId] = pair
          const created = await Promise.all([
            courseAPI.addTimeslotRequirement(Number(selectedCourseId), {
              timeslot_id: lectureTimeslotId,
              meeting_type: 'lecture',
              is_required: isRequired,
            }),
            courseAPI.addTimeslotRequirement(Number(selectedCourseId), {
              timeslot_id: labTimeslotId,
              meeting_type: 'lab',
              is_required: isRequired,
            }),
          ])
          setRows([...rows, ...(created as any[])])
          setShowModal(false)
          return
        }

        if (meetingType === 'lab') {
          if (pattern === 'paired') {
            const key = String(values.pattern_timeslot_key || '')
            const pair = pairedTimeslotIdsByKey.get(key)
            if (!pair) throw new Error('Select a paired-days timeslot')
            if (labReq > 0) {
              assertDuration(pair[0], labReq / 2, 'Lab session')
              assertDuration(pair[1], labReq / 2, 'Lab session')
            }

            const created = await Promise.all(
              pair.map((timeslotId: number) =>
                courseAPI.addTimeslotRequirement(Number(selectedCourseId), {
                  timeslot_id: timeslotId,
                  ...basePayload,
                })
              )
            )
            setRows([...rows, ...(created as any[])])
            setShowModal(false)
            return
          }

          if (pattern !== 'block') throw new Error('Lab timeslots must use Paired Days or Once a Week.')
          const payload = {
            timeslot_id: Number(values.timeslot_id),
            ...basePayload,
          }
          if (!Number.isFinite(payload.timeslot_id) || payload.timeslot_id <= 0) throw new Error('Select a lab timeslot')
          if (labReq > 0) assertDuration(payload.timeslot_id, labReq, 'Lab')
          const created = await courseAPI.addTimeslotRequirement(Number(selectedCourseId), payload)
          setRows([...rows, created as any])
          setShowModal(false)
          return
        }

        // Lecture patterns
        if (pattern === 'paired') {
          const key = String(values.pattern_timeslot_key || '')
          const pair = pairedTimeslotIdsByKey.get(key)
          if (!pair) throw new Error('Select a paired-days timeslot')

          if (lectureReq > 0) {
            assertDuration(pair[0], lectureReq / 2, 'Lecture session')
            assertDuration(pair[1], lectureReq / 2, 'Lecture session')
          }

          const created = await Promise.all(
            pair.map((timeslotId: number) =>
              courseAPI.addTimeslotRequirement(Number(selectedCourseId), {
                timeslot_id: timeslotId,
                ...basePayload,
              })
            )
          )
          setRows([...rows, ...(created as any[])])
        } else if (pattern === 'three') {
          // Two supported lecture splits:
          // - 3.0h lecture: 1h + 1h + 1h (same time, 3 days)
          // - 5.0h lecture: 1.5h + 1.5h + 2.0h (paired + one extra)
          if (isApprox(lectureReq, 5)) {
            const key = String(values.pattern_timeslot_key || '')
            const pair = paired15hTimeslotIdsByKey.get(key)
            if (!pair) throw new Error('Select a paired-days 1.5h timeslot')

            const extraId = Number(values.extra_timeslot_id)
            if (!Number.isFinite(extraId) || extraId <= 0) throw new Error('Select an additional 2h timeslot')

            assertDuration(pair[0], 1.5, 'Lecture session')
            assertDuration(pair[1], 1.5, 'Lecture session')
            assertDuration(extraId, 2, 'Lecture session')

            const created = await Promise.all(
              [pair[0], pair[1], extraId].map((timeslotId: number) =>
                courseAPI.addTimeslotRequirement(Number(selectedCourseId), {
                  timeslot_id: timeslotId,
                  ...basePayload,
                })
              )
            )
            setRows([...rows, ...(created as any[])])
          } else {
            const key = String(values.pattern_timeslot_key || '')
            const triple = mwfTimeslotIdsByKey.get(key)
            if (!triple) throw new Error('Select a 3-meetings/week timeslot')

            if (lectureReq > 0) {
              const per = lectureReq / 3
              assertDuration(triple[0], per, 'Lecture session')
              assertDuration(triple[1], per, 'Lecture session')
              assertDuration(triple[2], per, 'Lecture session')
            }

            const created = await Promise.all(
              triple.map((timeslotId: number) =>
                courseAPI.addTimeslotRequirement(Number(selectedCourseId), {
                  timeslot_id: timeslotId,
                  ...basePayload,
                })
              )
            )
            setRows([...rows, ...(created as any[])])
          }
        } else {
          // Once-a-week block
          const payload = {
            timeslot_id: Number(values.timeslot_id),
            ...basePayload,
          }
          if (!Number.isFinite(payload.timeslot_id) || payload.timeslot_id <= 0) throw new Error('Select a block timeslot')
          if (lectureReq > 0) assertDuration(payload.timeslot_id, lectureReq, 'Lecture')
          const created = await courseAPI.addTimeslotRequirement(Number(selectedCourseId), payload)
          setRows([...rows, created as any])
        }
      }

      setShowModal(false)
    } catch (err: any) {
      const message = err.response?.data?.detail || err?.message || 'Failed to save requirement'
      setFormError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const columns: Column<CourseTimeslotRow>[] = [
    {
      header: 'Timeslot',
      key: 'timeslot_id',
      render: (v) => {
        const ts = timeslotsById[Number(v)]
        return ts ? `${ts.day_of_week} ${formatTimeRange12(ts.start_time, ts.end_time, '-')}` : `#${String(v)}`
      },
    },
    {
      header: 'Meeting',
      key: 'meeting_type',
      width: '110px',
      render: (v) => (String(v) === 'lab' ? 'Lab' : 'Lecture'),
    },
    {
      header: 'Required',
      key: 'is_required',
      width: '110px',
      render: (v) => (v ? 'Yes' : 'No'),
    },
  ]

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

    return list.map((t) => ({
      value: t.id,
      label: `${t.day_of_week} ${formatTimeRange12(t.start_time, t.end_time, '-')}`,
      group: String(t.day_of_week || '').trim() || 'Other',
    }))
  }, [timeslots])

  const filteredTimeslotOptions = useMemo(() => {
    const allowedDays = allowedDaysForModal
    if (!allowedDays) return timeslotOptions
    const allowed = new Set(allowedDays)
    return timeslotOptions.filter((o) => {
      const ts = timeslotsById[Number(o.value)]
      if (!ts) return false
      return allowed.has(ts.day_of_week)
    })
  }, [timeslotOptions, allowedDaysForModal, timeslotsById])

  const fields: FormField[] = editingId
    ? ([
        { name: 'day_filter', label: 'Day', type: 'select', options: dayFilterOptions },
        { name: 'timeslot_id', label: 'Timeslot', type: 'select', required: true, options: filteredTimeslotOptions },
        {
          name: 'meeting_type',
          label: 'Meeting Type',
          type: 'select',
          required: true,
          options: [
            { value: 'lecture', label: 'Lecture' },
            { value: 'lab', label: 'Lab' },
          ],
        },
        { name: 'is_required', label: 'Required', type: 'checkbox', inlineLabel: true },
      ] as FormField[])
    : [
        {
          name: 'meeting_type',
          label: 'Meeting Type',
          type: 'select',
          required: true,
          options: [...meetingTypeOptionsForSelectedCourse],
          disabled: meetingTypeOptionsForSelectedCourse.length <= 1,
        },
        {
          name: 'pattern',
          label: 'Preferred Pattern',
          type: 'tiles',
          required: true,
          options: patternTileOptions,
        },
        { name: 'day_filter', label: 'Day', type: 'select', options: dayFilterOptions },
        ...(String(formValues.pattern || 'standard') === 'three' && isApprox(Number(normalizedRequiredHoursForModal) || 0, 5)
          ? ([
              {
                name: 'pattern_timeslot_key',
                label: 'Paired Days Timeslot (1.5h)',
                type: 'select',
                required: true,
                options: filteredPaired15hOptions.map((o) => ({
                  value: o.value,
                  label: o.label,
                  group: pairingGroupLabel((o as any).daysKey),
                })),
              } as FormField,
              {
                name: 'extra_timeslot_id',
                label: 'Additional Timeslot (2h)',
                type: 'select',
                required: true,
                options: (timeslots || [])
                  .filter((t) => {
                    if (allowedDaysForModal && !allowedDaysForModal.includes(t.day_of_week)) return false
                    const dur = Number((t as any).duration_hours)
                    return Number.isFinite(dur) && Math.abs(dur - 2) <= 0.01
                  })
                  .slice()
                  .sort((a, b) => {
                    const ka = `${a.day_of_week} ${a.start_time}-${a.end_time}`
                    const kb = `${b.day_of_week} ${b.start_time}-${b.end_time}`
                    return ka.localeCompare(kb)
                  })
                  .map((t) => ({
                    value: t.id,
                    label: `${t.day_of_week} ${formatTimeRange12(t.start_time, t.end_time, '-')}`,
                    group: dayGroupLabel(t.day_of_week),
                  })),
              } as FormField,
            ] as FormField[])
          : String(formValues.pattern || 'standard') === 'three'
            ? ([
                {
                  name: 'pattern_timeslot_key',
                  label: 'Timeslot (3 meetings/week)',
                  type: 'select',
                  required: true,
                  options: mwfTimeslotOptions
                    .filter((o) => {
                      const req = Number(normalizedRequiredHoursForModal) || 0
                      if (!isApprox(req, 3)) return true
                      const per = req / 3
                      return o.durationHours !== null && isApprox(o.durationHours, per)
                    })
                    .map((o) => ({
                      value: o.value,
                      label: o.label,
                      group: o.durationHours !== null ? `${o.durationHours}h each` : 'Other',
                    })),
                } as FormField,
              ] as FormField[])
            : String(formValues.pattern || 'standard') === 'paired'
              ? ([
                  {
                    name: 'pattern_timeslot_key',
                    label: 'Timeslot (Paired Days)',
                    type: 'select',
                    required: true,
                    options: filteredPairedOptionsForModal.map((o) => ({
                      value: o.value,
                      label: o.label,
                      group: pairingGroupLabel((o as any).daysKey),
                    })),
                  } as FormField,
                ] as FormField[])
              : String(formValues.pattern || 'standard') === 'block'
                ? ([
                    {
                      name: 'timeslot_id',
                      label: 'Timeslot (block)',
                      type: 'select',
                      required: true,
                      options: (timeslotOptionsForDuration.get((Number(normalizedRequiredHoursForModal) || 0).toFixed(2)) || [])
                        .filter((o) => {
                          if (!allowedDaysForModal) return true
                          const ts = timeslotsById[Number(o.value)]
                          if (!ts) return false
                          return allowedDaysForModal.includes(ts.day_of_week)
                        }),
                    } as FormField,
                  ] as FormField[])
                : ([] as FormField[])),
        { name: 'is_required', label: 'Required', type: 'checkbox', inlineLabel: true },
      ]

  const bulkFields: FormField[] = [
    { name: 'timeslot_id', label: 'Timeslot', type: 'select', required: true, options: filteredTimeslotOptions },
    {
      name: 'meeting_type',
      label: 'Meeting Type',
      type: 'select',
      required: true,
      options: [
        { value: 'lecture', label: 'Lecture' },
        { value: 'lab', label: 'Lab' },
      ],
    },
    { name: 'is_required', label: 'Required', type: 'checkbox', inlineLabel: true },
  ]

  return (
    <div className="space-y-6">
      {error && (
        <div className="p-4 bg-red-50 border border-red-200 text-red-700 rounded-lg">{error}</div>
      )}

      <div className="card">
        <h2 className="text-2xl font-bold mb-4 flex items-center gap-2">
          <span className="inline-flex h-10 w-10 items-center justify-center rounded-xl border border-blue-100 bg-blue-50 text-blue-700">
            <BookOpen size={20} />
          </span>
          <span>Course Timeslot Requirements</span>
        </h2>
        <div className="space-y-3">
          {/* Primary filters: Program / Year Level / Semester */}
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            <div className="space-y-1">
              <label className="text-xs font-semibold text-gray-700">Program</label>
              <select
                value={selectedDepartmentId}
                onChange={(e) => {
                  setSelectedDepartmentId(e.target.value || '')
                  setSelectedCourseId('')
                }}
                className="w-full px-3 py-1.5 rounded-lg border border-gray-300 text-sm font-medium text-gray-700 bg-white"
              >
                <option value="">All Programs</option>
                {departmentsSorted.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.department_code} - {d.department_name}
                  </option>
                ))}
              </select>
            </div>

            <div className="space-y-1">
              <label className="text-xs font-semibold text-gray-700">Year Level</label>
              <select
                value={selectedYearLevel}
                onChange={(e) => {
                  setSelectedYearLevel(e.target.value ? Number(e.target.value) : '')
                  setSelectedCourseId('')
                }}
                className="w-full px-3 py-1.5 rounded-lg border border-gray-300 text-sm font-medium text-gray-700 bg-white"
              >
                <option value="">All Year Levels</option>
                {[1, 2, 3, 4, 5].map((y) => (
                  <option key={y} value={y}>
                    Year {y}
                  </option>
                ))}
              </select>
            </div>

            <div className="space-y-1">
              <div className="flex items-baseline justify-between gap-2">
                <label className="text-xs font-semibold text-gray-700">Semester</label>
                <span className="text-[11px] text-gray-500 whitespace-nowrap">
                  {isDetectingAcademicYear ? '(detecting...)' : ''}
                </span>
              </div>
              <select
                value={semester}
                onChange={(e) => {
                  const v = String(e.target.value)
                  setSemester(v === 'all' ? 'all' : (Number(v) === 2 ? 2 : 1))
                  setSelectedCourseId('')
                }}
                className="w-full px-3 py-1.5 rounded-lg border border-gray-300 text-sm font-medium text-gray-700 bg-white"
              >
                <option value="all">All Semesters</option>
                  <option value={1}>First Semester</option>
                  <option value={2}>Second Semester</option>
              </select>
            </div>
          </div>

          {/* Secondary filter: Course */}
          <div className="space-y-3">
            <div className="space-y-1">
              <label className="text-xs font-semibold text-gray-700">Search Course</label>
              <input
                type="text"
                value={courseSearch}
                onChange={(e) => setCourseSearch(e.target.value)}
                placeholder="Search by course code or course name"
                className="w-full px-3 py-1.5 rounded-lg border border-gray-300 text-sm font-medium text-gray-700 bg-white"
              />
            </div>

            <div className="space-y-1">
              <label className="text-xs font-semibold text-gray-700">Course</label>
              <select
                value={selectedCourseId}
                onChange={(e) => setSelectedCourseId(e.target.value ? Number(e.target.value) : '')}
                className="w-full px-3 py-1.5 rounded-lg border border-gray-300 text-sm font-medium text-gray-700 bg-white"
              >
                <option value="">Select Course</option>
                {selectedYearLevel
                  ? searchedCourses.map((c) => (
                      <option key={c.id} value={c.id}>
                        {c.course_code} - {c.course_name}
                      </option>
                    ))
                  : coursesByYearLevel.map(([y, list]) => (
                      <optgroup key={y} label={`Year ${y || '-'}`}>
                        {list.map((c) => (
                          <option key={c.id} value={c.id}>
                            {c.course_code} - {c.course_name}
                          </option>
                        ))}
                      </optgroup>
                    ))}
              </select>
            </div>
          </div>
        </div>

        {selectedCourse && (
          <div className="mt-4 text-sm text-gray-700 space-y-1">
            <div className="font-medium">Course basis</div>
            <div>
              Units: {Number((selectedCourse as any).units ?? 0) || 0} | Lecture hours: {effectiveLectureHours} | Lab hours:{' '}
              {Number(selectedCourse.lab_hours || 0) || 0}
            </div>
            {isThreePlusThreeCourse ? (
              <div className="text-blue-700">
                This 3lec + 3lab course is handled as one paired 6-hour requirement: choose a paired 3-hour timeslot and the page will save the lecture on the first day and the lab on the paired day.
              </div>
            ) : null}
            <div>
              Offerings this term ({semesterLabel(semester)}): {termOfferingsForSelectedCourse.length}{' '}
              {termOfferingsForSelectedCourse.length > 0
                ? `(${termOfferingsForSelectedCourse
                    .map((o: any) => String(o?.section_id || '').trim())
                    .filter(Boolean)
                    .join(', ')})`
                : ''}
            </div>
            {lectureNeedsDouble && baseSlotHours ? (
              <div className="text-amber-700">
                Lecture uses consecutive base slots. When adding REQUIRED lecture timeslots, select {baseSlotHours}h start times.
              </div>
            ) : null}
          </div>
        )}

        {selectedCourseId && (
          <div className="mt-4 text-sm text-gray-700">
            <div className="font-medium mb-1">
              Teaching Professors ({semesterLabel(semester)})
            </div>
            <div>
              {teachingProfessorNames.length > 0
                ? teachingProfessorNames.join(', ')
                : 'None (no offerings or no assigned professor)'}
            </div>
          </div>
        )}

        {selectedCourseId && termOfferingsForSelectedCourse.length === 0 && (
          <div className="mt-3 p-3 bg-amber-50 border border-amber-200 text-amber-800 rounded-lg text-sm">
            No course offerings found for the selected term. Create an offering first before setting course-timeslot requirements.
          </div>
        )}
      </div>

      <DataTable
        title={(
          <span className="text-xl font-semibold text-gray-700 flex items-center gap-2">
            <Clock size={18} className="text-indigo-700" />
            <span>Timeslot Requirements</span>
          </span>
        )}
        data={rows}
        columns={columns}
        onAdd={handleAdd}
        onEdit={handleEdit}
        onDelete={(id) => handleDelete(Number(id))}
        rowActionsIconOnly
        onBulkEdit={openBulkEdit}
        onBulkDelete={handleBulkDelete}
        isLoading={isLoading}
      />

      <FormModal
        title={editingId ? 'Edit Requirement' : 'Add Requirement'}
        isOpen={showModal}
        fields={fields}
        values={formValues}
        maxWidthClassName={!editingId ? 'max-w-2xl' : undefined}
        onClose={() => setShowModal(false)}
        onSubmit={handleSubmit}
        isLoading={isLoading}
        error={formError}
        onValueChange={(name, value) =>
          setFormValues((prev) => {
            if (name === 'pattern' && !editingId) {
              // Switching patterns invalidates dependent selections.
              return {
                ...prev,
                pattern: value,
                timeslot_id: '',
                pattern_timeslot_key: '',
                extra_timeslot_id: '',
              }
            }

            if (name === 'meeting_type' && !editingId) {
              // Meeting type changes required-hours logic; clear dependent fields.
              return {
                ...prev,
                meeting_type: value,
                pattern: 'standard',
                timeslot_id: '',
                pattern_timeslot_key: '',
                extra_timeslot_id: '',
              }
            }

            return { ...prev, [name]: value }
          })
        }
      />

      <BulkEditModal
        title={bulkIds.length > 0 ? `Edit All Requirements (${bulkIds.length})` : 'Edit All Requirements'}
        isOpen={bulkShowModal}
        fields={bulkFields}
        rows={rows.filter((r) => bulkIds.includes(r.id)) as any}
        onClose={() => setBulkShowModal(false)}
        onSubmit={handleBulkSubmit as any}
        isLoading={isLoading}
        error={bulkError}
        rowLabel={(r: any) => `#${r.id}`}
      />
    </div>
  )
}
