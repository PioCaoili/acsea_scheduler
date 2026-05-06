import axiosInstance from './client'
import { Department, DepartmentGroup, Professor, Room, Course, Timeslot, CourseOffering, ViolationRule, Custodian, AuthLoginResponse, AuthUser, ManagedUserCreate, ManagedUserUpdate } from './types'

// ============================================================================
// Auth
// ============================================================================
export const authAPI = {
  login: async (username: string, password: string): Promise<AuthLoginResponse> => {
    const { data } = await axiosInstance.post('/auth/login', { username, password })
    return data
  },
  me: async (): Promise<AuthUser> => {
    const { data } = await axiosInstance.get('/auth/me')
    return data
  },
  changePassword: async (current_password: string, new_password: string) => {
    const { data } = await axiosInstance.put('/auth/password', { current_password, new_password })
    return data
  },
  listUsers: async (): Promise<AuthUser[]> => {
    const { data } = await axiosInstance.get('/auth/users')
    return data
  },
  createUser: async (payload: ManagedUserCreate): Promise<AuthUser> => {
    const { data } = await axiosInstance.post('/auth/users', payload)
    return data
  },
  updateUser: async (userId: number, payload: ManagedUserUpdate): Promise<AuthUser> => {
    const { data } = await axiosInstance.put(`/auth/users/${userId}`, payload)
    return data
  },
  deleteUser: async (userId: number) => {
    const { data } = await axiosInstance.delete(`/auth/users/${userId}`)
    return data
  },
}

// ============================================================================
// Department Groups (real academic departments)
// ============================================================================
export const departmentGroupAPI = {
  list: async (skip = 0, limit = 100) => {
    const { data } = await axiosInstance.get('/department-groups', { params: { skip, limit } })
    return (data || []).map((d: any) => ({
      id: d.group_id,
      group_code: d.group_code,
      group_name: d.group_name,
      description: d.description,
      created_at: d.created_at,
      updated_at: d.updated_at,
    }))
  },
  get: async (id: string) => {
    const { data } = await axiosInstance.get(`/department-groups/${id}`)
    return {
      id: data.group_id,
      group_code: data.group_code,
      group_name: data.group_name,
      description: data.description,
      created_at: data.created_at,
      updated_at: data.updated_at,
    }
  },
  create: async (payload: Partial<DepartmentGroup>) => {
    const { data } = await axiosInstance.post('/department-groups', {
      group_code: payload.group_code,
      group_name: payload.group_name,
      description: (payload as any).description,
    })
    return {
      id: data.group_id,
      group_code: data.group_code,
      group_name: data.group_name,
      description: data.description,
      created_at: data.created_at,
      updated_at: data.updated_at,
    }
  },
  update: async (id: string, payload: Partial<DepartmentGroup>) => {
    const { data } = await axiosInstance.put(`/department-groups/${id}`, {
      group_name: payload.group_name,
      description: (payload as any).description,
    })
    return {
      id: data.group_id,
      group_code: data.group_code,
      group_name: data.group_name,
      description: data.description,
      created_at: data.created_at,
      updated_at: data.updated_at,
    }
  },
  delete: async (id: string) => {
    await axiosInstance.delete(`/department-groups/${id}`)
  },
  getPrograms: async (id: string) => {
    const { data } = await axiosInstance.get(`/department-groups/${id}/programs`)
    return data
  },
}

// ============================================================================
// Departments (Programs)
// ============================================================================
export const departmentAPI = {
  list: async (skip = 0, limit = 100) => {
    const { data } = await axiosInstance.get('/departments', { params: { skip, limit } })
    const mapped = (data || []).map((d: any) => ({
      id: d.department_id,
      department_code: d.department_code,
      department_name: d.department_name,
      department_group_id: d.department_group_id ?? null,
      head_professor_id: undefined,
      created_at: d.created_at,
      updated_at: d.updated_at,
    }))
    return mapped
  },
  get: async (id: string) => {
    const { data } = await axiosInstance.get(`/departments/${id}`)
    return {
      id: data.department_id,
      department_code: data.department_code,
      department_name: data.department_name,
      department_group_id: data.department_group_id ?? null,
      head_professor_id: undefined,
      created_at: data.created_at,
      updated_at: data.updated_at,
    }
  },
  create: async (payload: Partial<Department>) => {
    const backendPayload: any = {
      department_code: payload.department_code,
      department_name: payload.department_name,
      department_group_id: payload.department_group_id || null,
      description: (payload as any).description,
    }
    const { data } = await axiosInstance.post('/departments', backendPayload)
    return {
      id: data.department_id,
      department_code: data.department_code,
      department_name: data.department_name,
      department_group_id: data.department_group_id ?? null,
      head_professor_id: undefined,
      created_at: data.created_at,
      updated_at: data.updated_at,
    }
  },
  update: async (id: string, payload: Partial<Department>) => {
    // Backend update schema may not allow changing department_code; send only supported fields.
    const backendPayload: any = {
      department_name: payload.department_name,
      department_group_id: payload.department_group_id ?? null,
      description: (payload as any).description,
    }
    const { data } = await axiosInstance.put(`/departments/${id}`, backendPayload)
    return {
      id: data.department_id,
      department_code: data.department_code,
      department_name: data.department_name,
      department_group_id: data.department_group_id ?? null,
      head_professor_id: undefined,
      created_at: data.created_at,
      updated_at: data.updated_at,
    }
  },
  delete: async (id: string) => {
    await axiosInstance.delete(`/departments/${id}`)
  },
  getProfessors: async (id: string) => {
    const { data } = await axiosInstance.get(`/departments/${id}/professors`)
    return data
  },
  getRooms: async (id: string) => {
    const { data } = await axiosInstance.get(`/departments/${id}/rooms`)
    return data
  },
  getCourses: async (id: string) => {
    const { data } = await axiosInstance.get(`/departments/${id}/courses`)
    return data
  },
}

