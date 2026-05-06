"""SQLAlchemy ORM models for all current scheduling tables."""
import json

from sqlalchemy import Column, Integer, String, Text, DateTime, Date, Time, Boolean, Enum, ForeignKey, Numeric, UniqueConstraint, Index, Float
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from app.database import Base
from datetime import datetime, date, time
from typing import List

# ============================================================================
# 0. DEPARTMENT GROUPS (real academic departments / colleges)
# ============================================================================
class DepartmentGroup(Base):
    __tablename__ = "department_groups"

    group_id = Column(String(20), primary_key=True)
    group_code = Column(String(20), unique=True, nullable=False)
    group_name = Column(String(150), nullable=False)
    description = Column(Text)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    # Relationships
    programs = relationship("Department", back_populates="department_group")


# ============================================================================
# 1. DEPARTMENTS  (a.k.a. "Programs" in the UI)
# ============================================================================
class Department(Base):
    __tablename__ = "departments"
    
    department_id = Column(String(10), primary_key=True)
    department_code = Column(String(10), unique=True, nullable=False)
    department_name = Column(String(100), nullable=False)
    department_group_id = Column(String(20), ForeignKey("department_groups.group_id", ondelete="SET NULL"), nullable=True)
    description = Column(Text)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())
    
    # Relationships
    department_group = relationship("DepartmentGroup", back_populates="programs")
    professors = relationship("Professor", back_populates="department", cascade="all, delete-orphan")
    professor_departments = relationship("ProfessorDepartment", back_populates="department", cascade="all, delete-orphan")
    room_departments = relationship("RoomDepartment", back_populates="department", cascade="all, delete-orphan")
    course_departments = relationship("CourseDepartment", back_populates="department", cascade="all, delete-orphan")
    course_offerings = relationship("CourseOffering", back_populates="department", cascade="all, delete-orphan")


# ============================================================================
# 2. PROFESSORS
# ============================================================================
class Professor(Base):
    __tablename__ = "professors"
    
    professor_id = Column(Integer, primary_key=True)
    employee_id = Column(String(20), unique=True, nullable=False)
    first_name = Column(String(50), nullable=False)
    last_name = Column(String(50), nullable=False)
    department_id = Column(String(10), ForeignKey("departments.department_id", ondelete="RESTRICT"), nullable=False)
    max_teaching_units = Column(Integer, default=15)
    min_teaching_units = Column(Integer, default=8)
    max_consecutive_classes = Column(Integer, default=3)
    notes = Column(Text)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())
    
    # Relationships
    department = relationship("Department", back_populates="professors")
    professor_departments = relationship("ProfessorDepartment", back_populates="professor", cascade="all, delete-orphan")
    professor_timeslots = relationship("ProfessorTimeslot", back_populates="professor", cascade="all, delete-orphan")
    course_offerings = relationship("CourseOffering", back_populates="professor", cascade="all, delete-orphan")

    @property
    def department_ids(self) -> List[str]:
        ids = [str(pd.department_id) for pd in (self.professor_departments or []) if pd.department_id]
        if not ids and self.department_id:
            ids = [str(self.department_id)]
        seen: set[str] = set()
        ordered: List[str] = []
        for department_id in ids:
            if department_id not in seen:
                ordered.append(department_id)
                seen.add(department_id)
        if self.department_id and self.department_id in seen:
            ordered.sort(key=lambda value: (0 if value == self.department_id else 1, value))
        return ordered
    
    __table_args__ = (
        Index('idx_department', 'department_id'),
    )


# ============================================================================
# 3. TIMESLOTS
# ============================================================================
class Timeslot(Base):
    __tablename__ = "timeslots"
    
    timeslot_id = Column(Integer, primary_key=True)
    day_of_week = Column(Enum('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'), nullable=False)
    start_time = Column(Time, nullable=False)
    end_time = Column(Time, nullable=False)
    duration_hours = Column(Numeric(5, 2), nullable=False)
    is_blocked = Column(Boolean, default=False)
    notes = Column(Text)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())
    
    # Relationships
    professor_timeslots = relationship("ProfessorTimeslot", back_populates="timeslot", cascade="all, delete-orphan")
    course_timeslots = relationship("CourseTimeslot", back_populates="timeslot", cascade="all, delete-orphan")
    generated_schedules = relationship("GeneratedSchedule", back_populates="timeslot")
    
    __table_args__ = (
        UniqueConstraint('day_of_week', 'start_time', 'end_time', name='unique_timeslot'),
        Index('idx_day', 'day_of_week'),
        Index('idx_is_blocked', 'is_blocked'),
    )


