import { useMemo, useState, useEffect } from 'react'
import { departmentGroupAPI } from '../api/endpoints'
import { DepartmentGroup } from '../api/types'
import DataTable, { Column } from '../components/DataTable'
import FormModal, { FormField } from '../components/FormModal'
import BulkEditModal from '../components/BulkEditModal'
import { formatPhilippineDate } from '../utils/philippineTime'
import { Building2 } from 'lucide-react'

export default function DepartmentGroups() {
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
    loadGroups()
  }, [])

  const visibleGroups = useMemo(() => {
    // Department groups are always fully visible (no chair-mode filtering at this level)
    return groups
  }, [groups])

  const loadGroups = async () => {
    try {
      setIsLoading(true)
      setError('')
      const response = await departmentGroupAPI.list(0, 100)
      setGroups(Array.isArray(response) ? response : response.items || [])
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to load departments'
      setError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const handleAdd = () => {
    setEditingId(null)
    setFormValues({
      group_code: '',
      group_name: '',
      description: '',
    })
    setFormError('')
    setShowModal(true)
  }

  const handleEdit = (group: DepartmentGroup) => {
    setEditingId(group.id)
    setFormValues({
      group_code: group.group_code,
      group_name: group.group_name,
      description: group.description || '',
    })
    setFormError('')
    setShowModal(true)
  }

  const handleDelete = async (id: string | number) => {
    try {
      setIsLoading(true)
      await departmentGroupAPI.delete(String(id))
      setGroups(groups.filter((g) => g.id !== String(id)))
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to delete department'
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
        const updated = await departmentGroupAPI.update(editingId, values)
        setGroups(groups.map((g) => (g.id === editingId ? updated : g)))
      } else {
        const created = await departmentGroupAPI.create(values)
        setGroups([...groups, created])
      }
      setShowModal(false)
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to save department'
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
      await Promise.all(normalized.map((id) => departmentGroupAPI.delete(id)))
      setGroups((prev) => prev.filter((g) => !normalized.includes(String(g.id))))
    } catch (err: any) {
      const message = err?.response?.data?.detail || 'Failed to delete all departments'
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
          departmentGroupAPI.update(String(r.id), {
            group_name: r.group_name,
            description: r.description,
          })
        )
      )
      const updatedById = new Map(updated.map((u: any) => [String(u.id), u]))
      setGroups((prev) => prev.map((g) => updatedById.get(String(g.id)) ?? g))
      setBulkShowModal(false)
    } catch (err: any) {
      const message = err?.response?.data?.detail || 'Failed to edit all departments'
      setBulkError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const columns: Column<DepartmentGroup>[] = [
    { header: 'Code', key: 'group_code' },
    { header: 'Name', key: 'group_name' },
    { header: 'Description', key: 'description' },
    {
      header: 'Created',
      key: 'created_at',
      render: (value) => formatPhilippineDate(value as string),
    },
  ]

  const fields: FormField[] = [
    {
      name: 'group_code',
      label: 'Department Code',
      type: 'text',
      placeholder: 'e.g., NATSCI',
      required: true,
      disabled: !!editingId,
    },
    {
      name: 'group_name',
      label: 'Department Name',
      type: 'text',
      placeholder: 'e.g., Natural Sciences Department',
      required: true,
    },
    {
      name: 'description',
      label: 'Description',
      type: 'text',
      placeholder: 'Optional description',
      required: false,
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
            <span className="inline-flex h-10 w-10 items-center justify-center rounded-xl border border-indigo-100 bg-indigo-50 text-indigo-700">
              <Building2 size={20} />
            </span>
            <span>Departments</span>
          </span>
        )}
        data={visibleGroups}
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
        title={editingId ? 'Edit Department' : 'Add Department'}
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
        title="Bulk Edit Departments"
        isOpen={bulkShowModal}
        fields={fields.filter((f) => f.name !== 'group_code')}
        rows={bulkIds.map((id) => {
          const g = groups.find((x) => String(x.id) === id)
          return g ? { id: g.id, group_code: g.group_code, group_name: g.group_name, description: g.description || '' } : { id }
        })}
        onClose={() => setBulkShowModal(false)}
        onSubmit={handleBulkSubmit}
        isLoading={isLoading}
        error={bulkError}
      />
    </div>
  )
}