// ============================================================================
// Professors
// ============================================================================
export const professorAPI = {
  list: async (skip = 0, limit = 100, department_id?: string) => {
    const { data } = await axiosInstance.get('/professors', {
      params: { skip, limit, department_id }
    })
    // backend returns List[ProfessorResponse]; map to frontend-friendly shape
    const mapped = (data || []).map((p: any) => ({
      id: p.professor_id,
      employee_id: p.employee_id,
      professor_name: `${p.first_name || ''}${p.last_name ? ' ' + p.last_name : ''}`.trim(),
      department_id: p.department_id,
      department_ids: Array.isArray(p.department_ids)
        ? p.department_ids.map(String)
        : (p.department_id ? [String(p.department_id)] : []),
      min_teaching_units: p.min_teaching_units,
      max_teaching_units: p.max_teaching_units,
      created_at: p.created_at,
      updated_at: p.updated_at,
    }))
    return mapped
  },
  get: async (id: number) => {
    const { data } = await axiosInstance.get(`/professors/${id}`)
    return {
      id: data.professor_id,
      employee_id: data.employee_id,
      professor_name: `${data.first_name || ''}${data.last_name ? ' ' + data.last_name : ''}`.trim(),
      department_id: data.department_id,
      department_ids: Array.isArray(data.department_ids)
        ? data.department_ids.map(String)
        : (data.department_id ? [String(data.department_id)] : []),
      min_teaching_units: data.min_teaching_units,
      max_teaching_units: data.max_teaching_units,
      created_at: data.created_at,
      updated_at: data.updated_at,
    }
  },
  create: async (payload: Partial<Professor>) => {
    // Translate frontend payload to backend schema
    const p: any = payload as any
    const [first_name, ...rest] = (payload.professor_name || '').split(' ')
    const last_name = rest.join(' ') || ''
    const backendPayload: any = {
      employee_id: p.employee_id,
      first_name: first_name || p.first_name || 'Unknown',
      last_name: last_name || p.last_name || '',
      department_id: (Array.isArray(p.department_ids) && p.department_ids.length > 0) ? p.department_ids[0] : payload.department_id,
      department_ids: Array.isArray(p.department_ids) ? p.department_ids : undefined,
      min_teaching_units: payload.min_teaching_units,
      max_teaching_units: payload.max_teaching_units,
    }
    const { data } = await axiosInstance.post('/professors', backendPayload)
    return {
      id: data.professor_id,
      employee_id: data.employee_id,
      professor_name: `${data.first_name || ''}${data.last_name ? ' ' + data.last_name : ''}`.trim(),
      department_id: data.department_id,
      department_ids: Array.isArray(data.department_ids)
        ? data.department_ids.map(String)
        : (data.department_id ? [String(data.department_id)] : []),
      min_teaching_units: data.min_teaching_units,
      max_teaching_units: data.max_teaching_units,
      created_at: data.created_at,
      updated_at: data.updated_at,
    }
  },
  update: async (id: number, payload: Partial<Professor>) => {
    const p: any = payload as any
    const [first_name, ...rest] = (payload.professor_name || '').split(' ')
    const last_name = rest.join(' ') || ''
    const backendPayload: any = {
      first_name: first_name || p.first_name,
      last_name: last_name || p.last_name,
      department_id: (Array.isArray(p.department_ids) && p.department_ids.length > 0) ? p.department_ids[0] : payload.department_id,
      department_ids: Array.isArray(p.department_ids) ? p.department_ids : undefined,
      min_teaching_units: payload.min_teaching_units,
      max_teaching_units: payload.max_teaching_units,
      notes: p.notes,
    }
    const { data } = await axiosInstance.put(`/professors/${id}`, backendPayload)
    return {
      id: data.professor_id,
      employee_id: data.employee_id,
      professor_name: `${data.first_name || ''}${data.last_name ? ' ' + data.last_name : ''}`.trim(),
      department_id: data.department_id,
      department_ids: Array.isArray(data.department_ids)
        ? data.department_ids.map(String)
        : (data.department_id ? [String(data.department_id)] : []),
      min_teaching_units: data.min_teaching_units,
      max_teaching_units: data.max_teaching_units,
      created_at: data.created_at,
      updated_at: data.updated_at,
    }
  },
  delete: async (id: number) => {
    await axiosInstance.delete(`/professors/${id}`)
  },
  getTimeslotConstraints: async (professorId: number) => {
    const { data } = await axiosInstance.get(`/professors/${professorId}/timeslots`)
    return (data || []).map((r: any) => ({
      id: r.professor_timeslot_id,
      professor_id: r.professor_id,
      timeslot_id: r.timeslot_id,
      constraint_type: r.constraint_type,
      created_at: r.created_at,
    }))
  },
  listTimeslotConstraints: async (departmentId?: string) => {
    const { data } = await axiosInstance.get(`/professors/timeslot-constraints`, {
      params: departmentId ? { department_id: departmentId } : undefined,
    })
    return (data || []).map((r: any) => ({
      id: r.professor_timeslot_id,
      professor_id: r.professor_id,
      timeslot_id: r.timeslot_id,
      constraint_type: r.constraint_type,
      created_at: r.created_at,
    }))
  },
  addTimeslotConstraint: async (professorId: number, payload: any) => {
    const { data } = await axiosInstance.post(`/professors/${professorId}/timeslots`, payload)
    return data
  },
  updateTimeslotConstraint: async (professorId: number, timeslotId: number, payload: any) => {
    const { data } = await axiosInstance.put(`/professors/${professorId}/timeslots/${timeslotId}`, payload)
    return data
  },
  removeTimeslotConstraint: async (professorId: number, timeslotId: number) => {
    await axiosInstance.delete(`/professors/${professorId}/timeslots/${timeslotId}`)
  },
  bulkSyncTimeslotConstraints: async (professorId: number, items: Array<{ timeslot_id: number; constraint_type: string | null }>) => {
    const { data } = await axiosInstance.put(`/professors/${professorId}/timeslots`, { items })
    return (data || []).map((r: any) => ({
      id: r.professor_timeslot_id,
      professor_id: r.professor_id,
      timeslot_id: r.timeslot_id,
      constraint_type: r.constraint_type,
      created_at: r.created_at,
    }))
  },
}