# ============================================================================
# 4. PROFESSOR_TIMESLOTS
# ============================================================================
class ProfessorTimeslot(Base):
    __tablename__ = "professor_timeslots"
    
    professor_timeslot_id = Column(Integer, primary_key=True)
    professor_id = Column(Integer, ForeignKey("professors.professor_id", ondelete="CASCADE"), nullable=False)
    timeslot_id = Column(Integer, ForeignKey("timeslots.timeslot_id", ondelete="CASCADE"), nullable=False)
    constraint_type = Column(Enum('fixed', 'preferred', 'forbidden'), nullable=False)
    notes = Column(Text)
    created_at = Column(DateTime, default=func.now())
    
    # Relationships
    professor = relationship("Professor", back_populates="professor_timeslots")
    timeslot = relationship("Timeslot", back_populates="professor_timeslots")
    
    __table_args__ = (
        UniqueConstraint('professor_id', 'timeslot_id', name='unique_prof_timeslot'),
        Index('idx_professor', 'professor_id'),
        Index('idx_constraint_type', 'constraint_type'),
    )


# ============================================================================
# 4B. PROFESSOR_DEPARTMENTS
# ============================================================================
class ProfessorDepartment(Base):
    __tablename__ = "professor_departments"

    professor_department_id = Column(Integer, primary_key=True)
    professor_id = Column(Integer, ForeignKey("professors.professor_id", ondelete="CASCADE"), nullable=False)
    department_id = Column(String(10), ForeignKey("departments.department_id", ondelete="CASCADE"), nullable=False)
    is_primary = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=func.now())

    professor = relationship("Professor", back_populates="professor_departments")
    department = relationship("Department", back_populates="professor_departments")

    __table_args__ = (
        UniqueConstraint('professor_id', 'department_id', name='unique_professor_department'),
        Index('idx_professor', 'professor_id'),
        Index('idx_department', 'department_id'),
        Index('idx_is_primary', 'is_primary'),
    )


# ============================================================================
# 5. CUSTODIANS
# ============================================================================
class Custodian(Base):
    __tablename__ = "custodians"
    
    custodian_id = Column(Integer, primary_key=True)
    employee_id = Column(String(20), unique=True, nullable=False)
    first_name = Column(String(50), nullable=False)
    last_name = Column(String(50), nullable=False)
    department_id = Column(String(10), ForeignKey("departments.department_id", ondelete="SET NULL"))
    work_start_time = Column(Time, nullable=False)
    work_end_time = Column(Time, nullable=False)
    max_daily_hours = Column(Numeric(5, 2), default=8.00, nullable=False)
    notes = Column(Text)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())
    
    # Relationships
    rooms = relationship("Room", back_populates="custodian")
    


# ============================================================================
# 6. ROOMS
# ============================================================================
class Room(Base):
    __tablename__ = "rooms"
    
    room_id = Column(Integer, primary_key=True)
    room_code = Column(String(20), unique=True, nullable=False)
    room_name = Column(String(100), nullable=False)
    capacity = Column(Integer, nullable=False)
    is_lab = Column(Boolean, default=False)
    custodian_id = Column(Integer, ForeignKey("custodians.custodian_id", ondelete="SET NULL"))
    notes = Column(Text)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())
    
    # Relationships
    custodian = relationship("Custodian", back_populates="rooms")
    room_departments = relationship("RoomDepartment", back_populates="room", cascade="all, delete-orphan")
    generated_schedules = relationship("GeneratedSchedule", back_populates="room")
    course_rooms = relationship("CourseRoom", back_populates="room", cascade="all, delete-orphan")
    
    __table_args__ = (
        Index('idx_is_lab', 'is_lab'),
        Index('idx_capacity', 'capacity'),
        Index('idx_custodian', 'custodian_id'),
    )


