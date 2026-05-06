import { useMemo, useState, useEffect } from 'react'
import { Plus, Users } from 'lucide-react'
import { professorAPI, departmentAPI } from '../api/endpoints'
import { Professor, Department } from '../api/types'
import DataTable, { Column } from '../components/DataTable'
import FormModal, { FormField } from '../components/FormModal'
import BulkEditModal from '../components/BulkEditModal'
import { useUIStore } from '../store'
import {
  CHAIR_MODE_LABELS,
  getChairModeDepartmentIdsFromDepartments,
  getDefaultDepartmentIdForChairMode,
  type ChairMode,
} from '../utils/chairMode'

function normalizeDepartmentId(id: unknown): string {
  return String(id ?? '').trim().toUpperCase()
}

function getProfessorCodePrefixForDepartment(departmentId: string): string {
  const dep = normalizeDepartmentId(departmentId)
  if (dep === 'ECE' || dep === 'CPE') return 'ECPEPRF'
  if (dep === 'CE' || dep === 'ARCH') return 'CEAPRF'
  if (dep === 'BIO') return 'EBPRF'
  if (dep === 'ENVI') return 'ENVPRF'
  if (dep === 'MATH') return 'MPRF'
  return ''
}

function normalizeProfessorCodeNumber(raw: unknown): { ok: boolean; value: string; error?: string } {
  const s = String(raw ?? '').trim()
  if (!s) return { ok: false, value: '', error: 'Please enter the numeric part of the Professor Code' }
  if (!/^[0-9]+$/.test(s)) return { ok: false, value: '', error: 'Professor Code number must contain digits only' }
  // Match the example formatting (01, 02, ...), without truncating longer codes.
  const padded = s.length >= 2 ? s : s.padStart(2, '0')
  return { ok: true, value: padded }
}

function buildProfessorCode(departmentId: string, codeNumber: unknown): { ok: boolean; value: string; error?: string } {
  const prefix = getProfessorCodePrefixForDepartment(departmentId)
  if (!prefix) return { ok: false, value: '', error: 'Unknown department prefix for Professor Code' }
  const normalized = normalizeProfessorCodeNumber(codeNumber)
  if (!normalized.ok) return { ok: false, value: '', error: normalized.error }
  return { ok: true, value: `${prefix}${normalized.value}` }
}