// ============================================================================
// Rooms
// ============================================================================
export const roomAPI = {
  list: async (skip = 0, limit = 100) => {
    const { data } = await axiosInstance.get('/rooms', { params: { skip, limit } })
    const mapped = (data || []).map((r: any) => ({
      id: r.room_id,
      room_code: r.room_code,
      capacity: r.capacity,
      is_lab: r.is_lab,
      custodian_id: r.custodian_id,
      created_at: r.created_at,
      updated_at: r.updated_at,
      // keep extra backend fields (like room_name) if present
      ...(r.room_name ? { room_name: r.room_name } : {}),
    }))
    return mapped
  },
  get: async (id: number) => {
    const { data } = await axiosInstance.get(`/rooms/${id}`)
    return {
      id: data.room_id,
      room_code: data.room_code,
      capacity: data.capacity,
      is_lab: data.is_lab,
      custodian_id: data.custodian_id,
      created_at: data.created_at,
      updated_at: data.updated_at,
      ...(data.room_name ? { room_name: data.room_name } : {}),
    }
  },
  create: async (payload: Partial<Room>) => {
    // Backend requires room_name; default it to room_code if UI doesn't provide.
    const backendPayload: any = {
      room_code: payload.room_code,
      room_name: (payload as any).room_name || payload.room_code,
      capacity: payload.capacity,
      is_lab: payload.is_lab,
      custodian_id: payload.custodian_id,
      notes: (payload as any).notes,
    }
    const { data } = await axiosInstance.post('/rooms', backendPayload)
    return {
      id: data.room_id,
      room_code: data.room_code,
      capacity: data.capacity,
      is_lab: data.is_lab,
      custodian_id: data.custodian_id,
      created_at: data.created_at,
      updated_at: data.updated_at,
      ...(data.room_name ? { room_name: data.room_name } : {}),
    }
  },
  update: async (id: number, payload: Partial<Room>) => {
    const backendPayload: any = {
      room_name: (payload as any).room_name,
      capacity: payload.capacity,
      is_lab: payload.is_lab,
      custodian_id: payload.custodian_id,
      notes: (payload as any).notes,
    }
    const { data } = await axiosInstance.put(`/rooms/${id}`, backendPayload)
    return {
      id: data.room_id,
      room_code: data.room_code,
      capacity: data.capacity,
      is_lab: data.is_lab,
      custodian_id: data.custodian_id,
      created_at: data.created_at,
      updated_at: data.updated_at,
      ...(data.room_name ? { room_name: data.room_name } : {}),
    }
  },
  delete: async (id: number) => {
    await axiosInstance.delete(`/rooms/${id}`)
  },
  assignToDepartment: async (roomId: number, departmentId: string, isPrimary = false) => {
    const payload = {
      department_id: departmentId,
      is_primary: Boolean(isPrimary),
    }
    const { data } = await axiosInstance.post(`/rooms/${roomId}/departments`, payload)
    return data
  },
  unassignFromDepartment: async (roomId: number, departmentId: string) => {
    await axiosInstance.delete(`/rooms/${roomId}/departments/${departmentId}`)
  },
}

