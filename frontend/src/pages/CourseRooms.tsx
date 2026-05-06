import { useEffect, useMemo, useState } from 'react'
import { Plus, Trash2, Building2, BookOpen, Check, X, ChevronDown, ChevronRight, Search, Layers, Clock } from 'lucide-react'
import { courseAPI, roomAPI, courseRoomAPI, departmentAPI, offeringAPI, timeslotAPI, CourseRoomAssignment, CourseWithRoomCount } from '../api/endpoints'
import { Course, Room, Department, CourseOffering, Timeslot } from '../api/types'
import { useUIStore } from '../store'
import { getChairModeDepartmentIdsFromDepartments } from '../utils/chairMode'

type MeetingType = 'lecture' | 'lab' | 'any'

const dayAbbrev = (day: unknown) => {
  const d = String(day || '')
  if (!d) return ''
  if (d.startsWith('Mon')) return 'Mon'
  if (d.startsWith('Tue')) return 'Tue'
  if (d.startsWith('Wed')) return 'Wed'
  if (d.startsWith('Thu')) return 'Thu'
  if (d.startsWith('Fri')) return 'Fri'
  if (d.startsWith('Sat')) return 'Sat'
  if (d.startsWith('Sun')) return 'Sun'
  return d.slice(0, 3)
}

const hhmm = (time: unknown) => {
  const raw = String(time || '')
  if (!raw) return ''
  // Supports 'HH:MM', 'HH:MM:SS', etc.
  return raw.length >= 5 ? raw.slice(0, 5) : raw
}

const roomMatchesMeetingType = (room: Room, meetingType: MeetingType) => {
  if (meetingType === 'any') return true
  const isLab = Boolean((room as any)?.is_lab)
  return meetingType === 'lab' ? isLab : !isLab
}

