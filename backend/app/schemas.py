"""
Pydantic models for request/response validation
"""
from pydantic import BaseModel, Field
from datetime import datetime, date, time
from typing import List, Optional
from enum import Enum

# ============================================================================
# ENUMS
# ============================================================================
class DayOfWeek(str, Enum):
    MONDAY = "Monday"
    TUESDAY = "Tuesday"
    WEDNESDAY = "Wednesday"
    THURSDAY = "Thursday"
    FRIDAY = "Friday"
    SATURDAY = "Saturday"
    SUNDAY = "Sunday"

class ConstraintType(str, Enum):
    FIXED = "fixed"
    PREFERRED = "preferred"
    FORBIDDEN = "forbidden"

class MeetingType(str, Enum):
    LECTURE = "lecture"
    LAB = "lab"

class MeetingTypeWithAny(str, Enum):
    LECTURE = "lecture"
    LAB = "lab"
    ANY = "any"

class ViolationType(str, Enum):
    HARD = "hard"
    SOFT = "soft"

class ScheduleSource(str, Enum):
    AUTOMATED = "automated"
    MANUAL = "manual"

class SolverStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"

class ValidationStatus(str, Enum):
    PENDING = "pending"
    VALIDATED = "validated"
    INVALID = "invalid"


class UserRole(str, Enum):
    ADMIN = "admin"
    CHAIR = "chair"


class UserBase(BaseModel):
    username: str
    display_name: str
    role: UserRole = UserRole.CHAIR
    department_group: Optional[str] = None
    is_active: bool = True


class UserCreate(UserBase):
    password: str


class UserUpdate(BaseModel):
    display_name: Optional[str] = None
    role: Optional[UserRole] = None
    department_group: Optional[str] = None
    is_active: Optional[bool] = None
    password: Optional[str] = None


class UserResponse(UserBase):
    user_id: int
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class AuthLoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserResponse


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


class MessageResponse(BaseModel):
    message: str


# ============================================================================
# UNMATCHED SOLVER ENTRY
# ============================================================================
class UnmatchedSolverEntryBase(BaseModel):
    raw_entry: dict
    mapped_course_code: Optional[str] = None
    mapped_room_code: Optional[str] = None
    offering_found: bool = False
    room_found: bool = False

class UnmatchedSolverEntryResponse(UnmatchedSolverEntryBase):
    entry_id: int
    solver_run_id: int
    created_at: datetime

    class Config:
        from_attributes = True

# ============================================================================
# DEPARTMENT GROUPS
# ============================================================================
class DepartmentGroupBase(BaseModel):
    group_code: str
    group_name: str
    description: Optional[str] = None

class DepartmentGroupCreate(DepartmentGroupBase):
    pass

class DepartmentGroupUpdate(BaseModel):
    group_name: Optional[str] = None
    description: Optional[str] = None

class DepartmentGroupResponse(DepartmentGroupBase):
    group_id: str
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True

# ============================================================================
# DEPARTMENTS  (a.k.a. "Programs")
# ============================================================================
class DepartmentBase(BaseModel):
    department_code: str
    department_name: str
    department_group_id: Optional[str] = None
    description: Optional[str] = None

class DepartmentCreate(DepartmentBase):
    pass

class DepartmentUpdate(BaseModel):
    department_name: Optional[str] = None
    department_group_id: Optional[str] = None
    description: Optional[str] = None

class DepartmentResponse(DepartmentBase):
    department_id: str
    created_at: datetime
    updated_at: datetime
    
    class Config:
        from_attributes = True

# ============================================================================
# PROFESSORS
# ============================================================================
class ProfessorBase(BaseModel):
    employee_id: str
    first_name: str
    last_name: str
    department_id: str
    department_ids: Optional[List[str]] = None
    max_teaching_units: int = 15
    min_teaching_units: int = 8
    max_consecutive_classes: int = 3
    notes: Optional[str] = None

class ProfessorCreate(ProfessorBase):
    pass