// ============================================================================
// Timeslots
// ============================================================================
export const timeslotAPI = {
  list: async (skip = 0, limit = 100) => {
    const { data } = await axiosInstance.get('/timeslots', { params: { skip, limit } })
    const mapped = (data || []).map((t: any) => ({
      id: t.timeslot_id,
      day_of_week: t.day_of_week,
      start_time: t.start_time,
      end_time: t.end_time,
      duration_hours: t.duration_hours,
      is_blocked: t.is_blocked,
      created_at: t.created_at,
      updated_at: t.updated_at,
    }))
    return mapped
  },
  get: async (id: number) => {
    const { data } = await axiosInstance.get(`/timeslots/${id}`)
    return {
      id: data.timeslot_id,
      day_of_week: data.day_of_week,
      start_time: data.start_time,
      end_time: data.end_time,
      duration_hours: data.duration_hours,
      is_blocked: data.is_blocked,
      created_at: data.created_at,
      updated_at: data.updated_at,
    }
  },
  create: async (payload: Partial<Timeslot>) => {
    const toMinutes = (hhmm?: string) => {
      if (!hhmm || typeof hhmm !== 'string') return null
      const [h, m] = hhmm.split(':').map((v) => parseInt(v, 10))
      if (Number.isNaN(h) || Number.isNaN(m)) return null
      return h * 60 + m
    }
    const startMin = toMinutes(payload.start_time as any)
    const endMin = toMinutes(payload.end_time as any)
    const duration = startMin !== null && endMin !== null ? Math.max(0, (endMin - startMin) / 60) : (payload as any).duration_hours

    const backendPayload: any = {
      day_of_week: payload.day_of_week,
      start_time: payload.start_time,
      end_time: payload.end_time,
      duration_hours: duration,
      is_blocked: payload.is_blocked ?? false,
      notes: (payload as any).notes,
    }
    const { data } = await axiosInstance.post('/timeslots', backendPayload)
    return {
      id: data.timeslot_id,
      day_of_week: data.day_of_week,
      start_time: data.start_time,
      end_time: data.end_time,
      duration_hours: data.duration_hours,
      is_blocked: data.is_blocked,
      created_at: data.created_at,
      updated_at: data.updated_at,
    }
  },
  update: async (id: number, payload: Partial<Timeslot>) => {
    const toMinutes = (hhmm?: string) => {
      if (!hhmm || typeof hhmm !== 'string') return null
      const [h, m] = hhmm.split(':').map((v) => parseInt(v, 10))
      if (Number.isNaN(h) || Number.isNaN(m)) return null
      return h * 60 + m
    }
    const startMin = toMinutes(payload.start_time as any)
    const endMin = toMinutes(payload.end_time as any)
    const duration =
      startMin !== null && endMin !== null
        ? Math.max(0, (endMin - startMin) / 60)
        : (payload as any).duration_hours

    const backendPayload: any = {
      day_of_week: payload.day_of_week,
      start_time: payload.start_time,
      end_time: payload.end_time,
      duration_hours: duration,
      is_blocked: payload.is_blocked,
      notes: (payload as any).notes,
    }
    const { data } = await axiosInstance.put(`/timeslots/${id}`, backendPayload)
    return {
      id: data.timeslot_id,
      day_of_week: data.day_of_week,
      start_time: data.start_time,
      end_time: data.end_time,
      duration_hours: data.duration_hours,
      is_blocked: data.is_blocked,
      created_at: data.created_at,
      updated_at: data.updated_at,
    }
  },
  delete: async (id: number) => {
    await axiosInstance.delete(`/timeslots/${id}`)
  },
}

// ============================================================================
// Courses
// ============================================================================
export const courseAPI = {
  list: async (skip = 0, limit = 100) => {
    const { data } = await axiosInstance.get('/courses', { params: { skip, limit } })
    const mapped = (data || []).map((c: any) => ({
      id: c.course_id,
      course_code: c.course_code,
      course_name: c.course_name,
      year_level: c.year_level,
      is_lab: c.is_lab,
      lecture_hours: c.lecture_hours,
      lab_hours: c.lab_hours,
      expected_student_count: 0,
      created_at: c.created_at,
      updated_at: c.updated_at,
      ...(c.units !== undefined ? { units: c.units } : {}),
      ...(c.pay_units !== undefined ? { pay_units: c.pay_units } : {}),
      ...(c.description ? { description: c.description } : {}),
    }))
    return mapped
  },
  get: async (id: number) => {
    const { data } = await axiosInstance.get(`/courses/${id}`)
    return {
      id: data.course_id,
      course_code: data.course_code,
      course_name: data.course_name,
      year_level: data.year_level,
      is_lab: data.is_lab,
      lecture_hours: data.lecture_hours,
      lab_hours: data.lab_hours,
      expected_student_count: 0,
      created_at: data.created_at,
      updated_at: data.updated_at,
      ...(data.units !== undefined ? { units: data.units } : {}),
      ...(data.pay_units !== undefined ? { pay_units: data.pay_units } : {}),
      ...(data.description ? { description: data.description } : {}),
    }
  },
  create: async (payload: Partial<Course>) => {
    const backendPayload: any = {
      course_code: payload.course_code,
      course_name: payload.course_name,
      year_level: payload.year_level,
      is_lab: payload.is_lab,
      units: (payload as any).units ?? 3,
      pay_units: (payload as any).pay_units,
      lecture_hours: payload.lecture_hours,
      lab_hours: payload.lab_hours ?? 0,
      description: (payload as any).description,
      // Optional: allow create+assign in one call.
      department_id: (payload as any).department_id,
      is_primary: (payload as any).is_primary,
    }
    const { data } = await axiosInstance.post('/courses', backendPayload)
    return {
      id: data.course_id,
      course_code: data.course_code,
      course_name: data.course_name,
      year_level: data.year_level,
      is_lab: data.is_lab,
      lecture_hours: data.lecture_hours,
      lab_hours: data.lab_hours,
      expected_student_count: 0,
      created_at: data.created_at,
      updated_at: data.updated_at,
      ...(data.units !== undefined ? { units: data.units } : {}),
      ...(data.pay_units !== undefined ? { pay_units: data.pay_units } : {}),
      ...(data.description ? { description: data.description } : {}),
    }
  },
  update: async (id: number, payload: Partial<Course>) => {
    const backendPayload: any = {
      course_code: payload.course_code,
      course_name: payload.course_name,
      year_level: payload.year_level,
      is_lab: payload.is_lab,
      units: (payload as any).units,
      pay_units: (payload as any).pay_units,
      lecture_hours: payload.lecture_hours,
      lab_hours: payload.lab_hours,
      description: (payload as any).description,
    }
    const { data } = await axiosInstance.put(`/courses/${id}`, backendPayload)
    return {
      id: data.course_id,
      course_code: data.course_code,
      course_name: data.course_name,
      year_level: data.year_level,
      is_lab: data.is_lab,
      lecture_hours: data.lecture_hours,
      lab_hours: data.lab_hours,
      expected_student_count: 0,
      created_at: data.created_at,
      updated_at: data.updated_at,
      ...(data.units !== undefined ? { units: data.units } : {}),
      ...(data.pay_units !== undefined ? { pay_units: data.pay_units } : {}),
      ...(data.description ? { description: data.description } : {}),
    }
  },
  cloneForDepartment: async (courseId: number, department_id: string) => {
    const { data } = await axiosInstance.post(`/courses/${courseId}/clone-for-department`, {
      department_id,
      clone_policies: true,
      move_offerings: true,
    })
    return {
      id: data.course_id,
      course_code: data.course_code,
      course_name: data.course_name,
      year_level: data.year_level,
      is_lab: data.is_lab,
      lecture_hours: data.lecture_hours,
      lab_hours: data.lab_hours,
      expected_student_count: 0,
      created_at: data.created_at,
      updated_at: data.updated_at,
      ...(data.units !== undefined ? { units: data.units } : {}),
      ...(data.pay_units !== undefined ? { pay_units: data.pay_units } : {}),
      ...(data.description ? { description: data.description } : {}),
    }
  },
  delete: async (id: number) => {
    await axiosInstance.delete(`/courses/${id}`)
  },
  getDepartments: async (courseId: number) => {
    const { data } = await axiosInstance.get(`/courses/${courseId}/departments`)
    return data
  },
  assignToDepartment: async (courseId: number, department_id: string, is_primary = true) => {
    const { data } = await axiosInstance.post(`/courses/${courseId}/departments`, {
      course_id: courseId,
      department_id,
      is_primary,
    })
    return data
  },
  unassignFromDepartment: async (courseId: number, department_id: string) => {
    await axiosInstance.delete(`/courses/${courseId}/departments/${department_id}`)
  },
  getTimeslotRequirements: async (courseId: number) => {
    const { data } = await axiosInstance.get(`/courses/${courseId}/timeslots`)
    return (data || []).map((r: any) => ({
      id: r.course_timeslot_id,
      course_id: r.course_id,
      timeslot_id: r.timeslot_id,
      meeting_type: r.meeting_type,
      is_required: r.is_required,
      created_at: r.created_at,
    }))
  },
  addTimeslotRequirement: async (courseId: number, payload: any) => {
    const { data } = await axiosInstance.post(`/courses/${courseId}/timeslots`, payload)
    return {
      id: data.course_timeslot_id,
      course_id: data.course_id,
      timeslot_id: data.timeslot_id,
      meeting_type: data.meeting_type,
      is_required: data.is_required,
      created_at: data.created_at,
    }
  },
  bulkSyncTimeslotRequirements: async (
    courseId: number,
    items: Array<{
      course_timeslot_id: number
      timeslot_id?: number
      meeting_type?: string
      is_required?: boolean
      delete?: boolean
    }>
  ) => {
    const { data } = await axiosInstance.put(`/courses/${courseId}/timeslots/bulk`, { items })
    return (data || []).map((r: any) => ({
      id: r.course_timeslot_id,
      course_id: r.course_id,
      timeslot_id: r.timeslot_id,
      meeting_type: r.meeting_type,
      is_required: r.is_required,
      created_at: r.created_at,
    }))
  },
  updateTimeslotRequirement: async (courseId: number, timeslotId: number, meetingType: string, payload: any) => {
    const { data } = await axiosInstance.put(`/courses/${courseId}/timeslots/${timeslotId}/${meetingType}`, payload)
    return {
      id: data.course_timeslot_id,
      course_id: data.course_id,
      timeslot_id: data.timeslot_id,
      meeting_type: data.meeting_type,
      is_required: data.is_required,
      created_at: data.created_at,
    }
  },
  removeTimeslotRequirement: async (courseId: number, timeslotId: number, meetingType: string) => {
    await axiosInstance.delete(`/courses/${courseId}/timeslots/${timeslotId}/${meetingType}`)
  },
}