export default function CourseRooms() {
  const sidebarOpen = useUIStore((s) => s.sidebarOpen)
  const chairMode = useUIStore((s) => s.chairMode)

  // Lookup data
  const [courses, setCourses] = useState<Course[]>([])
  const [rooms, setRooms] = useState<Room[]>([])
  const [departments, setDepartments] = useState<Department[]>([])
  const [offerings, setOfferings] = useState<CourseOffering[]>([])
  const [timeslots, setTimeslots] = useState<Timeslot[]>([])

  const allowedDepartmentIds = useMemo(
    () => getChairModeDepartmentIdsFromDepartments(chairMode, departments),
    [chairMode, departments]
  )

  // Derived state for rigorous grouping
  // map course_id -> department_id (authoritative from departmentAPI.getCourses)
  const [courseDeptMap, setCourseDeptMap] = useState<Map<number, string>>(new Map())

  // Course room assignments overview
  const [coursesWithRooms, setCoursesWithRooms] = useState<CourseWithRoomCount[]>([])

  // Current selection
  const [selectedCourseId, setSelectedCourseId] = useState<number | null>(null)
  const [selectedMeetingType, setSelectedMeetingType] = useState<MeetingType>('any')

  // Assignments for selected course
  const [assignments, setAssignments] = useState<CourseRoomAssignment[]>([])

  // UI state
  const [isLoading, setIsLoading] = useState(false)
  const [error, setError] = useState('')
  const [successMsg, setSuccessMsg] = useState('')
  const [expandedDepts, setExpandedDepts] = useState<Set<string>>(new Set())

  // Modal for adding rooms
  const [showAddModal, setShowAddModal] = useState(false)
  const [addMeetingType, setAddMeetingType] = useState<MeetingType>('any')
  const [addRoomIds, setAddRoomIds] = useState<number[]>([])
  const [addIsPreferred, setAddIsPreferred] = useState(false)
  const [addRoomSearch, setAddRoomSearch] = useState('')

  // Search/filter
  const [courseSearch, setCourseSearch] = useState('')
  const [filterProgram, setFilterProgram] = useState<string>('all')
  const [filterYear, setFilterYear] = useState<string>('all')
  const [filterSemester, setFilterSemester] = useState<string>('all')
  const [sortBy, setSortBy] = useState<'program' | 'year' | 'semester' | 'course_code'>('course_code')

  const normalizeList = (data: any): any[] => {
    if (!data) return []
    if (Array.isArray(data)) return data
    if (Array.isArray(data.items)) return data.items
    return []
  }

  useEffect(() => {
    void loadInitialData()
  }, [])

  useEffect(() => {
    if (allowedDepartmentIds.length === 0) return
    setFilterProgram((prev) => {
      if (prev === 'all') return prev
      if (prev === 'unassigned') return 'all'
      return allowedDepartmentIds.includes(prev) ? prev : 'all'
    })
  }, [allowedDepartmentIds])

  useEffect(() => {
    if (selectedCourseId) {
      void loadAssignments(selectedCourseId)
    } else {
      setAssignments([])
    }
  }, [selectedCourseId])

  const loadInitialData = async () => {
    try {
      setIsLoading(true)
      setError('')

      // 1. Fetch base resources
      const [courseData, roomData, coursesWithRoomsData, deptData, offeringData, timeslotData] = await Promise.all([
        courseAPI.list(0, 5000),
        roomAPI.list(0, 500),
        courseRoomAPI.getCoursesWithRoomAssignments(),
        departmentAPI.list(0, 500),
        offeringAPI.list(0, 5000),
        timeslotAPI.list(0, 5000),
      ])

      const loadedDepts = normalizeList(deptData) as Department[]
      // Resolve chair scope from the freshly loaded departments (do not rely on state).
      const allowedIds = getChairModeDepartmentIdsFromDepartments(chairMode, loadedDepts)
      const scopedDepts = allowedIds.length > 0
        ? loadedDepts.filter((d) => allowedIds.includes(String(d.id)))
        : loadedDepts

      // 2. Authoritative Grouping: Fetch courses for each department
      // This ensures we know exactly which courses belong to which department,
      // indistinguishably from how they are assigned in the curriculum/setup.
      const newCourseDeptMap = new Map<number, string>()

      // We can run these in parallel
      await Promise.all(scopedDepts.map(async (dept) => {
        try {
          const deptCourses = await departmentAPI.getCourses(dept.id)
          const validCourses = normalizeList(deptCourses)
          for (const c of validCourses) {
            // c might be a Course object
            if (c && c.course_id) {
              newCourseDeptMap.set(c.course_id, dept.id)
            }
          }
        } catch (e) {
          console.warn(`Failed to load courses for dept ${dept.department_code}`, e)
        }
      }))

      // Also fallback: if a course is not in the map from the explicit fetch,
      // check if it has an offering with a department_id.
      const loadedOfferingsRaw = normalizeList(offeringData) as CourseOffering[]
      const loadedOfferings = allowedDepartmentIds.length > 0
        ? loadedOfferingsRaw.filter((o) => o.department_id && allowedDepartmentIds.includes(String(o.department_id)))
        : loadedOfferingsRaw

      for (const off of loadedOfferings) {
        if (off.department_id && !newCourseDeptMap.has(off.course_id)) {
          newCourseDeptMap.set(off.course_id, off.department_id)
        }
      }

      const allowedCourseIds = allowedDepartmentIds.length > 0 ? new Set(Array.from(newCourseDeptMap.keys())) : null

      const loadedCourses = normalizeList(courseData) as Course[]
      setCourses(allowedCourseIds ? loadedCourses.filter((c) => allowedCourseIds.has(Number(c.id))) : loadedCourses)
      setRooms(normalizeList(roomData) as Room[])
      setCoursesWithRooms(allowedCourseIds ? (coursesWithRoomsData || []).filter((c: any) => allowedCourseIds.has(Number(c.course_id))) : coursesWithRoomsData)
      setDepartments(scopedDepts)
      setOfferings(loadedOfferings)
      setCourseDeptMap(newCourseDeptMap)
      setTimeslots(normalizeList(timeslotData) as Timeslot[])

      // Expand all visible departments by default
      setExpandedDepts(new Set(scopedDepts.map(d => d.id)))

    } catch (err: any) {
      console.error(err)
      setError(err.response?.data?.detail || 'Failed to load data')
    } finally {
      setIsLoading(false)
    }
  }

  const loadAssignments = async (courseId: number) => {
    try {
      // Don't set full page loading for this, just local if we had a spinner
      setError('')
      const data = await courseRoomAPI.list({ course_id: courseId })
      setAssignments(data)
    } catch (err: any) {
      setError(err.response?.data?.detail || 'Failed to load room assignments')
    }
  }

  const refreshCoursesWithRooms = async () => {
    try {
      const data = await courseRoomAPI.getCoursesWithRoomAssignments()
      setCoursesWithRooms(data)
    } catch {
      // Silently fail
    }
  }

  const toggleDept = (deptId: string) => {
    const next = new Set(expandedDepts)
    if (next.has(deptId)) {
      next.delete(deptId)
    } else {
      next.add(deptId)
    }
    setExpandedDepts(next)
  }

  // --- Handlers (Delete, Clear, Add) ---

  const handleDeleteAssignment = async (id: number) => {
    if (!window.confirm('Remove this room assignment?')) return
    try {
      await courseRoomAPI.delete(id)
      setSuccessMsg('Room assignment removed')
      setTimeout(() => setSuccessMsg(''), 3000)
      if (selectedCourseId) {
        await loadAssignments(selectedCourseId)
      }
      await refreshCoursesWithRooms()
    } catch (err: any) {
      setError(err.response?.data?.detail || 'Failed to delete assignment')
    }
  }

  const handleClearAllRooms = async () => {
    if (!selectedCourseId) return
    if (!window.confirm('Remove ALL room assignments for this course?')) return
    try {
      await courseRoomAPI.clearCourseRooms(selectedCourseId)
      setSuccessMsg('All room assignments cleared')
      setTimeout(() => setSuccessMsg(''), 3000)
      setAssignments([])
      await refreshCoursesWithRooms()
    } catch (err: any) {
      setError(err.response?.data?.detail || 'Failed to clear assignments')
    }
  }

  const handleBulkAssign = async () => {
    if (!selectedCourseId || addRoomIds.length === 0) return
    try {
      setIsLoading(true)
      await courseRoomAPI.bulkAssign({
        course_id: selectedCourseId,
        meeting_type: addMeetingType,
        room_ids: addRoomIds,
        is_preferred: addIsPreferred,
      })
      setSuccessMsg(`Added ${addRoomIds.length} room(s)`)
      setTimeout(() => setSuccessMsg(''), 3000)
      setShowAddModal(false)
      setAddRoomIds([])
      await loadAssignments(selectedCourseId)
      await refreshCoursesWithRooms()
    } catch (err: any) {
      setError(err.response?.data?.detail || 'Failed to assign rooms')
    } finally {
      setIsLoading(false)
    }
  }

  const handleTogglePreferred = async (assignment: CourseRoomAssignment) => {
    try {
      await courseRoomAPI.update(assignment.course_room_id, {
        is_preferred: !assignment.is_preferred,
      })
      if (selectedCourseId) {
        await loadAssignments(selectedCourseId)
      }
    } catch (err: any) {
      setError(err.response?.data?.detail || 'Failed to update assignment')
    }
  }

  const handleClearOfferingLock = async (
    offeringId: number,
    which: 'lecture_room' | 'lab_room' | 'lecture_timeslot' | 'lab_timeslot' | 'all'
  ) => {
    if (!Number.isFinite(offeringId) || offeringId <= 0) return
    const label =
      which === 'all'
        ? 'ALL locks (rooms + timeslots)'
        : which === 'lecture_room'
          ? 'lecture room lock'
          : which === 'lab_room'
            ? 'lab room lock'
            : which === 'lecture_timeslot'
              ? 'lecture timeslot lock'
              : 'lab timeslot lock'

    if (!window.confirm(`Clear ${label} for this offering?`)) return

    try {
      setIsLoading(true)
      setError('')

      const payload: any = {}
      if (which === 'lecture_room' || which === 'all') payload.locked_lecture_room_id = null
      if (which === 'lab_room' || which === 'all') payload.locked_lab_room_id = null
      if (which === 'lecture_timeslot' || which === 'all') payload.locked_lecture_timeslot_id = null
      if (which === 'lab_timeslot' || which === 'all') payload.locked_lab_timeslot_id = null

      await offeringAPI.update(offeringId, payload)
      setSuccessMsg('Offering lock cleared')
      setTimeout(() => setSuccessMsg(''), 3000)

      // Refresh offerings so the lock panel updates immediately.
      const offeringData = await offeringAPI.list(0, 5000)
      setOfferings(normalizeList(offeringData) as CourseOffering[])
    } catch (err: any) {
      setError(err.response?.data?.detail || 'Failed to clear offering lock')
    } finally {
      setIsLoading(false)
    }
  }

  // --- Derived State for Rendering ---

  const roomsById = useMemo(() => {
    return Object.fromEntries(rooms.map((r) => [r.id, r])) as Record<number, Room>
  }, [rooms])

  const timeslotsById = useMemo(() => {
    return Object.fromEntries((timeslots || []).map((t) => [t.id, t])) as Record<number, Timeslot>
  }, [timeslots])

  const coursesById = useMemo(() => {
    return Object.fromEntries(courses.map((c) => [c.id, c])) as Record<number, Course>
  }, [courses])

  const selectedCourse = selectedCourseId ? coursesById[selectedCourseId] : null

  const lockedRoomCountsByCourseId = useMemo(() => {
    const map = new Map<number, { lecture_room: number; lab_room: number; lecture_timeslot: number; lab_timeslot: number }>()
    for (const off of offerings) {
      const lectureRoomLocked = Number((off as any)?.locked_lecture_room_id ?? 0) > 0
      const labRoomLocked = Number((off as any)?.locked_lab_room_id ?? 0) > 0
      const lectureTimeslotLocked = Number((off as any)?.locked_lecture_timeslot_id ?? 0) > 0
      const labTimeslotLocked = Number((off as any)?.locked_lab_timeslot_id ?? 0) > 0
      if (!lectureRoomLocked && !labRoomLocked && !lectureTimeslotLocked && !labTimeslotLocked) continue
      const courseId = Number((off as any)?.course_id)
      if (!courseId) continue
      const prev = map.get(courseId) ?? { lecture_room: 0, lab_room: 0, lecture_timeslot: 0, lab_timeslot: 0 }
      if (lectureRoomLocked) prev.lecture_room += 1
      if (labRoomLocked) prev.lab_room += 1
      if (lectureTimeslotLocked) prev.lecture_timeslot += 1
      if (labTimeslotLocked) prev.lab_timeslot += 1
      map.set(courseId, prev)
    }
    return map
  }, [offerings])

  const selectedCourseOfferingLocks = useMemo(() => {
    if (!selectedCourseId) return []
    return offerings
      .filter((o) => Number((o as any)?.course_id) === selectedCourseId)
      .map((o) => {
        const offeringId = Number((o as any)?.offering_id ?? (o as any)?.id)
        const lectureRoomId = (o as any)?.locked_lecture_room_id ?? null
        const labRoomId = (o as any)?.locked_lab_room_id ?? null
        const lectureTimeslotId = (o as any)?.locked_lecture_timeslot_id ?? null
        const labTimeslotId = (o as any)?.locked_lab_timeslot_id ?? null
        return {
          offeringId,
          academic_year: (o as any)?.academic_year,
          semester: (o as any)?.semester,
          section_id: (o as any)?.section_id,
          locked_lecture_room_id: lectureRoomId,
          locked_lab_room_id: labRoomId,
          locked_lecture_timeslot_id: lectureTimeslotId,
          locked_lab_timeslot_id: labTimeslotId,
        }
      })
      .filter((o) => Number(o.locked_lecture_room_id ?? 0) > 0 || Number(o.locked_lab_room_id ?? 0) > 0 || Number(o.locked_lecture_timeslot_id ?? 0) > 0 || Number(o.locked_lab_timeslot_id ?? 0) > 0)
      .sort((a, b) => {
        const ay = Number(a.academic_year ?? 0) - Number(b.academic_year ?? 0)
        if (ay !== 0) return ay
        const sem = Number(a.semester ?? 0) - Number(b.semester ?? 0)
        if (sem !== 0) return sem
        return String(a.section_id ?? '').localeCompare(String(b.section_id ?? ''))
      })
  }, [offerings, selectedCourseId])

  const getEffectiveYearLevel = (course: CourseWithRoomCount) => {
    const direct = Number(course.year_level || 0)
    if (direct > 0) return direct
    const fallback = Number(coursesById[course.course_id]?.year_level || 0)
    return fallback > 0 ? fallback : 0
  }

  const courseSemesterMap = useMemo(() => {
    const map = new Map<number, Set<number>>()
    for (const o of offerings) {
      const cid = Number((o as any)?.course_id)
      const sem = Number((o as any)?.semester)
      if (!cid || !sem) continue
      if (!map.has(cid)) map.set(cid, new Set<number>())
      map.get(cid)?.add(sem)
    }
    return map
  }, [offerings])

  const minSemesterForCourse = (courseId: number) => {
    const sems = courseSemesterMap.get(courseId)
    if (!sems || sems.size === 0) return Number.MAX_SAFE_INTEGER
    return Math.min(...Array.from(sems))
  }

  const availableYears = useMemo(() => {
    return Array.from(new Set(coursesWithRooms.map((c) => getEffectiveYearLevel(c)))).sort((a, b) => a - b)
  }, [coursesWithRooms, coursesById])

  const availableSemesters = useMemo(() => {
    return Array.from(new Set(
      offerings
        .map((o) => Number((o as any)?.semester || 0))
        .filter((n) => n > 0)
    )).sort((a, b) => a - b)
  }, [offerings])

  // Group courses by Department -> Year Level
  const groupedCourses = useMemo(() => {
    const groups: Record<string, { deptName: string, deptCode: string, years: Record<number, CourseWithRoomCount[]> }> = {}

    // Helper to get or create group
    const getGroup = (deptId: string, deptName: string, deptCode: string) => {
      if (!groups[deptId]) {
        groups[deptId] = { deptName, deptCode, years: {} }
      }
      return groups[deptId]
    }

    const deptMap = new Map<string, Department>(departments.map(d => [d.id, d]))

    // Filter first
    let filtered = coursesWithRooms
    if (courseSearch.trim()) {
      const q = courseSearch.toLowerCase()
      filtered = filtered.filter(c =>
        c.course_code.toLowerCase().includes(q) ||
        c.course_name.toLowerCase().includes(q)
      )
    }

    if (filterYear !== 'all') {
      const selectedYear = Number(filterYear)
      filtered = filtered.filter(c => getEffectiveYearLevel(c) === selectedYear)
    }

    if (filterSemester !== 'all') {
      const selectedSem = Number(filterSemester)
      filtered = filtered.filter(c => courseSemesterMap.get(c.course_id)?.has(selectedSem))
    }

    for (const c of filtered) {
      const deptId = courseDeptMap.get(c.course_id)
      let targetDeptId = 'unassigned'

      if (deptId && deptMap.has(deptId)) {
        targetDeptId = deptId
      }

      if (filterProgram !== 'all' && targetDeptId !== filterProgram) {
        continue
      }

      const dept = deptMap.get(targetDeptId)
      const group = getGroup(
        targetDeptId,
        dept ? dept.department_name : 'Unassigned Courses',
        dept ? dept.department_code : 'N/A'
      )

      const yl = getEffectiveYearLevel(c)
      if (!group.years[yl]) group.years[yl] = []
      group.years[yl].push(c)
    }

    // Sort within years
    for (const d of Object.values(groups)) {
      for (const y of Object.keys(d.years)) {
        d.years[Number(y)].sort((a, b) => {
          if (sortBy === 'semester') {
            const semDiff = minSemesterForCourse(a.course_id) - minSemesterForCourse(b.course_id)
            if (semDiff !== 0) return semDiff
          }
          if (sortBy === 'year') {
            const yearDiff = Number(a.year_level || 0) - Number(b.year_level || 0)
            if (yearDiff !== 0) return yearDiff
          }
          return a.course_code.localeCompare(b.course_code)
        })
      }
    }

    return groups
  }, [coursesWithRooms, courseDeptMap, departments, courseSearch, filterProgram, filterYear, filterSemester, sortBy, courseSemesterMap])

  // Sort department keys: real departments alphabetically, then unassigned at bottom
  const sortedDeptIds = useMemo(() => {
    return Object.keys(groupedCourses).sort((a, b) => {
      if (a === 'unassigned') return 1
      if (b === 'unassigned') return -1
      if (sortBy === 'year') {
        const minYearA = Math.min(...Object.keys(groupedCourses[a].years).map(Number))
        const minYearB = Math.min(...Object.keys(groupedCourses[b].years).map(Number))
        if (minYearA !== minYearB) return minYearA - minYearB
      }
      if (sortBy === 'semester') {
        const minSemInGroup = (deptId: string) => {
          const allCourses = Object.values(groupedCourses[deptId].years).flat()
          if (!allCourses.length) return Number.MAX_SAFE_INTEGER
          return Math.min(...allCourses.map((c) => minSemesterForCourse(c.course_id)))
        }
        const semA = minSemInGroup(a)
        const semB = minSemInGroup(b)
        if (semA !== semB) return semA - semB
      }
      return groupedCourses[a].deptName.localeCompare(groupedCourses[b].deptName)
    })
  }, [groupedCourses, sortBy])


  const filteredAssignments = useMemo(() => {
    if (selectedMeetingType === 'any') return assignments
    return assignments.filter((a) => a.meeting_type === selectedMeetingType || a.meeting_type === 'any')
  }, [assignments, selectedMeetingType])

  const availableRoomsForAdd = useMemo(() => {
    const assignedRoomIds = new Set(
      assignments
        .filter((a) => a.meeting_type === addMeetingType || a.meeting_type === 'any' || addMeetingType === 'any')
        .map((a) => a.room_id)
    )
    return rooms
      .filter((r) => !assignedRoomIds.has(r.id))
      .filter((r) => roomMatchesMeetingType(r, addMeetingType))
  }, [rooms, assignments, addMeetingType])

  const filteredAvailableRoomsForAdd = useMemo(() => {
    const q = addRoomSearch.trim().toLowerCase()
    if (!q) return availableRoomsForAdd
    return availableRoomsForAdd.filter((r) => {
      return String(r.room_code || '').toLowerCase().includes(q) || String(r.room_name || '').toLowerCase().includes(q)
    })
  }, [availableRoomsForAdd, addRoomSearch])

  useEffect(() => {
    // If the user switches meeting type, ensure previously selected rooms still match.
    if (addMeetingType === 'any') return
    setAddRoomIds((prev) =>
      prev.filter((roomId) => {
        const room = roomsById[roomId]
        return room ? roomMatchesMeetingType(room, addMeetingType) : false
      })
    )
  }, [addMeetingType, roomsById])


  return (
    <div className="p-6 h-[calc(100vh-64px)] overflow-hidden flex flex-col bg-gray-50/50">
      <div className="card mb-6 flex-shrink-0">
        <div className="flex items-center justify-between">
          <div>
            <h1 className="text-2xl font-bold text-gray-900 flex items-center gap-2">
              <span className="inline-flex h-10 w-10 items-center justify-center rounded-xl border border-blue-100 bg-blue-50 text-blue-700">
                <Building2 size={20} />
              </span>
              Course Room Assignments
            </h1>
            <p className="text-gray-500 text-sm mt-1">
              Restrict courses to specific rooms. Unassigned courses will use any compatible room.
            </p>
          </div>
        </div>
      </div>

      {error && (
        <div className="bg-red-50 border border-red-200 text-red-700 px-4 py-3 rounded-lg mb-4 flex-shrink-0 flex justify-between items-center">
          <span>{error}</span>
          <button onClick={() => setError('')} className="text-red-500 hover:text-red-700"><X size={16} /></button>
        </div>
      )}

      {successMsg && (
        <div className="bg-green-50 border border-green-200 text-green-700 px-4 py-3 rounded-lg mb-4 flex-shrink-0">
          {successMsg}
        </div>
      )}

      <div className="flex gap-6 flex-1 overflow-hidden">

        {/* LEFT PANEL: Course Navigator */}
        <div className="w-[400px] flex flex-col bg-white rounded-xl shadow-sm border border-gray-200 overflow-hidden flex-shrink-0">
          <div className="p-4 border-b border-gray-100 bg-gray-50/50">
            <div className="relative">
              <Search className="absolute left-3 top-1/2 -translate-y-1/2 text-gray-400" size={16} />
              <input
                type="text"
                placeholder="Filter courses..."
                value={courseSearch}
                onChange={(e) => setCourseSearch(e.target.value)}
                className="w-full pl-9 pr-4 py-2 bg-white border border-gray-200 rounded-lg text-sm focus:ring-2 focus:ring-blue-500 focus:border-blue-500 transition-all shadow-sm"
              />
            </div>
            <div className="grid grid-cols-2 gap-2 mt-3">
              <select
                value={filterProgram}
                onChange={(e) => setFilterProgram(e.target.value)}
                className="w-full px-2 py-2 bg-white border border-gray-200 rounded-lg text-xs focus:ring-2 focus:ring-blue-500 focus:border-blue-500"
                title="Filter by program"
              >
                <option value="all">Program: All</option>
                {departments
                  .slice()
                  .sort((a, b) => a.department_name.localeCompare(b.department_name))
                  .map((d) => (
                    <option key={d.id} value={d.id}>{d.department_code}</option>
                  ))}
                {allowedDepartmentIds.length === 0 && <option value="unassigned">Unassigned</option>}
              </select>

              <select
                value={filterYear}
                onChange={(e) => setFilterYear(e.target.value)}
                className="w-full px-2 py-2 bg-white border border-gray-200 rounded-lg text-xs focus:ring-2 focus:ring-blue-500 focus:border-blue-500"
                title="Filter by year"
              >
                <option value="all">Year: All</option>
                {availableYears.map((year) => (
                  <option key={year} value={String(year)}>
                    {year === 0 ? 'Year: Elective/Other' : `Year ${year}`}
                  </option>
                ))}
              </select>

              <select
                value={filterSemester}
                onChange={(e) => setFilterSemester(e.target.value)}
                className="w-full px-2 py-2 bg-white border border-gray-200 rounded-lg text-xs focus:ring-2 focus:ring-blue-500 focus:border-blue-500"
                title="Filter by semester"
              >
                <option value="all">Sem: All</option>
                {availableSemesters.map((sem) => (
                  <option key={sem} value={String(sem)}>{`Sem ${sem}`}</option>
                ))}
              </select>

              <select
                value={sortBy}
                onChange={(e) => setSortBy(e.target.value as 'program' | 'year' | 'semester' | 'course_code')}
                className="w-full px-2 py-2 bg-white border border-gray-200 rounded-lg text-xs focus:ring-2 focus:ring-blue-500 focus:border-blue-500"
                title="Sort by"
              >
                <option value="course_code">Sort: Course Code</option>
                <option value="program">Sort: Program</option>
                <option value="year">Sort: Year</option>
                <option value="semester">Sort: Semester</option>
              </select>
            </div>
          </div>

          <div className="flex-1 overflow-y-auto custom-scrollbar p-2 space-y-2">
            {isLoading && coursesWithRooms.length === 0 ? (
              <div className="flex flex-col items-center justify-center h-40 text-gray-400">
                <div className="animate-spin mb-2"><Layers size={24} /></div>
                <p className="text-sm">Loading catalog...</p>
              </div>
            ) : sortedDeptIds.length === 0 ? (
              <div className="p-8 text-center text-gray-400 text-sm">
                No courses found matching your filter.
              </div>
            ) : (
              sortedDeptIds.map(deptId => {
                const group = groupedCourses[deptId]
                const isExpanded = expandedDepts.has(deptId)
                const totalCourses = Object.values(group.years).reduce((acc, l) => acc + l.length, 0)

                return (
                  <div key={deptId} className="border border-gray-200 rounded-lg bg-white overflow-hidden shadow-sm hover:shadow-md transition-shadow">
                    <button
                      onClick={() => toggleDept(deptId)}
                      className="w-full flex items-center justify-between p-3 bg-gray-50 hover:bg-gray-100 transition-colors text-left"
                    >
                      <div className="flex items-center gap-2 overflow-hidden">
                        {isExpanded ? <ChevronDown size={16} className="text-gray-400" /> : <ChevronRight size={16} className="text-gray-400" />}
                        <div className="font-semibold text-gray-800 truncate" title={group.deptName}>
                          {group.deptName}
                        </div>
                      </div>
                      <div className="flex items-center gap-2 flex-shrink-0">
                        <span className="text-xs font-mono bg-gray-200 text-gray-600 px-1.5 py-0.5 rounded">
                          {group.deptCode}
                        </span>
                        <span className="text-xs text-gray-400 w-6 text-right">{totalCourses}</span>
                      </div>
                    </button>

                    {isExpanded && (
                      <div className="divide-y divide-gray-100">
                        {Object.keys(group.years)
                          .map(Number)
                          .sort((a, b) => a - b)
                          .map(year => (
                            <div key={year} className="bg-white">
                              <div className="px-3 py-1.5 bg-gray-50/50 border-b border-gray-50 flex items-center justify-between">
                                <span className="text-[11px] font-bold text-gray-500 uppercase tracking-wider">
                                  {year === 0 ? 'Elective / Other' : `${year}${year === 1 ? 'st' : year === 2 ? 'nd' : year === 3 ? 'rd' : 'th'} Year`}
                                </span>
                              </div>
                              <div>
                                {group.years[year].map(c => {
                                  const isSelected = selectedCourseId === c.course_id
                                  const lockCounts = lockedRoomCountsByCourseId.get(c.course_id)
                                  const lockedOfferingCount = (lockCounts?.lecture_room || 0) + (lockCounts?.lab_room || 0) + (lockCounts?.lecture_timeslot || 0) + (lockCounts?.lab_timeslot || 0)
                                  return (
                                    <div
                                      key={c.course_id}
                                      onClick={() => setSelectedCourseId(c.course_id)}
                                      className={`
                                              px-4 py-3 cursor-pointer transition-all border-l-4
                                              ${isSelected
                                          ? 'bg-blue-50 border-blue-500'
                                          : 'border-transparent hover:bg-gray-50 hover:border-gray-200'
                                        }
                                            `}
                                    >
                                      <div className="flex items-start justify-between gap-3">
                                        <div className="min-w-0">
                                          <div className={`font-medium text-sm truncate ${isSelected ? 'text-blue-700' : 'text-gray-900'}`}>
                                            {c.course_code}
                                          </div>
                                          <div className="text-xs text-gray-500 truncate" title={c.course_name}>
                                            {c.course_name}
                                          </div>
                                        </div>

                                        <div className="flex flex-col items-end gap-1 flex-shrink-0">
                                          <div className="flex gap-1">
                                            {c.is_lab && (
                                              <span className="bg-purple-100 text-purple-700 text-[10px] px-1.5 py-0.5 rounded font-medium border border-purple-200">
                                                LAB
                                              </span>
                                            )}
                                            {lockedOfferingCount > 0 && (
                                              <span
                                                title={`Offering locks (offerings with locks): room(lecture=${lockCounts?.lecture_room || 0}, lab=${lockCounts?.lab_room || 0}), timeslot(lecture=${lockCounts?.lecture_timeslot || 0}, lab=${lockCounts?.lab_timeslot || 0})`}
                                                className="bg-red-100 text-red-700 text-[10px] px-1.5 py-0.5 rounded font-medium border border-red-200"
                                              >
                                                LOCK
                                              </span>
                                            )}
                                            {c.uses_all_rooms ? (
                                              <span className="bg-orange-100 text-orange-700 text-[10px] px-1.5 py-0.5 rounded font-medium border border-orange-200">
                                                ALL
                                              </span>
                                            ) : (
                                              c.assigned_room_count > 0 && (
                                                <span className="bg-blue-100 text-blue-700 text-[10px] px-1.5 py-0.5 rounded font-medium border border-blue-200">
                                                  {c.assigned_room_count}
                                                </span>
                                              )
                                            )}
                                          </div>
                                        </div>
                                      </div>
                                    </div>
                                  )
                                })}
                              </div>
                            </div>
                          ))}
                      </div>
                    )}
                  </div>
                )
              })
            )}
          </div>
        </div>

        {/* RIGHT PANEL: Assignments */}
        <div className="flex-1 bg-white rounded-xl shadow-sm border border-gray-200 overflow-hidden flex flex-col">
          {!selectedCourse ? (
            <div className="flex-1 flex flex-col items-center justify-center text-gray-400 p-8">
              <div className="w-16 h-16 bg-gray-100 rounded-full flex items-center justify-center mb-4">
                <BookOpen size={24} className="text-gray-300" />
              </div>
              <h3 className="text-lg font-semibold text-gray-700">No Course Selected</h3>
              <p className="text-sm mt-1 max-w-xs text-center">
                Select a course from the list on the left to view or manage its room assignments.
              </p>
            </div>
          ) : (
            <>
              {/* Header */}
              <div className="p-6 border-b border-gray-100 flex flex-col gap-4">
                <div className="flex items-start justify-between">
                  <div>
                    <h2 className="text-xl font-bold text-gray-900 flex items-center gap-2">
                      {selectedCourse.course_code}
                      {selectedCourse.is_lab && <span className="bg-purple-100 text-purple-700 text-xs px-2 py-0.5 rounded-full border border-purple-200">Lab Course</span>}
                    </h2>
                    <p className="text-gray-600 mt-1">{selectedCourse.course_name}</p>
                  </div>
                  <div className="flex items-center gap-2">
                    <button
                      onClick={() => {
                        setAddMeetingType('any')
                        setAddRoomIds([])
                        setAddIsPreferred(false)
                        setAddRoomSearch('')
                        setShowAddModal(true)
                      }}
                      className="flex items-center gap-2 px-4 py-2 bg-[color:var(--color-primary)] hover:opacity-90 text-white rounded-lg shadow-sm transition-all text-sm font-medium"
                    >
                      <Plus size={16} /> Add Assignment
                    </button>
                  </div>
                </div>

                {/* Stats & Tools */}
                <div className="flex items-center justify-between bg-gray-50/80 p-3 rounded-lg border border-gray-100">
                  <div className="flex items-center gap-6 text-sm text-gray-600">
                    <div title="Lecture Hours">
                      <span className="font-semibold text-gray-900">{selectedCourse.lecture_hours}h</span> Lecture
                    </div>
                    <div title="Lab Hours">
                      <span className="font-semibold text-gray-900">{selectedCourse.lab_hours}h</span> Lab
                    </div>
                    <div title="Year Level">
                      Year <span className="font-semibold text-gray-900">{selectedCourse.year_level || '?'}</span>
                    </div>
                  </div>

                  <div className="flex items-center gap-3">
                    {assignments.length > 0 && (
                      <button
                        onClick={handleClearAllRooms}
                        className="text-xs text-[color:var(--color-error)] hover:opacity-80 hover:underline flex items-center gap-1"
                      >
                        <Trash2 size={12} /> Clear All
                      </button>
                    )}
                    <div className="h-4 w-px bg-gray-300 mx-2"></div>
                    <div className="flex bg-white rounded-md border border-gray-200 p-0.5">
                      {(['any', 'lecture', 'lab'] as MeetingType[]).map(t => (
                        <button
                          key={t}
                          onClick={() => setSelectedMeetingType(t)}
                          className={`
                                  px-3 py-1 text-xs font-medium rounded transition-all capitalize
                                  ${selectedMeetingType === t ? 'bg-gray-100 text-gray-900 shadow-sm' : 'text-gray-500 hover:text-gray-700'}
                                `}
                        >
                          {t}
                        </button>
                      ))}
                    </div>
                  </div>
                </div>

                <div className="text-xs text-gray-500">
                  Room assignments below are a hard restriction: if you assign multiple rooms, the solver may use any of them. Preferred rooms are a soft preference. Offering-level locks (if present) override and force a specific room.
                </div>

                {selectedCourseOfferingLocks.length > 0 && (
                  <div className="bg-amber-50 border border-amber-200 text-amber-800 px-4 py-3 rounded-lg">
                    <div className="text-sm font-semibold">Offering-level locks</div>
                    <div className="text-xs text-amber-700 mt-0.5">
                      These are hard constraints per offering (section) and meeting type.
                    </div>
                    <div className="mt-2 space-y-1">
                      {selectedCourseOfferingLocks.map((o) => {
                        const lectureRoom = o.locked_lecture_room_id ? roomsById[Number(o.locked_lecture_room_id)] : undefined
                        const labRoom = o.locked_lab_room_id ? roomsById[Number(o.locked_lab_room_id)] : undefined
                        const label = `S${o.semester ?? '?'} ${o.section_id ?? ''}`.trim()
                        const canUpdate = Number.isFinite(Number(o.offeringId)) && Number(o.offeringId) > 0
                        return (
                          <div key={String(o.offeringId ?? label)} className="flex flex-wrap items-center justify-between gap-2 text-xs">
                            <div className="font-mono text-amber-900">{label}</div>
                            <div className="flex flex-wrap gap-2">
                              {o.locked_lecture_room_id && (
                                <span className="inline-flex items-center gap-2 px-2 py-1 rounded bg-blue-50 text-blue-700 border border-blue-100">
                                  <span>Lecture: {lectureRoom?.room_code || `ID:${o.locked_lecture_room_id}`}</span>
                                  {canUpdate && (
                                    <button
                                      onClick={() => handleClearOfferingLock(Number(o.offeringId), 'lecture_room')}
                                      className="text-[11px] underline hover:text-blue-900"
                                      title="Remove lecture room lock"
                                    >
                                      Clear
                                    </button>
                                  )}
                                </span>
                              )}
                              {o.locked_lab_room_id && (
                                <span className="inline-flex items-center gap-2 px-2 py-1 rounded bg-purple-50 text-purple-700 border border-purple-100">
                                  <span>Lab: {labRoom?.room_code || `ID:${o.locked_lab_room_id}`}</span>
                                  {canUpdate && (
                                    <button
                                      onClick={() => handleClearOfferingLock(Number(o.offeringId), 'lab_room')}
                                      className="text-[11px] underline hover:text-purple-900"
                                      title="Remove lab room lock"
                                    >
                                      Clear
                                    </button>
                                  )}
                                </span>
                              )}
                              {o.locked_lecture_timeslot_id && (
                                <span
                                  className="inline-flex items-center gap-1.5 px-2 py-1 rounded bg-red-50 text-red-700 border border-red-200"
                                  title={(() => {
                                    const tsId = Number(o.locked_lecture_timeslot_id)
                                    const ts = Number.isFinite(tsId) ? timeslotsById[tsId] : undefined
                                    if (!ts) return `Locked lecture timeslot (ID:${o.locked_lecture_timeslot_id})`
                                    const day = String(ts.day_of_week || '')
                                    const start = hhmm(ts.start_time)
                                    const end = hhmm(ts.end_time)
                                    return `Locked lecture timeslot: ${day} ${start}-${end} (ID:${tsId})`
                                  })()}
                                >
                                  <Clock size={14} className="text-red-600" />
                                  <span>
                                    Lecture: {(() => {
                                      const tsId = Number(o.locked_lecture_timeslot_id)
                                      const ts = Number.isFinite(tsId) ? timeslotsById[tsId] : undefined
                                      if (!ts) return `ID:${o.locked_lecture_timeslot_id}`
                                      const day = dayAbbrev(ts.day_of_week)
                                      const start = hhmm(ts.start_time)
                                      return start ? `${day} ${start}` : day
                                    })()}
                                  </span>
                                  {canUpdate && (
                                    <button
                                      onClick={() => handleClearOfferingLock(Number(o.offeringId), 'lecture_timeslot')}
                                      className="text-[11px] underline hover:text-red-900"
                                      title="Remove lecture timeslot lock"
                                    >
                                      Clear
                                    </button>
                                  )}
                                </span>
                              )}
                              {o.locked_lab_timeslot_id && (
                                <span
                                  className="inline-flex items-center gap-1.5 px-2 py-1 rounded bg-red-50 text-red-700 border border-red-200"
                                  title={(() => {
                                    const tsId = Number(o.locked_lab_timeslot_id)
                                    const ts = Number.isFinite(tsId) ? timeslotsById[tsId] : undefined
                                    if (!ts) return `Locked lab timeslot (ID:${o.locked_lab_timeslot_id})`
                                    const day = String(ts.day_of_week || '')
                                    const start = hhmm(ts.start_time)
                                    const end = hhmm(ts.end_time)
                                    return `Locked lab timeslot: ${day} ${start}-${end} (ID:${tsId})`
                                  })()}
                                >
                                  <Clock size={14} className="text-red-600" />
                                  <span>
                                    Lab: {(() => {
                                      const tsId = Number(o.locked_lab_timeslot_id)
                                      const ts = Number.isFinite(tsId) ? timeslotsById[tsId] : undefined
                                      if (!ts) return `ID:${o.locked_lab_timeslot_id}`
                                      const day = dayAbbrev(ts.day_of_week)
                                      const start = hhmm(ts.start_time)
                                      return start ? `${day} ${start}` : day
                                    })()}
                                  </span>
                                  {canUpdate && (
                                    <button
                                      onClick={() => handleClearOfferingLock(Number(o.offeringId), 'lab_timeslot')}
                                      className="text-[11px] underline hover:text-red-900"
                                      title="Remove lab timeslot lock"
                                    >
                                      Clear
                                    </button>
                                  )}
                                </span>
                              )}

                              {canUpdate && (
                                <button
                                  onClick={() => handleClearOfferingLock(Number(o.offeringId), 'all')}
                                  className="inline-flex items-center px-2 py-1 rounded bg-amber-100 text-amber-800 border border-amber-200 hover:bg-amber-200 transition-colors"
                                  title="Clear all locks for this offering"
                                >
                                  Clear All
                                </button>
                              )}
                            </div>
                          </div>
                        )
                      })}
                    </div>
                  </div>
                )}
              </div>

              {/* List */}
              <div className="flex-1 overflow-y-auto bg-gray-50/30">
                {filteredAssignments.length === 0 ? (
                  <div className="flex flex-col items-center justify-center h-64 text-gray-400">
                    <p className="font-medium">No assignments found</p>
                    <p className="text-xs mt-1">This course currently has no {selectedMeetingType !== 'any' ? selectedMeetingType : ''} room restrictions.</p>
                  </div>
                ) : (
                  <table className="w-full text-left border-collapse">
                    <thead className="bg-gray-50 border-b border-gray-200 text-xs uppercase text-gray-500 font-semibold sticky top-0">
                      <tr>
                        <th className="px-6 py-3">Room</th>
                        <th className="px-6 py-3">Room Type</th>
                        <th className="px-6 py-3">For Meeting</th>
                        <th className="px-6 py-3 text-center">Preferred</th>
                        <th className="px-6 py-3 text-right"></th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-gray-100 bg-white">
                      {filteredAssignments.map(a => {
                        const room = roomsById[a.room_id]
                        return (
                          <tr key={a.course_room_id} className="hover:bg-blue-50/50 transition-colors group">
                            <td className="px-6 py-3">
                              <div className="font-medium text-gray-900">{room?.room_code || a.room_code || `ID:${a.room_id}`}</div>
                              <div className="text-xs text-gray-500">{room?.room_name || a.room_name}</div>
                            </td>
                            <td className="px-6 py-3">
                              {room?.is_lab || a.room_is_lab ? (
                                <span className="inline-flex items-center gap-1.5 px-2 py-1 rounded bg-purple-50 text-purple-700 text-xs font-medium border border-purple-100">
                                  Lab Room
                                </span>
                              ) : (
                                <span className="inline-flex items-center gap-1.5 px-2 py-1 rounded bg-gray-100 text-gray-600 text-xs font-medium border border-gray-200">
                                  Lecture Room
                                </span>
                              )}
                            </td>
                            <td className="px-6 py-3">
                              <span className={`inline-block px-2 py-1 rounded text-xs capitalize border 
                                        ${a.meeting_type === 'lab' ? 'bg-purple-50 text-purple-700 border-purple-100' :
                                  a.meeting_type === 'lecture' ? 'bg-blue-50 text-blue-700 border-blue-100' :
                                    'bg-gray-50 text-gray-600 border-gray-200'}
                                     `}>
                                {a.meeting_type}
                              </span>
                            </td>
                            <td className="px-6 py-3 text-center">
                              <button
                                onClick={() => handleTogglePreferred(a)}
                                className={`p-1.5 rounded-full transition-all ${a.is_preferred ? 'text-green-600 bg-green-50 hover:bg-green-100' : 'text-gray-300 hover:bg-gray-100 hover:text-gray-500'}`}
                              >
                                <Check size={18} className={a.is_preferred ? 'opacity-100' : 'opacity-50'} />
                              </button>
                            </td>
                            <td className="px-6 py-3 text-right">
                              <button
                                onClick={() => handleDeleteAssignment(a.course_room_id)}
                                className="p-1.5 text-gray-400 hover:text-[color:var(--color-error)] hover:bg-red-50 rounded transition-colors opacity-0 group-hover:opacity-100"
                              >
                                <Trash2 size={16} />
                              </button>
                            </td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                )}
              </div>
            </>
          )}
        </div>

      </div>

      {/* MODAL: Add Room */}
      {showAddModal && selectedCourse && (
        <div className="fixed inset-0 z-50 flex">
          {sidebarOpen ? <div className="hidden md:block w-72" /> : null}
          <div className="flex-1 flex items-center justify-center p-4 bg-black/60 backdrop-blur-sm">
            <div className="bg-white rounded-xl shadow-xl w-full max-w-2xl max-h-[85vh] flex flex-col animate-in fade-in zoom-in duration-200">
            <div className="p-5 border-b border-gray-200 flex items-center justify-between">
              <div>
                <h3 className="text-lg font-bold text-gray-900">Add Room Assignments</h3>
                <p className="text-sm text-gray-500">Select rooms for <span className="font-medium text-gray-900">{selectedCourse.course_code}</span></p>
              </div>
            </div>

            <div className="p-5 overflow-y-auto flex-1 space-y-6">

              {/* 1. Meeting Type */}
              <div>
                <label className="block text-sm font-semibold text-gray-700 mb-2">Apply to Meeting Type</label>
                <div className="flex items-center gap-3">
                  {(['any', 'lecture', 'lab'] as MeetingType[]).map(t => (
                    <button
                      key={t}
                      onClick={() => setAddMeetingType(t)}
                      className={`flex-1 py-2.5 px-4 rounded-lg border text-sm font-medium transition-all capitalize
                                ${addMeetingType === t
                          ? 'bg-blue-50 border-blue-200 text-blue-700 shadow-sm ring-1 ring-blue-500'
                          : 'bg-white border-gray-200 text-gray-600 hover:border-gray-300 hover:bg-gray-50'}
                             `}
                    >
                      {t}
                    </button>
                  ))}
                </div>
              </div>

              {/* 2. Room Selector */}
              <div>
                <div className="flex items-center justify-between mb-2">
                  <label className="text-sm font-semibold text-gray-700">Select Rooms</label>
                  <span className="text-xs text-gray-500 bg-gray-100 px-2 py-0.5 rounded-full">
                    {addRoomIds.length} selected
                  </span>
                </div>

                <div className="relative mb-2">
                  <Search className="absolute left-3 top-1/2 -translate-y-1/2 text-gray-400" size={16} />
                  <input
                    type="text"
                    placeholder="Search rooms..."
                    value={addRoomSearch}
                    onChange={(e) => setAddRoomSearch(e.target.value)}
                    className="w-full pl-9 pr-4 py-2 bg-white border border-gray-200 rounded-lg text-sm focus:ring-2 focus:ring-blue-500 focus:border-blue-500 transition-all shadow-sm"
                  />
                </div>

                <div className="border border-gray-200 rounded-lg overflow-hidden h-64 flex flex-col">
                  {/* Header for list */}
                  <div className="bg-gray-50 border-b border-gray-200 px-3 py-2 text-xs font-semibold text-gray-500 flex">
                    <div className="flex-1">Room Code</div>
                    <div className="w-20 text-center">Type</div>
                    <div className="w-20 text-right">Capacity</div>
                  </div>

                  <div className="overflow-y-auto p-0 flex-1 bg-white">
                    {filteredAvailableRoomsForAdd.length === 0 ? (
                      <div className="h-full flex flex-col items-center justify-center text-gray-400 text-sm">
                        <p>No available rooms found for this criteria.</p>
                      </div>
                    ) : (
                      filteredAvailableRoomsForAdd.map(room => (
                        <label
                          key={room.id}
                          className={`flex items-center px-3 py-2 border-b border-gray-50 hover:bg-blue-50 cursor-pointer transition-colors
                                      ${addRoomIds.includes(room.id) ? 'bg-blue-50' : ''}
                                   `}
                        >
                          <input
                            type="checkbox"
                            className="w-4 h-4 text-blue-600 rounded border-gray-300 focus:ring-blue-500 mr-3"
                            checked={addRoomIds.includes(room.id)}
                            onChange={(e) => {
                              if (e.target.checked) setAddRoomIds(prev => [...prev, room.id])
                              else setAddRoomIds(prev => prev.filter(id => id !== room.id))
                            }}
                          />
                          <div className="flex-1 font-medium text-gray-700 text-sm">{room.room_code}</div>
                          <div className="w-20 text-center">
                            {room.is_lab ? (
                              <span className="text-[10px] bg-purple-100 text-purple-700 px-1.5 py-0.5 rounded border border-purple-200">LAB</span>
                            ) : (
                              <span className="text-[10px] bg-gray-100 text-gray-600 px-1.5 py-0.5 rounded border border-gray-200">LEC</span>
                            )}
                          </div>
                          <div className="w-20 text-right text-sm text-gray-500 font-mono">{room.capacity}</div>
                        </label>
                      ))
                    )}
                  </div>
                </div>
              </div>

              {/* 3. Options */}
              <label className="flex items-center gap-3 p-3 border border-gray-200 rounded-lg cursor-pointer hover:bg-gray-50 transition-colors">
                <input
                  type="checkbox"
                  checked={addIsPreferred}
                  onChange={e => setAddIsPreferred(e.target.checked)}
                  className="w-4 h-4 text-blue-600 rounded border-gray-300 focus:ring-blue-500"
                />
                <div>
                  <div className="text-sm font-medium text-gray-900">Mark as Preferred</div>
                  <div className="text-xs text-gray-500">Soft constraint: Scheduler will try to prioritizing these rooms but may use others if needed.</div>
                </div>
              </label>
            </div>

            <div className="p-5 border-t border-gray-200 bg-gray-50 rounded-b-xl flex items-center justify-end gap-3">
              <button
                onClick={() => setShowAddModal(false)}
                className="px-5 py-2.5 text-sm font-medium text-gray-600 hover:text-gray-800 hover:bg-gray-200 rounded-lg transition-colors"
              >
                Cancel
              </button>
              <button
                onClick={handleBulkAssign}
                disabled={addRoomIds.length === 0 || isLoading}
                className="px-5 py-2.5 text-sm font-medium text-white bg-[color:var(--color-primary)] hover:opacity-90 disabled:opacity-50 disabled:cursor-not-allowed rounded-lg shadow-sm transition-all"
              >
                {isLoading ? 'Saving...' : `Add ${addRoomIds.length} Assignment${addRoomIds.length !== 1 ? 's' : ''}`}
              </button>
            </div>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
