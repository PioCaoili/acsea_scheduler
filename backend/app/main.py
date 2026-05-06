"""
FastAPI main application with route setup
"""
from fastapi import FastAPI, Depends, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.orm import Session
import logging
import os
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv(*args, **kwargs):  # type: ignore
        return False

from app.database import get_db, engine, Base
from app import models
from app.database import SessionLocal
from app.auth import get_current_user, require_admin, hash_password

logger = logging.getLogger(__name__)

try:
    backend_dir = Path(__file__).resolve().parents[1]
    candidates = [Path.cwd() / ".env", backend_dir / ".env"]
    for env_path in candidates:
        if env_path.exists():
            load_dotenv(env_path)
            break
    else:
        load_dotenv()
except Exception:
    load_dotenv()

# Initialize FastAPI app
api_docs_enabled = os.getenv("API_DOCS_ENABLED", "1").strip().lower() not in {"0", "false", "no"}

app = FastAPI(
    title=os.getenv("API_TITLE", "Scheduling System API"),
    version=os.getenv("API_VERSION", "0.1.0"),
    description="Academic Scheduling System with Automatic Solver",
    docs_url="/docs" if api_docs_enabled else None,
    redoc_url="/redoc" if api_docs_enabled else None,
    openapi_url="/openapi.json" if api_docs_enabled else None,
)

# Add CORS middleware
# Configure allowed origins from environment variable or use safe localhost defaults.
# NOTE: Browsers reject `Access-Control-Allow-Origin: *` when `allow_credentials=True`.
# That combination commonly breaks POST/PUT/DELETE due to failed preflight.
cors_origins_str = os.getenv("CORS_ORIGINS", "")

if cors_origins_str:
    # Parse comma-separated origins from environment
    cors_origins = [origin.strip() for origin in cors_origins_str.split(",") if origin.strip()]
    cors_origin_regex: str | None = None
    cors_allow_credentials = True
else:
    # Safe local defaults for direct browser access during development.
    cors_origins = [
        "http://localhost",
        "http://127.0.0.1",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:8080",
        "http://127.0.0.1:8080",
    ]
    cors_origin_regex = None
    cors_allow_credentials = True

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_origin_regex=cors_origin_regex,
    allow_credentials=cors_allow_credentials,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ============================================================================
# HEALTH CHECK
# ============================================================================
@app.get("/health")
def health_check():
    """Health check endpoint"""
    return {"status": "ok"}

# ============================================================================
# ROOT ENDPOINT
# ============================================================================
@app.get("/")
def root():
    """API root endpoint"""
    payload = {
        "message": "Scheduling System API",
        "version": os.getenv("API_VERSION", "0.1.0"),
    }
    if api_docs_enabled:
        payload["docs"] = "/docs"
    return payload

# ============================================================================
# ROUTE IMPORTS
# ============================================================================
from app.routers import (
    departments, professors, rooms, timeslots, courses,
    offerings, violations, scheduler, manual_upload, schedules, custodians,
    course_rooms, department_groups, auth
)

# ============================================================================
# INCLUDE ROUTERS
# ============================================================================
app.include_router(auth.router, prefix="/api/auth", tags=["auth"])

protected = [Depends(get_current_user)]
admin_only = [Depends(require_admin)]

app.include_router(department_groups.router, prefix="/api/department-groups", tags=["department_groups"], dependencies=admin_only)
app.include_router(departments.router, prefix="/api/departments", tags=["departments"], dependencies=protected)
app.include_router(professors.router, prefix="/api/professors", tags=["professors"], dependencies=protected)
app.include_router(custodians.router, prefix="/api/custodians", tags=["custodians"], dependencies=protected)
app.include_router(rooms.router, prefix="/api/rooms", tags=["rooms"], dependencies=protected)
app.include_router(timeslots.router, prefix="/api/timeslots", tags=["timeslots"], dependencies=protected)
app.include_router(courses.router, prefix="/api/courses", tags=["courses"], dependencies=protected)
app.include_router(course_rooms.router, prefix="/api/course-rooms", tags=["course_rooms"], dependencies=protected)
app.include_router(offerings.router, prefix="/api/offerings", tags=["offerings"], dependencies=protected)
app.include_router(violations.router, prefix="/api/violations", tags=["violations"], dependencies=protected)
app.include_router(scheduler.router, prefix="/api/scheduler", tags=["scheduler"], dependencies=protected)
app.include_router(manual_upload.router, prefix="/api/manual-upload", tags=["manual_upload"], dependencies=admin_only)
app.include_router(schedules.router, prefix="/api/schedules", tags=["schedules"], dependencies=protected)