// ============================================================================
// Custodians
// ============================================================================
export const custodianAPI = {
  list: async (skip = 0, limit = 100) => {
    const { data } = await axiosInstance.get('/custodians', { params: { skip, limit } })
    return (data || []).map((c: any) => ({
      id: c.custodian_id,
      employee_id: c.employee_id,
      first_name: c.first_name,
      last_name: c.last_name,
      department_id: c.department_id,
      work_start_time: c.work_start_time,
      work_end_time: c.work_end_time,
      max_daily_hours: c.max_daily_hours,
      notes: c.notes,
      created_at: c.created_at,
      updated_at: c.updated_at,
    })) as Custodian[]
  },
  get: async (id: number) => {
    const { data } = await axiosInstance.get(`/custodians/${id}`)
    return {
      id: data.custodian_id,
      employee_id: data.employee_id,
      first_name: data.first_name,
      last_name: data.last_name,
      department_id: data.department_id,
      work_start_time: data.work_start_time,
      work_end_time: data.work_end_time,
      max_daily_hours: data.max_daily_hours,
      notes: data.notes,
      created_at: data.created_at,
      updated_at: data.updated_at,
    } as Custodian
  },
  create: async (payload: Partial<Custodian>) => {
    const backendPayload: any = {
      employee_id: payload.employee_id,
      first_name: payload.first_name,
      last_name: payload.last_name,
      department_id: payload.department_id || null,
      work_start_time: payload.work_start_time,
      work_end_time: payload.work_end_time,
      max_daily_hours: payload.max_daily_hours,
      notes: payload.notes,
    }
    const { data } = await axiosInstance.post('/custodians', backendPayload)
    return {
      id: data.custodian_id,
      employee_id: data.employee_id,
      first_name: data.first_name,
      last_name: data.last_name,
      department_id: data.department_id,
      work_start_time: data.work_start_time,
      work_end_time: data.work_end_time,
      max_daily_hours: data.max_daily_hours,
      notes: data.notes,
      created_at: data.created_at,
      updated_at: data.updated_at,
    } as Custodian
  },
  update: async (id: number, payload: Partial<Custodian>) => {
    const backendPayload: any = {
      employee_id: payload.employee_id,
      first_name: payload.first_name,
      last_name: payload.last_name,
      department_id: payload.department_id || null,
      work_start_time: payload.work_start_time,
      work_end_time: payload.work_end_time,
      max_daily_hours: payload.max_daily_hours,
      notes: payload.notes,
    }
    const { data } = await axiosInstance.put(`/custodians/${id}`, backendPayload)
    return {
      id: data.custodian_id,
      employee_id: data.employee_id,
      first_name: data.first_name,
      last_name: data.last_name,
      department_id: data.department_id,
      work_start_time: data.work_start_time,
      work_end_time: data.work_end_time,
      max_daily_hours: data.max_daily_hours,
      notes: data.notes,
      created_at: data.created_at,
      updated_at: data.updated_at,
    } as Custodian
  },
  delete: async (id: number) => {
    await axiosInstance.delete(`/custodians/${id}`)
  },
}

