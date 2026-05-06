-- ============================================================================
-- Scheduling System: MySQL Database Schema (24 Tables)
-- ============================================================================
-- All master/structural data is pre-populated via SQL scripts or admin tooling.
-- CSV/Excel upload is only for manual schedule validation, not data entry.
-- ============================================================================

SET NAMES utf8mb4;
SET CHARACTER SET utf8mb4;

-- ============================================================================
-- 0. DEPARTMENT GROUPS (real academic departments / colleges)
-- ============================================================================
CREATE TABLE IF NOT EXISTS department_groups (
  group_id VARCHAR(20) PRIMARY KEY,
  group_code VARCHAR(20) NOT NULL UNIQUE,
  group_name VARCHAR(150) NOT NULL,
  description TEXT,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- 1. DEPARTMENTS (a.k.a. "Programs" in the UI)
-- ============================================================================
CREATE TABLE IF NOT EXISTS departments (
  department_id VARCHAR(10) PRIMARY KEY,
  department_code VARCHAR(10) NOT NULL UNIQUE,
  department_name VARCHAR(100) NOT NULL,
  department_group_id VARCHAR(20),
  description TEXT,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  FOREIGN KEY (department_group_id) REFERENCES department_groups(group_id) ON DELETE SET NULL,
  INDEX idx_department_group (department_group_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- 2. PROFESSORS
-- ============================================================================
CREATE TABLE IF NOT EXISTS professors (
  professor_id INT AUTO_INCREMENT PRIMARY KEY,
  employee_id VARCHAR(20) NOT NULL UNIQUE,
  first_name VARCHAR(50) NOT NULL,
  last_name VARCHAR(50) NOT NULL,
  department_id VARCHAR(10) NOT NULL,
  max_teaching_units INT NOT NULL DEFAULT 15,
  min_teaching_units INT NOT NULL DEFAULT 8,
  max_consecutive_classes INT NOT NULL DEFAULT 3,
  notes TEXT,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  FOREIGN KEY (department_id) REFERENCES departments(department_id) ON DELETE RESTRICT,
  INDEX idx_department (department_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- 2B. PROFESSOR_DEPARTMENTS (many-to-many membership)
-- ============================================================================
CREATE TABLE IF NOT EXISTS professor_departments (
  professor_department_id INT AUTO_INCREMENT PRIMARY KEY,
  professor_id INT NOT NULL,
  department_id VARCHAR(10) NOT NULL,
  is_primary TINYINT(1) NOT NULL DEFAULT 0,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (professor_id) REFERENCES professors(professor_id) ON DELETE CASCADE,
  FOREIGN KEY (department_id) REFERENCES departments(department_id) ON DELETE CASCADE,
  UNIQUE KEY unique_professor_department (professor_id, department_id),
  INDEX idx_professor (professor_id),
  INDEX idx_department (department_id),
  INDEX idx_is_primary (is_primary)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- 3. TIMESLOTS
-- ============================================================================
CREATE TABLE IF NOT EXISTS timeslots (
  timeslot_id INT AUTO_INCREMENT PRIMARY KEY,
  day_of_week ENUM('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday') NOT NULL,
  start_time TIME NOT NULL,
  end_time TIME NOT NULL,
  duration_hours DECIMAL(5, 2) NOT NULL,
  is_blocked TINYINT(1) NOT NULL DEFAULT 0,
  notes TEXT,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY unique_timeslot (day_of_week, start_time, end_time),
  INDEX idx_day (day_of_week),
  INDEX idx_is_blocked (is_blocked)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- 4. PROFESSOR_TIMESLOTS
-- ============================================================================
CREATE TABLE IF NOT EXISTS professor_timeslots (
  professor_timeslot_id INT AUTO_INCREMENT PRIMARY KEY,
  professor_id INT NOT NULL,
  timeslot_id INT NOT NULL,
  constraint_type ENUM('fixed', 'preferred', 'forbidden') NOT NULL,
  notes TEXT,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (professor_id) REFERENCES professors(professor_id) ON DELETE CASCADE,
  FOREIGN KEY (timeslot_id) REFERENCES timeslots(timeslot_id) ON DELETE CASCADE,
  UNIQUE KEY unique_prof_timeslot (professor_id, timeslot_id),
  INDEX idx_professor (professor_id),
  INDEX idx_constraint_type (constraint_type)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- 5. CUSTODIANS
-- ============================================================================
CREATE TABLE IF NOT EXISTS custodians (
  custodian_id INT AUTO_INCREMENT PRIMARY KEY,
  employee_id VARCHAR(20) NOT NULL UNIQUE,
  first_name VARCHAR(50) NOT NULL,
  last_name VARCHAR(50) NOT NULL,
  department_id VARCHAR(10),
  work_start_time TIME NOT NULL,
  work_end_time TIME NOT NULL,
  max_daily_hours DECIMAL(5, 2) NOT NULL DEFAULT 8.00,
  notes TEXT,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  FOREIGN KEY (department_id) REFERENCES departments(department_id) ON DELETE SET NULL,
  INDEX idx_department (department_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- 6. ROOMS
-- ============================================================================
CREATE TABLE IF NOT EXISTS rooms (
  room_id INT AUTO_INCREMENT PRIMARY KEY,
  room_code VARCHAR(20) NOT NULL UNIQUE,
  room_name VARCHAR(100) NOT NULL,
  capacity INT NOT NULL,
  is_lab TINYINT(1) NOT NULL DEFAULT 0,
  custodian_id INT,
  notes TEXT,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  FOREIGN KEY (custodian_id) REFERENCES custodians(custodian_id) ON DELETE SET NULL,
  INDEX idx_is_lab (is_lab),
  INDEX idx_capacity (capacity),
  INDEX idx_custodian (custodian_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- 7. ROOM_DEPARTMENT
-- ============================================================================
CREATE TABLE IF NOT EXISTS room_department (
  room_department_id INT AUTO_INCREMENT PRIMARY KEY,
  room_id INT NOT NULL,
  department_id VARCHAR(10) NOT NULL,
  is_primary TINYINT(1) NOT NULL DEFAULT 0,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (room_id) REFERENCES rooms(room_id) ON DELETE CASCADE,
  FOREIGN KEY (department_id) REFERENCES departments(department_id) ON DELETE CASCADE,
  UNIQUE KEY unique_room_dept (room_id, department_id),
  INDEX idx_department (department_id),
  INDEX idx_is_primary (is_primary)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- 8. COURSES
-- ============================================================================
CREATE TABLE IF NOT EXISTS courses (
  course_id INT AUTO_INCREMENT PRIMARY KEY,
  -- NOTE (2026-01): course_code is not globally unique; uniqueness is enforced per department.
  course_code VARCHAR(20) NOT NULL,
  course_name VARCHAR(100) NOT NULL,
  year_level INT NOT NULL,
  is_lab TINYINT(1) NOT NULL DEFAULT 0,
  units INT NOT NULL,
  pay_units INT,
  lecture_hours INT NOT NULL,
  lab_hours INT NOT NULL DEFAULT 0,
  description TEXT,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  INDEX idx_year_level (year_level),
  INDEX idx_is_lab (is_lab),
  INDEX idx_course_code (course_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- 9. COURSE_DEPARTMENTS
-- ============================================================================
CREATE TABLE IF NOT EXISTS course_departments (
  course_department_id INT AUTO_INCREMENT PRIMARY KEY,
  course_id INT NOT NULL,
  department_id VARCHAR(10) NOT NULL,
  is_primary TINYINT(1) NOT NULL DEFAULT 0,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (course_id) REFERENCES courses(course_id) ON DELETE CASCADE,
  FOREIGN KEY (department_id) REFERENCES departments(department_id) ON DELETE CASCADE,
  UNIQUE KEY unique_course_dept (course_id, department_id),
  INDEX idx_department (department_id),
  INDEX idx_is_primary (is_primary)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- 9.5. COURSE_ROOMS (allowed rooms per course for scheduling)
-- ============================================================================
CREATE TABLE IF NOT EXISTS course_rooms (
  course_room_id INT AUTO_INCREMENT PRIMARY KEY,
  course_id INT NOT NULL,
  room_id INT NOT NULL,
  meeting_type ENUM('lecture', 'lab', 'any') NOT NULL DEFAULT 'any',
  is_preferred TINYINT(1) DEFAULT 0,
  priority INT DEFAULT 0,
  notes TEXT,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  FOREIGN KEY (course_id) REFERENCES courses(course_id) ON DELETE CASCADE,
  FOREIGN KEY (room_id) REFERENCES rooms(room_id) ON DELETE CASCADE,
  UNIQUE KEY unique_course_room_type (course_id, room_id, meeting_type),
  INDEX idx_course_room_course (course_id),
  INDEX idx_course_room_room (room_id),
  INDEX idx_course_room_meeting_type (meeting_type)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- 10. COURSE_OFFERINGS
-- ============================================================================
CREATE TABLE IF NOT EXISTS course_offerings (
  offering_id INT AUTO_INCREMENT PRIMARY KEY,
  course_id INT NOT NULL,
  professor_id INT,
  is_professor_locked TINYINT(1) NOT NULL DEFAULT 1,
  locked_lecture_room_id INT,
  locked_lecture_timeslot_id INT,
  locked_lab_room_id INT,
  locked_lab_timeslot_id INT,
  lecture_pattern VARCHAR(10),
  lab_pattern VARCHAR(10),
  department_id VARCHAR(10) NOT NULL,
  curriculum_note TEXT,
  academic_year INT NOT NULL,
  semester INT NOT NULL,
  section_id VARCHAR(10) NOT NULL,
  expected_student_count INT,
  notes TEXT,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  FOREIGN KEY (course_id) REFERENCES courses(course_id) ON DELETE CASCADE,
  FOREIGN KEY (professor_id) REFERENCES professors(professor_id) ON DELETE RESTRICT,
  FOREIGN KEY (locked_lecture_room_id) REFERENCES rooms(room_id) ON DELETE SET NULL,
  FOREIGN KEY (locked_lecture_timeslot_id) REFERENCES timeslots(timeslot_id) ON DELETE SET NULL,
  FOREIGN KEY (locked_lab_room_id) REFERENCES rooms(room_id) ON DELETE SET NULL,
  FOREIGN KEY (locked_lab_timeslot_id) REFERENCES timeslots(timeslot_id) ON DELETE SET NULL,
  FOREIGN KEY (department_id) REFERENCES departments(department_id) ON DELETE RESTRICT,
  UNIQUE KEY unique_offering (course_id, academic_year, semester, section_id),
  INDEX idx_academic_year_semester (academic_year, semester),
  INDEX idx_professor (professor_id),
  INDEX idx_course (course_id),
  INDEX idx_department (department_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- 11. COURSE_OFFERING_PROFESSORS (eligible professors per offering)
-- ============================================================================
CREATE TABLE IF NOT EXISTS course_offering_professors (
  offering_professor_id INT AUTO_INCREMENT PRIMARY KEY,
  offering_id INT NOT NULL,
  professor_id INT NOT NULL,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (offering_id) REFERENCES course_offerings(offering_id) ON DELETE CASCADE,
  FOREIGN KEY (professor_id) REFERENCES professors(professor_id) ON DELETE RESTRICT,
  UNIQUE KEY unique_offering_professor (offering_id, professor_id),
  INDEX idx_offering (offering_id),
  INDEX idx_professor (professor_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- 12. COURSE_TIMESLOTS
-- ============================================================================
CREATE TABLE IF NOT EXISTS course_timeslots (
  course_timeslot_id INT AUTO_INCREMENT PRIMARY KEY,
  course_id INT NOT NULL,
  timeslot_id INT NOT NULL,
  meeting_type ENUM('lecture', 'lab') NOT NULL,
  is_required TINYINT(1) NOT NULL DEFAULT 0,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (course_id) REFERENCES courses(course_id) ON DELETE CASCADE,
  FOREIGN KEY (timeslot_id) REFERENCES timeslots(timeslot_id) ON DELETE CASCADE,
  UNIQUE KEY unique_course_timeslot (course_id, timeslot_id, meeting_type),
  INDEX idx_course (course_id),
  INDEX idx_is_required (is_required)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- 13. VIOLATION_RULES
-- ============================================================================
CREATE TABLE IF NOT EXISTS violation_rules (
  rule_id INT AUTO_INCREMENT PRIMARY KEY,
  rule_code VARCHAR(30) NOT NULL UNIQUE,
  rule_name VARCHAR(100) NOT NULL,
  constraint_type ENUM('hard', 'soft') NOT NULL,
  enabled TINYINT(1) NOT NULL DEFAULT 1,
  penalty_points INT DEFAULT 0,
  description TEXT,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  INDEX idx_constraint_type (constraint_type),
  INDEX idx_rule_code (rule_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- 13B. USERS (authentication & access control)
-- ============================================================================
CREATE TABLE IF NOT EXISTS users (
  user_id INT AUTO_INCREMENT PRIMARY KEY,
  username VARCHAR(50) NOT NULL UNIQUE,
  password_hash VARCHAR(255) NOT NULL,
  display_name VARCHAR(100) NOT NULL,
  role ENUM('admin', 'chair') NOT NULL DEFAULT 'chair',
  department_group VARCHAR(20) NULL COMMENT 'Maps to chairMode: ece-cpe, ce-arch, bio, math. NULL for admins.',
  is_active TINYINT(1) NOT NULL DEFAULT 1,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  INDEX idx_role (role),
  INDEX idx_active (is_active)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- 14. SOLVER_RUNS
-- ============================================================================
CREATE TABLE IF NOT EXISTS solver_runs (
  solver_run_id INT AUTO_INCREMENT PRIMARY KEY,
  academic_year INT NOT NULL,
  semester INT NOT NULL,
  department_id VARCHAR(10) NULL,
  department_scope_json TEXT NULL,
  solver_type VARCHAR(50) NOT NULL,
  run_timestamp DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  solver_time_seconds DECIMAL(10, 2),
  total_violations INT DEFAULT 0,
  total_penalty_points INT DEFAULT 0,
  status ENUM('pending', 'running', 'completed', 'failed') NOT NULL DEFAULT 'pending',
  error_message TEXT,
  triggered_by_user_id INT NULL,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  FOREIGN KEY (department_id) REFERENCES departments(department_id) ON DELETE SET NULL,
  FOREIGN KEY (triggered_by_user_id) REFERENCES users(user_id) ON DELETE SET NULL,
  INDEX idx_academic_year_semester (academic_year, semester),
  INDEX idx_solver_run_department (department_id),
  INDEX idx_status (status),
  INDEX idx_run_timestamp (run_timestamp),
  INDEX idx_triggered_by (triggered_by_user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- 15. MANUAL_SCHEDULE_UPLOADS
-- ============================================================================
CREATE TABLE IF NOT EXISTS manual_schedule_uploads (
  upload_id INT AUTO_INCREMENT PRIMARY KEY,
  filename VARCHAR(255) NOT NULL,
  uploaded_by VARCHAR(100),
  upload_timestamp DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  academic_year INT NOT NULL,
  semester INT NOT NULL,
  evaluation_mode ENUM('partial', 'full') NOT NULL DEFAULT 'partial',
  completeness_score FLOAT DEFAULT 0.0,
  total_raw_rows INT DEFAULT 0,
  total_entries INT DEFAULT 0,
  total_violations INT DEFAULT 0,
  total_penalty_points INT DEFAULT 0,
  validation_status ENUM('pending', 'validated', 'invalid') NOT NULL DEFAULT 'pending',
  error_summary TEXT,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  INDEX idx_academic_year_semester (academic_year, semester),
  INDEX idx_validation_status (validation_status),
  INDEX idx_upload_timestamp (upload_timestamp)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- 16. GENERATED_SCHEDULES
-- ============================================================================
CREATE TABLE IF NOT EXISTS generated_schedules (
  schedule_id INT AUTO_INCREMENT PRIMARY KEY,
  offering_id INT NOT NULL,
  professor_id_snapshot INT,
  professor_name_snapshot VARCHAR(200),
  course_code_snapshot VARCHAR(20),
  course_name_snapshot VARCHAR(200),
  section_id_snapshot VARCHAR(10),
  room_id INT NOT NULL,
  day_of_week ENUM('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday') NOT NULL,
  start_time TIME NOT NULL,
  end_time TIME NOT NULL,
  timeslot_id INT,
  meeting_type ENUM('lecture', 'lab') NOT NULL,
  meeting_pattern VARCHAR(10),
  meeting_instance INT NOT NULL DEFAULT 1,
  schedule_source ENUM('automated', 'manual') NOT NULL,
  soft_violation_count INT DEFAULT 0,
  solver_run_id INT,
  upload_id INT,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  FOREIGN KEY (offering_id) REFERENCES course_offerings(offering_id) ON DELETE CASCADE,
  FOREIGN KEY (room_id) REFERENCES rooms(room_id) ON DELETE RESTRICT,
  FOREIGN KEY (timeslot_id) REFERENCES timeslots(timeslot_id) ON DELETE SET NULL,
  FOREIGN KEY (solver_run_id) REFERENCES solver_runs(solver_run_id) ON DELETE SET NULL,
  FOREIGN KEY (upload_id) REFERENCES manual_schedule_uploads(upload_id) ON DELETE SET NULL,
  INDEX idx_offering (offering_id),
  INDEX idx_room (room_id),
  INDEX idx_day_time (day_of_week, start_time),
  INDEX idx_source (schedule_source),
  INDEX idx_solver_run (solver_run_id),
  INDEX idx_upload (upload_id),
  INDEX idx_professor_snapshot (professor_id_snapshot)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- 16B. MANUAL_SCHEDULE_RAW_ROWS
-- ============================================================================
CREATE TABLE IF NOT EXISTS manual_schedule_raw_rows (
  raw_row_id INT AUTO_INCREMENT PRIMARY KEY,
  upload_id INT NOT NULL,
  program VARCHAR(100),
  year_level VARCHAR(50),
  subject_code VARCHAR(50),
  section VARCHAR(50),
  subject_title VARCHAR(255),
  room VARCHAR(100),
  teacher VARCHAR(255),
  day VARCHAR(100),
  time_from VARCHAR(50),
  time_to VARCHAR(50),
  lec_units VARCHAR(50),
  lab_units VARCHAR(50),
  pay_units VARCHAR(50),
  no_of_enlisted VARCHAR(50),
  row_index INT NOT NULL,
  is_valid TINYINT(1) DEFAULT 0,
  validation_status ENUM('pass', 'fail', 'not_checkable', 'reconstructed') DEFAULT 'not_checkable',
  status_message TEXT,
  generated_schedule_id INT NULL,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  FOREIGN KEY (upload_id) REFERENCES manual_schedule_uploads(upload_id) ON DELETE CASCADE,
  FOREIGN KEY (generated_schedule_id) REFERENCES generated_schedules(schedule_id) ON DELETE SET NULL,
  INDEX idx_raw_upload (upload_id),
  INDEX idx_raw_row_index (row_index)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- 16C. MANUAL_SCHEDULE_RECONSTRUCTION_LOGS
-- ============================================================================
CREATE TABLE IF NOT EXISTS manual_schedule_reconstruction_logs (
  log_id INT AUTO_INCREMENT PRIMARY KEY,
  upload_id INT NOT NULL,
  raw_row_id INT NOT NULL,
  schedule_id INT NULL,
  field_name VARCHAR(100) NOT NULL,
  original_value VARCHAR(255) NULL,
  filled_value VARCHAR(255) NOT NULL,
  reason TEXT NOT NULL,
  source VARCHAR(255) NOT NULL,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (upload_id) REFERENCES manual_schedule_uploads(upload_id) ON DELETE CASCADE,
  FOREIGN KEY (raw_row_id) REFERENCES manual_schedule_raw_rows(raw_row_id) ON DELETE CASCADE,
  FOREIGN KEY (schedule_id) REFERENCES generated_schedules(schedule_id) ON DELETE SET NULL,
  INDEX idx_recon_upload (upload_id),
  INDEX idx_recon_raw_row (raw_row_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- 17. SCHEDULE_VIOLATIONS
-- ============================================================================
CREATE TABLE IF NOT EXISTS schedule_violations (
  violation_id INT AUTO_INCREMENT PRIMARY KEY,
  schedule_id INT NOT NULL,
  rule_id INT NOT NULL,
  violation_details TEXT,
  detected_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (schedule_id) REFERENCES generated_schedules(schedule_id) ON DELETE CASCADE,
  FOREIGN KEY (rule_id) REFERENCES violation_rules(rule_id) ON DELETE RESTRICT,
  INDEX idx_schedule (schedule_id),
  INDEX idx_rule (rule_id),
  INDEX idx_detected_at (detected_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- 18. UNMATCHED_SOLVER_ENTRIES
-- ============================================================================
CREATE TABLE IF NOT EXISTS unmatched_solver_entries (
  entry_id INT AUTO_INCREMENT PRIMARY KEY,
  solver_run_id INT NOT NULL,
  raw_entry TEXT NOT NULL,
  mapped_course_code VARCHAR(50),
  mapped_room_code VARCHAR(50),
  offering_found TINYINT(1) DEFAULT 0,
  room_found TINYINT(1) DEFAULT 0,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (solver_run_id) REFERENCES solver_runs(solver_run_id) ON DELETE CASCADE,
  INDEX idx_solver_run (solver_run_id),
  INDEX idx_created_at (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- Additional Performance Indexes
-- ============================================================================
-- Note: MySQL does not support IF NOT EXISTS for CREATE INDEX statements.
CREATE INDEX idx_prof_dept_timeslot ON professor_timeslots(professor_id, constraint_type);
CREATE INDEX idx_room_dept_primary ON room_department(department_id, is_primary);
CREATE INDEX idx_course_dept_primary ON course_departments(department_id, is_primary);
CREATE INDEX idx_offering_year_sem ON course_offerings(academic_year, semester, course_id);
CREATE INDEX idx_schedule_offering_source ON generated_schedules(offering_id, schedule_source);