class ProfessorUpdate(BaseModel):
    department_id: Optional[str] = None
    department_ids: Optional[List[str]] = None
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    max_teaching_units: Optional[int] = None
    min_teaching_units: Optional[int] = None
    max_consecutive_classes: Optional[int] = None
    notes: Optional[str] = None

class ProfessorResponse(ProfessorBase):
    professor_id: int
    created_at: datetime
    updated_at: datetime
    
    class Config:
        from_attributes = True

# ============================================================================
# TIMESLOTS
# ============================================================================
class TimeslotBase(BaseModel):
    day_of_week: DayOfWeek
    start_time: time
    end_time: time
    duration_hours: float
    is_blocked: bool = False
    notes: Optional[str] = None

class TimeslotCreate(TimeslotBase):
    pass

class TimeslotUpdate(BaseModel):
    day_of_week: Optional[DayOfWeek] = None
    start_time: Optional[time] = None
    end_time: Optional[time] = None
    duration_hours: Optional[float] = None
    is_blocked: Optional[bool] = None
    notes: Optional[str] = None

class TimeslotResponse(TimeslotBase):
    timeslot_id: int
    created_at: datetime
    updated_at: datetime
    
    class Config:
        from_attributes = True

# ============================================================================
# PROFESSOR_TIMESLOTS
# ============================================================================
class ProfessorTimeslotBase(BaseModel):
    timeslot_id: int
    constraint_type: ConstraintType
    notes: Optional[str] = None

class ProfessorTimeslotCreate(ProfessorTimeslotBase):
    pass

class ProfessorTimeslotUpdate(BaseModel):
    constraint_type: Optional[ConstraintType] = None
    notes: Optional[str] = None

class ProfessorTimeslotBulkItem(BaseModel):
    timeslot_id: int
    constraint_type: Optional[ConstraintType] = None  # None = delete

class ProfessorTimeslotBulkRequest(BaseModel):
    items: List[ProfessorTimeslotBulkItem]

class ProfessorTimeslotResponse(ProfessorTimeslotBase):
    professor_timeslot_id: int
    professor_id: int
    created_at: datetime
    
    class Config:
        from_attributes = True

# ============================================================================
# CUSTODIANS
# ============================================================================
class CustodianBase(BaseModel):
    employee_id: str
    first_name: str
    last_name: str
    department_id: Optional[str] = None
    work_start_time: time
    work_end_time: time
    max_daily_hours: float = 8.0
    notes: Optional[str] = None

class CustodianCreate(CustodianBase):
    pass

class CustodianUpdate(BaseModel):
    employee_id: Optional[str] = None
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    department_id: Optional[str] = None
    work_start_time: Optional[time] = None
    work_end_time: Optional[time] = None
    max_daily_hours: Optional[float] = None
    notes: Optional[str] = None

class CustodianResponse(CustodianBase):
    custodian_id: int
    created_at: datetime
    updated_at: datetime
    
    class Config:
        from_attributes = True

# ============================================================================
# ROOMS
# ============================================================================
class RoomBase(BaseModel):
    room_code: str
    room_name: str
    capacity: int
    is_lab: bool = False
    custodian_id: Optional[int] = None
    notes: Optional[str] = None

class RoomCreate(RoomBase):
    pass

class RoomUpdate(BaseModel):
    room_name: Optional[str] = None
    capacity: Optional[int] = None
    is_lab: Optional[bool] = None
    custodian_id: Optional[int] = None
    notes: Optional[str] = None

class RoomResponse(RoomBase):
    room_id: int
    created_at: datetime
    updated_at: datetime
    
    class Config:
        from_attributes = True

# ============================================================================
# ROOM_DEPARTMENT
# ============================================================================
class RoomDepartmentCreate(BaseModel):
    department_id: str
    is_primary: bool = False


class RoomDepartmentResponse(BaseModel):
    room_id: int
    department_id: str
    is_primary: bool = False
    room_department_id: int
    created_at: datetime
    
    class Config:
        from_attributes = True