// ============================================================================
// Course Offerings
// ============================================================================
export const offeringAPI = {
  list: async (skip = 0, limit = 100, filters?: any) => {
    const nextFilters = { ...(filters || {}) }
    if (Array.isArray(nextFilters.department_ids) && nextFilters.department_ids.length > 0) {
      nextFilters.department_ids_csv = nextFilters.department_ids.join(',')
      delete nextFilters.department_ids
    }
    const { data } = await axiosInstance.get('/offerings', {
      params: { skip, limit, ...nextFilters }
    })
    return data
  },
  get: async (id: number) => {
    const { data } = await axiosInstance.get(`/offerings/${id}`)
    return data
  },
  create: async (payload: Partial<CourseOffering>, options?: { auto_split?: boolean }) => {
    const { data } = await axiosInstance.post('/offerings', payload, {
      params: options?.auto_split ? { auto_split: true } : undefined,
    })
    return data
  },
  update: async (id: number, payload: Partial<CourseOffering>) => {
    const { data } = await axiosInstance.put(`/offerings/${id}`, payload)
    return data
  },
  delete: async (id: number, options?: { force?: boolean }) => {
    await axiosInstance.delete(`/offerings/${id}`, {
      params: options?.force ? { force: true } : undefined,
    })
  },
}

// ============================================================================
// Violation Rules
// ============================================================================
export const violationAPI = {
  list: async (skip = 0, limit = 100) => {
    const { data } = await axiosInstance.get('/violations', { params: { skip, limit } })
    return (data || []).map((r: any) => ({
      id: r.rule_id,
      rule_code: r.rule_code,
      rule_name: r.rule_name,
      constraint_type: r.constraint_type,
      description: r.description || '',
      enabled: r.enabled ?? true,
      penalty_points: r.penalty_points,
      created_at: r.created_at,
      updated_at: r.updated_at,
    }))
  },
  get: async (id: number) => {
    const { data } = await axiosInstance.get(`/violations/${id}`)
    return {
      id: data.rule_id,
      rule_code: data.rule_code,
      rule_name: data.rule_name,
      constraint_type: data.constraint_type,
      description: data.description || '',
      enabled: data.enabled ?? true,
      penalty_points: data.penalty_points,
      created_at: data.created_at,
      updated_at: data.updated_at,
    }
  },
  create: async (payload: Partial<ViolationRule>) => {
    const backendPayload: any = {
      rule_code: payload.rule_code,
      rule_name: payload.rule_name,
      constraint_type: payload.constraint_type,
      enabled: payload.enabled,
      penalty_points: payload.penalty_points,
      description: payload.description,
    }
    const { data } = await axiosInstance.post('/violations', backendPayload)
    return {
      id: data.rule_id,
      rule_code: data.rule_code,
      rule_name: data.rule_name,
      constraint_type: data.constraint_type,
      description: data.description || '',
      enabled: data.enabled ?? true,
      penalty_points: data.penalty_points,
      created_at: data.created_at,
      updated_at: data.updated_at,
    }
  },
  update: async (id: number, payload: Partial<ViolationRule>) => {
    const backendPayload: any = {
      rule_name: payload.rule_name,
      constraint_type: payload.constraint_type,
      enabled: payload.enabled,
      penalty_points: payload.penalty_points,
      description: payload.description,
    }
    const { data } = await axiosInstance.put(`/violations/${id}`, backendPayload)
    return {
      id: data.rule_id,
      rule_code: data.rule_code,
      rule_name: data.rule_name,
      constraint_type: data.constraint_type,
      description: data.description || '',
      enabled: data.enabled ?? true,
      penalty_points: data.penalty_points,
      created_at: data.created_at,
      updated_at: data.updated_at,
    }
  },
  delete: async (id: number) => {
    await axiosInstance.delete(`/violations/${id}`)
  },
}

// ============================================================================
// Scheduler (Solver)
// ============================================================================
const normalizeSolverRun = (data: any) => ({
  id: data.solver_run_id,
  academic_year: data.academic_year,
  semester: data.semester,
  department_id: data.department_id ?? null,
  department_ids: Array.isArray(data.department_ids)
    ? data.department_ids.map(String)
    : (data.department_id ? [String(data.department_id)] : null),
  solver_type: data.solver_type,
  status: data.status,
  solver_time_seconds: data.solver_time_seconds,
  total_violations: data.total_violations,
  total_penalty_points: data.total_penalty_points,
  error_message: data.error_message,
  error_category: data.error_category ?? null,
  error_title: data.error_title ?? null,
  simplified_error_message: data.simplified_error_message ?? null,
  suggested_causes: Array.isArray(data.suggested_causes) ? data.suggested_causes.map(String) : [],
  triggered_by_user_id: data.triggered_by_user_id ?? null,
  triggered_by_display_name: data.triggered_by_display_name ?? null,
  created_at: data.created_at,
  updated_at: data.updated_at,
})

