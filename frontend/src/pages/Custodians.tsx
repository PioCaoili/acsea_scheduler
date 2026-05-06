import { useEffect, useMemo, useState } from 'react'
import DataTable, { Column } from '../components/DataTable'
import FormModal, { FormField } from '../components/FormModal'
import BulkEditModal from '../components/BulkEditModal'
import { formatTime12 } from '../utils/timeFormat'
import { custodianAPI, roomAPI } from '../api/endpoints'
import { Custodian, Room } from '../api/types'
import { Shield } from 'lucide-react'

export default function Custodians() {
  const [custodians, setCustodians] = useState<Custodian[]>([])
  const [rooms, setRooms] = useState<Room[]>([])
  const [isLoading, setIsLoading] = useState(false)
  const [error, setError] = useState('')

  const [showModal, setShowModal] = useState(false)
  const [editingId, setEditingId] = useState<number | null>(null)
  const [formValues, setFormValues] = useState<Record<string, any>>({})
  const [formError, setFormError] = useState('')

  const [bulkShowModal, setBulkShowModal] = useState(false)
  const [bulkIds, setBulkIds] = useState<number[]>([])
  const [bulkError, setBulkError] = useState('')

  useEffect(() => {
    void loadAll()
  }, [])

  const normalizeList = (data: any): any[] => {
    if (!data) return []
    if (Array.isArray(data)) return data
    if (Array.isArray(data.items)) return data.items
    return []
  }

  const loadAll = async () => {
    try {
      setIsLoading(true)
      setError('')

      const [cust, roomList] = await Promise.all([
        custodianAPI.list(0, 500),
        roomAPI.list(0, 2000),
      ])

      setCustodians(normalizeList(cust) as Custodian[])
      setRooms(normalizeList(roomList) as Room[])
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to load custodians'
      setError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const assignedRoomByCustodianId = useMemo(() => {
    const map: Record<number, string> = {}
    for (const room of rooms || []) {
      const custodianId = room.custodian_id
      if (!custodianId) continue
      const roomLabel = room.room_code || room.room_name || `Room ${room.id}`
      if (map[custodianId]) {
        map[custodianId] = `${map[custodianId]}, ${roomLabel}`
      } else {
        map[custodianId] = roomLabel
      }
    }
    return map
  }, [rooms])

  const getAssignedRoomsDisplay = (custodianId?: number | null) =>
    custodianId ? (assignedRoomByCustodianId[custodianId] || 'No assigned rooms yet. Manage assignments from the Rooms page.') : 'No assigned rooms yet. Manage assignments from the Rooms page.'

  const handleAdd = () => {
    setEditingId(null)
    setFormValues({
      employee_id: `CUST${Date.now() % 100000}`,
      first_name: '',
      last_name: '',
      department_id: '',
      assigned_rooms_display: getAssignedRoomsDisplay(null),
      work_start_time: '08:00:00',
      work_end_time: '17:00:00',
      max_daily_hours: 8,
      notes: '',
    })
    setFormError('')
    setShowModal(true)
  }

  const handleEdit = (c: Custodian) => {
    setEditingId(c.id)
    setFormValues({
      employee_id: c.employee_id,
      first_name: c.first_name,
      last_name: c.last_name,
      department_id: c.department_id || '',
      assigned_rooms_display: getAssignedRoomsDisplay(c.id),
      work_start_time: c.work_start_time,
      work_end_time: c.work_end_time,
      max_daily_hours: c.max_daily_hours,
      notes: c.notes || '',
    })
    setFormError('')
    setShowModal(true)
  }

  const handleDelete = async (id: number) => {
    try {
      setIsLoading(true)
      setError('')
      await custodianAPI.delete(id)
      setCustodians(custodians.filter((c) => c.id !== id))
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to delete custodian'
      setError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const handleSubmit = async (values: Record<string, any>) => {
    try {
      setIsLoading(true)
      setFormError('')

      const payload: Partial<Custodian> = {
        employee_id: values.employee_id,
        first_name: values.first_name,
        last_name: values.last_name,
        department_id: values.department_id || null,
        work_start_time: values.work_start_time,
        work_end_time: values.work_end_time,
        max_daily_hours: Number(values.max_daily_hours),
        notes: values.notes || undefined,
      }

      if (editingId) {
        const updated = await custodianAPI.update(editingId, payload)
        setCustodians((prev) => prev.map((c) => (c.id === editingId ? updated : c)))
      } else {
        const created = await custodianAPI.create(payload)
        setCustodians([...custodians, created])
      }

      setShowModal(false)
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to save custodian'
      setFormError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const openBulkEdit = async (ids: Array<number | string>) => {
    setBulkIds(ids.map((x) => Number(x)).filter((x) => Number.isFinite(x)))
    setBulkError('')
    setBulkShowModal(true)
  }

  const handleBulkDelete = async (ids: Array<number | string>) => {
    try {
      setIsLoading(true)
      setError('')
      const normalized = ids.map((x) => Number(x)).filter((x) => Number.isFinite(x))
      await Promise.all(normalized.map((id) => custodianAPI.delete(id)))
      setCustodians((prev) => prev.filter((c) => !normalized.includes(c.id)))
    } catch (err: any) {
      const message = err?.response?.data?.detail || 'Failed to delete all custodians'
      setError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const handleBulkSubmit = async (updatedRows: Array<{ id: string | number } & Record<string, any>>) => {
    try {
      setIsLoading(true)
      setBulkError('')

    await Promise.all(
      updatedRows.map((r) =>
        custodianAPI.update(Number(r.id), {
          employee_id: r.employee_id,
          first_name: r.first_name,
          last_name: r.last_name,
          department_id: custodians.find((c) => c.id === Number(r.id))?.department_id || null,
          work_start_time: r.work_start_time,
          work_end_time: r.work_end_time,
          max_daily_hours: Number(r.max_daily_hours),
          notes: r.notes || undefined,})))

    setCustodians((prev) =>
            prev.map((c) => {
              const edited = updatedRows.find((r) => Number(r.id) === c.id)
              return edited
                ? ({
                    ...c,
                    ...edited,
                    max_daily_hours: Number(edited.max_daily_hours),
                  } as Custodian)
                : c})) 
      
      setBulkShowModal(false)
    } catch (err: any) {
      const message = err?.response?.data?.detail || 'Failed to edit all custodians'
      setBulkError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const columns: Column<Custodian>[] = [
    { header: 'Employee ID', key: 'employee_id', width: '140px' },
    {
      header: 'Name',
      key: 'first_name',
      render: (_v, row) => `${row.first_name} ${row.last_name}`.trim(),
    },
    {
      header: 'Assigned Rooms',
      key: 'id',
      render: (_v, row) => assignedRoomByCustodianId[row.id] || '-',
      width: '180px',
    },
    { header: 'Work Start', key: 'work_start_time', width: '120px', render: (v) => formatTime12(v) },
    { header: 'Work End', key: 'work_end_time', width: '120px', render: (v) => formatTime12(v) },
    { header: 'Max Daily Hours', key: 'max_daily_hours', width: '130px' },
  ]

  const formFields: FormField[] = [
    // Employee ID
    { name: 'employee_id', label: 'Employee ID', type: 'text', required: true, colSpan: 2 },

    // First Name | Last Name
    { name: 'first_name', label: 'First Name', type: 'text', required: true },
    { name: 'last_name', label: 'Last Name', type: 'text', required: true },

    // Assigned Rooms
    {
      name: 'assigned_rooms_display',
      label: 'Assigned Rooms',
      type: 'textarea',
      disabled: true,
      colSpan: 2,
      title: 'Assigned rooms are managed from the Rooms page.',
    },

    // Work Start | Work End
    { name: 'work_start_time', label: 'Work Start Time', type: 'time', placeholder: 'HH:MM AM/PM', required: true },
    { name: 'work_end_time', label: 'Work End Time', type: 'time', placeholder: 'HH:MM AM/PM', required: true },

    // Max Daily Hours
    { name: 'max_daily_hours', label: 'Max Daily Hours', type: 'number', required: true, colSpan: 2 },

    // Notes
    { name: 'notes', label: 'Notes', type: 'textarea', colSpan: 2 },
  ]

  const bulkFields: FormField[] = [
    { name: 'employee_id', label: 'Employee ID', type: 'text', required: true, colSpan: 2 },
    { name: 'first_name', label: 'First Name', type: 'text', required: true },
    { name: 'last_name', label: 'Last Name', type: 'text', required: true },
    { name: 'work_start_time', label: 'Work Start Time', type: 'time', placeholder: 'HH:MM AM/PM', required: true },
    { name: 'work_end_time', label: 'Work End Time', type: 'time', placeholder: 'HH:MM AM/PM', required: true },
    { name: 'max_daily_hours', label: 'Max Daily Hours', type: 'number', required: true, colSpan: 2 },
    { name: 'notes', label: 'Notes', type: 'textarea', colSpan: 2 },
  ]

  return (
    <div className="space-y-6">
      {error && (
        <div className="p-4 bg-red-50 border border-red-200 text-red-700 rounded-lg">{error}</div>
      )}

      <div className="card">
        <div className="flex items-start justify-between gap-3 mb-1">
          <h2 className="text-2xl font-bold flex items-center gap-2">
            <span className="inline-flex h-10 w-10 items-center justify-center rounded-xl border border-indigo-100 bg-indigo-50 text-indigo-700">
              <Shield size={20} />
            </span>
            <span>Custodian Timeslots</span>
          </h2>
        </div>
        <div className="text-sm text-gray-600">
          Manage custodian work hours here. Assigned rooms are shown for reference and are still managed from the Rooms page.
        </div>
      </div>

      <DataTable
        title={(
          <span className="inline-flex items-center gap-2 text-xl font-semibold text-gray-700">
            <span className="inline-flex h-9 w-9 items-center justify-center rounded-xl border border-indigo-100 bg-indigo-50 text-indigo-700">
              <Shield size={18} />
            </span>
            <span>Custodian List</span>
          </span>
        )}
        data={custodians}
        columns={columns}
        onAdd={handleAdd}
        onEdit={handleEdit}
        onDelete={handleDelete}
        rowActionsIconOnly
        nowrapHeaders
        fitToScreen
        actionsColumnWidth="88px"
        onBulkEdit={openBulkEdit}
        onBulkDelete={handleBulkDelete}
        isLoading={isLoading}
      />

      <FormModal
        title={editingId ? 'Edit Custodian' : 'Add Custodian'}
        isOpen={showModal}
        fields={formFields}
        values={formValues}
        onClose={() => setShowModal(false)}
        onSubmit={handleSubmit}
        isLoading={isLoading}
        error={formError}
        onValueChange={(name, value) => setFormValues({ ...formValues, [name]: value })}
        fieldsLayout="grid"
        gridColumns={2}
        maxWidthClassName="max-w-2xl"
      />

      <BulkEditModal
        title={bulkIds.length > 0 ? `Edit All Custodians (${bulkIds.length})` : 'Edit All Custodians'}
        isOpen={bulkShowModal}
        fields={bulkFields}
        rows={custodians.filter((c) => bulkIds.includes(c.id)) as any}
        onClose={() => setBulkShowModal(false)}
        onSubmit={handleBulkSubmit as any}
        isLoading={isLoading}
        error={bulkError}
        rowLabel={(r: any) => `${r.first_name} ${r.last_name}`.trim() || `#${r.id}`}
        maxWidthClassName="max-w-3xl"
      />
    </div>
  )
}