# ============================================================================
# COURSES
# ============================================================================
class CourseBase(BaseModel):
    course_code: str
    course_name: str
    year_level: int
    is_lab: bool = False
    units: int
    pay_units: Optional[int] = None
    lecture_hours: int = Field(..., ge=0)
    lab_hours: int = Field(0, ge=0)
    description: Optional[str] = None

class CourseCreate(CourseBase):
    # Optional: if provided, backend will assign this new course to the department
    # and enforce course_code uniqueness within that department.
    department_id: Optional[str] = None
    is_primary: bool = True

class CourseUpdate(BaseModel):
    course_code: Optional[str] = None
    course_name: Optional[str] = None
    year_level: Optional[int] = None
    is_lab: Optional[bool] = None
    units: Optional[int] = None
    pay_units: Optional[int] = None
    lecture_hours: Optional[int] = Field(None, ge=0)
    lab_hours: Optional[int] = Field(None, ge=0)
    description: Optional[str] = None


class CourseCloneForDepartmentRequest(BaseModel):
    """Create a department-specific copy of a (possibly shared) course.

    This is used to prevent edits in one department from affecting other
    departments when a single course row is cross-listed.
    """

    department_id: str
    clone_policies: bool = True  # clones course_timeslots + course_rooms
    move_offerings: bool = True  # moves offerings for this dept to the cloned course

class CourseResponse(CourseBase):
    course_id: int
    created_at: datetime
    updated_at: datetime
    
    class Config:
        from_attributes = True

# ============================================================================
# COURSE_DEPARTMENTS
# ============================================================================
class CourseDepartmentBase(BaseModel):
    course_id: int
    department_id: str
    is_primary: bool = False

class CourseDepartmentCreate(CourseDepartmentBase):
    pass

class CourseDepartmentResponse(CourseDepartmentBase):
    course_department_id: int
    created_at: datetime
    
    class Config:
        from_attributes = True

# ============================================================================
# COURSE_OFFERINGS
# ============================================================================
class CourseOfferingBase(BaseModel):
    course_id: int
    professor_id: Optional[int] = None
    eligible_professor_ids: Optional[List[int]] = None
    is_professor_locked: bool = True
    locked_lecture_room_id: Optional[int] = None
    locked_lecture_timeslot_id: Optional[int] = None
    locked_lab_room_id: Optional[int] = None
    locked_lab_timeslot_id: Optional[int] = None
    lecture_pattern: Optional[str] = None
    lab_pattern: Optional[str] = None
    department_id: Optional[str] = None
    curriculum_note: Optional[str] = None
    academic_year: int
    semester: int
    section_id: str
    expected_student_count: Optional[int] = None
    notes: Optional[str] = None

class CourseOfferingCreate(CourseOfferingBase):
    pass

class CourseOfferingUpdate(BaseModel):
    course_id: Optional[int] = None
    professor_id: Optional[int] = None
    eligible_professor_ids: Optional[List[int]] = None
    is_professor_locked: Optional[bool] = None
    locked_lecture_room_id: Optional[int] = None
    locked_lecture_timeslot_id: Optional[int] = None
    locked_lab_room_id: Optional[int] = None
    locked_lab_timeslot_id: Optional[int] = None
    lecture_pattern: Optional[str] = None
    lab_pattern: Optional[str] = None
    department_id: Optional[str] = None
    curriculum_note: Optional[str] = None
    academic_year: Optional[int] = None
    semester: Optional[int] = None
    section_id: Optional[str] = None
    expected_student_count: Optional[int] = None
    notes: Optional[str] = None

class CourseOfferingResponse(CourseOfferingBase):
    offering_id: int
    created_at: datetime
    updated_at: datetime
    
    class Config:
        from_attributes = True

# ============================================================================
# COURSE_TIMESLOTS
# ============================================================================
class CourseTimeslotBase(BaseModel):
    timeslot_id: int
    meeting_type: MeetingType
    is_required: bool = False

