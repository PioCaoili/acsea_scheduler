// ============================================================================
// Entity Types
// ============================================================================

export interface DepartmentGroup {
  id: string
  group_code: string
  group_name: string
  description?: string
  created_at: string
  updated_at: string
}

export interface Department {
  id: string
  department_code: string
  department_name: string
  department_group_id?: string | null
  head_professor_id?: number
  created_at: string
  updated_at: string
}

export interface Professor {
  id: number
  employee_id?: string
  professor_name: string
  department_id: string
  department_ids?: string[]
  min_teaching_units: number
  max_teaching_units: number
  created_at: string
  updated_at: string
}

export interface ProfessorTimeslot {
  id: number
  professor_id: number
  timeslot_id: number
  constraint_type: 'fixed' | 'preferred' | 'forbidden'
  created_at: string
}

export interface Custodian {
  id: number
  employee_id: string
  first_name: string
  last_name: string
  department_id?: string | null
  work_start_time: string
  work_end_time: string
  max_daily_hours: number
  notes?: string | null
  created_at: string
  updated_at: string
}

export interface Room {
  id: number
  room_code: string
  room_name?: string
  capacity: number
  is_lab: boolean
  custodian_id?: number
  created_at: string
  updated_at: string
}

export interface RoomDepartment {
  id: number
  room_id: number
  department_id: string
  is_primary: boolean
  created_at: string
}

export interface Timeslot {
  id: number
  day_of_week: 'Monday' | 'Tuesday' | 'Wednesday' | 'Thursday' | 'Friday' | 'Saturday' | 'Sunday'
  start_time: string
  end_time: string
  duration_hours: number
  is_blocked: boolean
  created_at: string
  updated_at: string
}

export interface Course {
  id: number
  course_code: string
  course_name: string
  year_level: number
  units?: number
  pay_units?: number
  is_lab: boolean
  lecture_hours: number
  lab_hours: number
  expected_student_count: number
  created_at: string
  updated_at: string
}

export interface CourseDepartment {
  id: number
  course_id: number
  department_id: string
  created_at: string
}

export interface CourseOffering {
  // NOTE: Some backend responses use `offering_id` instead of `id`.
  // Keep both optional to support mixed shapes until endpoints.ts normalizes.
  id?: number
  offering_id?: number
  course_id: number
  professor_id?: number | null
  eligible_professor_ids?: number[] | null
  is_professor_locked?: boolean
  department_id?: string
  academic_year: number
  semester: number
  section_id: string
  expected_student_count?: number | null
  curriculum_note?: string | null
  locked_lecture_room_id?: number | null
  locked_lecture_timeslot_id?: number | null
  locked_lab_room_id?: number | null
  locked_lab_timeslot_id?: number | null
  created_at: string
  updated_at: string
}

export interface CourseTimeslot {
  id: number
  course_id: number
  timeslot_id: number
  meeting_type: 'lecture' | 'lab'
  is_required: boolean
  created_at: string
}

export interface ViolationRule {
  id: number
  rule_code: string
  rule_name: string
  constraint_type: 'hard' | 'soft'
  description: string
  enabled: boolean
  penalty_points: number
  created_at: string
  updated_at: string
}

export interface SolverRun {
  id: number
  academic_year: number
  semester: number
  department_id?: string | null
  department_ids?: string[] | null
  solver_type?: 'asp' | 'lp'
  status: 'pending' | 'running' | 'completed' | 'failed'
  solver_time_seconds?: number
  total_violations?: number
  total_penalty_points?: number
  error_message?: string
  error_category?: string | null
  error_title?: string | null
  simplified_error_message?: string | null
  suggested_causes?: string[]
  triggered_by_user_id?: number | null
  triggered_by_display_name?: string | null
  created_at: string
  updated_at: string
}

export type UserRole = 'admin' | 'chair'

export interface AuthUser {
  user_id: number
  username: string
  display_name: string
  role: UserRole
  department_group?: string | null
  is_active: boolean
  created_at: string
  updated_at: string
}

export interface AuthLoginResponse {
  access_token: string
  token_type: 'bearer'
  user: AuthUser
}

export interface ManagedUserCreate {
  username: string
  display_name: string
  role: UserRole
  department_group?: string | null
  is_active: boolean
  password: string
}

export interface ManagedUserUpdate {
  display_name?: string
  role?: UserRole
  department_group?: string | null
  is_active?: boolean
  password?: string
}

export interface GeneratedSchedule {
  id: number
  course_offering_id: number
  room_id: number
  timeslot_id: number
  solver_run_id?: number
  manual_upload_id?: number
  schedule_source: 'automated' | 'manual'
  soft_violation_count: number
  created_at: string
  updated_at: string
}

export interface ScheduleViolation {
  id: number
  schedule_id: number
  violation_rule_id: number
  violation_description: string
  created_at: string
}

// ============================================================================
// Request/Response Types
// ============================================================================

export interface CreateDepartmentRequest {
  department_code: string
  department_name: string
  head_professor_id?: number
}

export interface CreateProfessorRequest {
  professor_name: string
  department_id: string
  min_teaching_units: number
  max_teaching_units: number
}

export interface CreateRoomRequest {
  room_code: string
  capacity: number
  is_lab: boolean
  custodian_id?: number
}

export interface CreateTimeslotRequest {
  day_of_week: string
  start_time: string
  end_time: string
  duration_hours: number
  is_blocked: boolean
}

export interface CreateCourseRequest {
  course_code: string
  course_name: string
  year_level: number
  is_lab: boolean
  lecture_hours: number
  lab_hours: number
  expected_student_count: number
}

export interface CreateCurriculumRequest {
  curriculum_name: string
  department_id: string
  version_year: number
  active_from: string
  active_until?: string
}

export interface CreateCourseOfferingRequest {
  course_id: number
  professor_id?: number | null
  eligible_professor_ids?: number[] | null
  academic_year: number
  semester: number
  section_id: string
  expected_student_count?: number | null
}

export interface CreateViolationRuleRequest {
  rule_name: string
  constraint_type: 'hard' | 'soft'
  description: string
  penalty_points: number
}

// ============================================================================
// API Response Types
// ============================================================================

export interface ApiResponse<T> {
  data: T
  message?: string
  timestamp: string
}

export interface ListResponse<T> {
  items: T[]
  total: number
  skip: number
  limit: number
}

export interface ErrorResponse {
  detail: string | Array<{
    loc: string[]
    msg: string
    type: string
  }>
}

export interface SolverStatistics {
  total_schedules: number
  total_violations: number
  total_penalty_points: number
  max_penalty_points?: number
  solver_time_seconds?: number
  hard_violations: number
  soft_violations: number
  hard_penalty_points: number
  soft_penalty_points: number
  compliance_percentage: number
}

export interface ScheduleReport {
  academic_year: number
  semester: number
  total_offerings: number
  total_schedules: number
  total_violations: number
  violations_by_type: Record<string, number>
  violations_by_rule: Record<string, number>
  average_soft_violations_per_schedule: number
}

// ============================================================================
// UI Helper Types
// ============================================================================

export interface TablePaginationState {
  pageIndex: number
  pageSize: number
}

export interface SortingState {
  id: string
  desc: boolean
}

export interface ColumnFiltersState {
  id: string
  value: any
}

export interface ModalState {
  isOpen: boolean
  type: 'create' | 'edit' | 'view' | 'delete'
  data?: any
}