# ============================================================================
# 7. ROOM_DEPARTMENT
# ============================================================================
class RoomDepartment(Base):
    __tablename__ = "room_department"
    
    room_department_id = Column(Integer, primary_key=True)
    room_id = Column(Integer, ForeignKey("rooms.room_id", ondelete="CASCADE"), nullable=False)
    department_id = Column(String(10), ForeignKey("departments.department_id", ondelete="CASCADE"), nullable=False)
    is_primary = Column(Boolean, default=False)
    created_at = Column(DateTime, default=func.now())
    
    # Relationships
    room = relationship("Room", back_populates="room_departments")
    department = relationship("Department", back_populates="room_departments")
    
    __table_args__ = (
        UniqueConstraint('room_id', 'department_id', name='unique_room_dept'),
        Index('idx_department', 'department_id'),
        Index('idx_is_primary', 'is_primary'),
    )


# ============================================================================
# 8. COURSES
# ============================================================================
class Course(Base):
    __tablename__ = "courses"
    
    course_id = Column(Integer, primary_key=True)
    # NOTE: course_code is NOT globally unique; uniqueness is enforced per department.
    course_code = Column(String(20), nullable=False)
    course_name = Column(String(100), nullable=False)
    year_level = Column(Integer, nullable=False)
    is_lab = Column(Boolean, default=False)
    units = Column(Integer, nullable=False)
    # Teaching load units (a.k.a. "pay units" in some datasets). If NULL, default to `units`.
    pay_units = Column(Integer)
    lecture_hours = Column(Integer, nullable=False)
    lab_hours = Column(Integer, default=0)
    description = Column(Text)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())
    
    # Relationships
    course_departments = relationship("CourseDepartment", back_populates="course", cascade="all, delete-orphan")
    course_offerings = relationship("CourseOffering", back_populates="course", cascade="all, delete-orphan")
    course_timeslots = relationship("CourseTimeslot", back_populates="course", cascade="all, delete-orphan")
    course_rooms = relationship("CourseRoom", back_populates="course", cascade="all, delete-orphan")
    
    __table_args__ = (
        Index('idx_year_level', 'year_level'),
        Index('idx_is_lab', 'is_lab'),
        Index('idx_course_code', 'course_code'),
    )


# ============================================================================
# 9. COURSE_DEPARTMENTS
# ============================================================================
class CourseDepartment(Base):
    __tablename__ = "course_departments"
    
    course_department_id = Column(Integer, primary_key=True)
    course_id = Column(Integer, ForeignKey("courses.course_id", ondelete="CASCADE"), nullable=False)
    department_id = Column(String(10), ForeignKey("departments.department_id", ondelete="CASCADE"), nullable=False)
    is_primary = Column(Boolean, default=False)
    created_at = Column(DateTime, default=func.now())
    
    # Relationships
    course = relationship("Course", back_populates="course_departments")
    department = relationship("Department", back_populates="course_departments")
    
    __table_args__ = (
        UniqueConstraint('course_id', 'department_id', name='unique_course_dept'),
        Index('idx_department', 'department_id'),
        Index('idx_is_primary', 'is_primary'),
    )


# ============================================================================
# 9.5. COURSE_ROOMS (allowed rooms per course for scheduling)
# ============================================================================
class CourseRoom(Base):
    """Maps courses to allowed rooms for scheduling.
    
    If a course has NO entries in this table, all compatible rooms are allowed.
    If a course has entries, ONLY those rooms are considered during scheduling.
    This helps reduce the search space and gives users control over room assignments.
    """
    __tablename__ = "course_rooms"
    
    course_room_id = Column(Integer, primary_key=True)
    course_id = Column(Integer, ForeignKey("courses.course_id", ondelete="CASCADE"), nullable=False)
    room_id = Column(Integer, ForeignKey("rooms.room_id", ondelete="CASCADE"), nullable=False)
    meeting_type = Column(Enum('lecture', 'lab', 'any'), default='any', nullable=False)
    is_preferred = Column(Boolean, default=False)  # Preferred room (soft constraint)
    priority = Column(Integer, default=0)  # Higher = more preferred
    notes = Column(Text)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())
    
    # Relationships
    course = relationship("Course", back_populates="course_rooms")
    room = relationship("Room", back_populates="course_rooms")
    
    __table_args__ = (
        UniqueConstraint('course_id', 'room_id', 'meeting_type', name='unique_course_room_type'),
        Index('idx_course_room_course', 'course_id'),
        Index('idx_course_room_room', 'room_id'),
        Index('idx_course_room_meeting_type', 'meeting_type'),
    )