class CourseTimeslotCreate(CourseTimeslotBase):
    """Payload for creating a course timeslot requirement.

    Note: course_id is provided via the URL path (/courses/{course_id}/timeslots).
    """
    pass

class CourseTimeslotUpdate(BaseModel):
    meeting_type: Optional[MeetingType] = None
    is_required: Optional[bool] = None

class CourseTimeslotBulkItem(BaseModel):
    course_timeslot_id: int
    timeslot_id: Optional[int] = None
    meeting_type: Optional[MeetingType] = None
    is_required: Optional[bool] = None
    delete: bool = False

class CourseTimeslotBulkRequest(BaseModel):
    items: List[CourseTimeslotBulkItem]

class CourseTimeslotResponse(CourseTimeslotBase):
    course_id: int
    course_timeslot_id: int
    created_at: datetime
    
    class Config:
        from_attributes = True

# ============================================================================
# VIOLATION_RULES
# ============================================================================
class ViolationRuleBase(BaseModel):
    rule_code: str
    rule_name: str
    constraint_type: ViolationType
    enabled: bool = True
    penalty_points: int = 0
    description: Optional[str] = None

class ViolationRuleCreate(ViolationRuleBase):
    pass

class ViolationRuleUpdate(BaseModel):
    rule_name: Optional[str] = None
    constraint_type: Optional[ViolationType] = None
    enabled: Optional[bool] = None
    penalty_points: Optional[int] = None
    description: Optional[str] = None

class ViolationRuleResponse(ViolationRuleBase):
    rule_id: int
    created_at: datetime
    updated_at: datetime
    
    class Config:
        from_attributes = True

# ============================================================================
# SOLVER_RUNS
# ============================================================================
class SolverRunBase(BaseModel):
    academic_year: int
    semester: int
    department_id: Optional[str] = None
    solver_type: str

class SolverRunCreate(SolverRunBase):
    pass

class SolverRunResponse(BaseModel):
    solver_run_id: int
    academic_year: int
    semester: int
    department_id: Optional[str] = None
    department_ids: Optional[List[str]] = None
    solver_type: str
    run_timestamp: datetime
    solver_time_seconds: Optional[float] = None
    total_violations: int
    total_penalty_points: int
    status: SolverStatus
    error_message: Optional[str] = None
    error_category: Optional[str] = None
    error_title: Optional[str] = None
    simplified_error_message: Optional[str] = None
    suggested_causes: List[str] = Field(default_factory=list)
    triggered_by_user_id: Optional[int] = None
    triggered_by_display_name: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    
    class Config:
        from_attributes = True

# ============================================================================
# MANUAL_SCHEDULE_UPLOADS
# ============================================================================
class SkippedConstraintInfo(BaseModel):
    rule_code: str
    label: str
    applies_when: str
    reason: str


class ManualUploadResponse(BaseModel):
    upload_id: int
    filename: str
    uploaded_by: Optional[str] = None
    upload_timestamp: datetime
    academic_year: int
    semester: int
    evaluation_mode: str = 'partial'
    completeness_score: float = 0.0
    similarity_score: Optional[float] = None
    total_raw_rows: int = 0
    total_entries: int
    total_violations: int
    total_penalty_points: int
    hard_violation_count: int = 0
    hard_affected_entry_count: int = 0
    soft_violation_count: int = 0
    validation_status: ValidationStatus
    error_summary: Optional[str] = None
    skipped_constraints: List[SkippedConstraintInfo] = []
    created_at: datetime
    
    class Config:
        from_attributes = True

# ============================================================================
# GENERATED_SCHEDULES
# ============================================================================
class GeneratedScheduleBase(BaseModel):
    offering_id: int
    room_id: int
    day_of_week: DayOfWeek
    start_time: time
    end_time: time
    timeslot_id: Optional[int] = None
    meeting_type: MeetingType
    meeting_pattern: Optional[str] = None
    meeting_instance: int = 1
    schedule_source: ScheduleSource

