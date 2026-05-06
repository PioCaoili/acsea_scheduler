import { useEffect, useMemo, useState } from 'react'
import { FileText, Plus, ChevronDown, ChevronRight, GraduationCap, Landmark } from 'lucide-react'
import DataTable, { Column } from '../components/DataTable'
import FormModal, { FormField } from '../components/FormModal'
import BulkEditModal from '../components/BulkEditModal'
import { offeringAPI } from '../api/endpoints'
import { useCourseOfferingsCatalog, type OfferingRow } from '../hooks/useCourseOfferingsCatalog'
import { useUIStore } from '../store'
import {
  CHAIR_MODE_LABELS,
  getChairGroupLabelForDepartmentId,
  getChairModeDepartmentIdsFromDepartments,
  getDefaultDepartmentIdForChairMode,
} from '../utils/chairMode'
import { formatTimeRange12 } from '../utils/timeFormat'

export default function CourseOfferings() {
  const chairMode = useUIStore((state) => state.chairMode)
  const addNotification = useUIStore((s) => s.addNotification)
  const {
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
  } = useCourseOfferingsCatalog()

  const [isMutating, setIsMutating] = useState(false)
  const [pageError, setPageError] = useState('')

  const [showModal, setShowModal] = useState(false)
  const [editingId, setEditingId] = useState<number | null>(null)
  const [formValues, setFormValues] = useState<Record<string, any>>({})
  const [formError, setFormError] = useState('')

  const [bulkShowModal, setBulkShowModal] = useState(false)
  const [bulkIds, setBulkIds] = useState<number[]>([])
  const [bulkError, setBulkError] = useState('')

  // Collapsible state for departments and year levels
  const [expandedDepts, setExpandedDepts] = useState<Record<string, boolean>>({})
  const [expandedYears, setExpandedYears] = useState<Record<string, boolean>>({})
  const [selectedDepartmentId, setSelectedDepartmentId] = useState<string>('all')
  const allowedDepartmentIds = useMemo(
    () => getChairModeDepartmentIdsFromDepartments(chairMode, departments),
    [chairMode, departments]
  )

  const toggleDept = (key: string) => setExpandedDepts((prev) => ({ ...prev, [key]: !prev[key] }))
  const toggleYear = (key: string) => setExpandedYears((prev) => ({ ...prev, [key]: !prev[key] }))

  useEffect(() => {
    void reload(selectedDepartmentId === 'all' ? undefined : { departmentId: selectedDepartmentId })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedDepartmentId])

  useEffect(() => {
    setSelectedDepartmentId((previous) => {
      if (chairMode === 'all') return previous
      if (previous !== 'all' && allowedDepartmentIds.includes(previous)) return previous
      const defaultDepartmentId = getDefaultDepartmentIdForChairMode(chairMode, departments)
      return defaultDepartmentId ?? 'all'
    })
  }, [allowedDepartmentIds, chairMode, departments])

  const visibleDepartments = useMemo(() => {
    if (chairMode === 'all') return departments
    return departments.filter((department: any) => allowedDepartmentIds.includes(String(department.id)))
  }, [allowedDepartmentIds, chairMode, departments])

  const selectedDepartment = useMemo(
    () => visibleDepartments.find((department: any) => String(department.id) === selectedDepartmentId) ?? null,
    [selectedDepartmentId, visibleDepartments]
  )

  const deptLabelById = useMemo(() => {
    return Object.fromEntries(
      (departments || []).map((d: any) => [String(d.id), `${d.department_code} - ${d.department_name}`])
    ) as Record<string, string>
  }, [departments])

  const professorDepartmentIds = (p: any): string[] => {
    const ids = Array.isArray(p?.department_ids) && p.department_ids.length > 0
      ? p.department_ids
      : (p?.department_id ? [p.department_id] : [])
    return ids.map((x: any) => String(x))
  }

  const preferredEligibleGroup = useMemo(() => {
    const deptId = formValues.department_id === '' || formValues.department_id == null ? '' : String(formValues.department_id)
    if (!deptId) return ''
    return deptLabelById[deptId] || ''
  }, [deptLabelById, formValues.department_id])

  const visibleGrouped = useMemo(() => {
    return grouped.filter((deptGroup: any) => {
      const departmentId = String(deptGroup.department?.id || '')
      if (selectedDepartmentId !== 'all') return departmentId === selectedDepartmentId
      if (allowedDepartmentIds.length === 0) return true
      return allowedDepartmentIds.includes(departmentId)
    })
  }, [allowedDepartmentIds, grouped, selectedDepartmentId])

  const reloadCatalog = async () => {
    await reload(selectedDepartmentId === 'all' ? undefined : { departmentId: selectedDepartmentId })
  }

  const courseOptions = useMemo(() => {
    const list = [...(courses || [])]
    list.sort((a, b) => {
      const ya = Number(a.year_level ?? 999)
      const yb = Number(b.year_level ?? 999)
      if (ya !== yb) return ya - yb
      return a.course_code.localeCompare(b.course_code)
    })
    return list.map((c) => ({
      value: c.id,
      label: `${c.course_code} - ${c.course_name}`,
      group: c.year_level != null ? `Year ${c.year_level}` : 'Other',
    }))
  }, [courses])

  const filteredCourseOptions = useMemo(() => {
    const hasMap = courseDeptMap && Object.keys(courseDeptMap).length > 0
    if (!hasMap) return courseOptions

    const formDeptRaw = formValues.department_id
    const formDeptId = formDeptRaw === '' || formDeptRaw == null ? '' : String(formDeptRaw)

    // Scope priority:
    // 1) If a Program is selected in the form, show only that program's curriculum courses.
    // 2) Else if the page is filtered to a Program, use that.
    // 3) Else if chair mode has a department scope, use that scope.
    const scopeDeptIds: string[] = []
    if (formDeptId) scopeDeptIds.push(formDeptId)
    else if (selectedDepartmentId !== 'all') scopeDeptIds.push(selectedDepartmentId)
    else if (allowedDepartmentIds.length > 0) scopeDeptIds.push(...allowedDepartmentIds)

    if (scopeDeptIds.length === 0) return courseOptions

    const allowed = new Set(scopeDeptIds.map((x) => String(x).trim().toUpperCase()).filter(Boolean))

    return courseOptions.filter((opt: any) => {
      const courseId = Number(opt.value)
      if (!Number.isFinite(courseId)) return false
      const depts = courseDeptMap?.[courseId] || []
      if (!Array.isArray(depts) || depts.length === 0) return false
      return depts.some((d: any) => allowed.has(String(d).trim().toUpperCase()))
    })
  }, [allowedDepartmentIds, courseDeptMap, courseOptions, formValues.department_id, selectedDepartmentId])

  const departmentOptions = useMemo(() => {
    const list = [...visibleDepartments]
    list.sort((a: any, b: any) => String(a.department_code || '').localeCompare(String(b.department_code || '')))
    return list.map((d: any) => {
      const group = getChairGroupLabelForDepartmentId(String(d.department_group_id || '')) || 'Other'
      return { value: d.id, label: `${d.department_code} - ${d.department_name}`, group }
    })
  }, [visibleDepartments])

  const filteredDepartmentOptions = useMemo(() => {
    const courseIdRaw = formValues.course_id
    const courseId = courseIdRaw === '' || courseIdRaw == null ? null : Number(courseIdRaw)
    if (courseId == null || !Number.isFinite(courseId)) return departmentOptions

    const associated = courseDeptMap?.[courseId] || []
    if (!Array.isArray(associated) || associated.length === 0) return departmentOptions

    const allowed = new Set(associated.map((x: any) => String(x).trim().toUpperCase()).filter(Boolean))
    return departmentOptions.filter((opt: any) => allowed.has(String(opt.value).trim().toUpperCase()))
  }, [courseDeptMap, departmentOptions, formValues.course_id])

  useEffect(() => {
    if (!showModal) return

    const courseIdRaw = formValues.course_id
    const courseId = courseIdRaw === '' || courseIdRaw == null ? null : Number(courseIdRaw)
    if (courseId == null || !Number.isFinite(courseId)) return

    const nextOptions = filteredCourseOptions
    if (!Array.isArray(nextOptions) || nextOptions.length === 0) return

    const allowedSet = new Set(nextOptions.map((o: any) => String(o.value)))
    if (!allowedSet.has(String(courseId))) {
      setFormValues((prev) => ({ ...prev, course_id: '' }))
    }
  }, [filteredCourseOptions, formValues.course_id, showModal])

  useEffect(() => {
    if (!showModal) return

    const courseIdRaw = formValues.course_id
    const courseId = courseIdRaw === '' || courseIdRaw == null ? null : Number(courseIdRaw)
    if (courseId == null || !Number.isFinite(courseId)) return

    const nextOptions = filteredDepartmentOptions
    if (!Array.isArray(nextOptions) || nextOptions.length === 0) return

    setFormValues((prev) => {
      const currentDeptId = prev.department_id === '' || prev.department_id == null ? '' : String(prev.department_id)
      const allowedSet = new Set(nextOptions.map((o: any) => String(o.value)))

      // If the current selection becomes invalid for the selected course, clear it.
      if (currentDeptId && !allowedSet.has(currentDeptId)) {
        return { ...prev, department_id: '' }
      }

      // If there's exactly one valid program, auto-select it.
      if ((!currentDeptId || !allowedSet.has(currentDeptId)) && nextOptions.length === 1) {
        const only = String(nextOptions[0].value)
        if (only && currentDeptId !== only) return { ...prev, department_id: only }
      }

      return prev
    })
  }, [filteredDepartmentOptions, formValues.course_id, showModal])

  const assignedProfessorOptions = useMemo(() => {
    const eligibleRaw = formValues.eligible_professor_ids
    const eligibleIds = Array.isArray(eligibleRaw)
      ? eligibleRaw.map((x: any) => Number(x)).filter((x: number) => Number.isFinite(x))
      : []

    const deptId = formValues.department_id === '' || formValues.department_id == null ? '' : String(formValues.department_id)

    const byId = new Map<number, any>()
    for (const p of professors || []) {
      const pid = Number((p as any)?.id)
      if (!Number.isFinite(pid)) continue
      byId.set(pid, p)
    }

    const list = eligibleIds
      .map((id) => byId.get(Number(id)))
      .filter(Boolean)
      .filter((p: any) => String(p?.professor_name || '').trim())

    list.sort((a: any, b: any) => {
      const aDept = deptId ? professorDepartmentIds(a).includes(deptId) : false
      const bDept = deptId ? professorDepartmentIds(b).includes(deptId) : false
      if (aDept !== bDept) return aDept ? -1 : 1
      return String(a.professor_name || '').localeCompare(String(b.professor_name || ''))
    })

    return [{ value: '', label: 'Unassigned' } as any].concat(
      list.map((p: any) => ({ value: p.id, label: p.professor_name }))
    )
  }, [formValues.department_id, formValues.eligible_professor_ids, professors])

  const eligibleProfessorOptions = useMemo(() => {
    const seen = new Set<string>()
    // Chairperson view should still be able to select cross-department professors.
    const list = [...(professors || [])]
      .filter((p) => {
        const name = (p.professor_name || '').trim()
        if (!name) return false
        // De-dupe by department + name so the same last name across depts remains distinct.
        const key = `${String((p as any).department_id || '').trim().toLowerCase()}::${name.toLowerCase()}`
        if (seen.has(key)) return false
        seen.add(key)
        return true
      })
    list.sort((a, b) => a.professor_name.localeCompare(b.professor_name))

    return list.map((p: any) => {
      const deptId = String(p.department_id || '').trim()
      const group = deptLabelById[deptId] || (deptId ? deptId : 'Unknown Program')
      return { value: p.id, label: p.professor_name, group }
    })
  }, [deptLabelById, professors])

  useEffect(() => {
    if (!showModal) return
    // Ensure the assigned professor is always included in the eligible list
    // so the Assigned Professor dropdown never gets stuck.
    setFormValues((prev) => {
      const profRaw = prev.professor_id
      const professorId = profRaw === '' || profRaw == null ? null : Number(profRaw)
      if (professorId == null || !Number.isFinite(professorId)) return prev
      const eligibleRaw = prev.eligible_professor_ids
      const eligibleIds = Array.isArray(eligibleRaw)
        ? eligibleRaw.map((x: any) => Number(x)).filter((x: number) => Number.isFinite(x))
        : []
      if (eligibleIds.includes(professorId)) return prev
      return { ...prev, eligible_professor_ids: eligibleIds.concat([professorId]) }
    })
  }, [showModal])

  const DAY_SHORT: Record<string, string> = { Monday: 'Mon', Tuesday: 'Tue', Wednesday: 'Wed', Thursday: 'Thu', Friday: 'Fri', Saturday: 'Sat', Sunday: 'Sun' }
  const DAY_ORDER: Record<string, number> = { Monday: 0, Tuesday: 1, Wednesday: 2, Thursday: 3, Friday: 4, Saturday: 5, Sunday: 6 }

  const timeslotOptions = useMemo(() => {
    const sorted = [...(timeslots || [])].filter((t: any) => !t.is_blocked).sort((a: any, b: any) => {
      const dayDiff = (DAY_ORDER[a.day_of_week] ?? 99) - (DAY_ORDER[b.day_of_week] ?? 99)
      if (dayDiff !== 0) return dayDiff
      return (a.start_time || '').localeCompare(b.start_time || '')
    })
    return [
      { value: '', label: 'No Lock' },
      ...sorted.map((t: any) => ({
        value: t.id,
        label: `${DAY_SHORT[t.day_of_week] || t.day_of_week} ${formatTimeRange12(t.start_time, t.end_time)} (${t.duration_hours}h)`,
        group: t.day_of_week,
      }))
    ]
  }, [timeslots])

  const lockRoomOptions = useMemo(() => {
    const sorted = [...(rooms || [])].sort((a: any, b: any) => (a.room_code || '').localeCompare(b.room_code || ''))
    return [
      { value: '', label: 'No Lock' },
      ...sorted.map((r: any) => ({
        value: r.id,
        label: `${r.room_code}${r.capacity ? ` (Cap: ${r.capacity})` : ''}`,
        group: r.is_lab ? 'Lab Rooms' : 'Lecture Rooms',
      }))
    ]
  }, [rooms])

  const timeslotLabelById = useMemo(() => {
    const map: Record<number, string> = {}
    for (const t of (timeslots || []) as any[]) {
      map[t.id] = `${DAY_SHORT[t.day_of_week] || t.day_of_week} ${formatTimeRange12(t.start_time, t.end_time, '-')}`
    }
    return map
  }, [timeslots])

  const roomLabelById = useMemo(() => {
    const map: Record<number, string> = {}
    for (const r of (rooms || []) as any[]) {
      map[r.id] = r.room_code || `Room#${r.id}`
    }
    return map
  }, [rooms])

  const allOfferings = useMemo(() => {
    return visibleGrouped.flatMap((deptGroup: any) => deptGroup.year_groups.flatMap((yearGroup: any) => yearGroup.offerings))
  }, [visibleGrouped])

  const selectedBulkRows = useMemo(() => {
    if (!bulkIds.length) return []
    return allOfferings.filter((o: OfferingRow) => bulkIds.includes(o.id))
  }, [allOfferings, bulkIds])

  const handleAdd = () => {
    setEditingId(null)
    setFormValues({
      course_id: '',
      department_id:
        selectedDepartmentId !== 'all'
          ? selectedDepartmentId
          : (getDefaultDepartmentIdForChairMode(chairMode, departments) ?? ''),
      academic_year: new Date().getFullYear(),
      semester: 1,
      section_id: 'A',
      expected_student_count: '',
      is_professor_locked: false,
      professor_id: '',
      eligible_professor_ids: [],
      auto_split: true,
      curriculum_note: '',
      notes: '',
      locked_lecture_room_id: '',
      locked_lecture_timeslot_id: '',
      locked_lab_room_id: '',
      locked_lab_timeslot_id: '',
    })
    setFormError('')
    setShowModal(true)
  }

  const handleEdit = (row: OfferingRow) => {
    setEditingId(row.id)
    setFormValues({
      course_id: row.course_id,
      department_id: row.department_id ?? '',
      academic_year: row.academic_year,
      semester: row.semester,
      section_id: row.section_id,
      expected_student_count: row.expected_student_count ?? '',
      is_professor_locked: row.is_professor_locked,
      professor_id: row.professor_id ?? '',
      eligible_professor_ids: row.eligible_professor_ids ?? [],
      // Only used on create (query param). Keep a deterministic value for layout consistency.
      auto_split: false,
      curriculum_note: row.curriculum_note ?? '',
      notes: row.notes ?? '',
      locked_lecture_room_id: row.locked_lecture_room_id ?? '',
      locked_lecture_timeslot_id: row.locked_lecture_timeslot_id ?? '',
      locked_lab_room_id: row.locked_lab_room_id ?? '',
      locked_lab_timeslot_id: row.locked_lab_timeslot_id ?? '',
    })
    setFormError('')
    setShowModal(true)
  }

  const handleDelete = async (id: number) => {
    try {
      setIsMutating(true)
      setPageError('')
      try {
        await offeringAPI.delete(id)
        await reloadCatalog()
      } catch (err: any) {
        const status = err?.response?.status
        const detail = err?.response?.data?.detail
        if (status === 409) {
          const ok = window.confirm(
            `${detail || 'This offering has generated schedules.'}\n\nDelete anyway? This will also delete related schedule entries.`
          )
          if (!ok) return
          await offeringAPI.delete(id, { force: true } as any)
          await reloadCatalog()
        } else {
          throw err
        }
      }
    } catch (err: any) {
      const message = err?.response?.data?.detail || 'Failed to delete offering'
      setPageError(message)
    } finally {
      setIsMutating(false)
    }
  }

  const openBulkEdit = async (ids: Array<number | string>) => {
    setBulkIds(ids.map((x) => Number(x)).filter((x) => Number.isFinite(x)))
    setBulkError('')
    setBulkShowModal(true)
  }

  const handleBulkDelete = async (ids: Array<number | string>) => {
    try {
      setIsMutating(true)
      setPageError('')
      const normalized = ids.map((x) => Number(x)).filter((x) => Number.isFinite(x))

      const ok = window.confirm(
        `Delete ${normalized.length} selected offering(s)?\n\nThis will also delete related schedule entries.`
      )
      if (!ok) return

      const results = await Promise.allSettled(
        normalized.map(async (id) => {
          await offeringAPI.delete(id, { force: true } as any)
          return id
        })
      )

      const deleted: number[] = []
      const failed: Array<{ id: number; message: string }> = []
      for (const r of results) {
        if (r.status === 'fulfilled') deleted.push(r.value)
        else {
          const err: any = r.reason
          failed.push({
            id: Number((err as any)?.config?.url?.split('/').pop?.() ?? NaN) || -1,
            message: err?.response?.data?.detail || err?.message || 'Failed',
          })
        }
      }

      if (deleted.length > 0) {
        await reloadCatalog()
      }
      if (failed.length > 0) {
        setPageError(`Deleted ${deleted.length}. Failed ${failed.length}. First error: ${failed[0].message}`)
      }
    } catch (err: any) {
      const message = err?.response?.data?.detail || 'Failed to delete all offerings'
      setPageError(message)
    } finally {
      setIsMutating(false)
    }
  }

  const handleBulkSubmit = async (updatedRows: Array<{ id: string | number } & Record<string, any>>) => {
    try {
      setIsMutating(true)
      setBulkError('')

      const originalById = new Map<string, OfferingRow>()
      for (const row of selectedBulkRows) {
        originalById.set(String(row.id), row)
      }

      const results = await Promise.allSettled(
        updatedRows.map(async (r) => {
          const original = originalById.get(String(r.id))
          const isLocked = Boolean(r.is_professor_locked)
          const profRaw = r.professor_id
          const professorId = profRaw === '' || profRaw == null ? null : Number(profRaw)

          const eligibleRaw = r.eligible_professor_ids
          const eligibleIds = Array.isArray(eligibleRaw)
            ? eligibleRaw.map((x: any) => Number(x)).filter((x: number) => Number.isFinite(x))
            : []

          const deptRaw = r.department_id
          const departmentId = deptRaw === '' || deptRaw == null ? null : String(deptRaw)

          if (!departmentId) {
            throw new Error('Program is required')
          }

          if (isLocked && !professorId) {
            throw new Error('Professor is required when “Professor Locked” is enabled')
          }

          if (professorId != null) {
            if (!eligibleIds.length) throw new Error('Eligible Professors is required when a Professor is assigned')
            if (!eligibleIds.includes(professorId)) throw new Error('Assigned professor must be included in Eligible Professors')
          }

          const payload: any = {
            course_id: Number(r.course_id),
            department_id: departmentId,
            professor_id: professorId,
            eligible_professor_ids: eligibleIds,
            is_professor_locked: isLocked,
            academic_year: Number(r.academic_year ?? original?.academic_year),
            semester: Number(r.semester),
            section_id: String(r.section_id || '').trim(),
            expected_student_count:
              r.expected_student_count === '' || r.expected_student_count == null ? null : Number(r.expected_student_count),
            curriculum_note: r.curriculum_note === '' || r.curriculum_note == null ? null : String(r.curriculum_note),
            notes: r.notes ? String(r.notes) : null,
            locked_lecture_room_id: r.locked_lecture_room_id === '' || r.locked_lecture_room_id == null ? null : Number(r.locked_lecture_room_id),
            locked_lecture_timeslot_id: r.locked_lecture_timeslot_id === '' || r.locked_lecture_timeslot_id == null ? null : Number(r.locked_lecture_timeslot_id),
            locked_lab_room_id: r.locked_lab_room_id === '' || r.locked_lab_room_id == null ? null : Number(r.locked_lab_room_id),
            locked_lab_timeslot_id: r.locked_lab_timeslot_id === '' || r.locked_lab_timeslot_id == null ? null : Number(r.locked_lab_timeslot_id),
          }

          const updated = await offeringAPI.update(Number(r.id), payload)
          return updated
        })
      )

      const succeeded: any[] = []
      const failed: string[] = []
      for (const r of results) {
        if (r.status === 'fulfilled') succeeded.push(r.value)
        else {
          const err: any = r.reason
          failed.push(err?.response?.data?.detail || err?.message || 'Failed')
        }
      }

      if (succeeded.length > 0) {
        for (const u of succeeded) upsertOffering(u)
        await reloadCatalog()
      }

      if (failed.length === 0) {
        addNotification?.('success', `Saved ${succeeded.length} offering(s).`)
        setBulkShowModal(false)
        return
      }

      // Partial failure: close the modal (as requested) but surface the issue.
      // Most common cause is a uniqueness conflict when changing semester/section.
      if (succeeded.length > 0) {
        addNotification?.('warning', `Saved ${succeeded.length}. Failed ${failed.length}. First error: ${failed[0]}`)
        setBulkShowModal(false)
      } else {
        // Nothing saved; keep modal open so the user can fix the rows.
        setBulkError(`Saved ${succeeded.length}. Failed ${failed.length}. First error: ${failed[0]}`)
      }
    } catch (err: any) {
      const message = err?.response?.data?.detail || 'Failed to edit all offerings'
      setBulkError(message)
    } finally {
      setIsMutating(false)
    }
  }

  const handleSubmit = async (values: Record<string, any>) => {
    try {
      setIsMutating(true)
      setFormError('')

      const isLocked = Boolean(values.is_professor_locked)
      const profIdRaw = values.professor_id
      const professorId = profIdRaw === '' || profIdRaw == null ? null : Number(profIdRaw)

      const eligibleRaw = values.eligible_professor_ids
      const eligibleIds = Array.isArray(eligibleRaw)
        ? eligibleRaw.map((x: any) => Number(x)).filter((x: number) => Number.isFinite(x))
        : []

      if (isLocked && !professorId) {
        setFormError('Professor is required when “Professor Locked” is enabled')
        return
      }

      if (professorId != null) {
        if (!eligibleIds.length) {
          setFormError('Eligible Professors is required when a Professor is assigned')
          return
        }
        if (!eligibleIds.includes(professorId)) {
          setFormError('Assigned professor must be included in Eligible Professors')
          return
        }
      }

      const payload: any = {
        course_id: Number(values.course_id),
        department_id: values.department_id === '' || values.department_id == null ? null : String(values.department_id),
        professor_id: professorId,
        eligible_professor_ids: eligibleIds,
        is_professor_locked: isLocked,
        academic_year: Number(values.academic_year),
        semester: Number(values.semester),
        section_id: String(values.section_id || '').trim(),
        expected_student_count:
          values.expected_student_count === '' || values.expected_student_count == null
            ? null
            : Number(values.expected_student_count),
        curriculum_note: values.curriculum_note === '' || values.curriculum_note == null ? null : String(values.curriculum_note),
        notes: values.notes ? String(values.notes) : null,
        locked_lecture_room_id: values.locked_lecture_room_id === '' || values.locked_lecture_room_id == null ? null : Number(values.locked_lecture_room_id),
        locked_lecture_timeslot_id: values.locked_lecture_timeslot_id === '' || values.locked_lecture_timeslot_id == null ? null : Number(values.locked_lecture_timeslot_id),
        locked_lab_room_id: values.locked_lab_room_id === '' || values.locked_lab_room_id == null ? null : Number(values.locked_lab_room_id),
        locked_lab_timeslot_id: values.locked_lab_timeslot_id === '' || values.locked_lab_timeslot_id == null ? null : Number(values.locked_lab_timeslot_id),
      }

      if (!payload.course_id || !payload.department_id || !payload.academic_year || !payload.semester || !payload.section_id) {
        setFormError('Please fill all required fields')
        return
      }

      if (editingId != null) {
        const updated = await offeringAPI.update(editingId, payload)
        upsertOffering(updated)
      } else {
        const autoSplit = Boolean(values.auto_split)
        const created = await offeringAPI.create(payload, { auto_split: autoSplit })
        upsertOffering(created)
      }

      await reloadCatalog()

      setShowModal(false)
      addNotification?.('success', 'Course offering saved.')
    } catch (err: any) {
      const message = err?.response?.data?.detail || err?.message || 'Failed to save offering'
      setFormError(message)
    } finally {
      setIsMutating(false)
    }
  }

  const handleFormValueChange = (name: string, value: any) => {
    setFormValues((prev) => {
      const next = { ...prev, [name]: value }

      // Keep invariants friendly: if an Assigned Professor is set, ensure they're included in Eligible Professors.
      if (name === 'professor_id') {
        const profIdRaw = value
        const professorId = profIdRaw === '' || profIdRaw == null ? null : Number(profIdRaw)
        if (professorId != null && Number.isFinite(professorId)) {
          const eligibleRaw = next.eligible_professor_ids
          const eligibleIds = Array.isArray(eligibleRaw)
            ? eligibleRaw.map((x: any) => Number(x)).filter((x: number) => Number.isFinite(x))
            : []
          if (!eligibleIds.includes(professorId)) {
            next.eligible_professor_ids = eligibleIds.concat([professorId])
          }
        }
      }

      if (name === 'eligible_professor_ids') {
        const profIdRaw = next.professor_id
        const professorId = profIdRaw === '' || profIdRaw == null ? null : Number(profIdRaw)
        if (professorId != null && Number.isFinite(professorId)) {
          const eligibleRaw = value
          const eligibleIds = Array.isArray(eligibleRaw)
            ? eligibleRaw.map((x: any) => Number(x)).filter((x: number) => Number.isFinite(x))
            : []
          if (!eligibleIds.includes(professorId)) {
            next.eligible_professor_ids = eligibleIds.concat([professorId])
          }
        }
      }

      return next
    })
  }

  const columns: Column<OfferingRow>[] = [
    { header: 'Course', key: 'course', width: '260px' },
    {
      header: 'Curriculum Note',
      key: 'curriculum_note',
      width: '140px',
      render: (v) => (v ? String(v) : '-'),
    },
    { header: 'Sem', key: 'semester', width: '64px' },
    { header: 'Section', key: 'section_id', width: '82px' },
    {
      header: 'Expected',
      key: 'expected_student_count',
      width: '86px',
      render: (v) => (v != null ? String(v) : '-'),
    },
    { header: 'Professor', key: 'professor', width: '160px' },
    { header: 'Eligible', key: 'eligible_professors', width: '170px' },
    {
      header: 'Locked',
      key: 'is_professor_locked',
      width: '78px',
      render: (v) => (v ? 'Yes' : 'No'),
    },
    {
      header: 'Time/Room Locks',
      key: 'id' as keyof OfferingRow,
      width: '150px',
      render: (_v, row) => {
        const parts: React.ReactNode[] = []
        if (row.locked_lecture_timeslot_id) parts.push(
          <span key="lt" className="inline-block px-1.5 py-0.5 text-xs rounded bg-blue-100 text-blue-700">Lec: {timeslotLabelById[row.locked_lecture_timeslot_id] || '?'}</span>
        )
        if (row.locked_lecture_room_id) parts.push(
          <span key="lr" className="inline-block px-1.5 py-0.5 text-xs rounded bg-blue-50 text-blue-600">Lec Rm: {roomLabelById[row.locked_lecture_room_id] || '?'}</span>
        )
        if (row.locked_lab_timeslot_id) parts.push(
          <span key="labt" className="inline-block px-1.5 py-0.5 text-xs rounded bg-green-100 text-green-700">Lab: {timeslotLabelById[row.locked_lab_timeslot_id] || '?'}</span>
        )
        if (row.locked_lab_room_id) parts.push(
          <span key="labr" className="inline-block px-1.5 py-0.5 text-xs rounded bg-green-50 text-green-600">Lab Rm: {roomLabelById[row.locked_lab_room_id] || '?'}</span>
        )
        return parts.length > 0 ? <div className="flex flex-wrap gap-1">{parts}</div> : <span className="text-gray-400">—</span>
      },
    },
  ]

  const fields: FormField[] = [
    // Program
    { name: 'department_id', label: 'Program', type: 'select', required: true, options: filteredDepartmentOptions, colSpan: 2 },

    // Course
    { name: 'course_id', label: 'Course', type: 'select', required: true, options: filteredCourseOptions, colSpan: 2 },

    // Semester
    {
      name: 'semester',
      label: 'Semester',
      type: 'select',
      required: true,
      options: [
        { value: 1, label: '1st Semester' },
        { value: 2, label: '2nd Semester' },
      ],
    },

    // Section | Expected Students
    { name: 'section_id', label: 'Section', type: 'text', required: true },
    { name: 'expected_student_count', label: 'Expected Students', type: 'number' },

    // Assigned Professor
    { name: 'professor_id', label: 'Assigned Professor', type: 'select', options: assignedProfessorOptions, colSpan: 2 },

    // ☐ Professor Locked
    { name: 'is_professor_locked', label: 'Professor Locked', type: 'checkbox', colSpan: 2, inlineLabel: true },

    // Eligible Professors
    {
      name: 'eligible_professor_ids',
      label: 'Eligible Professors',
      type: 'multiselect',
      options: eligibleProfessorOptions,
      searchable: true,
      searchPlaceholder: 'Search professors...',
      preferredGroup: preferredEligibleGroup || undefined,
      colSpan: 2,
    },

    // ☐ Auto-split if oversized (create-only)
    {
      name: 'auto_split',
      label: 'Auto-split if oversized',
      type: 'checkbox',
      colSpan: 2,
      inlineLabel: true,
      disabled: editingId != null,
    },

    // --- Time & Room Locks ---
    { name: 'locked_lecture_timeslot_id', label: 'Lock Lecture Timeslot', type: 'select', options: timeslotOptions },
    { name: 'locked_lecture_room_id', label: 'Lock Lecture Room', type: 'select', options: lockRoomOptions },
    { name: 'locked_lab_timeslot_id', label: 'Lock Lab Timeslot', type: 'select', options: timeslotOptions },
    { name: 'locked_lab_room_id', label: 'Lock Lab Room', type: 'select', options: lockRoomOptions },

    // Curriculum Note
    { name: 'curriculum_note', label: 'Curriculum Note', type: 'text', colSpan: 2 },

    // Notes
    { name: 'notes', label: 'Notes', type: 'textarea', colSpan: 2 },
  ]

  const bulkFields: FormField[] = [
    { name: 'department_id', label: 'Program', type: 'select', required: true, options: departmentOptions, colSpan: 2 },
    { name: 'course_id', label: 'Course', type: 'select', required: true, options: courseOptions, colSpan: 2 },
    {
      name: 'semester',
      label: 'Semester',
      type: 'select',
      required: true,
      options: [
        { value: 1, label: '1st Semester' },
        { value: 2, label: '2nd Semester' },
      ],
    },
    { name: 'section_id', label: 'Section', type: 'text', required: true },
    { name: 'expected_student_count', label: 'Expected Students', type: 'number' },
    // Bulk: options are resolved per-row so Assigned Professor only shows the eligible list.
    { name: 'professor_id', label: 'Assigned Professor', type: 'select', options: [{ value: '', label: 'Unassigned' } as any], colSpan: 2 },
    { name: 'is_professor_locked', label: 'Professor Locked', type: 'checkbox', colSpan: 2, inlineLabel: true },
    {
      name: 'eligible_professor_ids',
      label: 'Eligible Professors',
      type: 'multiselect',
      options: eligibleProfessorOptions,
      searchable: true,
      searchPlaceholder: 'Search professors...',
      colSpan: 2,
    },
    {
      name: 'auto_split',
      label: 'Auto-split if oversized',
      type: 'checkbox',
      colSpan: 2,
      inlineLabel: true,
      disabled: true,
      defaultValue: false,
    },
    { name: 'locked_lecture_timeslot_id', label: 'Lock Lecture Timeslot', type: 'select', options: timeslotOptions },
    { name: 'locked_lecture_room_id', label: 'Lock Lecture Room', type: 'select', options: lockRoomOptions },
    { name: 'locked_lab_timeslot_id', label: 'Lock Lab Timeslot', type: 'select', options: timeslotOptions },
    { name: 'locked_lab_room_id', label: 'Lock Lab Room', type: 'select', options: lockRoomOptions },
    { name: 'curriculum_note', label: 'Curriculum Note', type: 'text', colSpan: 2 },
    { name: 'notes', label: 'Notes', type: 'textarea', colSpan: 2 },
  ]

  const resolveBulkField = useMemo(() => {
    const profById = new Map<number, any>()
    for (const p of professors || []) {
      const pid = Number((p as any)?.id)
      if (!Number.isFinite(pid)) continue
      profById.set(pid, p)
    }

    const deptIdsForProfessor = (p: any): string[] => {
      const ids = Array.isArray(p?.department_ids) && p.department_ids.length > 0
        ? p.department_ids
        : (p?.department_id ? [p.department_id] : [])
      return ids.map((x: any) => String(x))
    }

    const buildAssignedOptions = (eligibleRaw: any, deptRaw: any) => {
      const deptId = deptRaw === '' || deptRaw == null ? '' : String(deptRaw)
      const eligibleIds = Array.isArray(eligibleRaw)
        ? eligibleRaw.map((x: any) => Number(x)).filter((x: number) => Number.isFinite(x))
        : []

      const list = eligibleIds
        .map((id) => profById.get(Number(id)))
        .filter(Boolean)
        .filter((p: any) => String(p?.professor_name || '').trim())

      list.sort((a: any, b: any) => {
        const aDept = deptId ? deptIdsForProfessor(a).includes(deptId) : false
        const bDept = deptId ? deptIdsForProfessor(b).includes(deptId) : false
        if (aDept !== bDept) return aDept ? -1 : 1
        return String(a.professor_name || '').localeCompare(String(b.professor_name || ''))
      })

      return [{ value: '', label: 'Unassigned' } as any].concat(
        list.map((p: any) => ({ value: p.id, label: p.professor_name }))
      )
    }

    const filterDepartmentOptionsByCourse = (courseIdRaw: any) => {
      const courseId = courseIdRaw === '' || courseIdRaw == null ? null : Number(courseIdRaw)
      if (courseId == null || !Number.isFinite(courseId)) return departmentOptions

      const associated = courseDeptMap?.[courseId] || []
      if (!Array.isArray(associated) || associated.length === 0) return departmentOptions

      const allowed = new Set(associated.map((x: any) => String(x).trim().toUpperCase()).filter(Boolean))
      return departmentOptions.filter((opt: any) => allowed.has(String(opt.value).trim().toUpperCase()))
    }

    const filterCourseOptionsByDeptScope = (departmentIdRaw: any) => {
      const hasMap = courseDeptMap && Object.keys(courseDeptMap).length > 0
      if (!hasMap) return courseOptions

      const deptId = departmentIdRaw === '' || departmentIdRaw == null ? '' : String(departmentIdRaw)
      const scopeDeptIds: string[] = []
      if (deptId) scopeDeptIds.push(deptId)
      else if (selectedDepartmentId !== 'all') scopeDeptIds.push(selectedDepartmentId)
      else if (allowedDepartmentIds.length > 0) scopeDeptIds.push(...allowedDepartmentIds)

      if (scopeDeptIds.length === 0) return courseOptions

      const allowed = new Set(scopeDeptIds.map((x) => String(x).trim().toUpperCase()).filter(Boolean))
      return courseOptions.filter((opt: any) => {
        const courseId = Number(opt.value)
        if (!Number.isFinite(courseId)) return false
        const depts = courseDeptMap?.[courseId] || []
        if (!Array.isArray(depts) || depts.length === 0) return false
        return depts.some((d: any) => allowed.has(String(d).trim().toUpperCase()))
      })
    }

    return (field: FormField, ctx: { mode: 'bulk' | 'row'; values: Record<string, any> }) => {
      if (field.name === 'department_id') {
        const nextOptions = filterDepartmentOptionsByCourse(ctx.values.course_id)
        return { ...field, options: nextOptions }
      }
      if (field.name === 'course_id') {
        const nextOptions = filterCourseOptionsByDeptScope(ctx.values.department_id)
        return { ...field, options: nextOptions }
      }

      if (field.name === 'professor_id') {
        return { ...field, options: buildAssignedOptions(ctx.values.eligible_professor_ids, ctx.values.department_id) }
      }

      if (field.name === 'eligible_professor_ids') {
        const deptId = ctx.values.department_id === '' || ctx.values.department_id == null ? '' : String(ctx.values.department_id)
        const preferred = deptId ? (deptLabelById[deptId] || '') : ''
        return { ...field, preferredGroup: preferred || undefined }
      }
      return field
    }
  }, [allowedDepartmentIds, courseDeptMap, courseOptions, departmentOptions, deptLabelById, professors, selectedDepartmentId])

  return (
    <div className="space-y-6">
      {(error || pageError) && (
        <div className="p-4 bg-red-50 border border-red-200 text-red-700 rounded-lg">{pageError || error}</div>
      )}

      <div className="card">
        <div className="flex items-start justify-between gap-3 mb-1">
          <h2 className="text-2xl font-bold flex items-center gap-2">
            <span className="inline-flex h-10 w-10 items-center justify-center rounded-xl border border-blue-100 bg-blue-50 text-blue-700">
              <FileText size={20} />
            </span>
            <span>Course Offerings</span>
          </h2>
          <div className="flex items-center gap-2">
            <button onClick={handleAdd} className="btn btn-primary flex items-center gap-2">
              <Plus size={20} />
              Add New
            </button>
          </div>
        </div>
      </div>

      <div className="bg-gray-50 border border-gray-200 rounded-lg px-4 py-3 flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-2">
          <label htmlFor="offeringsDepartment" className="text-sm font-medium text-gray-700 whitespace-nowrap">
            Program
          </label>
          <select
            id="offeringsDepartment"
            value={selectedDepartmentId}
            onChange={(e) => setSelectedDepartmentId(e.target.value)}
            className="px-3 py-2 bg-white border border-gray-200 rounded-lg text-sm focus:ring-2 focus:ring-blue-500 focus:border-blue-500 transition-all"
            aria-label="Filter offerings by department"
          >
            <option value="all">{chairMode === 'all' ? 'All Programs' : `All Programs in ${CHAIR_MODE_LABELS[chairMode]}`}</option>
            {departmentOptions.map((option) => (
              <option key={String(option.value)} value={String(option.value)}>
                {option.label}
              </option>
            ))}
          </select>
        </div>

        {selectedDepartment ? (
          <div className="text-sm text-gray-600">
            Showing offerings for {selectedDepartment.department_code} - {selectedDepartment.department_name}
          </div>
        ) : chairMode !== 'all' ? (
          <div className="text-sm text-gray-600">Showing offerings for {CHAIR_MODE_LABELS[chairMode]}</div>
        ) : (
          <div className="text-sm text-gray-600">Showing offerings across all programs</div>
        )}
      </div>

      {selectedDepartment && (
        <div className="rounded-lg border border-blue-200 bg-blue-50 px-4 py-3 text-sm text-blue-900">
          Showing offerings for {selectedDepartment.department_code} - {selectedDepartment.department_name}. New offerings will default to this program.
        </div>
      )}

      {!selectedDepartment && chairMode !== 'all' && (
        <div className="rounded-lg border border-blue-200 bg-blue-50 px-4 py-3 text-sm text-blue-900">
          Showing grouped offerings for {CHAIR_MODE_LABELS[chairMode]}.
        </div>
      )}

      <div className="space-y-6">
        {visibleGrouped.length === 0 ? (
          <div className="card text-center py-12">
            <div className="text-6xl mb-4">📭</div>
            <h3 className="text-xl font-semibold text-gray-700 mb-2">No Course Offerings Found</h3>
            <p className="text-gray-500">{selectedDepartment ? `No offerings found yet for ${selectedDepartment.department_code}.` : 'Add course offerings to get started.'}</p>
          </div>
        ) : (
          visibleGrouped.map((deptGroup: any) => {
            const deptKey = deptGroup.department?.id ?? deptGroup.department_label
            const deptExpanded = expandedDepts[deptKey] ?? true
            const totalOfferings = deptGroup.total_offerings

            return (
              <div key={deptKey} className="card border-l-4 border-l-blue-500">
                {/* Department Header */}
                <button
                  type="button"
                  onClick={() => toggleDept(deptKey)}
                  className="w-full text-left"
                >
                  <div className="flex items-center justify-between gap-3">
                    <div className="flex items-center gap-3">
                      {deptExpanded ? <ChevronDown size={20} className="text-gray-500" /> : <ChevronRight size={20} className="text-gray-500" />}
                      <Landmark size={24} className="text-blue-600" />
                      <div>
                        <div className="text-lg font-bold text-gray-800">{deptGroup.department_label}</div>
                        <div className="text-sm text-gray-500">
                          {deptGroup.year_groups.length} year level(s) • {totalOfferings} offering(s)
                        </div>
                      </div>
                    </div>
                  </div>
                </button>

                {deptExpanded && (
                  <div className="mt-4 ml-6 space-y-4">
                    {deptGroup.year_groups.map((yearGroup: any) => {
                      const yearKey = `${deptKey}||${yearGroup.year_level ?? 'NA'}`
                      const yearExpanded = expandedYears[yearKey] ?? true

                      return (
                        <div key={yearKey} className="rounded-lg border border-gray-200 bg-gray-50">
                          {/* Year Level Header */}
                          <div className="p-3">
                            <button
                              type="button"
                              onClick={() => toggleYear(yearKey)}
                              className="flex items-center gap-2 text-left"
                            >
                              {yearExpanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                              <GraduationCap size={16} className="text-green-600" />
                              <span className="font-medium">{yearGroup.year_label}</span>
                              <span className="text-sm text-gray-500">({new Set((yearGroup.offerings || []).map((o: OfferingRow) => Number(o.course_id))).size} subjects)</span>
                            </button>
                          </div>

                          {yearExpanded && (
                            <div className="border-t border-gray-200 p-3 space-y-4">
                              {([1, 2] as const).map((sem) => {
                                const semOfferings = (yearGroup.offerings || []).filter((o: OfferingRow) => Number(o.semester) === sem)
                                const semLabel = sem === 1 ? '1st Semester' : '2nd Semester'

                                return (
                                  <div key={`${yearKey}||sem${sem}`} className="rounded-lg border border-gray-200 bg-white">
                                    <div className="px-4 py-3 border-b border-gray-200 flex items-center justify-between">
                                      <div className="text-sm font-semibold text-gray-700">{semLabel}</div>
                                      <div className="text-xs text-gray-500">{semOfferings.length} offering(s)</div>
                                    </div>
                                    <div className="p-2">
                                      <DataTable
                                        title={undefined}
                                        data={semOfferings}
                                        columns={columns}
                                        onEdit={handleEdit}
                                        onDelete={(id) => handleDelete(Number(id))}
                                        rowActionsIconOnly
                                        onBulkEdit={openBulkEdit}
                                        onBulkDelete={handleBulkDelete}
                                        isLoading={isLoading || isMutating}
                                        fitToScreen
                                        nowrapHeaders
                                        actionsColumnWidth="88px"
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
        title={editingId ? 'Edit Course Offering' : 'Add Course Offering'}
        isOpen={showModal}
        fields={fields}
        values={formValues}
        onClose={() => setShowModal(false)}
        onSubmit={handleSubmit}
        isLoading={isLoading || isMutating}
        error={formError}
        onValueChange={handleFormValueChange}
        fieldsLayout="grid"
        gridColumns={2}
        maxWidthClassName="max-w-3xl"
      />

      <BulkEditModal
        title={bulkIds.length > 0 ? `Edit All Offerings (${bulkIds.length})` : 'Edit All Offerings'}
        isOpen={bulkShowModal}
        fields={bulkFields}
        rows={selectedBulkRows as any}
        onClose={() => setBulkShowModal(false)}
        onSubmit={handleBulkSubmit as any}
        isLoading={isLoading || isMutating}
        error={bulkError}
        rowLabel={(r: any) => `${r.course} (${r.section_id})`}
        maxWidthClassName="max-w-4xl"
        resolveField={resolveBulkField as any}
      />
    </div>
  )
}
