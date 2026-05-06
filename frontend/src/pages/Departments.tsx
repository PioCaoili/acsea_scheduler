import { useMemo, useState, useEffect } from 'react'
import { departmentAPI, departmentGroupAPI } from '../api/endpoints'
import { Department, DepartmentGroup } from '../api/types'
import DataTable, { Column } from '../components/DataTable'
import FormModal, { FormField } from '../components/FormModal'
import BulkEditModal from '../components/BulkEditModal'
import { formatPhilippineDate } from '../utils/philippineTime'
import { Landmark } from 'lucide-react'
import { useUIStore } from '../store'
import { filterDepartmentsForChairMode } from '../utils/chairMode'

export default function Departments() {
  const chairMode = useUIStore((s) => s.chairMode)

  const [departments, setDepartments] = useState<Department[]>([])
  const [groups, setGroups] = useState<DepartmentGroup[]>([])
  const [isLoading, setIsLoading] = useState(false)
  const [error, setError] = useState('')
  const [showModal, setShowModal] = useState(false)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [formValues, setFormValues] = useState<Record<string, any>>({})
  const [formError, setFormError] = useState('')

  const [bulkShowModal, setBulkShowModal] = useState(false)
  const [bulkIds, setBulkIds] = useState<Array<string>>([])
  const [bulkError, setBulkError] = useState('')

  useEffect(() => {
    loadDepartments()
    loadGroups()
  }, [])

  const groupsById = useMemo(
    () => Object.fromEntries(groups.map((g) => [g.id, g])),
    [groups]
  )

  const visibleDepartments = useMemo(() => {
    return filterDepartmentsForChairMode(departments || [], chairMode)
  }, [chairMode, departments])

  const loadDepartments = async () => {
    try {
      setIsLoading(true)
      setError('')
      const response = await departmentAPI.list(0, 100)
      setDepartments(response.items || response || [])
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to load programs'
      setError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const loadGroups = async () => {
    try {
      const response = await departmentGroupAPI.list(0, 100)
      setGroups(Array.isArray(response) ? response : response.items || [])
    } catch {
      // Non-critical; groups dropdown will be empty
    }
  }

  const handleAdd = () => {
    setEditingId(null)
    setFormValues({
      department_code: '',
      department_name: '',
      department_group_id: '',
    })
    setFormError('')
    setShowModal(true)
  }

  const handleEdit = (dept: Department) => {
    setEditingId(dept.id)
    setFormValues({
      department_code: dept.department_code,
      department_name: dept.department_name,
      department_group_id: dept.department_group_id || '',
    })
    setFormError('')
    setShowModal(true)
  }

  const handleDelete = async (id: string | number) => {
    try {
      setIsLoading(true)
      await departmentAPI.delete(String(id))
      setDepartments(departments.filter((d) => d.id !== String(id)))
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to delete program'
      setError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const handleSubmit = async (values: Record<string, any>) => {
    try {
      setIsLoading(true)
      setFormError('')
      const payload = {
        ...values,
        department_group_id: values.department_group_id || null,
      }
      if (editingId) {
        const updated = await departmentAPI.update(editingId, payload)
        setDepartments(departments.map((d) => (d.id === editingId ? updated : d)))
      } else {
        const created = await departmentAPI.create(payload)
        setDepartments([...departments, created])
      }
      setShowModal(false)
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to save program'
      setFormError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const openBulkEdit = async (ids: Array<string | number>) => {
    setBulkIds(ids.map((x) => String(x)))
    setBulkError('')
    setBulkShowModal(true)
  }

  const handleBulkDelete = async (ids: Array<string | number>) => {
    try {
      setIsLoading(true)
      setError('')
      const normalized = ids.map((x) => String(x))
      await Promise.all(normalized.map((id) => departmentAPI.delete(id)))
      setDepartments((prev) => prev.filter((d) => !normalized.includes(String(d.id))))
    } catch (err: any) {
      const message = err?.response?.data?.detail || 'Failed to delete all programs'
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
          departmentAPI.update(String(r.id), {
            department_code: r.department_code,
            department_name: r.department_name,
            department_group_id: r.department_group_id || null,
          })
        )
      )
      const updatedById = new Map(updated.map((u: any) => [String(u.id), u]))
      setDepartments((prev) => prev.map((d) => updatedById.get(String(d.id)) ?? d))
      setBulkShowModal(false)
    } catch (err: any) {
      const message = err?.response?.data?.detail || 'Failed to edit all programs'
      setBulkError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const columns: Column<Department>[] = [
    {
      header: 'Code',
      key: 'department_code',
    },
    {
      header: 'Name',
      key: 'department_name',
    },
    {
      header: 'Department',
      key: 'department_group_id',
      render: (value) => {
        if (!value) return '—'
        const g = groupsById[value as string]
        return g ? g.group_name : String(value)
      },
    },
    {
      header: 'Created',
      key: 'created_at',
      render: (value) => formatPhilippineDate(value as string),
    },
  ]

  const groupOptions = useMemo(
    () => groups.map((g) => ({ value: g.id, label: g.group_name })),
    [groups]
  )

  const fields: FormField[] = [
    {
      name: 'department_code',
      label: 'Program Code',
      type: 'text',
      placeholder: 'e.g., CS',
      required: true,
      disabled: !!editingId,
    },
    {
      name: 'department_name',
      label: 'Program Name',
      type: 'text',
      placeholder: 'e.g., Computer Science',
      required: true,
    },
    {
      name: 'department_group_id',
      label: 'Department',
      type: 'select',
      options: groupOptions,
    },
  ]

  return (
    <div className="space-y-6">
      {error && (
        <div className="p-4 bg-red-50 border border-red-200 text-red-700 rounded-lg">
          {error}
        </div>
      )}

      <DataTable
        title={(
          <span className="inline-flex items-center gap-3">
            <span className="inline-flex h-10 w-10 items-center justify-center rounded-xl border border-blue-100 bg-blue-50 text-blue-700">
              <Landmark size={20} />
            </span>
            <span>Programs</span>
          </span>
        )}
        data={visibleDepartments}
        columns={columns}
        onAdd={handleAdd}
        onEdit={handleEdit}
        onDelete={handleDelete}
        actionsAlign="right"
        actionsHeader={null}
        rowActionsIconOnly
        onBulkEdit={openBulkEdit}
        onBulkDelete={handleBulkDelete}
        isLoading={isLoading}
      />

      <FormModal
        title={editingId ? 'Edit Program' : 'Add Program'}
        isOpen={showModal}
        fields={fields}
        values={formValues}
        onClose={() => setShowModal(false)}
        onSubmit={handleSubmit}
        isLoading={isLoading}
        error={formError}
        onValueChange={(name, value) =>
          setFormValues((prev) => ({ ...prev, [name]: value }))
        }
      />

      <BulkEditModal
        title={bulkIds.length > 0 ? `Edit All Programs (${bulkIds.length})` : 'Edit All Programs'}
        isOpen={bulkShowModal}
        fields={fields}
        rows={visibleDepartments.filter((d) => bulkIds.includes(String(d.id))) as any}
        onClose={() => setBulkShowModal(false)}
        onSubmit={handleBulkSubmit as any}
        isLoading={isLoading}
        error={bulkError}
        rowLabel={(r: any) => r.department_name || r.department_code || `#${r.id}`}
      />
    </div>
  )
}