@app.on_event("startup")
def _ensure_schema_on_startup() -> None:
    """Best-effort schema patching for dev/test environments.

    Docker Compose initializes the DB from `database/schema.sql` only on first volume creation.
    When pulling new code with an existing MySQL volume, missing columns can cause runtime 500s.
    """
    db = SessionLocal()
    try:
        # Add violation_rules.enabled if missing (introduced in 2026-01 updates).
        # This prevents 500s when using an existing MySQL volume without running migrations.
        enabled_cnt = db.execute(
            text(
                """
                SELECT COUNT(*)
                FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'violation_rules'
                  AND COLUMN_NAME = 'enabled'
                """
            )
        ).scalar_one()

        if int(enabled_cnt or 0) == 0:
            db.execute(text("ALTER TABLE violation_rules ADD COLUMN enabled TINYINT(1) NOT NULL DEFAULT 1"))
            db.commit()
            logger.info("Applied schema patch: added violation_rules.enabled")

        # Add course_offerings.curriculum_note if missing (introduced in 2025-12 updates).
        cnt = db.execute(
            text(
                """
                SELECT COUNT(*)
                FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'course_offerings'
                  AND COLUMN_NAME = 'curriculum_note'
                """
            )
        ).scalar_one()

        if int(cnt or 0) == 0:
            db.execute(text("ALTER TABLE course_offerings ADD COLUMN curriculum_note TEXT NULL"))
            db.commit()
            logger.info("Applied schema patch: added course_offerings.curriculum_note")

        # Add courses.pay_units if missing.
        pay_units_cnt = db.execute(
            text(
                """
                SELECT COUNT(*)
                FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'courses'
                  AND COLUMN_NAME = 'pay_units'
                """
            )
        ).scalar_one()

        if int(pay_units_cnt or 0) == 0:
            db.execute(text("ALTER TABLE courses ADD COLUMN pay_units INT NULL"))
            db.execute(text("UPDATE courses SET pay_units = units WHERE pay_units IS NULL"))
            db.commit()
            logger.info("Applied schema patch: added courses.pay_units")

        solver_run_department_cnt = db.execute(
            text(
                """
                SELECT COUNT(*)
                FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'solver_runs'
                  AND COLUMN_NAME = 'department_id'
                """
            )
        ).scalar_one()

        if int(solver_run_department_cnt or 0) == 0:
            db.execute(text("ALTER TABLE solver_runs ADD COLUMN department_id VARCHAR(10) NULL"))
            db.execute(text("CREATE INDEX idx_solver_run_department ON solver_runs (department_id)"))
            db.commit()
            logger.info("Applied schema patch: added solver_runs.department_id")

        solver_run_scope_cnt = db.execute(
            text(
                """
                SELECT COUNT(*)
                FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'solver_runs'
                  AND COLUMN_NAME = 'department_scope_json'
                """
            )
        ).scalar_one()

        if int(solver_run_scope_cnt or 0) == 0:
            db.execute(text("ALTER TABLE solver_runs ADD COLUMN department_scope_json TEXT NULL"))
            db.commit()
            logger.info("Applied schema patch: added solver_runs.department_scope_json")

        users_cnt = db.execute(
            text(
                """
                SELECT COUNT(*)
                FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'users'
                  AND COLUMN_NAME = 'user_id'
                """
            )
        ).scalar_one()
        if int(users_cnt or 0) == 0:
            db.execute(
                text(
                    """
                    CREATE TABLE users (
                      user_id INT AUTO_INCREMENT PRIMARY KEY,
                      username VARCHAR(50) NOT NULL UNIQUE,
                      password_hash VARCHAR(255) NOT NULL,
                      display_name VARCHAR(100) NOT NULL,
                      role ENUM('admin', 'chair') NOT NULL DEFAULT 'chair',
                      department_group VARCHAR(20) NULL,
                      is_active TINYINT(1) NOT NULL DEFAULT 1,
                      created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                      updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                      INDEX idx_role (role),
                      INDEX idx_active (is_active)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                    """
                )
            )
            db.commit()
            logger.info("Applied schema patch: created users table")

        run_user_cnt = db.execute(
            text(
                """
                SELECT COUNT(*)
                FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'solver_runs'
                  AND COLUMN_NAME = 'triggered_by_user_id'
                """
            )
        ).scalar_one()
        if int(run_user_cnt or 0) == 0:
            db.execute(text("ALTER TABLE solver_runs ADD COLUMN triggered_by_user_id INT NULL"))
            db.execute(text("CREATE INDEX idx_triggered_by ON solver_runs (triggered_by_user_id)"))
            db.commit()
            logger.info("Applied schema patch: added solver_runs.triggered_by_user_id")

        default_password = os.getenv("DEFAULT_USER_PASSWORD", "12345")
        seeds = [
            ("admin1", "Administrator 1", "admin", None),
            ("admin2", "Administrator 2", "admin", None),
            ("chair_ece_cpe", "Chair ECE/CPE", "chair", "ece-cpe"),
            ("chair_ce_arch", "Chair CE/Arch", "chair", "ce-arch"),
            ("chair_bio", "Chair NatSci", "chair", "bio"),
            ("chair_math", "Chair Math", "chair", "math"),
        ]
        existing_usernames = {
            str(username)
            for (username,) in db.query(models.User.username).all()
            if username
        }
        missing_users = [seed for seed in seeds if seed[0] not in existing_usernames]
        if missing_users:
            hashed_default_password = hash_password(default_password)
            for username, display_name, role, department_group in missing_users:
                db.add(
                    models.User(
                        username=username,
                        password_hash=hashed_default_password,
                        display_name=display_name,
                        role=role,
                        department_group=department_group,
                        is_active=True,
                    )
                )
            db.commit()
            logger.info(
                "Seeded %s missing default user account(s) (change DEFAULT_USER_PASSWORD in production)",
                len(missing_users),
            )

        upload_eval_mode_cnt = db.execute(
            text(
                """
                SELECT COUNT(*)
                FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'manual_schedule_uploads'
                  AND COLUMN_NAME = 'evaluation_mode'
                """
            )
        ).scalar_one()

        if int(upload_eval_mode_cnt or 0) == 0:
            db.execute(text("ALTER TABLE manual_schedule_uploads ADD COLUMN evaluation_mode ENUM('partial', 'full') NOT NULL DEFAULT 'partial'"))
            db.commit()
            logger.info("Applied schema patch: added manual_schedule_uploads.evaluation_mode")

        upload_completeness_cnt = db.execute(
            text(
                """
                SELECT COUNT(*)
                FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'manual_schedule_uploads'
                  AND COLUMN_NAME = 'completeness_score'
                """
            )
        ).scalar_one()

        if int(upload_completeness_cnt or 0) == 0:
            db.execute(text("ALTER TABLE manual_schedule_uploads ADD COLUMN completeness_score FLOAT DEFAULT 0.0"))
            db.commit()
            logger.info("Applied schema patch: added manual_schedule_uploads.completeness_score")

        upload_total_raw_rows_cnt = db.execute(
            text(
                """
                SELECT COUNT(*)
                FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'manual_schedule_uploads'
                  AND COLUMN_NAME = 'total_raw_rows'
                """
            )
        ).scalar_one()

        if int(upload_total_raw_rows_cnt or 0) == 0:
            db.execute(text("ALTER TABLE manual_schedule_uploads ADD COLUMN total_raw_rows INT DEFAULT 0"))
            db.commit()
            logger.info("Applied schema patch: added manual_schedule_uploads.total_raw_rows")

        raw_rows_table_cnt = db.execute(
            text(
                """
                SELECT COUNT(*)
                FROM INFORMATION_SCHEMA.TABLES
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'manual_schedule_raw_rows'
                """
            )
        ).scalar_one()

        if int(raw_rows_table_cnt or 0) == 0:
            models.ManualScheduleRawRow.__table__.create(bind=engine, checkfirst=True)
            logger.info("Applied schema patch: created manual_schedule_raw_rows")

        raw_row_program_cnt = db.execute(
            text(
                """
                SELECT COUNT(*)
                FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'manual_schedule_raw_rows'
                  AND COLUMN_NAME = 'program'
                """
            )
        ).scalar_one()

        if int(raw_row_program_cnt or 0) == 0:
            db.execute(text("ALTER TABLE manual_schedule_raw_rows ADD COLUMN program VARCHAR(100) NULL"))
            db.commit()
            logger.info("Applied schema patch: added manual_schedule_raw_rows.program")

        raw_row_year_level_cnt = db.execute(
            text(
                """
                SELECT COUNT(*)
                FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'manual_schedule_raw_rows'
                  AND COLUMN_NAME = 'year_level'
                """
            )
        ).scalar_one()

        if int(raw_row_year_level_cnt or 0) == 0:
            db.execute(text("ALTER TABLE manual_schedule_raw_rows ADD COLUMN year_level VARCHAR(50) NULL"))
            db.commit()
            logger.info("Applied schema patch: added manual_schedule_raw_rows.year_level")

        raw_row_subject_title_cnt = db.execute(
            text(
                """
                SELECT COUNT(*)
                FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'manual_schedule_raw_rows'
                  AND COLUMN_NAME = 'subject_title'
                """
            )
        ).scalar_one()

        if int(raw_row_subject_title_cnt or 0) == 0:
            db.execute(text("ALTER TABLE manual_schedule_raw_rows ADD COLUMN subject_title VARCHAR(255) NULL"))
            db.commit()
            logger.info("Applied schema patch: added manual_schedule_raw_rows.subject_title")

        reconstruction_logs_table_cnt = db.execute(
            text(
                """
                SELECT COUNT(*)
                FROM INFORMATION_SCHEMA.TABLES
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'manual_schedule_reconstruction_logs'
                """
            )
        ).scalar_one()

        if int(reconstruction_logs_table_cnt or 0) == 0:
            models.ManualScheduleReconstructionLog.__table__.create(bind=engine, checkfirst=True)
            logger.info("Applied schema patch: created manual_schedule_reconstruction_logs")

        # Relax courses.course_code uniqueness (2026-01): allow same course_code across departments.
        # Older DB volumes may have a UNIQUE index created by earlier schemas.
        unique_course_code_idxs = db.execute(
            text(
                """
                SELECT DISTINCT INDEX_NAME
                FROM INFORMATION_SCHEMA.STATISTICS
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'courses'
                  AND COLUMN_NAME = 'course_code'
                  AND NON_UNIQUE = 0
                  AND INDEX_NAME <> 'PRIMARY'
                """
            )
        ).fetchall()

        for (idx_name,) in unique_course_code_idxs:
            try:
                db.execute(text(f"ALTER TABLE courses DROP INDEX `{idx_name}`"))
                db.commit()
                logger.info("Applied schema patch: dropped UNIQUE index on courses.course_code (%s)", idx_name)
            except Exception:
                db.rollback()

        # Ensure we still have a (non-unique) index on course_code for lookups.
        course_code_idx_cnt = db.execute(
            text(
                """
                SELECT COUNT(*)
                FROM INFORMATION_SCHEMA.STATISTICS
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'courses'
                  AND COLUMN_NAME = 'course_code'
                """
            )
        ).scalar_one()

        if int(course_code_idx_cnt or 0) == 0:
            try:
                db.execute(text("CREATE INDEX idx_course_code ON courses (course_code)"))
                db.commit()
                logger.info("Applied schema patch: added INDEX idx_course_code on courses.course_code")
            except Exception:
                db.rollback()

        # Enforce professors.employee_id uniqueness across existing volumes.
        # This prevents the same instructor from being stored as multiple rows.
        col_nullable = db.execute(
            text(
                """
                SELECT IS_NULLABLE
                FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'professors'
                  AND COLUMN_NAME = 'employee_id'
                """
            )
        ).scalar_one_or_none()

        if col_nullable is None:
            logger.warning("Schema patch: professors.employee_id column not found; cannot enforce uniqueness")
            return

        # Normalize check: consider NULL/empty/whitespace-only values invalid.
        invalid_cnt = db.execute(
            text("SELECT COUNT(*) FROM professors WHERE employee_id IS NULL OR TRIM(employee_id) = ''")
        ).scalar_one()

        if str(col_nullable).upper() == "YES":
            if int(invalid_cnt or 0) > 0:
                logger.warning(
                    "Schema patch: cannot set professors.employee_id NOT NULL; %s row(s) have NULL/blank employee_id",
                    int(invalid_cnt or 0),
                )
            else:
                db.execute(text("ALTER TABLE professors MODIFY employee_id VARCHAR(20) NOT NULL"))
                db.commit()
                logger.info("Applied schema patch: set professors.employee_id NOT NULL")

        unique_idx_cnt = db.execute(
            text(
                """
                SELECT COUNT(*)
                FROM INFORMATION_SCHEMA.STATISTICS
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'professors'
                  AND COLUMN_NAME = 'employee_id'
                  AND NON_UNIQUE = 0
                """
            )
        ).scalar_one()

        if int(unique_idx_cnt or 0) == 0:
            # Check duplicates (using trimmed values to avoid space-variants).
            dup_cnt = db.execute(
                text(
                    """
                    SELECT COUNT(*) FROM (
                      SELECT TRIM(employee_id) AS emp
                      FROM professors
                      WHERE employee_id IS NOT NULL AND TRIM(employee_id) <> ''
                      GROUP BY TRIM(employee_id)
                      HAVING COUNT(*) > 1
                    ) t
                    """
                )
            ).scalar_one()

            if int(dup_cnt or 0) > 0:
                logger.warning(
                    "Schema patch: cannot add UNIQUE index on professors.employee_id; %s duplicate employee_id value(s) exist",
                    int(dup_cnt or 0),
                )
            elif int(invalid_cnt or 0) > 0:
                logger.warning(
                    "Schema patch: cannot add UNIQUE index on professors.employee_id; %s row(s) have NULL/blank employee_id",
                    int(invalid_cnt or 0),
                )
            else:
                db.execute(text("ALTER TABLE professors ADD UNIQUE INDEX uq_professors_employee_id (employee_id)"))
                db.commit()
                logger.info("Applied schema patch: added UNIQUE index uq_professors_employee_id on professors.employee_id")

        # Add generated_schedules snapshot columns if missing (introduced 2025-01 updates).
        # These preserve historical professor/course data when course_offerings are edited.
        snapshot_col_cnt = db.execute(
            text(
                """
                SELECT COUNT(*)
                FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'generated_schedules'
                  AND COLUMN_NAME = 'professor_id_snapshot'
                """
            )
        ).scalar_one()

        if int(snapshot_col_cnt or 0) == 0:
            db.execute(text("""
                ALTER TABLE generated_schedules
                    ADD COLUMN professor_id_snapshot INT NULL AFTER offering_id,
                    ADD COLUMN professor_name_snapshot VARCHAR(200) NULL AFTER professor_id_snapshot,
                    ADD COLUMN course_code_snapshot VARCHAR(20) NULL AFTER professor_name_snapshot,
                    ADD COLUMN course_name_snapshot VARCHAR(200) NULL AFTER course_code_snapshot,
                    ADD COLUMN section_id_snapshot VARCHAR(10) NULL AFTER course_name_snapshot,
                    ADD INDEX idx_professor_snapshot (professor_id_snapshot)
            """))
            db.commit()
            logger.info("Applied schema patch: added generated_schedules snapshot columns")
            
            # Backfill existing records with current data
            db.execute(text("""
                UPDATE generated_schedules gs
                JOIN course_offerings co ON gs.offering_id = co.offering_id
                JOIN courses c ON co.course_id = c.course_id
                LEFT JOIN professors p ON co.professor_id = p.professor_id
                SET 
                    gs.professor_id_snapshot = co.professor_id,
                    gs.professor_name_snapshot = CASE 
                        WHEN p.professor_id IS NOT NULL 
                        THEN CONCAT(p.last_name, ', ', p.first_name) 
                        ELSE NULL 
                    END,
                    gs.course_code_snapshot = c.course_code,
                    gs.course_name_snapshot = c.course_name,
                    gs.section_id_snapshot = co.section_id
                WHERE gs.professor_id_snapshot IS NULL
            """))
            db.commit()
            logger.info("Applied schema patch: backfilled existing generated_schedules with snapshot data")

        # Create course_rooms table if missing (introduced 2026-01 updates).
        # Allows users to assign specific rooms to courses for scheduling.
        course_rooms_exists = db.execute(
            text(
                """
                SELECT COUNT(*)
                FROM INFORMATION_SCHEMA.TABLES
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'course_rooms'
                """
            )
        ).scalar_one()

        if int(course_rooms_exists or 0) == 0:
            db.execute(text("""
                CREATE TABLE course_rooms (
                    course_room_id INT AUTO_INCREMENT PRIMARY KEY,
                    course_id INT NOT NULL,
                    room_id INT NOT NULL,
                    meeting_type ENUM('lecture', 'lab', 'any') NOT NULL DEFAULT 'any',
                    is_preferred BOOLEAN DEFAULT FALSE,
                    priority INT DEFAULT 0,
                    notes TEXT,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                    CONSTRAINT fk_course_room_course FOREIGN KEY (course_id) 
                        REFERENCES courses(course_id) ON DELETE CASCADE,
                    CONSTRAINT fk_course_room_room FOREIGN KEY (room_id) 
                        REFERENCES rooms(room_id) ON DELETE CASCADE,
                    CONSTRAINT unique_course_room_type UNIQUE (course_id, room_id, meeting_type),
                    INDEX idx_course_room_course (course_id),
                    INDEX idx_course_room_room (room_id),
                    INDEX idx_course_room_meeting_type (meeting_type)
                )
            """))
            db.commit()
            logger.info("Applied schema patch: created course_rooms table")

        # Create department_groups table if missing (introduced 2026-03 updates).
        dept_groups_exists = db.execute(
            text(
                """
                SELECT COUNT(*)
                FROM INFORMATION_SCHEMA.TABLES
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'department_groups'
                """
            )
        ).scalar_one()

        if int(dept_groups_exists or 0) == 0:
            db.execute(text("""
                CREATE TABLE department_groups (
                    group_id VARCHAR(20) PRIMARY KEY,
                    group_code VARCHAR(20) NOT NULL UNIQUE,
                    group_name VARCHAR(150) NOT NULL,
                    description TEXT,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
            """))
            db.commit()
            logger.info("Applied schema patch: created department_groups table")

        # Add departments.department_group_id FK if missing.
        dept_group_fk_cnt = db.execute(
            text(
                """
                SELECT COUNT(*)
                FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'departments'
                  AND COLUMN_NAME = 'department_group_id'
                """
            )
        ).scalar_one()

        if int(dept_group_fk_cnt or 0) == 0:
            db.execute(text("ALTER TABLE departments ADD COLUMN department_group_id VARCHAR(20) NULL"))
            db.execute(text("ALTER TABLE departments ADD INDEX idx_department_group (department_group_id)"))
            db.execute(text("""
                ALTER TABLE departments
                ADD CONSTRAINT fk_dept_group
                FOREIGN KEY (department_group_id) REFERENCES department_groups(group_id) ON DELETE SET NULL
            """))
            db.commit()
            logger.info("Applied schema patch: added departments.department_group_id")

        # Create course_offering_professors table if missing (introduced 2026-01 updates).
        # Provides explicit eligible-professor lists per offering (used by HC10).
        offering_profs_exists = db.execute(
            text(
                """
                SELECT COUNT(*)
                FROM INFORMATION_SCHEMA.TABLES
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'course_offering_professors'
                """
            )
        ).scalar_one()

        if int(offering_profs_exists or 0) == 0:
            db.execute(
                text(
                    """
                    CREATE TABLE course_offering_professors (
                      offering_professor_id INT AUTO_INCREMENT PRIMARY KEY,
                      offering_id INT NOT NULL,
                      professor_id INT NOT NULL,
                      created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                      CONSTRAINT fk_offering_prof_offering
                        FOREIGN KEY (offering_id) REFERENCES course_offerings(offering_id) ON DELETE CASCADE,
                      CONSTRAINT fk_offering_prof_professor
                        FOREIGN KEY (professor_id) REFERENCES professors(professor_id) ON DELETE RESTRICT,
                      UNIQUE KEY unique_offering_professor (offering_id, professor_id),
                      INDEX idx_offering (offering_id),
                      INDEX idx_professor (professor_id)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                    """
                )
            )
            db.commit()
            logger.info("Applied schema patch: created course_offering_professors table")

        # Backfill eligible-professor rows from existing fixed assignments.
        # This prevents existing offerings from showing HC10 violations after the feature is introduced.
        try:
            db.execute(
                text(
                    """
                    INSERT IGNORE INTO course_offering_professors (offering_id, professor_id)
                    SELECT co.offering_id, co.professor_id
                    FROM course_offerings co
                    WHERE co.professor_id IS NOT NULL
                    """
                )
            )
            db.commit()
        except Exception:
            db.rollback()

    except Exception as exc:
        db.rollback()
        logger.warning("Schema patch skipped/failed: %s", exc)
    finally:
        db.close()