# ============================================================================
# 10. COURSE_OFFERINGS
# ============================================================================
class CourseOffering(Base):
    __tablename__ = "course_offerings"
    
    offering_id = Column(Integer, primary_key=True)
    course_id = Column(Integer, ForeignKey("courses.course_id", ondelete="CASCADE"), nullable=False)
    professor_id = Column(Integer, ForeignKey("professors.professor_id", ondelete="RESTRICT"))
    is_professor_locked = Column(Boolean, default=True, nullable=False)
    locked_lecture_room_id = Column(Integer, ForeignKey("rooms.room_id", ondelete="SET NULL"))
    locked_lecture_timeslot_id = Column(Integer, ForeignKey("timeslots.timeslot_id", ondelete="SET NULL"))
    locked_lab_room_id = Column(Integer, ForeignKey("rooms.room_id", ondelete="SET NULL"))
    locked_lab_timeslot_id = Column(Integer, ForeignKey("timeslots.timeslot_id", ondelete="SET NULL"))
    lecture_pattern = Column(String(10))
    lab_pattern = Column(String(10))
    department_id = Column(String(10), ForeignKey("departments.department_id", ondelete="RESTRICT"), nullable=False)
    curriculum_note = Column(Text)
    academic_year = Column(Integer, nullable=False)
    semester = Column(Integer, nullable=False)
    section_id = Column(String(10), nullable=False)
    expected_student_count = Column(Integer)
    notes = Column(Text)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())
    
    # Relationships
    course = relationship("Course", back_populates="course_offerings")
    professor = relationship("Professor", back_populates="course_offerings")
    department = relationship("Department", back_populates="course_offerings")
    offering_professors = relationship("CourseOfferingProfessor", back_populates="offering", cascade="all, delete-orphan")
    generated_schedules = relationship("GeneratedSchedule", back_populates="offering", cascade="all, delete-orphan")

    @property
    def eligible_professor_ids(self) -> List[int]:
        try:
            ids = [int(x.professor_id) for x in (self.offering_professors or []) if x.professor_id is not None]
        except Exception:
            ids = []
        ids.sort()
        return ids
    
    __table_args__ = (
        UniqueConstraint('course_id', 'academic_year', 'semester', 'section_id', name='unique_offering'),
        Index('idx_academic_year_semester', 'academic_year', 'semester'),
        Index('idx_professor', 'professor_id'),
        Index('idx_course', 'course_id'),
        Index('idx_department', 'department_id'),
    )


# ============================================================================
# 11. COURSE_OFFERING_PROFESSORS (eligible professors per offering)
# ============================================================================
class CourseOfferingProfessor(Base):
    __tablename__ = "course_offering_professors"

    offering_professor_id = Column(Integer, primary_key=True)
    offering_id = Column(Integer, ForeignKey("course_offerings.offering_id", ondelete="CASCADE"), nullable=False)
    professor_id = Column(Integer, ForeignKey("professors.professor_id", ondelete="RESTRICT"), nullable=False)
    created_at = Column(DateTime, default=func.now())

    offering = relationship("CourseOffering", back_populates="offering_professors")
    professor = relationship("Professor")

    __table_args__ = (
        UniqueConstraint('offering_id', 'professor_id', name='unique_offering_professor'),
        Index('idx_offering', 'offering_id'),
        Index('idx_professor', 'professor_id'),
    )


# ============================================================================
# 12. COURSE_TIMESLOTS
# ============================================================================
class CourseTimeslot(Base):
    __tablename__ = "course_timeslots"
    
    course_timeslot_id = Column(Integer, primary_key=True)
    course_id = Column(Integer, ForeignKey("courses.course_id", ondelete="CASCADE"), nullable=False)
    timeslot_id = Column(Integer, ForeignKey("timeslots.timeslot_id", ondelete="CASCADE"), nullable=False)
    meeting_type = Column(Enum('lecture', 'lab'), nullable=False)
    is_required = Column(Boolean, default=False)
    created_at = Column(DateTime, default=func.now())
    
    # Relationships
    course = relationship("Course", back_populates="course_timeslots")
    timeslot = relationship("Timeslot", back_populates="course_timeslots")
    
    __table_args__ = (
        UniqueConstraint('course_id', 'timeslot_id', 'meeting_type', name='unique_course_timeslot'),
        Index('idx_course', 'course_id'),
        Index('idx_is_required', 'is_required'),
    )


