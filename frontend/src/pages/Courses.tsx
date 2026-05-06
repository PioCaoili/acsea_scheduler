import { useState, useEffect, useMemo } from 'react'
import { Plus, ChevronDown, ChevronRight, GraduationCap, BookOpen, Landmark } from 'lucide-react'
import { courseAPI, departmentAPI, offeringAPI } from '../api/endpoints'
import { Course, Department } from '../api/types'
import DataTable, { Column } from '../components/DataTable'
import FormModal, { FormField } from '../components/FormModal'
import BulkEditModal from '../components/BulkEditModal'
import { useUIStore } from '../store'
import {
  CHAIR_MODE_LABELS,
  getChairModeDepartmentIdsFromDepartments,
  getDefaultDepartmentIdForChairMode,
} from '../utils/chairMode'

type CourseRow = Course & {
  department_id?: string
  department_label?: string
}

type YearGroup = {
  year_level: number | null
  year_label: string
  courses: CourseRow[]
}

type DepartmentGroup = {
  department: Department | null
  department_label: string
  year_groups: YearGroup[]
  total_courses: number
}

type CourseSemesterEntry = {
  sem1: boolean
  sem2: boolean
  preferred: 1 | 2
}

const PREFERRED_DEPARTMENT_ORDER = ['cpe', 'ece', 'ce', 'arch', 'bio', 'math']

function normalizeDeptCode(value: string): string {
  return String(value || '').trim().toLowerCase().replace(/\s+/g, '')
}

function departmentOrderIndex(deptCode: string): number {
  const normalized = normalizeDeptCode(deptCode)
  const idx = PREFERRED_DEPARTMENT_ORDER.indexOf(normalized)
  return idx === -1 ? Number.POSITIVE_INFINITY : idx
}

function toOptionalNumber(value: any): number | null {
  if (value === '' || value == null) return null
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : null
}

function computePayUnitsFromValues(values: Record<string, any>): number | '' {
  const lectureHours = toOptionalNumber(values.lecture_hours)
  const labHours = toOptionalNumber(values.lab_hours)
  if (lectureHours !== null || labHours !== null) {
    return Math.max(0, (lectureHours || 0) + (labHours || 0))
  }

  const units = toOptionalNumber(values.units)
  return units !== null ? Math.max(0, units) : ''
}