export const schedulerAPI = {
  triggerRun: async (
    academic_year: number,
    semester: number,
    solver_type: 'asp' | 'lp' = 'lp',
    time_limit_seconds?: number,
    scope?: { department_id?: string; department_ids?: string[] },
    options?: { force?: boolean },
  ) => {
    // Backend expects query params (not JSON body)
    const { data } = await axiosInstance.post('/scheduler/runs', null, {
      params: {
        academic_year,
        semester,
        solver_type,
        ...(scope?.department_id ? { department_id: scope.department_id } : {}),
        ...(scope?.department_ids && scope.department_ids.length > 0 ? { department_ids: scope.department_ids } : {}),
        ...(solver_type === 'asp'
          ? {
            // Enable run-to-run diversity for ASP by default.
            // 'time' is parsed by the backend into an integer seed.
            asp_random_seed: 'time',
            // Small randomization frequency to keep overhead modest.
            asp_rand_freq: 0.1,
          }
          : {}),
        ...(solver_type === 'lp'
          ? {
            // Enable run-to-run diversity for LP by default.
            // Uses a tiny objective tie-break term so the primary objective stays dominant.
            lp_random_seed: 'time',
            lp_tiebreak_eps: 0.000001,
          }
          : {}),
        ...(time_limit_seconds != null ? { time_limit_seconds } : {}),
        ...(options?.force ? { force: true } : {}),
      },
    })
    return normalizeSolverRun(data)
  },
  listRuns: async (skip = 0, limit = 100) => {
    const { data } = await axiosInstance.get('/scheduler/runs', { params: { skip, limit } })
    return (data || []).map((run: any) => normalizeSolverRun(run))
  },
  getRun: async (run_id: number) => {
    const { data } = await axiosInstance.get(`/scheduler/runs/${run_id}`)
    return normalizeSolverRun(data)
  },
  deleteRun: async (run_id: number) => {
    await axiosInstance.delete(`/scheduler/runs/${run_id}`)
  },
  cancelRun: async (run_id: number) => {
    const { data } = await axiosInstance.post(`/scheduler/runs/${run_id}/cancel`)
    return normalizeSolverRun(data)
  },
  getSchedules: async (run_id: number) => {
    const { data } = await axiosInstance.get(`/scheduler/runs/${run_id}/schedules`)
    return data
  },
  getStatistics: async (run_id: number) => {
    const { data } = await axiosInstance.get(`/scheduler/runs/${run_id}/statistics`)
    return data
  },
  getViolations: async (run_id: number) => {
    const { data } = await axiosInstance.get(`/scheduler/runs/${run_id}/violations`)
    return data
  },
}

// ============================================================================
// Schedules (View)
// ============================================================================
export const scheduleAPI = {
  listAll: async (skip = 0, limit = 100) => {
    const { data } = await axiosInstance.get('/schedules', { params: { skip, limit } })
    return data
  },
  deleteGenerated: async (params?: { solver_run_id?: number; academic_year?: number; semester?: number }) => {
    const { data } = await axiosInstance.delete('/schedules/generated', { params: params || {} })
    return data
  },
  exportExcel: async (params?: { solver_run_id?: number; academic_year?: number; semester?: number; schedule_source?: string }) => {
    const resp = await axiosInstance.get('/schedules/export/excel', {
      params: params || {},
      responseType: 'blob',
    })
    const cd = (resp.headers as any)?.['content-disposition'] || ''
    const match = /filename\s*=\s*"?([^";]+)"?/i.exec(String(cd))
    const filename = match?.[1] || 'schedules.xlsx'
    return { blob: resp.data as Blob, filename }
  },
  exportInstructorExcel: async (
    professor_id: number,
    params?: { solver_run_id?: number; academic_year?: number; semester?: number; schedule_source?: string }
  ) => {
    const resp = await axiosInstance.get(`/schedules/export/instructor/${professor_id}/excel`, {
      params: params || {},
      responseType: 'blob',
    })
    const cd = (resp.headers as any)?.['content-disposition'] || ''
    const match = /filename\s*=\s*"?([^";]+)"?/i.exec(String(cd))
    const filename = match?.[1] || `instructor_schedule_prof-${professor_id}.xlsx`
    return { blob: resp.data as Blob, filename }
  },
  getByProfessor: async (professor_id: number) => {
    const { data } = await axiosInstance.get(`/schedules/by-professor/${professor_id}`)
    return data
  },
  getByRoom: async (room_id: number) => {
    const { data } = await axiosInstance.get(`/schedules/by-room/${room_id}`)
    return data
  },
  getByCourse: async (course_id: number) => {
    const { data } = await axiosInstance.get(`/schedules/by-course/${course_id}`)
    return data
  },
  getByOffering: async (offering_id: number) => {
    const { data } = await axiosInstance.get(`/schedules/by-offering/${offering_id}`)
    return data
  },
  getByDepartment: async (department_id: string) => {
    const { data } = await axiosInstance.get(`/schedules/by-department/${department_id}`)
    return data
  },
  getViolations: async (skip = 0, limit = 100) => {
    const { data } = await axiosInstance.get('/schedules/violations', { params: { skip, limit } })
    return data
  },
  getDetailedReport: async (academic_year: number, semester: number) => {
    const { data } = await axiosInstance.get('/schedules/report/detailed', {
      params: { academic_year, semester }
    })
    return data
  },
}