@app.on_event("startup")
def _auto_seed_on_startup() -> None:
    """Seed the database on first startup (empty DB).

    This makes a fresh clone + `docker compose up` work on other devices without
    requiring a manual `seed` service/profile.

    Controlled via env vars:
    - AUTO_SEED_ON_STARTUP: default "0" (disabled)
    - AUTO_SEED_SNAPSHOT_PATH: default "<repo_root>/backend/seed_data/final_seed_snapshot.json"
    - AUTO_SEED_PURGE_ALL: default "0" (DANGEROUS: purges ALL tables before seeding)
    """

    enabled = (os.getenv("AUTO_SEED_ON_STARTUP", "0") or "0").strip().lower() in {"1", "true", "yes"}
    if not enabled:
        return

    repo_root = Path(__file__).resolve().parents[2]
    default_snapshot_path = repo_root / "backend" / "seed_data" / "final_seed_snapshot.json"
    snapshot_path = Path(os.getenv("AUTO_SEED_SNAPSHOT_PATH", str(default_snapshot_path))).resolve()

    if not snapshot_path.exists():
        logger.warning("AUTO_SEED_ON_STARTUP is enabled but snapshot file not found: %s", snapshot_path)
        return

    purge_all_enabled = (os.getenv("AUTO_SEED_PURGE_ALL", "0") or "0").strip().lower() in {"1", "true", "yes"}

    db = SessionLocal()
    try:
        # Only seed if the DB is empty, unless explicitly told to purge.
        has_any_department = db.query(models.Department.department_id).limit(1).first() is not None
        if has_any_department and not purge_all_enabled:
            return

        # Prevent concurrent seed attempts (e.g., multiple workers/containers).
        try:
            got_lock = db.execute(text("SELECT GET_LOCK('sp_research_auto_seed', 60)")).scalar_one_or_none()
        except Exception:
            got_lock = 1

        if int(got_lock or 0) != 1:
            logger.warning("AUTO_SEED_ON_STARTUP: could not acquire seed lock; skipping")
            return

        # Re-check after acquiring lock.
        has_any_department = db.query(models.Department.department_id).limit(1).first() is not None
        if has_any_department and not purge_all_enabled:
            return

        if purge_all_enabled:
            logger.warning("AUTO_SEED_ON_STARTUP: purging ALL tables before seeding (AUTO_SEED_PURGE_ALL=1)")
            from sqlalchemy import text as _text

            db.execute(_text("SET FOREIGN_KEY_CHECKS=0"))
            tables = db.execute(
                _text(
                    """
                    SELECT TABLE_NAME
                    FROM INFORMATION_SCHEMA.TABLES
                    WHERE TABLE_SCHEMA = DATABASE()
                      AND TABLE_TYPE = 'BASE TABLE'
                    ORDER BY TABLE_NAME
                    """
                )
            ).fetchall()
            for (tname,) in tables:
                safe = str(tname).replace("`", "")
                db.execute(_text(f"TRUNCATE TABLE `{safe}`"))
            db.execute(_text("SET FOREIGN_KEY_CHECKS=1"))
            db.commit()

        logger.info("AUTO_SEED_ON_STARTUP: seeding DB from snapshot %s", snapshot_path)
        from seed_snapshot import apply_seed_snapshot

        apply_seed_snapshot(in_path=snapshot_path, purge=purge_all_enabled)
        db.commit()
        logger.info("AUTO_SEED_ON_STARTUP: seed completed")
    except Exception:
        logger.exception("AUTO_SEED_ON_STARTUP: failed")
    finally:
        try:
            db.execute(text("SELECT RELEASE_LOCK('sp_research_auto_seed')"))
            db.commit()
        except Exception:
            pass
        db.close()