class GeneratedScheduleResponse(GeneratedScheduleBase):
    schedule_id: int
    # Snapshot fields (historical display)
    professor_id_snapshot: Optional[int] = None
    professor_name_snapshot: Optional[str] = None
    course_code_snapshot: Optional[str] = None
    course_name_snapshot: Optional[str] = None
    section_id_snapshot: Optional[str] = None
    soft_violation_count: int
    solver_run_id: Optional[int] = None
    upload_id: Optional[int] = None
    created_at: datetime
    updated_at: datetime
    
    class Config:
        from_attributes = True

# ============================================================================
# SCHEDULE_VIOLATIONS
# ============================================================================
class ScheduleViolationResponse(BaseModel):
    violation_id: int
    schedule_id: int
    rule_id: int
    violation_details: Optional[str] = None
    detected_at: datetime
    created_at: datetime
    
    class Config:
        from_attributes = True

# ============================================================================
# COMPOSITE/DETAILED RESPONSES
# ============================================================================
class GeneratedScheduleWithViolations(GeneratedScheduleResponse):
    violations: List[ScheduleViolationResponse] = []

class ScheduleReport(BaseModel):
    total_entries: int
    total_violations: int
    total_hard_violations: int
    total_soft_violations: int
    total_penalty_points: int
    schedules: List[GeneratedScheduleWithViolations]

class SolverRunDetail(SolverRunResponse):
    schedule_count: int
    violation_count: int


# ============================================================================
# COURSE_ROOMS (allowed rooms per course for scheduling)
# ============================================================================
class CourseRoomBase(BaseModel):
    course_id: int
    room_id: int
    meeting_type: MeetingTypeWithAny = MeetingTypeWithAny.ANY
    is_preferred: bool = False
    priority: int = 0
    notes: Optional[str] = None

class CourseRoomCreate(CourseRoomBase):
    pass

class CourseRoomUpdate(BaseModel):
    meeting_type: Optional[MeetingTypeWithAny] = None
    is_preferred: Optional[bool] = None
    priority: Optional[int] = None
    notes: Optional[str] = None

class CourseRoomResponse(CourseRoomBase):
    course_room_id: int
    created_at: datetime
    updated_at: datetime
    
    class Config:
        from_attributes = True

class CourseRoomWithDetails(CourseRoomResponse):
    """CourseRoom with embedded course and room details for display."""
    course_code: Optional[str] = None
    course_name: Optional[str] = None
    room_code: Optional[str] = None
    room_name: Optional[str] = None
    room_is_lab: Optional[bool] = None
    room_capacity: Optional[int] = None

class CourseRoomBulkAssign(BaseModel):
    """Bulk assign multiple rooms to a course (appends new rooms for that meeting_type)."""
    course_id: int
    meeting_type: MeetingTypeWithAny = MeetingTypeWithAny.ANY
    room_ids: List[int]
    is_preferred: bool = False


# ============================================================================
# MANUAL SCHEDULE RAW ROWS & RECONSTRUCTION
# ============================================================================
class ManualScheduleRawRowBase(BaseModel):
    program: Optional[str] = None
    year_level: Optional[str] = None
    subject_code: Optional[str] = None
    section: Optional[str] = None
    subject_title: Optional[str] = None
    room: Optional[str] = None
    teacher: Optional[str] = None
    day: Optional[str] = None
    time_from: Optional[str] = None
    time_to: Optional[str] = None
    lec_units: Optional[str] = None
    lab_units: Optional[str] = None
    pay_units: Optional[str] = None
    no_of_enlisted: Optional[str] = None
    row_index: int
    is_valid: bool
    validation_status: str
    status_message: Optional[str] = None


class ManualScheduleRawRowResponse(ManualScheduleRawRowBase):
    raw_row_id: int
    upload_id: int
    generated_schedule_id: Optional[int] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class ManualScheduleUploadCompletenessResponse(ManualUploadResponse):
    raw_rows: List[ManualScheduleRawRowResponse] = []

    class Config:
        from_attributes = True