# ============================================================================
# 13. VIOLATION_RULES
# ============================================================================
class ViolationRule(Base):
    __tablename__ = "violation_rules"
    
    rule_id = Column(Integer, primary_key=True)
    rule_code = Column(String(30), unique=True, nullable=False)
    rule_name = Column(String(100), nullable=False)
    constraint_type = Column(Enum('hard', 'soft'), nullable=False)
    enabled = Column(Boolean, default=True, nullable=False)
    penalty_points = Column(Integer, default=0)
    description = Column(Text)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())
    
    # Relationships
    schedule_violations = relationship("ScheduleViolation", back_populates="rule")
    
    __table_args__ = (
        Index('idx_constraint_type', 'constraint_type'),
        Index('idx_rule_code', 'rule_code'),
    )


# ============================================================================
# 13B. USERS
# ============================================================================
class User(Base):
    __tablename__ = "users"

    user_id = Column(Integer, primary_key=True)
    username = Column(String(50), unique=True, nullable=False)
    password_hash = Column(String(255), nullable=False)
    display_name = Column(String(100), nullable=False)
    role = Column(Enum('admin', 'chair'), nullable=False, default='chair')
    department_group = Column(String(20), nullable=True)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    solver_runs = relationship("SolverRun", back_populates="triggered_by_user")

    __table_args__ = (
        Index('idx_role', 'role'),
        Index('idx_active', 'is_active'),
    )