// ============================================================================
// Manual Upload
// ============================================================================
export const uploadAPI = {
  upload: async (
    file: File,
    meta?: { academic_year?: number; semester?: number; uploaded_by?: string }
  ) => {
    const formData = new FormData()
    formData.append('file', file)
    if (meta) {
      if (meta.academic_year !== undefined) formData.append('academic_year', String(meta.academic_year))
      if (meta.semester !== undefined) formData.append('semester', String(meta.semester))
      if (meta.uploaded_by) formData.append('uploaded_by', meta.uploaded_by)
    }
    const { data } = await axiosInstance.post('/manual-upload/upload', formData, {
      headers: { 'Content-Type': 'multipart/form-data' }
    })
    return data
  },
  listUploads: async (skip = 0, limit = 100) => {
    const { data } = await axiosInstance.get('/manual-upload/uploads', { params: { skip, limit } })
    return data
  },
  getUploadDetails: async (upload_id: number) => {
    const { data } = await axiosInstance.get(`/manual-upload/uploads/${upload_id}`)
    return data
  },
  getUploadCompleteness: async (upload_id: number) => {
    const { data } = await axiosInstance.get(`/manual-upload/uploads/${upload_id}/completeness`)
    return data
  },
  getUploadSchedules: async (upload_id: number) => {
    const { data } = await axiosInstance.get(`/manual-upload/uploads/${upload_id}/schedules`)
    return data
  },
  getUploadViolations: async (upload_id: number) => {
    const { data } = await axiosInstance.get(`/manual-upload/uploads/${upload_id}/violations`)
    return data
  },
  downloadUploadCsv: async (upload_id: number) => {
    const { data, headers } = await axiosInstance.get(`/manual-upload/uploads/${upload_id}/download.csv`, {
      responseType: 'blob',
    })
    return { data, headers }
  },
  deleteUpload: async (upload_id: number) => {
    await axiosInstance.delete(`/manual-upload/uploads/${upload_id}`)
  },
  deleteUploads: async (upload_ids: number[]) => {
    for (const upload_id of upload_ids) {
      await axiosInstance.delete(`/manual-upload/uploads/${upload_id}`)
    }
  },
}

// ============================================================================
// Course Rooms (room assignments for scheduling)
// ============================================================================
export interface CourseRoomAssignment {
  course_room_id: number
  course_id: number
  room_id: number
  meeting_type: 'lecture' | 'lab' | 'any'
  is_preferred: boolean
  priority: number
  notes?: string
  created_at: string
  updated_at: string
  course_code?: string
  course_name?: string
  room_code?: string
  room_name?: string
  room_is_lab?: boolean
  room_capacity?: number
}

export interface CourseWithRoomCount {
  course_id: number
  course_code: string
  course_name: string
  year_level: number
  is_lab: boolean
  lecture_hours: number
  lab_hours: number
  assigned_room_count: number
  uses_all_rooms: boolean
}

const withCourseRoomPathFallback = async <T>(
  primaryPath: string,
  call: (path: string) => Promise<T>
): Promise<T> => {
  try {
    return await call(primaryPath)
  } catch (err: any) {
    if (err?.response?.status !== 404) throw err

    const fallbackPath = primaryPath
      .replace('/course-rooms', '/course_rooms')
      .replace('/courses-with-rooms', '/courses_with_rooms')

    if (fallbackPath === primaryPath) throw err
    return await call(fallbackPath)
  }
}

export const courseRoomAPI = {
  list: async (params?: { course_id?: number; room_id?: number; meeting_type?: string }) => {
    const { data } = await withCourseRoomPathFallback('/course-rooms/', (path) =>
      axiosInstance.get<CourseRoomAssignment[]>(path, { params })
    )
    return data
  },

  getCoursesWithRoomAssignments: async () => {
    const { data } = await withCourseRoomPathFallback('/course-rooms/courses-with-rooms', (path) =>
      axiosInstance.get<CourseWithRoomCount[]>(path)
    )
    return data
  },

  get: async (id: number) => {
    const { data } = await withCourseRoomPathFallback(`/course-rooms/${id}`, (path) =>
      axiosInstance.get<CourseRoomAssignment>(path)
    )
    return data
  },

  create: async (payload: {
    course_id: number
    room_id: number
    meeting_type?: 'lecture' | 'lab' | 'any'
    is_preferred?: boolean
    priority?: number
    notes?: string
  }) => {
    const { data } = await withCourseRoomPathFallback('/course-rooms/', (path) =>
      axiosInstance.post<CourseRoomAssignment>(path, payload)
    )
    return data
  },

  update: async (id: number, payload: {
    meeting_type?: 'lecture' | 'lab' | 'any'
    is_preferred?: boolean
    priority?: number
    notes?: string
  }) => {
    const { data } = await withCourseRoomPathFallback(`/course-rooms/${id}`, (path) =>
      axiosInstance.put<CourseRoomAssignment>(path, payload)
    )
    return data
  },

  delete: async (id: number) => {
    await withCourseRoomPathFallback(`/course-rooms/${id}`, (path) => axiosInstance.delete(path))
  },

  bulkAssign: async (payload: {
    course_id: number
    meeting_type: 'lecture' | 'lab' | 'any'
    room_ids: number[]
    is_preferred?: boolean
  }) => {
    const { data } = await withCourseRoomPathFallback('/course-rooms/bulk-assign', (path) =>
      axiosInstance.post<CourseRoomAssignment[]>(path, payload)
    )
    return data
  },

  clearCourseRooms: async (course_id: number, meeting_type?: string) => {
    await withCourseRoomPathFallback(`/course-rooms/course/${course_id}`, (path) =>
      axiosInstance.delete(path, { params: { meeting_type } })
    )
  },
}