@app.on_event("startup")
def _fail_leftover_running_solver_runs_on_startup() -> None:
    """BackgroundTasks are not durable across restarts.

    If the backend process/container restarts while a solver run is marked as 'running',
    that run will not continue executing and would otherwise block new runs.
    """

    import os
    from datetime import datetime

    enabled = os.getenv("SOLVER_FAIL_RUNNING_ON_STARTUP", "1").strip().lower() not in {"0", "false", "no"}
    if not enabled:
        return

    db = SessionLocal()
    try:
        running = (
            db.query(models.SolverRun)
            .filter(models.SolverRun.status == "running")
            .order_by(models.SolverRun.solver_run_id.desc())
            .all()
        )
        if not running:
            return

        now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S UTC")
        for run in running:
            run.status = "failed"
            prefix = f"Backend restarted at {now}. "
            msg = "Previous solver run was left in 'running' and has been marked as failed." \
                  " Re-run the solver."
            run.error_message = (prefix + msg)

        db.commit()
        logger.warning("Marked %s leftover 'running' solver run(s) as failed on startup", len(running))
    except Exception as exc:
        try:
            db.rollback()
        except Exception:
            pass
        logger.warning("Failed to reconcile leftover running solver runs on startup: %s", exc)
    finally:
        try:
            db.close()
        except Exception:
            pass