export default function Professors() {
  const chairMode = useUIStore((state) => state.chairMode)
  const [professors, setProfessors] = useState<Professor[]>([])
  const [departments, setDepartments] = useState<Department[]>([])
  const [searchQuery, setSearchQuery] = useState('')
  const [programFilter, setProgramFilter] = useState('all')
  const [sortOption, setSortOption] = useState('employee_asc')
  const [isLoading, setIsLoading] = useState(false)
  const [error, setError] = useState('')
  const [showModal, setShowModal] = useState(false)
  const [editingId, setEditingId] = useState<number | null>(null)
  const [formValues, setFormValues] = useState<Record<string, any>>({})
  const [formError, setFormError] = useState('')

  const [bulkShowModal, setBulkShowModal] = useState(false)
  const [bulkIds, setBulkIds] = useState<number[]>([])
  const [bulkError, setBulkError] = useState('')
  const allowedDepartmentIds = useMemo(
    () => getChairModeDepartmentIdsFromDepartments(chairMode, departments),
    [chairMode, departments]
  )
  const isChair = chairMode !== 'all'

  useEffect(() => {
    void loadDepartments()
  }, [])

  useEffect(() => {
    void loadProfessors(programFilter, chairMode)
  }, [programFilter, chairMode, departments])

  useEffect(() => {
    setProgramFilter((previous) => {
      if (chairMode === 'all') return previous
      if (previous !== 'all' && allowedDepartmentIds.includes(previous)) return previous
      const defaultDepartmentId = getDefaultDepartmentIdForChairMode(chairMode, departments)
      return defaultDepartmentId ?? 'all'
    })
  }, [allowedDepartmentIds, chairMode, departments])

  const loadDepartments = async () => {
    try {
      const deptsRes = await departmentAPI.list(0, 100)
      setDepartments(deptsRes.items || deptsRes || [])
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to load departments'
      setError(message)
    }
  }

  const loadProfessors = async (departmentId: string, activeChairMode: ChairMode) => {
    try {
      setIsLoading(true)
      setError('')
      // Always fetch the full list so we can filter by `department_ids` client-side.
      // This preserves cross-program visibility (e.g., professors from other departments
      // who are assigned to teach within the chairperson's program).
      const profsRes = await professorAPI.list(0, 5000)
      const items = profsRes.items || profsRes || []
      const normalizedProgramFilter = departmentId !== 'all' ? normalizeDepartmentId(departmentId) : null
      const programFiltered = normalizedProgramFilter
        ? items.filter((professor: Professor) => {
            const ids = Array.isArray(professor.department_ids) && professor.department_ids.length > 0
              ? professor.department_ids.map((id) => normalizeDepartmentId(id))
              : [normalizeDepartmentId(professor.department_id)]
            return ids.includes(normalizedProgramFilter)
          })
        : items

      const scopedDepartmentIds = getChairModeDepartmentIdsFromDepartments(activeChairMode, departments).map((x) => normalizeDepartmentId(x))
      const chairScoped = scopedDepartmentIds.length === 0
        ? programFiltered
        : programFiltered.filter((professor: Professor) => {
            const ids = Array.isArray(professor.department_ids) && professor.department_ids.length > 0
              ? professor.department_ids.map((id) => normalizeDepartmentId(id))
              : [normalizeDepartmentId(professor.department_id)]
            return ids.some((id) => scopedDepartmentIds.includes(id))
          })

      setProfessors(chairScoped)
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to load data'
      setError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const departmentsById = useMemo(() => {
    return Object.fromEntries((departments || []).map((d) => [String(d.id), d])) as Record<string, Department>
  }, [departments])

  const visibleDepartments = useMemo(() => {
    if (chairMode === 'all') return departments
    return departments.filter((department) => allowedDepartmentIds.includes(String(department.id)))
  }, [allowedDepartmentIds, chairMode, departments])

  const selectedDepartment = useMemo(() => {
    if (programFilter === 'all') return null
    return visibleDepartments.find((department) => String(department.id) === programFilter) ?? null
  }, [programFilter, visibleDepartments])

  const sortedProfessors = useMemo(() => {
    const normalizedQuery = searchQuery.trim().toLowerCase()

    const filtered = professors.filter((professor) => {
      if (!normalizedQuery) return true

      const employeeId = String(professor.employee_id || '').toLowerCase()
      const professorName = String(professor.professor_name || '').toLowerCase()
      return employeeId.includes(normalizedQuery) || professorName.includes(normalizedQuery)
    })

    const sorted = [...filtered]
    sorted.sort((a, b) => {
      if (sortOption === 'name_desc') {
        return b.professor_name.localeCompare(a.professor_name)
      }
      if (sortOption === 'employee_asc') {
        return String(a.employee_id || '').localeCompare(String(b.employee_id || ''))
      }
      if (sortOption === 'employee_desc') {
        return String(b.employee_id || '').localeCompare(String(a.employee_id || ''))
      }
      return a.professor_name.localeCompare(b.professor_name)
    })

    return sorted
  }, [professors, searchQuery, sortOption])

  const sortLabel = useMemo(() => {
    switch (sortOption) {
      case 'name_desc':
        return 'Name (Z-A)'
      case 'employee_asc':
        return 'Employee ID (Ascending)'
      case 'employee_desc':
        return 'Employee ID (Descending)'
      case 'name_asc':
      default:
        return 'Name (A-Z)'
    }
  }, [sortOption])

  const renderDepartments = (professor: Professor) => {
    const allIds = Array.isArray(professor.department_ids) && professor.department_ids.length > 0
      ? professor.department_ids.map((id) => String(id))
      : (professor.department_id ? [String(professor.department_id)] : [])

    if (allIds.length === 0) return 'N/A'

    return allIds
      .map((id) => departmentsById[id]?.department_code || departmentsById[id]?.department_name || id)
      .join(', ')
  }

  const canManageProfessor = (professor: Professor): boolean => {
    if (!isChair) return true
    return allowedDepartmentIds.includes(normalizeDepartmentId(professor.department_id))
  }

  const handleAdd = () => {
    const allowed = getChairModeDepartmentIdsFromDepartments(chairMode, departments)
    const departmentFromFilter = programFilter !== 'all' ? programFilter : ''
    const initialDepartmentId = isChair
      ? (allowed.includes(normalizeDepartmentId(departmentFromFilter))
          ? normalizeDepartmentId(departmentFromFilter)
          : (allowed.length === 1 ? allowed[0] : (allowed[0] || '')))
      : (departmentFromFilter ? normalizeDepartmentId(departmentFromFilter) : '')

    setEditingId(null)
    setFormValues({
      department_id: initialDepartmentId,
      professor_code_prefix: initialDepartmentId ? getProfessorCodePrefixForDepartment(initialDepartmentId) : '',
      professor_code_number: '',
      employee_id: initialDepartmentId ? getProfessorCodePrefixForDepartment(initialDepartmentId) : '',
      professor_name: '',
      department_ids: initialDepartmentId ? [initialDepartmentId] : [],
      min_teaching_units: 1,
      max_teaching_units: 6,
    })
    setFormError('')
    setShowModal(true)
  }

  const handleEdit = (prof: Professor) => {
    if (!canManageProfessor(prof)) {
      setError('Edit is only allowed for professors in your department.')
      return
    }
    setEditingId(prof.id)
    setFormValues({
      department_id: prof.department_id || '',
      employee_id: prof.employee_id || '',
      professor_code_prefix: '',
      professor_code_number: '',
      professor_name: prof.professor_name,
      department_ids: (prof.department_ids && prof.department_ids.length > 0)
        ? prof.department_ids
        : (prof.department_id ? [prof.department_id] : []),
      min_teaching_units: prof.min_teaching_units,
      max_teaching_units: prof.max_teaching_units,
    })
    setFormError('')
    setShowModal(true)
  }

  const handleDelete = async (id: number) => {
    try {
      const target = professors.find((p) => p.id === id)
      if (target && !canManageProfessor(target)) {
        setError('Only professors in your department can be deleted.')
        return
      }
      setIsLoading(true)
      await professorAPI.delete(id)
      await loadProfessors(programFilter, chairMode)
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to delete professor'
      setError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const handleSubmit = async (values: Record<string, any>) => {
    try {
      setIsLoading(true)
      setFormError('')
      const primaryDepartmentId = normalizeDepartmentId(values.department_id)
      if (!primaryDepartmentId) {
        setFormError('Please select a Department')
        setIsLoading(false)
        return
      }

      if (isChair && !allowedDepartmentIds.includes(primaryDepartmentId)) {
        setFormError('Professors from other departments must be added by the respective department’s Chairperson.')
        setIsLoading(false)
        return
      }

      const selectedDepartmentIdsRaw = Array.isArray(values.department_ids)
        ? values.department_ids.map(String).filter((v: string) => v.length > 0)
        : []
      if (selectedDepartmentIdsRaw.length === 0) {
        setFormError('Please select at least one Program')
        setIsLoading(false)
        return
      }

      // Ensure primary department is included and is first.
      const selectedDepartmentIds = [
        primaryDepartmentId,
        ...selectedDepartmentIdsRaw.filter((id: string) => normalizeDepartmentId(id) !== primaryDepartmentId),
      ]

      // Auto-generate Professor Code when creating.
      let employeeId = String(values.employee_id || '').trim()
      if (!editingId) {
        const built = buildProfessorCode(primaryDepartmentId, values.professor_code_number)
        if (!built.ok) {
          setFormError(built.error || 'Invalid Professor Code')
          setIsLoading(false)
          return
        }
        employeeId = built.value
      }

      const payload = {
        ...values,
        employee_id: employeeId,
        department_id: primaryDepartmentId,
        department_ids: selectedDepartmentIds,
        min_teaching_units: parseInt(values.min_teaching_units),
        max_teaching_units: parseInt(values.max_teaching_units),
      }
      if (editingId) {
        await professorAPI.update(editingId, payload)
      } else {
        await professorAPI.create(payload)
      }
      await loadProfessors(programFilter, chairMode)
      setShowModal(false)
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to save professor'
      setFormError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const columns: Column<Professor>[] = [
    {
      header: 'Professor Code',
      key: 'employee_id',
      width: '140px',
      render: (v) => (v ? String(v) : '-'),
    },
    {
      header: 'Name',
      key: 'professor_name',
    },
    {
      header: 'Programs',
      key: 'department_id',
      render: (_value, row) => {
        return renderDepartments(row)
      },
    },
    {
      header: 'Min Teaching Pay Units',
      key: 'min_teaching_units',
    },
    {
      header: 'Max Teaching Pay Units',
      key: 'max_teaching_units',
    },
  ]

  const departmentOptionsForCreate = useMemo(() => {
    const all = (departments || []).map((d) => ({
      value: String(d.id),
      label: `${d.department_code} - ${d.department_name}`,
    }))

    if (!isChair) return all

    const allowed = new Set(allowedDepartmentIds.map((x) => normalizeDepartmentId(x)))
    return all.filter((opt) => allowed.has(normalizeDepartmentId(opt.value)))
  }, [allowedDepartmentIds, departments, isChair])

  const programOptionsAllDepartments = useMemo(() => {
    // Cross-program teaching assignment: allow selecting any program in CSEA.
    return (departments || []).map((d) => ({
      value: String(d.id),
      label: `${d.department_code} - ${d.department_name}`,
    }))
  }, [departments])

  const fields: FormField[] = useMemo(() => {
    const base: FormField[] = [
      {
        name: 'department_id',
        label: 'Department',
        type: 'select',
        options: departmentOptionsForCreate,
        required: true,
        disabled: editingId != null || (isChair && departmentOptionsForCreate.length <= 1),
        colSpan: 3,
      },
    ]

    if (!editingId) {
      base.push(
        {
          name: 'professor_code_prefix',
          label: 'Professor Code',
          type: 'text',
          placeholder: 'Auto-generated',
          required: false,
          disabled: true,
          colSpan: 1,
        },
        {
          name: 'professor_code_number',
          // Blank label (keeps the input aligned with the prefix field label)
          label: '⠀',
          hideLabel: false,
          type: 'text',
          placeholder: 'e.g., 01',
          // Validation is handled in handleSubmit via buildProfessorCode.
          required: false,
          colSpan: 2,
        }
      )
    } else {
      base.push({
        name: 'employee_id',
        label: 'Professor Code',
        type: 'text',
        placeholder: 'Auto-generated',
        required: false,
        disabled: true,
        colSpan: 3,
      })
    }

    base.push(
      {
        name: 'professor_name',
        label: 'Professor Name',
        type: 'text',
        placeholder: 'e.g., Dr. John Smith',
        required: true,
        colSpan: 3,
      },
      {
        name: 'department_ids',
        label: 'Programs',
        type: 'multiselect',
        options: programOptionsAllDepartments,
        required: true,
        colSpan: 3,
      },
      {
        name: 'min_teaching_units',
        label: 'Min Teaching Pay Units',
        type: 'number',
        required: true,
        colSpan: 1,
      },
      {
        name: 'max_teaching_units',
        label: 'Max Teaching Pay Units',
        type: 'number',
        required: true,
        colSpan: 1,
      }
    )

    return base
  }, [departmentOptionsForCreate, editingId, isChair, programOptionsAllDepartments])

  const bulkFields: FormField[] = useMemo(() => {
    return [
      {
        name: 'professor_name',
        label: 'Professor Name',
        type: 'text',
        required: true,
      },
      {
        name: 'department_ids',
        label: 'Programs',
        type: 'multiselect',
        options: programOptionsAllDepartments,
        required: true,
      },
      {
        name: 'min_teaching_units',
        label: 'Min Teaching Pay Units',
        type: 'number',
        required: true,
      },
      {
        name: 'max_teaching_units',
        label: 'Max Teaching Pay Units',
        type: 'number',
        required: true,
      },
    ]
  }, [programOptionsAllDepartments])

  const openBulkEdit = async (ids: Array<number | string>) => {
    const normalized = ids.map((x) => Number(x)).filter((x) => Number.isFinite(x))
    if (!isChair) {
      setBulkIds(normalized)
      setBulkError('')
      setBulkShowModal(true)
      return
    }

    const rowsById = new Map<number, Professor>((professors || []).map((p) => [p.id, p]))
    const allowedIds = normalized.filter((id) => {
      const p = rowsById.get(id)
      return p ? canManageProfessor(p) : true
    })
    const skipped = normalized.length - allowedIds.length
    setBulkIds(allowedIds)
    setBulkError(skipped > 0 ? 'Some selected professors were skipped because they belong to other departments.' : '')
    setBulkShowModal(true)
  }

  const handleBulkDelete = async (ids: Array<number | string>) => {
    try {
      setIsLoading(true)
      setError('')
      const normalized = ids.map((x) => Number(x)).filter((x) => Number.isFinite(x))
      const rowsById = new Map<number, Professor>((professors || []).map((p) => [p.id, p]))
      const allowedIds = normalized.filter((id) => {
        const p = rowsById.get(id)
        return p ? canManageProfessor(p) : true
      })

      const skipped = normalized.length - allowedIds.length
      if (skipped > 0) {
        setError('Some selected professors were skipped because they belong to other departments.')
      }

      await Promise.all(allowedIds.map((id) => professorAPI.delete(id)))
      await loadProfessors(programFilter, chairMode)
    } catch (err: any) {
      const message = err?.response?.data?.detail || 'Failed to delete all professors'
      setError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const handleBulkSubmit = async (updatedRows: Array<{ id: string | number } & Record<string, any>>) => {
    try {
      setIsLoading(true)
      setBulkError('')

      const currentById = new Map<number, Professor>((professors || []).map((p) => [p.id, p]))

      const updated = await Promise.all(
        updatedRows.map((r) =>
          {
            const id = Number(r.id)
            const existing = currentById.get(id)
            const home = normalizeDepartmentId(existing?.department_id)
            const rawIds = Array.isArray(r.department_ids) ? r.department_ids.map(String).filter((x) => String(x).trim().length > 0) : []
            const normalizedUnique = Array.from(new Set(rawIds.map((x) => normalizeDepartmentId(x)).filter(Boolean)))

            const departmentIds = home
              ? [home, ...normalizedUnique.filter((x) => x !== home)]
              : (normalizedUnique.length > 0 ? normalizedUnique : undefined)

            return professorAPI.update(id, {
              professor_name: r.professor_name,
              department_id: home || (departmentIds && departmentIds.length > 0 ? String(departmentIds[0]) : undefined),
              department_ids: departmentIds,
              min_teaching_units: Number(r.min_teaching_units),
              max_teaching_units: Number(r.max_teaching_units),
            })
          }
        )
      )

      void updated
      await loadProfessors(programFilter, chairMode)
      setBulkShowModal(false)
    } catch (err: any) {
      const message = err?.response?.data?.detail || 'Failed to edit all professors'
      setBulkError(message)
    } finally {
      setIsLoading(false)
    }
  }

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
            <span className="inline-flex h-10 w-10 items-center justify-center rounded-xl border border-purple-100 bg-purple-50 text-purple-700">
              <Users size={20} />
            </span>
            <span>Professors</span>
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
        <div className="flex flex-wrap items-center gap-4">
          <div className="flex items-center gap-2">
            <label htmlFor="professorsSearch" className="text-sm text-gray-700 select-none font-medium whitespace-nowrap">
              Search
            </label>
            <input
              id="professorsSearch"
              type="text"
              className="w-[260px] max-w-[70vw] px-3 py-2 bg-white border border-gray-200 rounded-lg text-sm focus:ring-2 focus:ring-blue-500 focus:border-blue-500 transition-all"
              placeholder="Name or employee ID"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
            />
          </div>

          <div className="flex items-center gap-2">
            <label htmlFor="professorsProgram" className="text-sm text-gray-700 select-none font-medium whitespace-nowrap">
              Program
            </label>
            <select
              id="professorsProgram"
              className="px-3 py-2 bg-white border border-gray-200 rounded-lg text-sm focus:ring-2 focus:ring-blue-500 focus:border-blue-500 transition-all"
              value={programFilter}
              onChange={(e) => setProgramFilter(e.target.value)}
            >
              <option value="all">{chairMode === 'all' ? 'All Programs' : `All Programs in ${CHAIR_MODE_LABELS[chairMode]}`}</option>
              {visibleDepartments.map((department) => (
                <option key={department.id} value={String(department.id)}>
                  {department.department_code} - {department.department_name}
                </option>
              ))}
            </select>
          </div>

          <div className="flex items-center gap-2">
            <label htmlFor="professorsSort" className="text-sm text-gray-700 select-none font-medium whitespace-nowrap">
              Sort
            </label>
            <select
              id="professorsSort"
              className="px-3 py-2 bg-white border border-gray-200 rounded-lg text-sm focus:ring-2 focus:ring-blue-500 focus:border-blue-500 transition-all"
              value={sortOption}
              onChange={(e) => setSortOption(e.target.value)}
            >
              <option value="name_asc">Name (A-Z)</option>
              <option value="name_desc">Name (Z-A)</option>
              <option value="employee_asc">Employee ID (Ascending)</option>
              <option value="employee_desc">Employee ID (Descending)</option>
            </select>
          </div>
        </div>

        <div className="text-sm text-gray-600">{sortLabel}</div>
      </div>

      {selectedDepartment && (
        <div className="rounded-lg border border-blue-200 bg-blue-50 px-4 py-3 text-sm text-blue-800">
          Showing professors for {selectedDepartment.department_code} - {selectedDepartment.department_name}. New professors will default to this program.
        </div>
      )}

      {!selectedDepartment && chairMode !== 'all' && (
        <div className="rounded-lg border border-blue-200 bg-blue-50 px-4 py-3 text-sm text-blue-800">
          Showing professors for {CHAIR_MODE_LABELS[chairMode]}.
        </div>
      )}

      {isChair && (
        <div className="rounded border border-yellow-200 bg-yellow-50 px-3 py-2 text-sm text-yellow-900">
          Professors from other departments must be added by the respective department’s Chairperson.
        </div>
      )}

      <DataTable
        title={undefined}
        data={sortedProfessors}
        columns={columns}
        onEdit={handleEdit}
        onDelete={handleDelete}
        canEditRow={(row) => canManageProfessor(row)}
        getEditDisabledReason={() => 'Only professors in your department can be edited.'}
        canDeleteRow={(row) => canManageProfessor(row)}
        getDeleteDisabledReason={() => 'Only professors in your department can be deleted.'}
        rowActionsIconOnly
        onBulkEdit={openBulkEdit}
        onBulkDelete={handleBulkDelete}
        isLoading={isLoading}
      />

      <FormModal
        title={editingId ? 'Edit Professor' : 'Add Professor'}
        isOpen={showModal}
        fields={fields}
        values={formValues}
        onClose={() => setShowModal(false)}
        onSubmit={handleSubmit}
        isLoading={isLoading}
        error={formError}
        fieldsLayout="grid"
        gridColumns={3}
        maxWidthClassName="max-w-xl"
        onValueChange={(name, value) => {
          // Keep derived Professor Code visible as the user selects a department
          // and types the numeric part.
          const next = { ...formValues, [name]: value }

          if (name === 'department_id') {
            const dept = normalizeDepartmentId(value)
            next.department_id = dept

            const currentIds = Array.isArray(next.department_ids) ? next.department_ids.map(String) : []
            // Ensure primary department remains included in Programs.
            if (dept && !currentIds.map(normalizeDepartmentId).includes(dept)) {
              next.department_ids = [dept, ...currentIds]
            }
          }

          if (!editingId && (name === 'department_id' || name === 'professor_code_number')) {
            const dept = normalizeDepartmentId(next.department_id)
            const built = dept ? buildProfessorCode(dept, next.professor_code_number) : { ok: false, value: '' }
            const prefix = dept ? getProfessorCodePrefixForDepartment(dept) : ''
            next.professor_code_prefix = prefix || ''
            next.employee_id = built.ok ? built.value : (prefix || '')
          }

          setFormValues(next)
        }}
      />

      <BulkEditModal
        title={bulkIds.length > 0 ? `Edit All Professors (${bulkIds.length})` : 'Edit All Professors'}
        isOpen={bulkShowModal}
        fields={bulkFields}
        rows={professors.filter((p) => bulkIds.includes(p.id)) as any}
        onClose={() => setBulkShowModal(false)}
        onSubmit={handleBulkSubmit as any}
        isLoading={isLoading}
        error={bulkError}
        rowLabel={(r: any) => r.professor_name || `#${r.id}`}
      />
    </div>
  )
}