# ============================================================================
# 14. SOLVER_RUNS
# ============================================================================
class SolverRun(Base):
    __tablename__ = "solver_runs"
    
    solver_run_id = Column(Integer, primary_key=True)
    academic_year = Column(Integer, nullable=False)
    semester = Column(Integer, nullable=False)
    department_id = Column(String(10), ForeignKey("departments.department_id", ondelete="SET NULL"), nullable=True)
    department_scope_json = Column(Text, nullable=True)
    solver_type = Column(String(50), nullable=False)
    run_timestamp = Column(DateTime, default=func.now(), nullable=False)
    solver_time_seconds = Column(Numeric(10, 2))
    total_violations = Column(Integer, default=0)
    total_penalty_points = Column(Integer, default=0)
    status = Column(Enum('pending', 'running', 'completed', 'failed'), default='pending')
    error_message = Column(Text)
    triggered_by_user_id = Column(Integer, ForeignKey("users.user_id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())
    
    # Relationships
    generated_schedules = relationship("GeneratedSchedule", back_populates="solver_run")
    triggered_by_user = relationship("User", back_populates="solver_runs")

    @property
    def department_ids(self) -> List[str] | None:
        if self.department_scope_json:
            try:
                parsed = json.loads(self.department_scope_json)
                if isinstance(parsed, list):
                    values = [str(item).strip() for item in parsed if str(item).strip()]
                    return values or None
            except Exception:
                pass
        if self.department_id:
            return [str(self.department_id)]
        return None
    
    __table_args__ = (
        Index('idx_academic_year_semester', 'academic_year', 'semester'),
        Index('idx_solver_run_department', 'department_id'),
        Index('idx_status', 'status'),
        Index('idx_run_timestamp', 'run_timestamp'),
        Index('idx_triggered_by', 'triggered_by_user_id'),
    )


# ============================================================================
# UNMATCHED SOLVER ENTRIES
# ============================================================================
class UnmatchedSolverEntry(Base):
    __tablename__ = "unmatched_solver_entries"

    entry_id = Column(Integer, primary_key=True)
    solver_run_id = Column(Integer, ForeignKey("solver_runs.solver_run_id", ondelete="CASCADE"), nullable=False)
    raw_entry = Column(Text, nullable=False)
    mapped_course_code = Column(String(50))
    mapped_room_code = Column(String(50))
    offering_found = Column(Boolean, default=False)
    room_found = Column(Boolean, default=False)
    created_at = Column(DateTime, default=func.now())

    # Relationships
    solver_run = relationship("SolverRun")

    __table_args__ = (
        Index('idx_solver_run', 'solver_run_id'),
        Index('idx_created_at', 'created_at'),
    )


# ============================================================================
# 15. MANUAL_SCHEDULE_UPLOADS
# ============================================================================
class ManualScheduleUpload(Base):
    __tablename__ = "manual_schedule_uploads"
    
    upload_id = Column(Integer, primary_key=True)
    filename = Column(String(255), nullable=False)
    uploaded_by = Column(String(100))
    upload_timestamp = Column(DateTime, default=func.now(), nullable=False)
    academic_year = Column(Integer, nullable=False)
    semester = Column(Integer, nullable=False)
    evaluation_mode = Column(Enum('partial', 'full'), default='partial', nullable=False)
    completeness_score = Column(Float, default=0.0)
    total_raw_rows = Column(Integer, default=0)
    total_entries = Column(Integer, default=0)
    total_violations = Column(Integer, default=0)
    total_penalty_points = Column(Integer, default=0)
    validation_status = Column(Enum('pending', 'validated', 'invalid'), default='pending')
    error_summary = Column(Text)
    created_at = Column(DateTime, default=func.now())
    
    # Relationships
    generated_schedules = relationship("GeneratedSchedule", back_populates="manual_upload")
    raw_rows = relationship("ManualScheduleRawRow", back_populates="manual_upload", cascade="all, delete-orphan")
    reconstruction_logs = relationship("ManualScheduleReconstructionLog", back_populates="manual_upload", cascade="all, delete-orphan")
    
    __table_args__ = (
        Index('idx_academic_year_semester', 'academic_year', 'semester'),
        Index('idx_validation_status', 'validation_status'),
        Index('idx_upload_timestamp', 'upload_timestamp'),
    )


class ManualScheduleRawRow(Base):
    __tablename__ = "manual_schedule_raw_rows"

    raw_row_id = Column(Integer, primary_key=True)
    upload_id = Column(Integer, ForeignKey("manual_schedule_uploads.upload_id", ondelete="CASCADE"), nullable=False)
    program = Column(String(100))
    year_level = Column(String(50))
    subject_code = Column(String(50))
    section = Column(String(50))
    subject_title = Column(String(255))
    room = Column(String(100))
    teacher = Column(String(255))
    day = Column(String(100))
    time_from = Column(String(50))
    time_to = Column(String(50))
    lec_units = Column(String(50))
    lab_units = Column(String(50))
    pay_units = Column(String(50))
    no_of_enlisted = Column(String(50))
    row_index = Column(Integer, nullable=False)
    is_valid = Column(Boolean, default=False)
    validation_status = Column(Enum('pass', 'fail', 'not_checkable', 'reconstructed'), default='not_checkable')
    status_message = Column(Text)
    generated_schedule_id = Column(Integer, ForeignKey("generated_schedules.schedule_id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    manual_upload = relationship("ManualScheduleUpload", back_populates="raw_rows")
    generated_schedule = relationship("GeneratedSchedule")
    reconstruction_logs = relationship("ManualScheduleReconstructionLog", back_populates="raw_row", cascade="all, delete-orphan")

    __table_args__ = (
        Index('idx_raw_upload', 'upload_id'),
        Index('idx_raw_row_index', 'row_index'),
    )


class ManualScheduleReconstructionLog(Base):
    __tablename__ = "manual_schedule_reconstruction_logs"

    log_id = Column(Integer, primary_key=True)
    upload_id = Column(Integer, ForeignKey("manual_schedule_uploads.upload_id", ondelete="CASCADE"), nullable=False)
    raw_row_id = Column(Integer, ForeignKey("manual_schedule_raw_rows.raw_row_id", ondelete="CASCADE"), nullable=False)
    schedule_id = Column(Integer, ForeignKey("generated_schedules.schedule_id", ondelete="SET NULL"), nullable=True)
    field_name = Column(String(100), nullable=False)
    original_value = Column(String(255), nullable=True)
    filled_value = Column(String(255), nullable=False)
    reason = Column(Text, nullable=False)
    source = Column(String(255), nullable=False)
    created_at = Column(DateTime, default=func.now())

    manual_upload = relationship("ManualScheduleUpload", back_populates="reconstruction_logs")
    raw_row = relationship("ManualScheduleRawRow", back_populates="reconstruction_logs")
    generated_schedule = relationship("GeneratedSchedule")

    __table_args__ = (
        Index('idx_recon_upload', 'upload_id'),
        Index('idx_recon_raw_row', 'raw_row_id'),
    )


# ============================================================================
# 16. GENERATED_SCHEDULES
# ============================================================================
class GeneratedSchedule(Base):
    __tablename__ = "generated_schedules"
    
    schedule_id = Column(Integer, primary_key=True)
    offering_id = Column(Integer, ForeignKey("course_offerings.offering_id", ondelete="CASCADE"), nullable=False)
    
    # Snapshot columns: preserve historical data at schedule generation time
    # These ensure old schedules don't "change" when course_offerings are edited
    professor_id_snapshot = Column(Integer, nullable=True)
    professor_name_snapshot = Column(String(200), nullable=True)
    course_code_snapshot = Column(String(20), nullable=True)
    course_name_snapshot = Column(String(200), nullable=True)
    section_id_snapshot = Column(String(10), nullable=True)
    
    room_id = Column(Integer, ForeignKey("rooms.room_id", ondelete="RESTRICT"), nullable=False)
    day_of_week = Column(Enum('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'), nullable=False)
    start_time = Column(Time, nullable=False)
    end_time = Column(Time, nullable=False)
    timeslot_id = Column(Integer, ForeignKey("timeslots.timeslot_id", ondelete="SET NULL"))
    meeting_type = Column(Enum('lecture', 'lab'), nullable=False)
    meeting_pattern = Column(String(10))
    meeting_instance = Column(Integer, default=1, nullable=False)
    schedule_source = Column(Enum('automated', 'manual'), nullable=False)
    soft_violation_count = Column(Integer, default=0)
    solver_run_id = Column(Integer, ForeignKey("solver_runs.solver_run_id", ondelete="SET NULL"))
    upload_id = Column(Integer, ForeignKey("manual_schedule_uploads.upload_id", ondelete="SET NULL"))
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())
    
    # Relationships
    offering = relationship("CourseOffering", back_populates="generated_schedules")
    room = relationship("Room", back_populates="generated_schedules")
    timeslot = relationship("Timeslot", back_populates="generated_schedules")
    solver_run = relationship("SolverRun", back_populates="generated_schedules")
    manual_upload = relationship("ManualScheduleUpload", back_populates="generated_schedules")
    schedule_violations = relationship("ScheduleViolation", back_populates="schedule", cascade="all, delete-orphan")
    
    __table_args__ = (
        Index('idx_offering', 'offering_id'),
        Index('idx_room', 'room_id'),
        Index('idx_day_time', 'day_of_week', 'start_time'),
        Index('idx_source', 'schedule_source'),
        Index('idx_solver_run', 'solver_run_id'),
        Index('idx_upload', 'upload_id'),
    )


# ============================================================================
# 17. SCHEDULE_VIOLATIONS
# ============================================================================
class ScheduleViolation(Base):
    __tablename__ = "schedule_violations"
    
    violation_id = Column(Integer, primary_key=True)
    schedule_id = Column(Integer, ForeignKey("generated_schedules.schedule_id", ondelete="CASCADE"), nullable=False)
    rule_id = Column(Integer, ForeignKey("violation_rules.rule_id", ondelete="RESTRICT"), nullable=False)
    violation_details = Column(Text)
    detected_at = Column(DateTime, default=func.now(), nullable=False)
    created_at = Column(DateTime, default=func.now())
    
    # Relationships
    schedule = relationship("GeneratedSchedule", back_populates="schedule_violations")
    rule = relationship("ViolationRule", back_populates="schedule_violations")
    
    __table_args__ = (
        Index('idx_schedule', 'schedule_id'),
        Index('idx_rule', 'rule_id'),
        Index('idx_detected_at', 'detected_at'),
    )

# Schema is applied explicitly via `manage_db.py` to avoid import-time DB connections.