@app.on_event("startup")
def _ensure_violation_rules_on_startup() -> None:
    """Upsert required violation rules so validators can always resolve HC*/SC* codes."""
    try:
        from ensure_violation_rules import REQUIRED_RULES  # type: ignore
    except Exception:
        return

    db = SessionLocal()
    try:
        legacy_hc19 = (
            db.query(models.ViolationRule)
            .filter(models.ViolationRule.rule_code == "HC19")
            .first()
        )
        legacy_hc19_enabled: bool | None = None
        if legacy_hc19 is not None:
            try:
                legacy_hc19_enabled = bool(getattr(legacy_hc19, "enabled"))
            except Exception:
                legacy_hc19_enabled = None

        # Remove deprecated HC19 so it no longer appears in Violation Rules.
        # If HC19 existed, carry its enabled state forward into HC20 when HC20
        # is being created for the first time.
        db.query(models.ViolationRule).filter(models.ViolationRule.rule_code == "HC19").delete(synchronize_session=False)

        for rule_data in REQUIRED_RULES:
            existing = (
                db.query(models.ViolationRule)
                .filter(models.ViolationRule.rule_code == rule_data["rule_code"])
                .first()
            )
            if existing:
                # Allow specific policy text changes to take effect on startup.
                # (Used for rules whose wording is maintained in code.)
                if existing.rule_code in ("HC10", "HC11", "HC20", "SC5", "SC6", "SC7"):
                    existing.rule_name = rule_data.get("rule_name") or existing.rule_name
                    existing.constraint_type = rule_data.get("constraint_type") or existing.constraint_type
                    existing.description = rule_data.get("description") or existing.description
                    if existing.rule_code == "HC11":
                        existing.enabled = False
                    if existing.rule_code in ("HC10", "HC11", "HC20", "SC6", "SC7"):
                        # Keep code-defined penalties aligned with canonical rule definitions.
                        existing.penalty_points = rule_data.get("penalty_points")
                elif existing.rule_code == "SC4":
                    # Keep SC4 canonical fields in sync with the canonical rule definition.
                    existing.rule_name = rule_data.get("rule_name") or existing.rule_name
                    existing.constraint_type = rule_data.get("constraint_type") or existing.constraint_type
                    existing.description = rule_data.get("description") or existing.description
                    existing.penalty_points = rule_data.get("penalty_points")
                else:
                    existing.rule_name = existing.rule_name or rule_data.get("rule_name")
                    existing.constraint_type = existing.constraint_type or rule_data.get("constraint_type")
                    existing.description = existing.description or rule_data.get("description")
                if existing.penalty_points is None:
                    existing.penalty_points = rule_data.get("penalty_points")
            else:
                create_payload = dict(rule_data)
                if create_payload.get("rule_code") == "HC20" and legacy_hc19_enabled is not None:
                    create_payload["enabled"] = legacy_hc19_enabled
                db.add(models.ViolationRule(**create_payload))

        db.commit()
    except Exception as exc:
        # If the DB isn't up yet (or schema isn't applied), don't crash the whole API.
        try:
            db.rollback()
        except Exception:
            pass
        logger.warning("Skipping violation rule upsert on startup: %s", exc)
    finally:
        db.close()

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