export default function Courses() {
  const chairMode = useUIStore((state) => state.chairMode)
  const sidebarOpen = useUIStore((state) => state.sidebarOpen)
  const addNotification = useUIStore((state) => state.addNotification)
  const [courses, setCourses] = useState<CourseRow[]>([])
  const [departments, setDepartments] = useState<Department[]>([])
  const [courseDeptMap, setCourseDeptMap] = useState<Record<number, string[]>>({})
  const [rawOfferings, setRawOfferings] = useState<any[]>([])
  const [selectedDepartmentId, setSelectedDepartmentId] = useState('all')
  const [isLoading, setIsLoading] = useState(false)
  const [error, setError] = useState('')
  const [showModal, setShowModal] = useState(false)
  const [editingId, setEditingId] = useState<number | null>(null)
  const [editingDeptId, setEditingDeptId] = useState<string>('')
  const [formValues, setFormValues] = useState<Record<string, any>>({})
  const [formError, setFormError] = useState('')

  const [pendingCourseDelete, setPendingCourseDelete] = useState<null | {
    courseId: number
    courseLabel: string
    offeringIds: number[]
  }>(null)

  const [pendingBulkCourseDelete, setPendingBulkCourseDelete] = useState<null | {
    courseIds: number[]
    offeringIds: number[]
  }>(null)

  const [bulkSelectionResetKey, setBulkSelectionResetKey] = useState(0)

  const [bulkShowModal, setBulkShowModal] = useState(false)
  const [bulkIds, setBulkIds] = useState<number[]>([])
  const [bulkDeptId, setBulkDeptId] = useState<string>('')
  const [bulkSemester, setBulkSemester] = useState<1 | 2 | null>(null)
  const [bulkError, setBulkError] = useState('')

  // Collapsible state
  const [expandedDepts, setExpandedDepts] = useState<Record<string, boolean>>({})
  const [expandedYears, setExpandedYears] = useState<Record<string, boolean>>({})
  const allowedDepartmentIds = useMemo(
    () => getChairModeDepartmentIdsFromDepartments(chairMode, departments),
    [chairMode, departments]
  )

  const toggleDept = (key: string) => setExpandedDepts((prev) => ({ ...prev, [key]: !prev[key] }))
  const toggleYear = (key: string) => setExpandedYears((prev) => ({ ...prev, [key]: !prev[key] }))

  useEffect(() => {
    loadAll()
  }, [])

  useEffect(() => {
    setSelectedDepartmentId((previous) => {
      if (chairMode === 'all') return previous
      if (previous !== 'all' && allowedDepartmentIds.includes(previous)) return previous
      const defaultDepartmentId = getDefaultDepartmentIdForChairMode(chairMode, departments)
      return defaultDepartmentId ?? 'all'
    })
  }, [allowedDepartmentIds, chairMode, departments])

  const normalizeList = (data: any): any[] => {
    if (!data) return []
    if (Array.isArray(data)) return data
    if (Array.isArray(data.items)) return data.items
    return []
  }

  const getOfferingIdsForCourse = (courseId: number): number[] => {
    const list = normalizeList(rawOfferings)
    const ids: number[] = []

    for (const o of list) {
      if (Number(o?.course_id) !== Number(courseId)) continue
      const oid = Number(o?.id ?? o?.offering_id)
      if (!Number.isFinite(oid)) continue
      ids.push(oid)
    }

    // De-dupe for safety.
    return Array.from(new Set(ids))
  }

  const performCascadeDelete = async (courseId: number, offeringIds: number[]) => {
    try {
      setIsLoading(true)
      setError('')

      if (offeringIds.length > 0) {
        const results = await Promise.allSettled(
          offeringIds.map((id) => offeringAPI.delete(id, { force: true } as any))
        )

        const firstFailure = results.find((r) => r.status === 'rejected') as PromiseRejectedResult | undefined
        if (firstFailure) throw (firstFailure.reason || new Error('Failed to delete offering(s)'))
      }

      await courseAPI.delete(courseId)

      addNotification?.('success', 'Course and its offering(s) have been successfully deleted.')
      setPendingCourseDelete(null)
      await loadAll()
    } catch (err: any) {
      const message = err?.response?.data?.detail || err?.message || 'Failed to delete course'
      setError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const performCascadeDeleteMany = async (courseIds: number[], offeringIds: number[]) => {
    try {
      setIsLoading(true)
      setError('')

      if (offeringIds.length > 0) {
        const results = await Promise.allSettled(
          Array.from(new Set(offeringIds)).map((id) => offeringAPI.delete(id, { force: true } as any))
        )
        const firstFailure = results.find((r) => r.status === 'rejected') as PromiseRejectedResult | undefined
        if (firstFailure) throw (firstFailure.reason || new Error('Failed to delete offering(s)'))
      }

      const courseResults = await Promise.allSettled(courseIds.map((id) => courseAPI.delete(id)))
      const firstCourseFailure = courseResults.find((r) => r.status === 'rejected') as PromiseRejectedResult | undefined
      if (firstCourseFailure) throw (firstCourseFailure.reason || new Error('Failed to delete course(s)'))

      addNotification?.('success', 'Course and its offering(s) have been successfully deleted.')
      setPendingBulkCourseDelete(null)
      setBulkSelectionResetKey((k) => k + 1)
      await loadAll()
    } catch (err: any) {
      const message = err?.response?.data?.detail || err?.message || 'Failed to delete course(s)'
      setError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const loadAll = async () => {
    try {
      setIsLoading(true)
      setError('')

      // Load departments and courses
      const [deptData, courseData, offeringData] = await Promise.all([
        departmentAPI.list(0, 500),
        courseAPI.list(0, 5000),
        offeringAPI.list(0, 20000),
      ])

      const deptList = normalizeList(deptData) as Department[]
      const courseList = normalizeList(courseData) as Course[]
      const offeringList = normalizeList(offeringData)

      setDepartments(deptList)
      setRawOfferings(offeringList)

      // For each department, get its courses to build the mapping
      const deptCourseMap: Record<number, string[]> = {}
      await Promise.all(
        deptList.map(async (dept) => {
          try {
            const deptCourses = await departmentAPI.getCourses(dept.id)
            const deptCourseList = normalizeList(deptCourses)

            for (const dc of deptCourseList) {
              const courseId = dc.course_id ?? dc.id
              if (courseId) {
                if (!deptCourseMap[courseId]) {
                  deptCourseMap[courseId] = []
                }
                if (!deptCourseMap[courseId].includes(dept.id)) {
                  deptCourseMap[courseId].push(dept.id)
                }
              }
            }
          } catch (e: any) {
            // Ignore per-department mapping failures; other departments may still load.
          }
        })
      )

      // Fallback: if a course appears in course_offerings for a department, ensure the course
      // shows under that department in the Courses page even if course_departments mapping is missing.
      for (const o of offeringList) {
        const courseId = Number(o?.course_id)
        const deptId = String(o?.department_id || '')
        if (!Number.isFinite(courseId) || !deptId) continue
        if (!deptCourseMap[courseId]) deptCourseMap[courseId] = []
        if (!deptCourseMap[courseId].includes(deptId)) deptCourseMap[courseId].push(deptId)
      }

      setCourseDeptMap(deptCourseMap)
      setCourses(courseList)
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to load courses'
      setError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const offeringsAcademicYear = useMemo(() => {
    const list = normalizeList(rawOfferings).filter((offering) => (
      selectedDepartmentId === 'all' || String(offering?.department_id || '') === selectedDepartmentId
    ))
    let maxYear: number | null = null
    for (const o of list) {
      const y = Number(o?.academic_year)
      if (!Number.isFinite(y)) continue
      if (maxYear == null || y > maxYear) maxYear = y
    }
    return maxYear
  }, [rawOfferings, selectedDepartmentId])

  const courseSemestersByDeptCourse = useMemo(() => {
    const list = normalizeList(rawOfferings).filter((offering) => (
      selectedDepartmentId === 'all' || String(offering?.department_id || '') === selectedDepartmentId
    ))
    const ay = offeringsAcademicYear
    const map = new Map<string, CourseSemesterEntry>()
    const earliest = new Map<string, { offeringId: number; semester: 1 | 2 }>()
    if (ay == null) return map

    for (const o of list) {
      if (Number(o?.academic_year) !== ay) continue
      const courseId = Number(o?.course_id)
      if (!Number.isFinite(courseId)) continue
      const departmentId = String(o?.department_id || '').trim()
      if (!departmentId) continue
      const sem = Number(o?.semester)
      if (sem !== 1 && sem !== 2) continue
      const key = `${departmentId}::${courseId}`

      const oid = Number(o?.offering_id)
      if (Number.isFinite(oid)) {
        const current = earliest.get(key)
        if (!current || oid < current.offeringId) earliest.set(key, { offeringId: oid, semester: sem as 1 | 2 })
      }

      if (!map.has(key)) map.set(key, { sem1: false, sem2: false, preferred: 1 })
      const entry = map.get(key)!
      if (sem === 1) entry.sem1 = true
      if (sem === 2) entry.sem2 = true
    }

    // Pick a deterministic preferred semester per department+course so shared
    // cross-department courses do not leak another department's semester.
    for (const [key, entry] of map.entries()) {
      if (entry.sem1 && entry.sem2) {
        entry.preferred = earliest.get(key)?.semester ?? 1
      } else if (entry.sem2 && !entry.sem1) {
        entry.preferred = 2
      } else {
        entry.preferred = 1
      }
      map.set(key, entry)
    }
    return map
  }, [rawOfferings, offeringsAcademicYear, selectedDepartmentId])

  const getCourseSemesterEntry = (courseId: number, departmentId?: string | null): CourseSemesterEntry | undefined => {
    const normalizedDepartmentId = String(departmentId || '').trim()
    if (normalizedDepartmentId) {
      const scopedEntry = courseSemestersByDeptCourse.get(`${normalizedDepartmentId}::${courseId}`)
      if (scopedEntry) return scopedEntry
    }
    if (selectedDepartmentId !== 'all') {
      return courseSemestersByDeptCourse.get(`${selectedDepartmentId}::${courseId}`)
    }
    return undefined
  }

  const departmentsById = useMemo(() => {
    return Object.fromEntries((departments || []).map((d) => [d.id, d])) as Record<string, Department>
  }, [departments])

  const visibleDepartments = useMemo(() => {
    if (chairMode === 'all') return departments
    return departments.filter((department) => allowedDepartmentIds.includes(String(department.id)))
  }, [allowedDepartmentIds, chairMode, departments])

  const selectedDepartment = useMemo(() => {
    if (selectedDepartmentId === 'all') return null
    return departments.find((department) => String(department.id) === selectedDepartmentId) ?? null
  }, [departments, selectedDepartmentId])

  const grouped = useMemo((): DepartmentGroup[] => {
    const deptBuckets = new Map<string, Map<number | null, CourseRow[]>>()
    const unknownDeptKey = '__unknown__'

    for (const course of courses) {
      const deptIds = courseDeptMap[course.id] ?? []
      const yearLevel = course.year_level ?? null

      if (selectedDepartmentId !== 'all' && !deptIds.includes(selectedDepartmentId)) {
        continue
      }

      if (selectedDepartmentId === 'all' && allowedDepartmentIds.length > 0 && !deptIds.some((departmentId) => allowedDepartmentIds.includes(departmentId))) {
        continue
      }

      // If course has no departments, put in unknown bucket
      if (deptIds.length === 0 && selectedDepartmentId === 'all') {
        if (!deptBuckets.has(unknownDeptKey)) deptBuckets.set(unknownDeptKey, new Map())
        const yearBuckets = deptBuckets.get(unknownDeptKey)!
        if (!yearBuckets.has(yearLevel)) yearBuckets.set(yearLevel, [])
        yearBuckets.get(yearLevel)!.push({ ...course, department_id: undefined, department_label: undefined })
      } else {
        // Add course to each department it belongs to
        for (const deptId of deptIds) {
          if (selectedDepartmentId !== 'all' && deptId !== selectedDepartmentId) {
            continue
          }
          if (selectedDepartmentId === 'all' && allowedDepartmentIds.length > 0 && !allowedDepartmentIds.includes(deptId)) {
            continue
          }
          if (!deptBuckets.has(deptId)) deptBuckets.set(deptId, new Map())
          const yearBuckets = deptBuckets.get(deptId)!
          if (!yearBuckets.has(yearLevel)) yearBuckets.set(yearLevel, [])
          const dept = departmentsById[deptId]
          const deptLabel = dept ? `${dept.department_code} - ${dept.department_name}` : String(deptId)
          yearBuckets.get(yearLevel)!.push({ ...course, department_id: deptId, department_label: deptLabel })
        }
      }
    }

    const groups: DepartmentGroup[] = []
    for (const [deptId, yearBuckets] of deptBuckets.entries()) {
      const dept = deptId !== unknownDeptKey ? departmentsById[deptId] ?? null : null
      const departmentLabel = dept
        ? `${dept.department_code} - ${dept.department_name}`
        : 'Unassigned / Shared Courses'

      const yearGroups: YearGroup[] = []
      let totalCourses = 0

      for (const [yearLevel, yearCourses] of yearBuckets.entries()) {
        const sortedCourses = [...yearCourses].sort((a, b) => a.course_code.localeCompare(b.course_code))
        totalCourses += sortedCourses.length

        yearGroups.push({
          year_level: yearLevel,
          year_label: yearLevel != null ? `Year ${yearLevel}` : 'Unspecified Year',
          courses: sortedCourses,
        })
      }

      yearGroups.sort((a, b) => (a.year_level ?? 999) - (b.year_level ?? 999))

      groups.push({
        department: dept,
        department_label: departmentLabel,
        year_groups: yearGroups,
        total_courses: totalCourses,
      })
    }

    groups.sort((a, b) => {
      const ao = departmentOrderIndex(a.department?.department_code ?? '')
      const bo = departmentOrderIndex(b.department?.department_code ?? '')
      if (ao !== bo) return ao - bo
      return a.department_label.localeCompare(b.department_label)
    })

    return groups
  }, [allowedDepartmentIds, courses, courseDeptMap, departmentsById, selectedDepartmentId])

  const departmentOptions = useMemo(() => {
    const list = [...visibleDepartments]
    list.sort((a, b) => {
      const ao = departmentOrderIndex(a.department_code)
      const bo = departmentOrderIndex(b.department_code)
      if (ao !== bo) return ao - bo
      return a.department_code.localeCompare(b.department_code)
    })
    return list.map((d) => ({
      value: d.id,
      label: `${d.department_code} - ${d.department_name}`,
    }))
  }, [visibleDepartments])

  const handleAdd = () => {
    setEditingId(null)
    setEditingDeptId(
      selectedDepartmentId !== 'all'
        ? selectedDepartmentId
        : (getDefaultDepartmentIdForChairMode(chairMode, departments) ?? '')
    )
    setFormValues({
      course_code: '',
      course_name: '',
      department_id:
        selectedDepartmentId !== 'all'
          ? selectedDepartmentId
          : (getDefaultDepartmentIdForChairMode(chairMode, departments) ?? ''),
      semester: 1,
      year_level: 1,
      is_lab: false,
      units: 3,
      lecture_hours: 3,
      lab_hours: 0,
      pay_units: 3,
    })
    setFormError('')
    setShowModal(true)
  }

  const handleEdit = (course: CourseRow) => {
    setEditingId(course.id)
    const contextDeptId = String(course.department_id ?? (courseDeptMap[course.id] ?? [])[0] ?? '')
    setEditingDeptId(contextDeptId)
    const units = (course as any).units ?? 3
    const semesterPref = (() => {
      const entry = getCourseSemesterEntry(Number(course.id), contextDeptId)
      if (!entry) return 1
      if (entry.sem1 && !entry.sem2) return 1
      if (entry.sem2 && !entry.sem1) return 2
      return entry.preferred ?? 1
    })()
    setFormValues({
      course_code: course.course_code,
      course_name: course.course_name,
      department_id: contextDeptId,
      semester: semesterPref,
      year_level: course.year_level,
      is_lab: course.is_lab,
      units,
      pay_units: (course as any).pay_units ?? computePayUnitsFromValues(course as any),
      lecture_hours: course.lecture_hours,
      lab_hours: course.lab_hours,
    })
    setFormError('')
    setShowModal(true)
  }

  const pickAvailableSectionId = (existing: string[]): string => {
    const used = new Set(existing.map((s) => String(s || '').trim().toUpperCase()).filter(Boolean))
    for (let i = 0; i < 26; i++) {
      const ch = String.fromCharCode('A'.charCodeAt(0) + i)
      if (!used.has(ch)) return ch
    }
    return 'A'
  }

  const ensureOfferingForCourseInSemester = async (courseId: number, departmentId: string, semester: 1 | 2) => {
    const academicYear = offeringsAcademicYear ?? new Date().getFullYear()
    if (!Number.isFinite(academicYear)) return
    if (!departmentId) return

    const list = normalizeList(rawOfferings)
    const offeringsForCourseAy = list.filter(
      (o) => Number(o?.course_id) === Number(courseId) && Number(o?.academic_year) === Number(academicYear)
    )

    const offeringsInTargetSem = offeringsForCourseAy.filter((o) => Number(o?.semester) === semester)

    // If an offering already exists in the target semester, keep it there and
    // (best-effort) align its department with the selected department.
    if (offeringsInTargetSem.length > 0) {
      const candidate = [...offeringsInTargetSem]
        .filter((o) => Number.isFinite(Number(o?.offering_id)))
        .sort((a, b) => Number(a?.offering_id) - Number(b?.offering_id))[0]

      if (candidate && String(candidate?.department_id ?? '') !== String(departmentId)) {
        await offeringAPI.update(Number(candidate.offering_id), { department_id: String(departmentId) } as any)
      }
      return
    }

    const usedSections = offeringsForCourseAy
      .filter((o) => Number(o?.semester) === semester)
      .map((o) => String(o?.section_id ?? ''))
    const nextSectionId = pickAvailableSectionId(usedSections)

    const movable = [...offeringsForCourseAy]
      .filter((o) => Number.isFinite(Number(o?.offering_id)))
      .sort((a, b) => Number(a?.offering_id) - Number(b?.offering_id))[0]

    if (movable?.offering_id) {
      await offeringAPI.update(Number(movable.offering_id), {
        semester,
        section_id: nextSectionId,
        department_id: String(departmentId),
      } as any)
      return
    }

    await offeringAPI.create({
      course_id: Number(courseId),
      department_id: String(departmentId),
      academic_year: Number(academicYear),
      semester,
      section_id: nextSectionId,
      professor_id: null,
      is_professor_locked: false,
      expected_student_count: null,
      curriculum_note: null,
      notes: null,
    } as any)
  }

  const handleDelete = async (id: number) => {
    const course = courses.find((c) => Number(c.id) === Number(id))
    const courseLabel = course ? `${course.course_code} - ${course.course_name}` : `Course #${id}`

    const offeringIds = getOfferingIdsForCourse(id)
    if (offeringIds.length > 0) {
      setPendingCourseDelete({ courseId: id, courseLabel, offeringIds })
      return
    }

    const ok = window.confirm('Are you sure you want to delete this course?')
    if (!ok) return

    await performCascadeDelete(id, [])
  }

  const openBulkEdit = async (ids: Array<number | string>, deptId?: string | null, semester?: 1 | 2) => {
    setBulkIds(ids.map((x) => Number(x)).filter((x) => Number.isFinite(x)))
    setBulkDeptId(String(deptId || ''))
    setBulkSemester(semester ?? null)
    setBulkError('')
    setBulkShowModal(true)
  }

  const handleBulkDelete = async (ids: Array<number | string>) => {
    const normalized = ids.map((x) => Number(x)).filter((x) => Number.isFinite(x))
    const offeringIds = normalized.flatMap((courseId) => getOfferingIdsForCourse(courseId))

    if (offeringIds.length > 0) {
      setPendingBulkCourseDelete({ courseIds: normalized, offeringIds })
      return false
    }

    const ok = window.confirm(`Delete ${normalized.length} selected course(s)?`)
    if (!ok) return false

    await performCascadeDeleteMany(normalized, [])
    return true
  }

  const handleBulkSubmit = async (updatedRows: Array<{ id: string | number } & Record<string, any>>) => {
    try {
      setIsLoading(true)
      setBulkError('')

      const updated = await Promise.all(
        updatedRows.map(async (r) => {
          const originalCourseId = Number(r.id)
          let courseId = originalCourseId
          const nextDeptId = String(r.department_id || '')
          const currentDeptId = String(bulkDeptId || (courseDeptMap[courseId] ?? [])[0] || '')

          // If this course is cross-listed, split it so edits are department-specific.
          const assignedDeptIds = courseDeptMap[courseId] ?? []
          if (currentDeptId && assignedDeptIds.length > 1) {
            const cloned = await courseAPI.cloneForDepartment(courseId, currentDeptId)
            courseId = Number(cloned.id)
          }

          const res = await courseAPI.update(courseId, {
            course_code: r.course_code,
            course_name: r.course_name,
            year_level: Number(r.year_level),
            units: Number(r.units),
            pay_units: (() => {
              const explicit = toOptionalNumber(r.pay_units)
              if (explicit !== null) return explicit
              const computed = computePayUnitsFromValues(r)
              return computed === '' ? undefined : Number(computed)
            })(),
            lecture_hours: Number(r.lecture_hours),
            lab_hours: Number(r.lab_hours),
            is_lab: Boolean(r.is_lab),
          } as any)

          if (nextDeptId !== currentDeptId) {
            if (currentDeptId) {
              await courseAPI.unassignFromDepartment(courseId, currentDeptId)
            }
            if (nextDeptId) {
              await courseAPI.assignToDepartment(courseId, nextDeptId, true)
            }
          }

          const semester = Number(r.semester)
          if (nextDeptId && (semester === 1 || semester === 2)) {
            await ensureOfferingForCourseInSemester(courseId, nextDeptId, semester as 1 | 2)
          }

          return res
        })
      )
      setCourses((prev) => {
        const next = [...prev]
        for (const u of updated) {
          const idx = next.findIndex((c) => c.id === u.id)
          if (idx >= 0) next[idx] = u
          else next.push(u)
        }
        return next
      })
      setBulkShowModal(false)
      void loadAll()
    } catch (err: any) {
      const message = err?.response?.data?.detail || 'Failed to edit all courses'
      setBulkError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const handleSubmit = async (values: Record<string, any>) => {
    try {
      setIsLoading(true)
      setFormError('')

      const nextDeptId = String(values.department_id || '')
      const payload = {
        ...Object.fromEntries(Object.entries(values).filter(([k]) => k !== 'department_id' && k !== 'semester')),
        year_level: parseInt(values.year_level),
        units: parseInt(values.units),
        pay_units: (() => {
          const explicit = toOptionalNumber(values.pay_units)
          if (explicit !== null) return explicit
          const computed = computePayUnitsFromValues(values)
          return computed === '' ? undefined : Number(computed)
        })(),
        lecture_hours: parseInt(values.lecture_hours),
        lab_hours: parseInt(values.lab_hours),
      }
      if (editingId) {
        let targetCourseId = editingId
        const currentDeptId = String(editingDeptId || (courseDeptMap[editingId] ?? [])[0] || '')
        const assignedDeptIds = courseDeptMap[editingId] ?? []
        if (currentDeptId && assignedDeptIds.length > 1) {
          const cloned = await courseAPI.cloneForDepartment(targetCourseId, currentDeptId)
          targetCourseId = Number(cloned.id)
        }

        const updated = await courseAPI.update(targetCourseId, payload)
        setCourses((prev) => {
          const idx = prev.findIndex((c) => c.id === updated.id)
          if (idx >= 0) return prev.map((c) => (c.id === updated.id ? updated : c))
          return [...prev, updated]
        })
        if (nextDeptId !== currentDeptId) {
          if (currentDeptId) {
            await courseAPI.unassignFromDepartment(targetCourseId, currentDeptId)
          }
          if (nextDeptId) {
            await courseAPI.assignToDepartment(targetCourseId, nextDeptId, true)
          }
        }

        const semester = Number(values.semester)
        if (nextDeptId && (semester === 1 || semester === 2)) {
          await ensureOfferingForCourseInSemester(targetCourseId, nextDeptId, semester as 1 | 2)
        }
      } else {
        const created = await courseAPI.create({
          ...(payload as any),
          department_id: nextDeptId || undefined,
          is_primary: true,
        } as any)
        setCourses([...courses, created])

        const semester = Number(values.semester)
        if (nextDeptId && (semester === 1 || semester === 2)) {
          await ensureOfferingForCourseInSemester(Number(created.id), nextDeptId, semester as 1 | 2)
        }
      }
      setShowModal(false)
      setEditingDeptId('')
      // Reload to get updated department mappings
      void loadAll()
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to save course'
      setFormError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const columns: Column<CourseRow>[] = [
    { header: 'Code', key: 'course_code', width: '120px', render: (value) => {
      // Strip department suffix (e.g., NSCS101-CPE -> NSCS101) for display
      const code = String(value || '')
      return code.replace(/-(CPE|ECE|CE|ARCHI|NATSCHI|MATH)$/i, '')
    }},
    { header: 'Name', key: 'course_name' },
    { header: 'Units', key: 'units' as any, width: '80px', render: (value) => (value ?? '—') as any },
    { header: 'Pay Units', key: 'pay_units' as any, width: '90px', render: (_, row) => ((row as any)?.pay_units ?? (row as any)?.units ?? '—') as any },
    { header: 'Lec Hrs', key: 'lecture_hours', width: '90px' },
    { header: 'Lab Hrs', key: 'lab_hours', width: '90px' },
    { header: 'Lab', key: 'is_lab', width: '70px', render: (value) => (value ? 'Yes' : 'No') },
  ]

  const fields: FormField[] = [
    // Program
    { name: 'department_id', label: 'Program', type: 'select', options: departmentOptions, colSpan: 2 },

    // Course Code | Course Name
    { name: 'course_code', label: 'Course Code', type: 'text', placeholder: 'e.g., CS101', required: true },
    { name: 'course_name', label: 'Course Name', type: 'text', placeholder: 'e.g., Introduction to Programming', required: true },

    // Year Level | Semester
    { name: 'year_level', label: 'Year Level', type: 'number', required: true, min: 1, step: 1 },
    {
      name: 'semester',
      label: 'Semester',
      type: 'select',
      required: true,
      options: [
        { value: 1, label: '1' },
        { value: 2, label: '2' },
      ],
    },

    // Units | Pay Units
    { name: 'units', label: 'Units', type: 'number', required: true, min: 0, step: 1 },
    { name: 'pay_units', label: 'Pay Units', type: 'number', required: false, min: 0, step: 1 },

    // Lecture Hours | Lab Hours
    { name: 'lecture_hours', label: 'Lecture Hours', type: 'number', required: true, min: 0, step: 1 },
    { name: 'lab_hours', label: 'Lab Hours', type: 'number', required: true, min: 0, step: 1 },

    // Inline checkbox row
    { name: 'is_lab', label: 'Is Lab Course', type: 'checkbox', colSpan: 2, inlineLabel: true },
  ]

  const bulkRows = useMemo(() => {
    const selected = courses.filter((c) => bulkIds.includes(c.id))
    return selected.map((c) => ({
      ...c,
      department_id: bulkDeptId || ((courseDeptMap[c.id] ?? [])[0] ?? ''),
      semester: (() => {
        const entry = getCourseSemesterEntry(Number(c.id), bulkDeptId || ((courseDeptMap[c.id] ?? [])[0] ?? ''))
        if (!entry) return bulkSemester ?? 1
        if (entry.sem1 && !entry.sem2) return 1
        if (entry.sem2 && !entry.sem1) return 2
        return entry.preferred ?? (bulkSemester ?? 1)
      })(),
    }))
  }, [bulkDeptId, bulkIds, bulkSemester, courseDeptMap, courseSemestersByDeptCourse, courses])

  return (
    <div className="space-y-6">
      {error && (
        <div className="p-4 bg-red-50 border border-red-200 text-red-700 rounded-lg">{error}</div>
      )}

      <div className="card">
        <div className="flex items-start justify-between gap-3 mb-1">
          <h2 className="text-2xl font-bold flex items-center gap-2">
            <span className="inline-flex h-10 w-10 items-center justify-center rounded-xl border border-green-100 bg-green-50 text-green-700">
              <BookOpen size={20} />
            </span>
            <span>Courses</span>
          </h2>
          <div className="flex items-center gap-2">
            <button onClick={handleAdd} className="btn btn-primary flex items-center gap-2">
              <Plus size={20} />
              Add New
            </button>
          </div>
        </div>

        {offeringsAcademicYear != null && (
          <div className="text-sm text-gray-600">Separated by semester (based on offerings).</div>
        )}
      </div>

      <div className="bg-gray-50 border border-gray-200 rounded-lg px-4 py-3 flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-2">
          <label htmlFor="coursesDepartment" className="text-sm font-medium text-gray-700 whitespace-nowrap">
            Program
          </label>
          <select
            id="coursesDepartment"
            className="px-3 py-2 bg-white border border-gray-200 rounded-lg text-sm focus:ring-2 focus:ring-blue-500 focus:border-blue-500 transition-all"
            value={selectedDepartmentId}
            onChange={(e) => setSelectedDepartmentId(e.target.value)}
          >
            <option value="all">{chairMode === 'all' ? 'All Programs' : `All Programs in ${CHAIR_MODE_LABELS[chairMode]}`}</option>
            {visibleDepartments.map((department) => (
              <option key={department.id} value={String(department.id)}>
                {department.department_code} - {department.department_name}
              </option>
            ))}
          </select>
        </div>

        {selectedDepartment ? (
          <div className="text-sm text-gray-600">
            Showing courses for {selectedDepartment.department_code} - {selectedDepartment.department_name}
          </div>
        ) : chairMode !== 'all' ? (
          <div className="text-sm text-gray-600">Showing courses for{CHAIR_MODE_LABELS[chairMode]}</div>
        ) : (
          <div className="text-sm text-gray-600">Showing courses across all programs</div>
        )}
      </div>

      {selectedDepartment && (
        <div className="rounded-lg border border-blue-200 bg-blue-50 px-4 py-3 text-sm text-blue-800">
          New courses will default to {selectedDepartment.department_code}. Semester grouping is based on offerings for this program.
        </div>
      )}

      {!selectedDepartment && chairMode !== 'all' && (
        <div className="rounded-lg border border-blue-200 bg-blue-50 px-4 py-3 text-sm text-blue-800">
          Showing grouped courses for {CHAIR_MODE_LABELS[chairMode]}.
        </div>
      )}

      <div className="space-y-6">
        {grouped.length === 0 ? (
          <div className="card text-center py-12">
            <div className="text-6xl mb-4">📭</div>
            <h3 className="text-xl font-semibold text-gray-700 mb-2">No Courses Found</h3>
            <p className="text-gray-500">
              {selectedDepartment
                ? `No courses found for ${selectedDepartment.department_code} - ${selectedDepartment.department_name}.`
                : 'Add courses to get started.'}
            </p>
          </div>
        ) : (
          grouped.map((deptGroup) => {
            const deptKey = deptGroup.department?.id ?? deptGroup.department_label
            const deptExpanded = expandedDepts[deptKey] ?? true

            return (
              <div key={deptKey} className="card border-l-4 border-l-blue-500">
                {/* Department Header */}
                <button type="button" onClick={() => toggleDept(deptKey)} className="w-full text-left">
                  <div className="flex items-center justify-between gap-3">
                    <div className="flex items-center gap-3">
                      {deptExpanded ? <ChevronDown size={20} className="text-gray-500" /> : <ChevronRight size={20} className="text-gray-500" />}
                      <Landmark size={24} className="text-blue-600" />
                      <div>
                        <div className="text-lg font-bold text-gray-800">{deptGroup.department_label}</div>
                        <div className="text-sm text-gray-500">
                          {deptGroup.year_groups.length} year level(s) • {deptGroup.total_courses} course(s)
                        </div>
                      </div>
                    </div>
                  </div>
                </button>

                {deptExpanded && (
                  <div className="mt-4 ml-6 space-y-3">
                    {deptGroup.year_groups.map((yearGroup) => {
                      const yearKey = `${deptKey}||${yearGroup.year_level ?? 'NA'}`
                      const yearExpanded = expandedYears[yearKey] ?? true

                      return (
                        <div key={yearKey} className="rounded-lg border border-gray-200 bg-gray-50">
                          {/* Year Level Header */}
                          <div className="p-3">
                            <button type="button" onClick={() => toggleYear(yearKey)} className="flex items-center gap-2 text-left">
                              {yearExpanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                              <GraduationCap size={16} className="text-green-600" />
                              <span className="font-medium">{yearGroup.year_label}</span>
                              <span className="text-sm text-gray-500">({yearGroup.courses.length} courses)</span>
                            </button>
                          </div>

                          {yearExpanded && (
                            <div className="border-t border-gray-200 p-3 space-y-4">
                              {([1, 2] as const).map((sem) => {
                                const semLabel = sem === 1 ? '1st Semester' : '2nd Semester'
                                const semCourses = offeringsAcademicYear == null
                                  ? yearGroup.courses
                                  : yearGroup.courses.filter((c) => {
                                      const entry = getCourseSemesterEntry(
                                        Number(c.id),
                                        String(c.department_id ?? deptGroup.department?.id ?? ''),
                                      )
                                      if (!entry) return sem === 1
                                      const has1 = Boolean(entry.sem1)
                                      const has2 = Boolean(entry.sem2)
                                      if (has1 && has2) return entry.preferred === sem
                                      return sem === 1 ? has1 : has2
                                    })

                                return (
                                  <div key={`${yearKey}||sem${sem}`} className="rounded-lg border border-gray-200 bg-white">
                                    <div className="px-4 py-3 border-b border-gray-200 flex items-center justify-between">
                                      <div className="text-sm font-semibold text-gray-700">{semLabel}</div>
                                      <div className="text-xs text-gray-500">{semCourses.length} course(s)</div>
                                    </div>
                                    <div className="p-2">
                                      <DataTable
                                        title={undefined}
                                        data={semCourses}
                                        columns={columns}
                                        onEdit={handleEdit}
                                        onDelete={(id) => handleDelete(Number(id))}
                                        confirmDelete={false}
                                        rowActionsIconOnly
                                        onBulkEdit={(ids) => openBulkEdit(ids, deptGroup.department?.id ?? null, sem)}
                                        onBulkDelete={handleBulkDelete}
                                        confirmBulkDelete={false}
                                        selectionResetKey={bulkSelectionResetKey}
                                        isLoading={isLoading}
                                      />
                                    </div>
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
            )
          })
        )}
      </div>

      <FormModal
        title={editingId ? 'Edit Course' : 'Add Course'}
        isOpen={showModal}
        fields={fields}
        values={formValues}
        onClose={() => setShowModal(false)}
        onSubmit={handleSubmit}
        isLoading={isLoading}
        error={formError}
        onValueChange={(name, value) => {
          setFormValues((prev) => {
            const next = { ...prev, [name]: value }
            if (name === 'lecture_hours' || name === 'lab_hours') {
              next.pay_units = computePayUnitsFromValues(next)
            }
            return next
          })
        }}
        fieldsLayout="grid"
        gridColumns={2}
        maxWidthClassName="max-w-2xl"
      />

      <BulkEditModal
        title={bulkIds.length > 0 ? `Edit All Courses (${bulkIds.length})` : 'Edit All Courses'}
        isOpen={bulkShowModal}
        fields={fields}
        rows={bulkRows as any}
        onClose={() => setBulkShowModal(false)}
        onSubmit={handleBulkSubmit as any}
        isLoading={isLoading}
        error={bulkError}
        rowLabel={(r: any) => r.course_code || `#${r.id}`}
      />

      {pendingCourseDelete && (
        <div className="fixed inset-0 z-50 flex">
          {sidebarOpen ? <div className="hidden md:block w-72" /> : null}
          <div className="flex-1 bg-black/45 backdrop-blur-[2px] flex items-center justify-center p-4">
            <div className="bg-white rounded-lg shadow-lg w-full max-w-lg max-h-[90vh] overflow-y-auto">
              <div className="flex items-center justify-between p-6 border-b border-gray-200 sticky top-0 bg-white">
                <h2 className="text-xl font-bold text-gray-900">Confirm Deletion</h2>
              </div>

              <div className="p-6 space-y-3">
                <div className="text-sm text-gray-800">
                  <div className="font-semibold">{pendingCourseDelete.courseLabel}</div>
                  <div className="mt-2">
                    {(() => {
                      const count = pendingCourseDelete.offeringIds.length
                      const plural = count === 1 ? '' : 's'
                      return (
                        <>This course has {count} active offering{plural}. Deleting the course will also permanently delete all associated course offering{plural}. Are you sure you want to proceed?</>
                      )
                    })()}
                  </div>
                </div>
              </div>

              <div className="flex items-center justify-end gap-3 px-6 pb-6 pt-4 border-t border-gray-200">
                <button
                  type="button"
                  onClick={() => setPendingCourseDelete(null)}
                  className="px-5 py-2.5 text-sm font-medium text-gray-600 hover:text-gray-800 hover:bg-gray-200 rounded-lg transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                  disabled={isLoading}
                >
                  Cancel
                </button>
                <button
                  type="button"
                  onClick={() => performCascadeDelete(pendingCourseDelete.courseId, pendingCourseDelete.offeringIds)}
                  className="px-5 py-2.5 text-sm font-medium text-white bg-[color:var(--color-error)] hover:opacity-90 disabled:opacity-50 disabled:cursor-not-allowed rounded-lg shadow-sm transition-all"
                  disabled={isLoading}
                >
                  {isLoading ? 'Deleting...' : 'Delete Anyway'}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {pendingBulkCourseDelete && (
        <div className="fixed inset-0 z-50 flex">
          {sidebarOpen ? <div className="hidden md:block w-72" /> : null}
          <div className="flex-1 bg-black/45 backdrop-blur-[2px] flex items-center justify-center p-4">
            <div className="bg-white rounded-lg shadow-lg w-full max-w-lg max-h-[90vh] overflow-y-auto">
              <div className="flex items-center justify-between p-6 border-b border-gray-200 sticky top-0 bg-white">
                <h2 className="text-xl font-bold text-gray-900">Confirm Deletion</h2>
              </div>

              <div className="p-6 space-y-3">
                <div className="text-sm text-gray-800">
                  <div className="font-semibold">Delete {pendingBulkCourseDelete.courseIds.length} course(s)</div>
                  <div className="mt-2">
                    {(() => {
                      const count = Array.from(new Set(pendingBulkCourseDelete.offeringIds)).length
                      const plural = count === 1 ? '' : 's'
                      const coursePlural = pendingBulkCourseDelete.courseIds.length === 1 ? '' : 's'
                      return (
                        <>These course{coursePlural} have {count} active offering{plural}. Deleting the course{coursePlural} will also permanently delete all associated course offering{plural}. Are you sure you want to proceed?</>
                      )
                    })()}
                  </div>
                </div>
              </div>

              <div className="flex items-center justify-end gap-3 px-6 pb-6 pt-4 border-t border-gray-200">
                <button
                  type="button"
                  onClick={() => setPendingBulkCourseDelete(null)}
                  className="px-5 py-2.5 text-sm font-medium text-gray-600 hover:text-gray-800 hover:bg-gray-200 rounded-lg transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                  disabled={isLoading}
                >
                  Cancel
                </button>
                <button
                  type="button"
                  onClick={() => performCascadeDeleteMany(pendingBulkCourseDelete.courseIds, pendingBulkCourseDelete.offeringIds)}
                  className="px-5 py-2.5 text-sm font-medium text-white bg-[color:var(--color-error)] hover:opacity-90 disabled:opacity-50 disabled:cursor-not-allowed rounded-lg shadow-sm transition-all"
                  disabled={isLoading}
                >
                  {isLoading ? 'Deleting...' : 'Delete Anyway'}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
