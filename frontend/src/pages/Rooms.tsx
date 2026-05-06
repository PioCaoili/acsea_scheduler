import { useMemo, useState, useEffect, useRef } from 'react'
import { custodianAPI, departmentAPI, roomAPI } from '../api/endpoints'
import { Custodian, Department, Room } from '../api/types'
import DataTable, { Column } from '../components/DataTable'
import FormModal, { FormField } from '../components/FormModal'
import BulkEditModal from '../components/BulkEditModal'
import { formatPhilippineDate } from '../utils/philippineTime'
import { Building2, FlaskConical, Plus, School, X } from 'lucide-react'
import { useUIStore } from '../store'
import { getChairModeDepartmentIdsFromDepartments } from '../utils/chairMode'

export default function Rooms() {
  const [rooms, setRooms] = useState<Room[]>([])
  const [custodians, setCustodians] = useState<Custodian[]>([])
  const [departments, setDepartments] = useState<Department[]>([])
  const [roomDeptIdsMap, setRoomDeptIdsMap] = useState<Record<number, string[]>>({})
  const [programFilterIds, setProgramFilterIds] = useState<string[]>([])
  const [programFilterOpen, setProgramFilterOpen] = useState(false)
  const [isLoading, setIsLoading] = useState(false)
  const [error, setError] = useState('')
  const [showModal, setShowModal] = useState(false)
  const [editingId, setEditingId] = useState<number | null>(null)
  const [formValues, setFormValues] = useState<Record<string, any>>({})
  const [formError, setFormError] = useState('')

  const [bulkShowModal, setBulkShowModal] = useState(false)
  const [bulkIds, setBulkIds] = useState<number[]>([])
  const [bulkError, setBulkError] = useState('')

  const [expandedGroups, setExpandedGroups] = useState<Record<string, boolean>>({})

  const chairMode = useUIStore((s) => s.chairMode)
  const addNotification = useUIStore((s) => s.addNotification)
  const allowedDepartmentIds = useMemo(() => {
    const ids = getChairModeDepartmentIdsFromDepartments(chairMode, departments)
    return ids.length > 0 ? new Set(ids.map((id) => id.toUpperCase())) : null
  }, [chairMode, departments])

  useEffect(() => {
    void loadAll()
  }, [])

  const normalizeList = (data: any): any[] => {
    if (!data) return []
    if (Array.isArray(data)) return data
    if (Array.isArray(data.items)) return data.items
    return []
  }

  const loadDepartmentsAndRoomLinks = async (deptList: Department[]) => {
    // Build map room_id -> [department_id, ...]
    const map: Record<number, string[]> = {}

    await Promise.all(
      (deptList || []).map(async (dept) => {
        try {
          const resp = await departmentAPI.getRooms(String(dept.id))
          const rows = normalizeList(resp)
          for (const r of rows) {
            const roomId = Number(r.room_id ?? r.id)
            if (!Number.isFinite(roomId)) continue
            if (!map[roomId]) map[roomId] = []
            if (!map[roomId].includes(String(dept.id))) map[roomId].push(String(dept.id))
          }
        } catch {
          // Non-blocking
        }
      })
    )

    setRoomDeptIdsMap(map)
  }

  const loadAll = async () => {
    try {
      setIsLoading(true)
      setError('')

      const [roomsResp, custResp, deptResp] = await Promise.all([
        roomAPI.list(0, 5000),
        custodianAPI.list(0, 500),
        departmentAPI.list(0, 500),
      ])

      const deptList = normalizeList(deptResp) as Department[]
      setDepartments(deptList)
      await loadDepartmentsAndRoomLinks(deptList)

      const roomRows = (roomsResp as any)?.items || roomsResp || []
      setRooms(roomRows)
      setCustodians(normalizeList(custResp) as Custodian[])
    } catch (err: any) {
      const message = err?.response?.data?.detail || 'Failed to load rooms'
      setError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const handleAdd = () => {
    setEditingId(null)
    setFormValues({
      room_code: '',
      capacity: 40,
      is_lab: false,
      custodian_id: '',
      sharing_mode: 'single',
      department_id: '',
      department_ids: [],
    })
    setFormError('')
    setShowModal(true)
  }

  const handleEdit = (room: Room) => {
    setEditingId(room.id)
    const deptIds = roomDeptIdsMap[room.id] || []
    // In chair mode, only allow editing department associations within the chair's scope.
    const scopedDeptIds = allowedDepartmentIds
      ? deptIds.filter((id) => allowedDepartmentIds.has(String(id).toUpperCase()))
      : deptIds
    const isShared = deptIds.length > 1
    setFormValues({
      room_code: room.room_code,
      capacity: room.capacity,
      is_lab: room.is_lab,
      custodian_id: room.custodian_id ?? '',
      sharing_mode: isShared ? 'shared' : 'single',
      department_id: !isShared && scopedDeptIds.length === 1 ? String(scopedDeptIds[0]) : '',
      department_ids: scopedDeptIds,
    })
    setFormError('')
    setShowModal(true)
  }

  const handleDelete = async (id: number) => {
    try {
      setIsLoading(true)

      const isChairView = Boolean(allowedDepartmentIds)
      if (!isChairView) {
        await roomAPI.delete(id)
        setRooms(rooms.filter((r) => r.id !== id))
        setRoomDeptIdsMap((prev) => {
          const next = { ...prev }
          delete next[id]
          return next
        })
        return
      }

      // Chairperson delete = remove this room only from the chair's department(s).
      const currentDeptIds = (roomDeptIdsMap[id] || []).map(String)
      const toRemove = currentDeptIds.filter((deptId) => allowedDepartmentIds?.has(String(deptId).toUpperCase()))

      if (toRemove.length === 0) {
        setError('Nothing to remove for your program(s).')
        return
      }

      await Promise.all(toRemove.map((deptId) => roomAPI.unassignFromDepartment(id, deptId)))

      const nextDeptIds = currentDeptIds.filter((deptId) => !toRemove.includes(deptId))
      setRoomDeptIdsMap((prev) => ({
        ...prev,
        [id]: nextDeptIds,
      }))

      // If no departments remain, delete the room globally.
      if (nextDeptIds.length === 0) {
        await roomAPI.delete(id)
        setRooms((prev) => prev.filter((r) => r.id !== id))
        setRoomDeptIdsMap((prev) => {
          const next = { ...prev }
          delete next[id]
          return next
        })
      }
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to delete room'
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

  const handleBulkDelete = async (ids: Array<number | string>) => {
    try {
      setIsLoading(true)
      setError('')
      const normalized = ids.map((x) => Number(x)).filter((x) => Number.isFinite(x))

      const isChairView = Boolean(allowedDepartmentIds)
      if (!isChairView) {
        await Promise.all(normalized.map((id) => roomAPI.delete(id)))
        setRooms((prev) => prev.filter((r) => !normalized.includes(r.id)))
        setRoomDeptIdsMap((prev) => {
          const next = { ...prev }
          for (const id of normalized) delete next[id]
          return next
        })
        return
      }

      // Chair bulk delete = unassign from chair scope; delete globally only if no depts remain.
      await Promise.all(
        normalized.map(async (roomId) => {
          const currentDeptIds = (roomDeptIdsMap[roomId] || []).map(String)
          const toRemove = currentDeptIds.filter((deptId) => allowedDepartmentIds?.has(String(deptId).toUpperCase()))
          if (toRemove.length === 0) return

          await Promise.all(toRemove.map((deptId) => roomAPI.unassignFromDepartment(roomId, deptId)))
          const nextDeptIds = currentDeptIds.filter((deptId) => !toRemove.includes(deptId))

          setRoomDeptIdsMap((prev) => ({
            ...prev,
            [roomId]: nextDeptIds,
          }))

          if (nextDeptIds.length === 0) {
            await roomAPI.delete(roomId)
            setRooms((prev) => prev.filter((r) => r.id !== roomId))
            setRoomDeptIdsMap((prev) => {
              const next = { ...prev }
              delete next[roomId]
              return next
            })
          }
        })
      )
    } catch (err: any) {
      const message = err?.response?.data?.detail || 'Failed to delete all rooms'
      setError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const handleBulkSubmit = async (updatedRows: Array<{ id: string | number } & Record<string, any>>) => {
    try {
      setIsLoading(true)
      setBulkError('')

      const currentDeptMap = roomDeptIdsMap
      const isChairView = Boolean(allowedDepartmentIds)

      const results = await Promise.all(
        updatedRows.map(async (r) => {
          const id = Number(r.id)

          const updatedRoom = isChairView
            ? ((rooms.find((x) => x.id === id) as Room | undefined) ?? (await roomAPI.get(id)))
            : await roomAPI.update(id, {
                capacity: Number(r.capacity),
                is_lab: Boolean(r.is_lab),
                custodian_id: r.custodian_id ? Number(r.custodian_id) : undefined,
              })

          const sharingMode = String(r.sharing_mode || 'single')
          const desiredDeptIds =
            sharingMode === 'shared'
              ? (Array.isArray(r.department_ids) ? (r.department_ids as any[]).map(String).filter(Boolean) : [])
              : (r.department_id ? [String(r.department_id)] : [])

          const currentDeptIds = (currentDeptMap[id] || []).map(String)

          const toAdd = desiredDeptIds.filter((d) => !currentDeptIds.includes(d))
          const toRemove = isChairView
            ? currentDeptIds.filter(
                (d) => allowedDepartmentIds?.has(String(d).toUpperCase()) && !desiredDeptIds.includes(d)
              )
            : currentDeptIds.filter((d) => !desiredDeptIds.includes(d))

          await Promise.all([
            ...toRemove.map((deptId) => roomAPI.unassignFromDepartment(id, deptId)),
            ...toAdd.map((deptId, idx) =>
              roomAPI.assignToDepartment(id, deptId, isChairView ? false : desiredDeptIds.length === 1 || idx === 0)
            ),
          ])

          const nextDeptIds = isChairView
            ? Array.from(new Set([...currentDeptIds.filter((d) => !toRemove.includes(d)), ...toAdd]))
            : desiredDeptIds

          return { id, updatedRoom, desiredDeptIds: nextDeptIds }
        })
      )

      const updatedById = new Map(results.map((x) => [x.updatedRoom.id, x.updatedRoom]))
      setRooms((prev) => prev.map((r) => updatedById.get(r.id) ?? r))

      setRoomDeptIdsMap((prev) => {
        const next = { ...prev }
        for (const r of results) next[r.id] = r.desiredDeptIds
        return next
      })
      setBulkShowModal(false)
    } catch (err: any) {
      const message = err?.response?.data?.detail || 'Failed to edit all rooms'
      setBulkError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const toggleGroup = (key: string) => setExpandedGroups((prev) => ({ ...prev, [key]: !prev[key] }))

  const handleSubmit = async (values: Record<string, any>) => {
    try {
      setIsLoading(true)
      setFormError('')

      const isChairView = Boolean(allowedDepartmentIds)

      const sharingMode = String(values.sharing_mode || 'single')
      const desiredDeptIds =
        sharingMode === 'shared'
          ? (Array.isArray(values.department_ids) ? (values.department_ids as any[]).map(String).filter(Boolean) : [])
          : (values.department_id ? [String(values.department_id)] : [])

      if (sharingMode === 'shared' && desiredDeptIds.length === 0) {
        setFormError('Select at least one program.')
        return
      }

      if (sharingMode !== 'shared' && desiredDeptIds.length !== 1) {
        setFormError('Select a program.')
        return
      }

      const payload = {
        ...values,
        capacity: parseInt(values.capacity),
        custodian_id: values.custodian_id ? Number(values.custodian_id) : undefined,
      }

      // Departments are managed via room_department endpoints, not the /rooms payload.
      delete (payload as any).department_ids
      delete (payload as any).department_id
      delete (payload as any).sharing_mode

      if (editingId) {
        // Chairperson edit should not modify global room properties.
        const updated = isChairView
          ? ((rooms.find((r) => r.id === editingId) as Room | undefined) ?? (await roomAPI.get(editingId)))
          : await roomAPI.update(editingId, payload)
        if (!isChairView) setRooms(rooms.map((r) => (r.id === editingId ? updated : r)))

        const currentDeptIds = (roomDeptIdsMap[editingId] || []).map(String)
        const toAdd = desiredDeptIds.filter((d) => !currentDeptIds.includes(d))
        const toRemove = isChairView
          ? currentDeptIds.filter((d) => allowedDepartmentIds?.has(String(d).toUpperCase()) && !desiredDeptIds.includes(d))
          : currentDeptIds.filter((d) => !desiredDeptIds.includes(d))

        await Promise.all([
          ...toRemove.map((deptId) => roomAPI.unassignFromDepartment(editingId, deptId)),
          ...toAdd.map((deptId, idx) =>
            roomAPI.assignToDepartment(editingId, deptId, isChairView ? false : desiredDeptIds.length === 1 || idx === 0)
          ),
        ])

        const nextDeptIds = isChairView
          ? Array.from(new Set([...currentDeptIds.filter((d) => !toRemove.includes(d)), ...toAdd]))
          : desiredDeptIds

        setRoomDeptIdsMap((prev) => ({
          ...prev,
          [editingId]: nextDeptIds,
        }))
      } else {
        try {
          const created = await roomAPI.create(payload)
          setRooms([...rooms, created])

          if (desiredDeptIds.length > 0) {
            await Promise.all(
              desiredDeptIds.map((deptId, idx) =>
                roomAPI.assignToDepartment(created.id, deptId, desiredDeptIds.length === 1 || idx === 0)
              )
            )
            setRoomDeptIdsMap((prev) => ({
              ...prev,
              [created.id]: desiredDeptIds,
            }))
          }
        } catch (err: any) {
          const detail = err?.response?.data?.detail
          const message = detail || 'Failed to save room'

          const isChairView = Boolean(allowedDepartmentIds)
          const alreadyExists = typeof message === 'string' && message.toLowerCase().includes('already exists')

          // Chairperson UX: if a room code exists in another program, treat "Add" as "share with my program".
          if (isChairView && alreadyExists) {
            const roomCode = String(values.room_code || '').trim()
            if (!roomCode) {
              setFormError(message)
              return
            }

            // Prefer the in-memory list (admin fetch) but fall back to a fresh list if needed.
            let existing = rooms.find((r) => String(r.room_code || '').trim().toUpperCase() === roomCode.toUpperCase())
            if (!existing) {
              try {
                const all: Room[] = (await roomAPI.list(0, 5000)) as any
                for (const candidate of all) {
                  if (String(candidate.room_code || '').trim().toUpperCase() === roomCode.toUpperCase()) {
                    existing = candidate
                    break
                  }
                }
                if (existing) setRooms((prev) => (prev.some((x) => x.id === existing!.id) ? prev : [...prev, existing!]))
              } catch {
                // ignore; we'll surface the original error below
              }
            }

            if (!existing) {
              setFormError(message)
              return
            }

            const currentDeptIds = (roomDeptIdsMap[existing.id] || []).map(String)
            const toAdd = desiredDeptIds.filter((d) => !currentDeptIds.includes(d))

            if (toAdd.length === 0) {
              setFormError('Room code already exists in your program')
              return
            }

            // Avoid changing the current primary assignment for an existing room.
            await Promise.all(toAdd.map((deptId) => roomAPI.assignToDepartment(existing!.id, deptId, false)))

            const nextDeptIds = Array.from(new Set([...currentDeptIds, ...toAdd]))
            setRoomDeptIdsMap((prev) => ({
              ...prev,
              [existing!.id]: nextDeptIds,
            }))

            const programLabels = toAdd
              .map((id) => departments.find((d) => String(d.id) === String(id)))
              .filter(Boolean)
              .map((d) => (d ? (d.department_name || d.department_code || String(d.id)) : ''))
              .filter(Boolean)

            const label = programLabels.length > 0 ? programLabels.join(', ') : toAdd.join(', ')
            addNotification?.('success', `This room already exists and is now shared with ${label}.`)

            setShowModal(false)
            return
          }

          throw err
        }
      }
      setShowModal(false)
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to save room'
      setFormError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const columns: Column<Room>[] = [
    {
      header: 'Room Code',
      key: 'room_code',
    },
    {
      header: 'Programs',
      key: 'id',
      render: (_value, row) => {
        const deptIds = roomDeptIdsMap[row.id] || []
        if (deptIds.length === 0) return <span className="text-gray-400">Unassigned</span>
        return (
          <div className="flex flex-wrap gap-1">
            {deptIds
              .map(String)
              .map((id) => departmentsById[id])
              .filter(Boolean)
              .map((d) => (
                <span
                  key={d.id}
                  className="px-2 py-0.5 rounded-full text-xs bg-blue-50 text-blue-700 border border-blue-200"
                  title={d.department_name}
                >
                  {d.department_code}
                </span>
              ))}
          </div>
        )
      },
      width: '220px',
    },
    {
      header: 'Capacity',
      key: 'capacity',
    },
    {
      header: 'Lab',
      key: 'is_lab',
      render: (value) => (value ? 'Yes' : 'No'),
    },
    {
      header: 'Custodian',
      key: 'custodian_id',
      render: (value) => {
        const id = value as any
        if (!id) return '-'
        const c = custodians.find((x) => x.id === Number(id))
        return c ? `${c.first_name} ${c.last_name}`.trim() : String(id)
      },
    },
    {
      header: 'Created',
      key: 'created_at',
      render: (value) => formatPhilippineDate(value as string),
    },
  ]

  const custodianOptions = (custodians || []).map((c) => ({
    value: c.id,
    label: `${c.first_name} ${c.last_name}`.trim(),
  }))

  const departmentOptions = useMemo(
    () =>
      (departments || [])
        .filter((d) => !allowedDepartmentIds || allowedDepartmentIds.has(String(d.id).toUpperCase()))
        .map((d) => ({
          value: String(d.id),
          label: `${d.department_code} - ${d.department_name}`,
        }))
        .sort((a, b) => a.label.localeCompare(b.label)),
    [departments, allowedDepartmentIds]
  )

  const programFilterSet = useMemo(() => {
    return new Set((programFilterIds || []).map(String).filter(Boolean))
  }, [programFilterIds])

  const programFilterRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    if (!programFilterOpen) return

    const onMouseDown = (e: MouseEvent) => {
      const target = e.target as Node | null
      if (!target) return
      if (programFilterRef.current && !programFilterRef.current.contains(target)) {
        setProgramFilterOpen(false)
      }
    }

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setProgramFilterOpen(false)
    }

    document.addEventListener('mousedown', onMouseDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('mousedown', onMouseDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [programFilterOpen])

  const chairFilteredRooms = useMemo(() => {
    if (!allowedDepartmentIds) return rooms
    return rooms.filter((r) => {
      const deptIds = (roomDeptIdsMap[r.id] || []).map(String)
      if (deptIds.length === 0) return false
      return deptIds.some((id) => allowedDepartmentIds.has(id.toUpperCase()))
    })
  }, [rooms, roomDeptIdsMap, allowedDepartmentIds])

  const filteredRooms = useMemo(() => {
    if (programFilterSet.size === 0) return chairFilteredRooms
    return chairFilteredRooms.filter((r) => {
      const deptIds = (roomDeptIdsMap[r.id] || []).map(String)
      if (deptIds.length === 0) return false
      return deptIds.some((id) => programFilterSet.has(id))
    })
  }, [chairFilteredRooms, roomDeptIdsMap, programFilterSet])

  const hasCpeEce = useMemo(() => {
    const ids = new Set((departments || []).map((d) => String(d.id)))
    return ids.has('CPE') && ids.has('ECE')
  }, [departments])

  const baseFields: FormField[] = [
    {
      name: 'room_code',
      label: 'Room Code',
      type: 'text',
      placeholder: 'e.g., A101',
      required: true,
    },
    {
      name: 'sharing_mode',
      label: 'Program Access',
      type: 'select',
      defaultValue: 'single',
      options: [
        { value: 'single', label: 'Single Program' },
        { value: 'shared', label: 'Shared Across Programs' },
      ],
    },
    {
      name: 'department_ids',
      label: 'Shared With (Programs)',
      type: 'multiselect' as const,
      options: departmentOptions,
      defaultValue: [],
    },
    {
      name: 'department_id',
      label: 'Program',
      type: 'select' as const,
      options: departmentOptions,
      defaultValue: '',
      required: true,
    },
    {
      name: 'capacity',
      label: 'Capacity',
      type: 'number',
      required: true,
    },
    {
      name: 'is_lab',
      label: 'Is Lab',
      type: 'checkbox',
      inlineLabel: true,
    },
    {
      name: 'custodian_id',
      label: 'Custodian',
      type: 'select',
      options: custodianOptions,
    },
  ]

  const formMode = String(formValues.sharing_mode || 'single')
  const adminOnlyTitle = 'Only editable in the Admin view.'
  const formFields: FormField[] = baseFields
    .map((f) => {
      if (f.name === 'room_code') return { ...f, disabled: Boolean(editingId) }
      // Chairperson edit should not change global room properties.
      const isChairEdit = Boolean(allowedDepartmentIds) && Boolean(editingId)
      if (isChairEdit && (f.name === 'capacity' || f.name === 'is_lab' || f.name === 'custodian_id')) {
        return { ...f, disabled: true, title: adminOnlyTitle }
      }
      return f
    })
    .filter((f) => {
      if (f.name === 'department_ids') return formMode === 'shared'
      if (f.name === 'department_id') return formMode !== 'shared'
      return true
    })

  const bulkFieldsUnordered: FormField[] = baseFields
    // In bulk edit, allow changing fields like `is_lab` without forcing users
    // to fill required identifiers like room code.
    .map((f) => {
      if (f.name === 'room_code') return { ...f, required: false, disabled: false }
      const isChairView = Boolean(allowedDepartmentIds)
      if (isChairView && (f.name === 'capacity' || f.name === 'is_lab' || f.name === 'custodian_id')) {
        return { ...f, disabled: true, title: adminOnlyTitle }
      }
      return f
    })

  // Arrange fields so the 2-column BulkEditModal grid reads as clear pairs.
  // Row 1: Room Code | Capacity
  // Row 2: Is Lab    | Custodian
  // Row 3: Usage     | Department / Shared With
  const bulkFieldOrder = ['room_code', 'capacity', 'is_lab', 'custodian_id', 'sharing_mode', 'department_id', 'department_ids']
  const bulkFields: FormField[] = [
    ...bulkFieldOrder.map((name) => bulkFieldsUnordered.find((f) => f.name === name)).filter(Boolean),
    ...bulkFieldsUnordered.filter((f) => !bulkFieldOrder.includes(f.name)),
  ] as FormField[]

  const departmentsById = useMemo(() => {
    return Object.fromEntries((departments || []).map((d) => [String(d.id), d])) as Record<string, Department>
  }, [departments])

  const sharedLectureRooms = useMemo(() => {
    return filteredRooms
      .filter((r) => !r.is_lab)
      .filter((r) => (roomDeptIdsMap[r.id] || []).length > 1)
      .slice()
      .sort((a, b) => a.room_code.localeCompare(b.room_code))
  }, [filteredRooms, roomDeptIdsMap])

  const sharedLabRooms = useMemo(() => {
    return filteredRooms
      .filter((r) => r.is_lab)
      .filter((r) => (roomDeptIdsMap[r.id] || []).length > 1)
      .slice()
      .sort((a, b) => a.room_code.localeCompare(b.room_code))
  }, [filteredRooms, roomDeptIdsMap])

  const grouped = useMemo(() => {
    type Group = { key: string; label: string; items: Room[] }

    const preferred = ['cpe/ece', 'ce/archi', 'natschi', 'math']
    const norm = (v: string) => String(v || '').trim().toLowerCase().replace(/\s+/g, '')
    const orderIndex = (code?: string) => {
      const i = preferred.indexOf(norm(code || ''))
      return i === -1 ? Number.POSITIVE_INFINITY : i
    }

    const groupRooms = (subset: Room[]) => {
      const buckets = new Map<string, Room[]>()
      const unassignedKey = '__unassigned__'

      for (const room of subset) {
        const deptIds = roomDeptIdsMap[room.id] || []
        if (deptIds.length === 0) {
          if (!buckets.has(unassignedKey)) buckets.set(unassignedKey, [])
          buckets.get(unassignedKey)!.push(room)
          continue
        }
        // Shared rooms are handled in a single dedicated container above.
        if (deptIds.length > 1) continue

        const deptId = String(deptIds[0])
        if (!buckets.has(deptId)) buckets.set(deptId, [])
        buckets.get(deptId)!.push(room)
      }

      const groups: Group[] = Array.from(buckets.entries()).map(([key, items]) => {
        let label = 'Unassigned Rooms'
        if (key === unassignedKey) label = 'Unassigned Rooms'
        else {
          const dept = departmentsById[key]
          label = dept ? `${dept.department_code} - ${dept.department_name}` : `Program #${key}`
        }
        const sorted = [...items].sort((a, b) => a.room_code.localeCompare(b.room_code))
        return { key, label, items: sorted }
      })

      groups.sort((a, b) => {
        // Put real departments first, then unassigned.
        const aIsSpecial = a.key.startsWith('__')
        const bIsSpecial = b.key.startsWith('__')
        if (aIsSpecial !== bIsSpecial) return aIsSpecial ? 1 : -1
        if (!aIsSpecial && !bIsSpecial) {
          const ao = orderIndex(departmentsById[a.key]?.department_code)
          const bo = orderIndex(departmentsById[b.key]?.department_code)
          if (ao !== bo) return ao - bo
        }
        return a.label.localeCompare(b.label)
      })

      return groups
    }

    const lectureRooms = filteredRooms.filter((r) => !r.is_lab)
    const labRooms = filteredRooms.filter((r) => r.is_lab)

    return {
      lectureGroups: groupRooms(lectureRooms).map((g) => ({ ...g, key: `lecture-${g.key}` })),
      labGroups: groupRooms(labRooms).map((g) => ({ ...g, key: `lab-${g.key}` })),
    }
  }, [filteredRooms, roomDeptIdsMap, departmentsById])

  const toggleProgramFilter = (deptId: string) => {
    setProgramFilterIds((prev) => {
      const next = new Set((prev || []).map(String))
      const v = String(deptId)
      if (next.has(v)) next.delete(v)
      else next.add(v)
      return Array.from(next)
    })
  }

  const clearProgramFilter = () => setProgramFilterIds([])

  const allProgramIds = useMemo(() => departmentOptions.map((o) => String(o.value)), [departmentOptions])
  const allProgramsSelected = useMemo(() => {
    if (allProgramIds.length === 0) return false
    return allProgramIds.every((id) => programFilterSet.has(id))
  }, [allProgramIds, programFilterSet])

  const toggleAllPrograms = () => {
    if (allProgramsSelected) {
      setProgramFilterIds([])
      return
    }
    setProgramFilterIds(allProgramIds)
  }

  const selectedProgramChips = useMemo(() => {
    const selected = (programFilterIds || []).map(String).filter(Boolean)
    return selected
      .map((id) => departmentsById[id])
      .filter(Boolean)
      .sort((a, b) => String(a.department_code || '').localeCompare(String(b.department_code || '')))
  }, [programFilterIds, departmentsById])

  return (
    <div className="space-y-6">
      {error && <div className="p-4 bg-red-50 border border-red-200 text-red-700 rounded-lg">{error}</div>}

      <div className="card">
        <div className="flex items-start justify-between gap-3 mb-1">
          <h2 className="text-2xl font-bold flex items-center gap-2">
            <span className="inline-flex h-10 w-10 items-center justify-center rounded-xl border border-orange-100 bg-orange-50 text-orange-700">
              <Building2 size={20} />
            </span>
            <span>Rooms</span>
          </h2>
          <div className="flex items-center gap-2">
            <button onClick={handleAdd} className="btn btn-primary flex items-center gap-2">
              <Plus size={20} />
              Add New
            </button>
          </div>
        </div>
      </div>

      <div className="bg-gray-50 border border-gray-200 rounded-lg px-4 py-3 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="flex flex-wrap items-center gap-3">
            <div ref={programFilterRef} className="relative flex items-center gap-3">
              <label className="text-sm font-medium text-gray-700">Programs</label>
              <button
                type="button"
                onClick={() => setProgramFilterOpen((v) => !v)}
                className="min-w-[280px] flex items-center justify-between gap-2 px-3 py-2 border border-gray-300 rounded-lg bg-white hover:bg-gray-50 focus:outline-none focus:ring-2 focus:ring-blue-500"
                aria-haspopup="listbox"
                aria-expanded={programFilterOpen}
              >
                <span className="text-sm text-gray-800">
                  {programFilterSet.size === 0 ? 'All Programs' : `${programFilterSet.size} selected`}
                </span>
                <span className="text-gray-600">▾</span>
              </button>

              {programFilterOpen && (
                <div className="absolute left-0 top-full mt-2 w-[420px] max-w-[90vw] bg-white border border-gray-200 rounded-lg shadow-lg z-10">
                  <div className="p-2 border-b border-gray-100">
                    <label
                      htmlFor="room-program-filter-all"
                      className="flex items-center gap-2 px-2 py-1 rounded cursor-pointer hover:bg-gray-50"
                    >
                      <input
                        id="room-program-filter-all"
                        type="checkbox"
                        checked={allProgramsSelected}
                        onChange={toggleAllPrograms}
                        className="w-4 h-4 border border-gray-300 rounded focus:ring-2 focus:ring-blue-500"
                      />
                      <span className="text-sm text-gray-700">Select all programs</span>
                    </label>
                  </div>

                  <div className="max-h-56 overflow-y-auto p-2 space-y-1">
                    {departmentOptions.length === 0 ? (
                      <div className="text-sm text-gray-500 px-2 py-2">No programs</div>
                    ) : (
                      departmentOptions.map((opt) => {
                        const v = String(opt.value)
                        const checked = programFilterSet.has(v)
                        const id = `room-program-filter-${v}`
                        return (
                          <label
                            key={v}
                            htmlFor={id}
                            className="flex items-center gap-2 px-2 py-1 rounded cursor-pointer hover:bg-gray-50"
                          >
                            <input
                              id={id}
                              type="checkbox"
                              checked={checked}
                              onChange={() => toggleProgramFilter(v)}
                              className="w-4 h-4 border border-gray-300 rounded focus:ring-2 focus:ring-blue-500"
                            />
                            <span className="text-sm text-gray-700">{opt.label}</span>
                          </label>
                        )
                      })
                    )}
                  </div>
                </div>
              )}
            </div>

            <button
              type="button"
              onClick={clearProgramFilter}
              className={
                programFilterSet.size === 0
                  ? 'text-sm text-gray-400 cursor-not-allowed'
                  : 'text-sm text-gray-600 hover:text-gray-900 underline'
              }
              disabled={programFilterSet.size === 0}
            >
              Clear
            </button>
          </div>
        </div>

        {programFilterSet.size > 0 && (
          <div className="flex flex-wrap gap-2">
            {selectedProgramChips.map((d) => (
              <button
                key={String(d.id)}
                type="button"
                onClick={() => toggleProgramFilter(String(d.id))}
                className="group inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs bg-blue-50 text-blue-700 border border-blue-200 hover:bg-red-50 hover:text-red-700 hover:border-red-200"
                title={`Remove ${d.department_code} from filter`}
              >
                <span>{d.department_code}</span>
                <X size={12} className="opacity-0 group-hover:opacity-100" />
              </button>
            ))}
          </div>
        )}

        <div className="text-sm text-gray-600">
          Showing:{' '}
          {programFilterSet.size === 0 ? (
            <span className="text-gray-800">All Programs</span>
          ) : (
            <span className="text-gray-800">{programFilterSet.size} program(s)</span>
          )}
        </div>
      </div>

      {programFilterSet.size > 0 && filteredRooms.length === 0 && (
        <div className="p-4 bg-gray-50 border border-gray-200 text-gray-700 rounded-lg">
          No rooms match the selected program(s).
        </div>
      )}

      {sharedLectureRooms.length > 0 && (
        <div className="mb-8">
          <DataTable
            title={
              <span className="text-xl font-semibold text-gray-700 flex items-center gap-2">
                <School size={18} className="text-orange-600" />
                <span>Shared Lecture Rooms</span>
              </span>
            }
            data={sharedLectureRooms}
            columns={columns}
            fitToScreen
            onEdit={handleEdit}
            onDelete={handleDelete}
            rowActionsIconOnly
            onBulkEdit={openBulkEdit}
            onBulkDelete={handleBulkDelete}
            isLoading={isLoading}
          />
        </div>
      )}

      {sharedLabRooms.length > 0 && (
        <div className="mb-8">
          <DataTable
            title={
              <span className="text-xl font-semibold text-gray-700 flex items-center gap-2">
                <FlaskConical size={18} className="text-purple-600" />
                <span>Shared Laboratories</span>
              </span>
            }
            data={sharedLabRooms}
            columns={columns}
            fitToScreen
            onEdit={handleEdit}
            onDelete={handleDelete}
            rowActionsIconOnly
            onBulkEdit={openBulkEdit}
            onBulkDelete={handleBulkDelete}
            isLoading={isLoading}
          />
        </div>
      )}

      {(grouped.lectureGroups.length > 0 || grouped.labGroups.length > 0) && (
        <div className="card">
          <div className="space-y-8">
            {grouped.lectureGroups.length > 0 && (
              <div>
                <h3 className="text-xl font-semibold mb-3 text-gray-700 flex items-center gap-2">
                  <School size={18} className="text-orange-600" />
                  <span>Lecture Rooms</span>
                </h3>
                <div className="space-y-3">
                  {grouped.lectureGroups.map((g) => {
                    const expanded = !!expandedGroups[g.key]
                    return (
                      <div key={g.key} className="border border-gray-200 rounded-lg">
                        <button
                          type="button"
                          onClick={() => toggleGroup(g.key)}
                          className="w-full flex items-center justify-between px-4 py-3 text-left"
                        >
                          <span className="font-semibold">{g.label}</span>
                          <span className="text-sm text-gray-500">
                            {expanded ? 'Hide' : 'Show'} ({g.items.length})
                          </span>
                        </button>

                        {expanded && (
                          <div className="px-2 pb-2">
                            <DataTable
                              title={undefined}
                              data={g.items}
                              columns={columns}
                              fitToScreen
                              onEdit={handleEdit}
                              onDelete={handleDelete}
                              rowActionsIconOnly
                              onBulkEdit={openBulkEdit}
                              onBulkDelete={handleBulkDelete}
                              isLoading={isLoading}
                            />
                          </div>
                        )}
                      </div>
                    )
                  })}
                </div>
              </div>
            )}

            {grouped.labGroups.length > 0 && (
              <div>
                <h3 className="text-xl font-semibold mb-3 text-gray-700 flex items-center gap-2">
                  <FlaskConical size={18} className="text-purple-600" />
                  <span>Laboratories</span>
                </h3>
                <div className="space-y-3">
                  {grouped.labGroups.map((g) => {
                    const expanded = !!expandedGroups[g.key]
                    return (
                      <div key={g.key} className="border border-gray-200 rounded-lg">
                        <button
                          type="button"
                          onClick={() => toggleGroup(g.key)}
                          className="w-full flex items-center justify-between px-4 py-3 text-left"
                        >
                          <span className="font-semibold">{g.label}</span>
                          <span className="text-sm text-gray-500">
                            {expanded ? 'Hide' : 'Show'} ({g.items.length})
                          </span>
                        </button>

                        {expanded && (
                          <div className="px-2 pb-2">
                            <DataTable
                              title={undefined}
                              data={g.items}
                              columns={columns}
                              fitToScreen
                              onEdit={handleEdit}
                              onDelete={handleDelete}
                              rowActionsIconOnly
                              onBulkEdit={openBulkEdit}
                              onBulkDelete={handleBulkDelete}
                              isLoading={isLoading}
                            />
                          </div>
                        )}
                      </div>
                    )
                  })}
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      <FormModal
        title={editingId ? 'Edit Room' : 'Add Room'}
        isOpen={showModal}
        fields={formFields}
        values={formValues}
        onClose={() => setShowModal(false)}
        onSubmit={handleSubmit}
        isLoading={isLoading}
        error={formError}
        onValueChange={(name, value) => {
          // Help users quickly share rooms across CPE/ECE.
          if (name === 'sharing_mode') {
            const nextMode = String(value || 'single')
            if (nextMode === 'shared' && hasCpeEce) {
              setFormValues({
                ...formValues,
                sharing_mode: nextMode,
                department_id: '',
                department_ids: Array.from(new Set([...(formValues.department_ids || []), 'CPE', 'ECE'])),
              })
              return
            }
            if (nextMode === 'single') {
              const first = Array.isArray(formValues.department_ids) && formValues.department_ids.length > 0 ? String(formValues.department_ids[0]) : ''
              setFormValues({
                ...formValues,
                sharing_mode: nextMode,
                department_id: formValues.department_id || first,
                department_ids: [],
              })
              return
            }
          }

          setFormValues({ ...formValues, [name]: value })
        }}
      />

      <BulkEditModal
        title={bulkIds.length > 0 ? `Edit All Rooms (${bulkIds.length})` : 'Edit All Rooms'}
        isOpen={bulkShowModal}
        fields={bulkFields}
        rows={rooms
          .filter((r) => bulkIds.includes(r.id))
          .map((room) => {
            const deptIds = (roomDeptIdsMap[room.id] || []).map(String)
            const isShared = deptIds.length > 1
            return {
              ...room,
              sharing_mode: isShared ? 'shared' : 'single',
              department_id: !isShared && deptIds.length === 1 ? String(deptIds[0]) : '',
              department_ids: deptIds,
            }
          }) as any}
        onClose={() => setBulkShowModal(false)}
        onSubmit={handleBulkSubmit as any}
        isLoading={isLoading}
        error={bulkError}
        rowLabel={(r: any) => r.room_code || `#${r.id}`}
      />
    </div>
  )
}
