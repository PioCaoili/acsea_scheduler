import { useMemo, useState } from 'react'
import { courseAPI, departmentAPI, offeringAPI, professorAPI, roomAPI, timeslotAPI } from '../api/endpoints'
import type { Course, Department, Professor, Room, Timeslot } from '../api/types'

export type OfferingRow = {
  id: number
  course_id: number
  course: string
  is_lab: boolean
  professor_id: number | null
  professor: string
  eligible_professor_ids: number[]
  eligible_professors: string
  is_professor_locked: boolean
  department_id?: string | null
  academic_year: number
  semester: number
  section_id: string
  expected_student_count?: number | null
  curriculum_note?: string | null
  notes?: string | null
  locked_lecture_room_id?: number | null
  locked_lecture_timeslot_id?: number | null
  locked_lab_room_id?: number | null
  locked_lab_timeslot_id?: number | null
}

type YearGroup = {
  year_level: number | null
  year_label: string
  offerings: OfferingRow[]
}

type DepartmentGroup = {
  department: Department | null
  department_label: string
  year_groups: YearGroup[]
  total_offerings: number
}

const normalizeList = (data: any): any[] => {
  if (!data) return []
  if (Array.isArray(data)) return data
  if (Array.isArray(data.items)) return data.items
  return []
}

export function useCourseOfferingsCatalog() {
  const [isLoading, setIsLoading] = useState(false)
  const [error, setError] = useState('')

  const [courses, setCourses] = useState<Course[]>([])
  const [professors, setProfessors] = useState<Professor[]>([])
  const [departments, setDepartments] = useState<Department[]>([])
  const [rooms, setRooms] = useState<Room[]>([])
  const [timeslots, setTimeslots] = useState<Timeslot[]>([])

  const [courseDeptMap, setCourseDeptMap] = useState<Record<number, string[]>>({})
  const [courseDeptMapKey, setCourseDeptMapKey] = useState<string>('')

  const [rawOfferings, setRawOfferings] = useState<any[]>([])

  const coursesById = useMemo(() => Object.fromEntries((courses || []).map((c) => [c.id, c])) as Record<number, Course>, [courses])
  const professorsById = useMemo(() => Object.fromEntries((professors || []).map((p) => [p.id, p])) as Record<number, Professor>, [professors])

  const departmentsById = useMemo(
    () => Object.fromEntries((departments || []).map((d) => [String(d.id), d])) as Record<string, Department>,
    [departments]
  )

  const offeringRows: OfferingRow[] = useMemo(() => {
    const list = normalizeList(rawOfferings)

    return list
      .map((o: any) => {
        const id = Number(o.id ?? o.offering_id)
        const courseId = Number(o.course_id)
        const course = coursesById[courseId]

        const professorId = o.professor_id == null ? null : Number(o.professor_id)
        const professor = professorId != null ? professorsById[professorId] : null

        const courseLabel = course ? `${course.course_code} - ${course.course_name}` : `COURSE#${String(courseId || '?')}`
        const professorLabel = professor ? professor.professor_name : 'Unassigned'

        const eligibleIdsRaw: unknown[] = Array.isArray(o.eligible_professor_ids) ? o.eligible_professor_ids : []
        const eligibleIds: number[] = eligibleIdsRaw
          .map((x: unknown) => Number(x))
          .filter((x: number) => Number.isFinite(x))
          .sort((a: number, b: number) => a - b)

        const eligibleNames: string[] = eligibleIds
          .map((pid: number) => professorsById[pid]?.professor_name)
          .filter((n): n is string => Boolean(n))
        const eligibleLabel = eligibleNames.length > 0 ? eligibleNames.join(', ') : '-'

        return {
          id,
          course_id: courseId,
          course: courseLabel,
          is_lab: Boolean(course?.is_lab),
          professor_id: professorId,
          professor: professorLabel,
          eligible_professor_ids: eligibleIds,
          eligible_professors: eligibleLabel,
          is_professor_locked: Boolean(o.is_professor_locked),
          department_id: o.department_id ?? null,
          academic_year: Number(o.academic_year),
          semester: Number(o.semester),
          section_id: String(o.section_id ?? ''),
          expected_student_count: o.expected_student_count ?? null,
          curriculum_note: o.curriculum_note ?? null,
          notes: o.notes ?? null,
          locked_lecture_room_id: o.locked_lecture_room_id ?? null,
          locked_lecture_timeslot_id: o.locked_lecture_timeslot_id ?? null,
          locked_lab_room_id: o.locked_lab_room_id ?? null,
          locked_lab_timeslot_id: o.locked_lab_timeslot_id ?? null,
        } satisfies OfferingRow
      })
      .filter((r) => Number.isFinite(r.id))
  }, [rawOfferings, coursesById, professorsById])

  const grouped: DepartmentGroup[] = useMemo(() => {
    const map = new Map<string, { department: Department | null; department_label: string; yearMap: Map<string, YearGroup> }>()

    for (const row of offeringRows) {
      const course = coursesById[row.course_id]
      const yearLevel = course?.year_level ?? null
      const yearLabel = yearLevel != null ? `Year ${yearLevel}` : 'Year N/A'

      const deptId = row.department_id != null ? String(row.department_id) : ''
      const dept = deptId ? departmentsById[deptId] : null
      const deptLabel = dept ? `${dept.department_code} - ${dept.department_name}` : 'Unknown Department'
      const deptKey = dept?.id ? String(dept.id) : deptLabel

      if (!map.has(deptKey)) {
        map.set(deptKey, { department: dept, department_label: deptLabel, yearMap: new Map() })
      }

      const entry = map.get(deptKey)!
      const yearKey = String(yearLevel ?? 'NA')
      if (!entry.yearMap.has(yearKey)) {
        entry.yearMap.set(yearKey, { year_level: yearLevel, year_label: yearLabel, offerings: [] })
      }
      entry.yearMap.get(yearKey)!.offerings.push(row)
    }

    const groups: DepartmentGroup[] = Array.from(map.values()).map((g) => {
      const yearGroups = Array.from(g.yearMap.values())
      yearGroups.sort((a, b) => (a.year_level ?? 999) - (b.year_level ?? 999))

      // Sort offerings for stable display
      for (const yg of yearGroups) {
        yg.offerings.sort((a, b) => {
          if (a.course !== b.course) return a.course.localeCompare(b.course)
          if (a.section_id !== b.section_id) return a.section_id.localeCompare(b.section_id)
          return a.id - b.id
        })
      }

      return {
        department: g.department,
        department_label: g.department_label,
        year_groups: yearGroups,
        total_offerings: yearGroups.reduce((acc, y) => acc + (y.offerings?.length ?? 0), 0),
      }
    })

    groups.sort((a, b) => a.department_label.localeCompare(b.department_label))
    return groups
  }, [offeringRows, coursesById, departmentsById])

  const reload = async (filters?: { departmentId?: string | null }) => {
    try {
      setIsLoading(true)
      setError('')

      const [cs, ps, ds, offs, rs, ts] = await Promise.all([
        courseAPI.list(0, 5000),
        professorAPI.list(0, 5000),
        departmentAPI.list(0, 500),
        offeringAPI.list(0, 20000, {
          ...(filters?.departmentId ? { department_id: filters.departmentId } : {}),
        }),
        roomAPI.list(0, 1000),
        timeslotAPI.list(0, 5000),
      ])

      const deptList = normalizeList(ds) as Department[]
      const offeringList = normalizeList(offs)

      setCourses(normalizeList(cs) as Course[])
      setProfessors(normalizeList(ps) as Professor[])
      setDepartments(deptList)
      setRawOfferings(offeringList)
      setRooms(normalizeList(rs) as Room[])
      setTimeslots(normalizeList(ts) as Timeslot[])

      // Build course→department mapping from authoritative department→courses endpoint.
      // Cache by department-id set so we don't refetch on every filter reload.
      const deptKey = deptList
        .map((d) => String(d.id))
        .filter(Boolean)
        .sort()
        .join('|')

      if (deptKey && deptKey !== courseDeptMapKey) {
        const deptCourseMap: Record<number, string[]> = {}

        await Promise.all(
          deptList.map(async (dept) => {
            try {
              const deptCourses = await departmentAPI.getCourses(dept.id)
              const deptCourseList = normalizeList(deptCourses)

              for (const dc of deptCourseList) {
                const courseId = Number((dc as any).course_id ?? (dc as any).id)
                if (!Number.isFinite(courseId)) continue

                if (!deptCourseMap[courseId]) deptCourseMap[courseId] = []
                if (!deptCourseMap[courseId].includes(String(dept.id))) {
                  deptCourseMap[courseId].push(String(dept.id))
                }
              }
            } catch {
              // Ignore per-department mapping failures; partial mapping is still useful.
            }
          })
        )

        // If mappings are missing for some courses, avoid wiping out a previously loaded map.
        // Prefer the new map when it has any entries.
        if (Object.keys(deptCourseMap).length > 0) {
          setCourseDeptMap(deptCourseMap)
          setCourseDeptMapKey(deptKey)
        } else {
          // Still update the key so we don't retry endlessly if the endpoint is unavailable.
          setCourseDeptMapKey(deptKey)
        }
      }
    } catch (e: any) {
      setError(e?.response?.data?.detail || 'Failed to load course offerings catalog')
    } finally {
      setIsLoading(false)
    }
  }

  const upsertOffering = (offering: any) => {
    const id = Number(offering?.id ?? offering?.offering_id)
    if (!Number.isFinite(id)) return
    setRawOfferings((prev) => {
      const list = normalizeList(prev)
      const idx = list.findIndex((o: any) => Number(o?.id ?? o?.offering_id) === id)
      if (idx >= 0) {
        const next = [...list]
        next[idx] = offering
        return next
      }
      return [offering, ...list]
    })
  }

  const removeOffering = (id: number) => {
    setRawOfferings((prev) => normalizeList(prev).filter((o: any) => Number(o?.id ?? o?.offering_id) !== Number(id)))
  }

  return {
    isLoading,
    error,
    reload,
    courses,
    professors,
    departments,
    rooms,
    timeslots,
    courseDeptMap,
    grouped,
    upsertOffering,
    removeOffering,
  }
}
