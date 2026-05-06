"""Create/apply a seed snapshot from the current database.

Goal
- Capture the *current* backend DB state (master data + offerings + constraints)
  into a deterministic JSON file.
- Replay that JSON into a fresh DB as the "final" seed.

This intentionally excludes solver output tables by default (solver_runs,
manual_uploads, generated_schedules, schedule_violations, unmatched_solver_entries)
so seeding stays clean and reproducible.

Usage (repo root):
  python backend/seed_snapshot.py export --out backend/seed_data/final_seed_snapshot.json
  python backend/seed_snapshot.py apply  --in  backend/seed_data/final_seed_snapshot.json --purge

DB connection uses the same env vars as the backend:
  DB_HOST, DB_PORT, DB_USER, DB_PASSWORD, DB_NAME

For Docker Compose (default mapping), you likely want DB_PORT=3307 on Windows host.
"""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import asdict, dataclass
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable


def _to_jsonable(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, time):
        return value.isoformat(timespec="seconds")
    return str(value)


def _dump_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False, default=_to_jsonable)


def _load_json(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


@dataclass(frozen=True)
class TimeslotKey:
    day_of_week: str
    start_time: str  # HH:MM:SS
    end_time: str  # HH:MM:SS


def _timeslot_key(day_of_week: str, start_time: time, end_time: time) -> TimeslotKey:
    return TimeslotKey(
        day_of_week=day_of_week,
        start_time=start_time.isoformat(timespec="seconds"),
        end_time=end_time.isoformat(timespec="seconds"),
    )


def export_seed_snapshot(*, out_path: Path, include_solver_outputs: bool = False) -> dict:
    # Import locally to keep this module fast to import and to respect env vars.
    from app.database import SessionLocal
    from app import models

    db = SessionLocal()
    try:
        payload: dict[str, Any] = {
            "meta": {
                "exported_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
                "include_solver_outputs": bool(include_solver_outputs),
                "db": {
                    "host": os.getenv("DB_HOST"),
                    "port": os.getenv("DB_PORT"),
                    "name": os.getenv("DB_NAME"),
                    "user": os.getenv("DB_USER"),
                },
            },
            "departments": [],
            "department_groups": [],
            "timeslots": [],
            "custodians": [],
            "rooms": [],
            "room_department": [],
            "professors": [],
            "professor_departments": [],
            "professor_timeslots": [],
            "courses": [],
            "course_departments": [],
            "course_rooms": [],
            "course_timeslots": [],
            "course_offerings": [],
            "course_offering_professors": [],
            "violation_rules": [],
        }

        # Master tables
        for dg in db.query(models.DepartmentGroup).order_by(models.DepartmentGroup.group_id.asc()).all():
            payload["department_groups"].append(
                {
                    "group_id": dg.group_id,
                    "group_code": dg.group_code,
                    "group_name": dg.group_name,
                    "description": dg.description,
                }
            )

        for d in db.query(models.Department).order_by(models.Department.department_id.asc()).all():
            payload["departments"].append(
                {
                    "department_id": d.department_id,
                    "department_code": d.department_code,
                    "department_name": d.department_name,
                    "description": d.description,
                    "department_group_id": d.department_group_id,
                }
            )

        for t in (
            db.query(models.Timeslot)
            .order_by(models.Timeslot.day_of_week.asc(), models.Timeslot.start_time.asc(), models.Timeslot.end_time.asc())
            .all()
        ):
            payload["timeslots"].append(
                {
                    **asdict(_timeslot_key(t.day_of_week, t.start_time, t.end_time)),
                    "duration_hours": float(t.duration_hours) if t.duration_hours is not None else None,
                    "is_blocked": bool(t.is_blocked),
                    "notes": t.notes,
                }
            )

        custodians = (
            db.query(models.Custodian)
            .order_by(models.Custodian.employee_id.asc())
            .all()
        )
        for c in custodians:
            payload["custodians"].append(
                {
                    "employee_id": c.employee_id,
                    "first_name": c.first_name,
                    "last_name": c.last_name,
                    "department_id": c.department_id,
                    "work_start_time": c.work_start_time.isoformat(timespec="seconds") if c.work_start_time else None,
                    "work_end_time": c.work_end_time.isoformat(timespec="seconds") if c.work_end_time else None,
                    "max_daily_hours": float(c.max_daily_hours) if c.max_daily_hours is not None else None,
                    "notes": c.notes,
                }
            )

        custodian_by_id = {c.custodian_id: c.employee_id for c in custodians}

        rooms = db.query(models.Room).order_by(models.Room.room_code.asc()).all()
        for r in rooms:
            payload["rooms"].append(
                {
                    "room_code": r.room_code,
                    "room_name": r.room_name,
                    "capacity": int(r.capacity) if r.capacity is not None else None,
                    "is_lab": bool(r.is_lab),
                    "custodian_employee_id": custodian_by_id.get(r.custodian_id) if r.custodian_id else None,
                    "notes": r.notes,
                }
            )

        room_by_id = {r.room_id: r.room_code for r in rooms}

        for rd in (
            db.query(models.RoomDepartment)
            .join(models.Room, models.RoomDepartment.room_id == models.Room.room_id)
            .order_by(models.Room.room_code.asc(), models.RoomDepartment.department_id.asc())
            .all()
        ):
            payload["room_department"].append(
                {
                    "room_code": room_by_id.get(rd.room_id),
                    "department_id": rd.department_id,
                    "is_primary": bool(rd.is_primary),
                }
            )

        professors = db.query(models.Professor).order_by(models.Professor.employee_id.asc()).all()
        for p in professors:
            payload["professors"].append(
                {
                    "employee_id": p.employee_id,
                    "first_name": p.first_name,
                    "last_name": p.last_name,
                    "department_id": p.department_id,
                    "max_teaching_units": int(p.max_teaching_units) if p.max_teaching_units is not None else None,
                    "min_teaching_units": int(p.min_teaching_units) if p.min_teaching_units is not None else None,
                    "max_consecutive_classes": int(p.max_consecutive_classes) if p.max_consecutive_classes is not None else None,
                    "notes": p.notes,
                }
            )

        for pd in (
            db.query(models.ProfessorDepartment)
            .join(models.Professor, models.ProfessorDepartment.professor_id == models.Professor.professor_id)
            .order_by(models.Professor.employee_id.asc(), models.ProfessorDepartment.department_id.asc())
            .all()
        ):
            payload["professor_departments"].append(
                {
                    "professor_employee_id": professor_emp_by_id.get(pd.professor_id),
                    "department_id": pd.department_id,
                    "is_primary": bool(pd.is_primary),
                }
            )

        professor_emp_by_id = {p.professor_id: p.employee_id for p in professors}

        # Lookup map for timeslots so we can export constraint mappings cleanly.
        timeslots = db.query(models.Timeslot).all()
        timeslot_key_by_id = {
            t.timeslot_id: asdict(_timeslot_key(t.day_of_week, t.start_time, t.end_time)) for t in timeslots
        }

        for pt in (
            db.query(models.ProfessorTimeslot)
            .order_by(models.ProfessorTimeslot.professor_id.asc(), models.ProfessorTimeslot.timeslot_id.asc())
            .all()
        ):
            payload["professor_timeslots"].append(
                {
                    "professor_employee_id": professor_emp_by_id.get(pt.professor_id),
                    "timeslot": timeslot_key_by_id.get(pt.timeslot_id),
                    "constraint_type": pt.constraint_type,
                    "notes": pt.notes,
                }
            )

        # ------------------------------------------------------------------
        # Courses (+ department-aware course_code remapping)
        #
        # The live DB schema (2026-01) allows the same `course_code` to exist in
        # multiple departments (or multiple course rows).
        #
        # However, the seed snapshot APPLY logic uses `course_code` as the unique
        # key (no course_id in JSON). To keep the seed loadable and deterministic,
        # we export a department-suffixed code when a base code is ambiguous.
        # Example: QECC101-CPE, QECC101-ECE.
        #
        # This matches the earlier "split_shared_courses" approach, but done
        # directly at export-time so the exported seed always works.
        # ------------------------------------------------------------------

        courses = db.query(models.Course).order_by(models.Course.course_code.asc(), models.Course.course_id.asc()).all()

        # course_id -> set(department_id)
        course_depts = (
            db.query(models.CourseDepartment)
            .order_by(models.CourseDepartment.course_id.asc(), models.CourseDepartment.department_id.asc())
            .all()
        )
        dept_ids_by_course_id: dict[int, set[str]] = {}
        for cd in course_depts:
            dept_ids_by_course_id.setdefault(int(cd.course_id), set()).add(str(cd.department_id))

        # Fallback: infer dept_ids via offerings if CourseDepartment rows are missing.
        offering_rows = (
            db.query(models.CourseOffering.course_id, models.CourseOffering.department_id)
            .order_by(models.CourseOffering.course_id.asc())
            .all()
        )
        offering_depts_by_course_id: dict[int, set[str]] = {}
        for course_id, dept_id in offering_rows:
            if course_id is None or not dept_id:
                continue
            offering_depts_by_course_id.setdefault(int(course_id), set()).add(str(dept_id))

        # Determine ambiguous base codes.
        ids_by_code: dict[str, set[int]] = {}
        for c in courses:
            ids_by_code.setdefault(str(c.course_code), set()).add(int(c.course_id))

        ambiguous_codes: set[str] = set()
        for code, ids in ids_by_code.items():
            if len(ids) > 1:
                ambiguous_codes.add(code)
                continue
            # Even a single course row can map to multiple departments.
            only_id = next(iter(ids))
            dept_ids = dept_ids_by_course_id.get(int(only_id)) or offering_depts_by_course_id.get(int(only_id)) or set()
            if len(dept_ids) > 1:
                ambiguous_codes.add(code)

        # Remap: (course_id, department_id) -> exported course_code
        code_remap: dict[tuple[int, str], str] = {}

        exported_courses: list[dict[str, Any]] = []
        for c in courses:
            base_code = str(c.course_code)
            course_id = int(c.course_id)

            dept_ids = dept_ids_by_course_id.get(course_id) or offering_depts_by_course_id.get(course_id) or set()

            if base_code in ambiguous_codes:
                # Export one course entry per department.
                if not dept_ids:
                    # Last-resort: keep base code (may produce duplicates), but still export.
                    exported_courses.append(
                        {
                            "course_code": base_code,
                            "course_name": c.course_name,
                            "year_level": int(c.year_level) if c.year_level is not None else None,
                            "is_lab": bool(c.is_lab),
                            "units": int(c.units) if c.units is not None else None,
                            "pay_units": int(c.pay_units) if c.pay_units is not None else None,
                            "lecture_hours": int(c.lecture_hours) if c.lecture_hours is not None else None,
                            "lab_hours": int(c.lab_hours) if c.lab_hours is not None else None,
                            "description": c.description,
                            "original_code": base_code,
                        }
                    )
                else:
                    for dept_id in sorted(dept_ids):
                        new_code = f"{base_code}-{dept_id}"
                        code_remap[(course_id, str(dept_id))] = new_code
                        exported_courses.append(
                            {
                                "course_code": new_code,
                                "course_name": c.course_name,
                                "year_level": int(c.year_level) if c.year_level is not None else None,
                                "is_lab": bool(c.is_lab),
                                "units": int(c.units) if c.units is not None else None,
                                "pay_units": int(c.pay_units) if c.pay_units is not None else None,
                                "lecture_hours": int(c.lecture_hours) if c.lecture_hours is not None else None,
                                "lab_hours": int(c.lab_hours) if c.lab_hours is not None else None,
                                "description": c.description,
                                "original_code": base_code,
                            }
                        )
            else:
                exported_courses.append(
                    {
                        "course_code": base_code,
                        "course_name": c.course_name,
                        "year_level": int(c.year_level) if c.year_level is not None else None,
                        "is_lab": bool(c.is_lab),
                        "units": int(c.units) if c.units is not None else None,
                        "pay_units": int(c.pay_units) if c.pay_units is not None else None,
                        "lecture_hours": int(c.lecture_hours) if c.lecture_hours is not None else None,
                        "lab_hours": int(c.lab_hours) if c.lab_hours is not None else None,
                        "description": c.description,
                    }
                )
                # Non-ambiguous: map all known dept_ids to the base code.
                for dept_id in sorted(dept_ids):
                    code_remap[(course_id, str(dept_id))] = base_code

        payload["courses"] = exported_courses

        def _course_code_for(course_id: int, dept_id: str | None) -> str | None:
            try:
                cid = int(course_id)
            except Exception:
                return None
            dept = str(dept_id) if dept_id else ""
            if dept:
                if (cid, dept) in code_remap:
                    return code_remap[(cid, dept)]
            # Fallback: prefer a non-department mapping if it exists.
            try:
                base = next((cc for (c_id, _d), cc in code_remap.items() if int(c_id) == cid), None)
                if base:
                    return base
            except Exception:
                pass
            # Last resort: use the raw course_code.
            try:
                return str(next(c.course_code for c in courses if int(c.course_id) == cid))
            except Exception:
                return None

        for cd in course_depts:
            payload["course_departments"].append(
                {
                    "course_code": _course_code_for(int(cd.course_id), str(cd.department_id)),
                    "department_id": cd.department_id,
                    "is_primary": bool(cd.is_primary),
                }
            )

        # Build a convenient course_id -> list of exported codes (used to duplicate constraints).
        exported_codes_by_course_id: dict[int, list[str]] = {}
        for (cid, _dept), code in code_remap.items():
            exported_codes_by_course_id.setdefault(int(cid), []).append(str(code))

        for cr in (
            db.query(models.CourseRoom)
            .order_by(models.CourseRoom.course_id.asc(), models.CourseRoom.room_id.asc(), models.CourseRoom.meeting_type.asc())
            .all()
        ):
            # If a course was exported as multiple department-suffixed codes, duplicate
            # room preferences/constraints for each exported code.
            codes = exported_codes_by_course_id.get(int(cr.course_id)) or []
            if not codes:
                base = _course_code_for(int(cr.course_id), None)
                if base:
                    codes = [base]
            for code in sorted(set(codes)):
                payload["course_rooms"].append(
                    {
                        "course_code": code,
                        "room_code": room_by_id.get(cr.room_id),
                        "meeting_type": cr.meeting_type,
                        "is_preferred": bool(cr.is_preferred),
                        "priority": int(cr.priority) if cr.priority is not None else 0,
                        "notes": cr.notes,
                    }
                )

        for ct in (
            db.query(models.CourseTimeslot)
            .order_by(models.CourseTimeslot.course_id.asc(), models.CourseTimeslot.timeslot_id.asc(), models.CourseTimeslot.meeting_type.asc())
            .all()
        ):
            codes = exported_codes_by_course_id.get(int(ct.course_id)) or []
            if not codes:
                base = _course_code_for(int(ct.course_id), None)
                if base:
                    codes = [base]
            for code in sorted(set(codes)):
                payload["course_timeslots"].append(
                    {
                        "course_code": code,
                        "timeslot": timeslot_key_by_id.get(ct.timeslot_id),
                        "meeting_type": ct.meeting_type,
                        "is_required": bool(ct.is_required),
                    }
                )

        offerings = (
            db.query(models.CourseOffering)
            .order_by(
                models.CourseOffering.academic_year.asc(),
                models.CourseOffering.semester.asc(),
                models.CourseOffering.section_id.asc(),
                models.CourseOffering.course_id.asc(),
            )
            .all()
        )
        for o in offerings:
            payload["course_offerings"].append(
                {
                    "course_code": _course_code_for(int(o.course_id), str(o.department_id)),
                    "academic_year": int(o.academic_year),
                    "semester": int(o.semester),
                    "section_id": o.section_id,
                    "department_id": o.department_id,
                    "professor_employee_id": professor_emp_by_id.get(o.professor_id) if o.professor_id else None,
                    "is_professor_locked": bool(o.is_professor_locked),
                    "locked_lecture_room_code": room_by_id.get(o.locked_lecture_room_id) if o.locked_lecture_room_id else None,
                    "locked_lab_room_code": room_by_id.get(o.locked_lab_room_id) if o.locked_lab_room_id else None,
                    "locked_lecture_timeslot": timeslot_key_by_id.get(o.locked_lecture_timeslot_id) if o.locked_lecture_timeslot_id else None,
                    "locked_lab_timeslot": timeslot_key_by_id.get(o.locked_lab_timeslot_id) if o.locked_lab_timeslot_id else None,
                    "lecture_pattern": o.lecture_pattern,
                    "lab_pattern": o.lab_pattern,
                    "curriculum_note": o.curriculum_note,
                    "expected_student_count": int(o.expected_student_count) if o.expected_student_count is not None else None,
                    "notes": o.notes,
                }
            )

        # Eligible professors per offering (course_offering_professors)
        offering_by_id = {int(o.offering_id): o for o in offerings if o.offering_id is not None}
        cop_rows = (
            db.query(models.CourseOfferingProfessor)
            .order_by(models.CourseOfferingProfessor.offering_id.asc(), models.CourseOfferingProfessor.professor_id.asc())
            .all()
        )
        for cop in cop_rows:
            off = offering_by_id.get(int(cop.offering_id)) if cop.offering_id is not None else None
            if off is None:
                continue
            payload["course_offering_professors"].append(
                {
                    "course_code": _course_code_for(int(off.course_id), str(off.department_id)),
                    "academic_year": int(off.academic_year),
                    "semester": int(off.semester),
                    "section_id": off.section_id,
                    "department_id": off.department_id,
                    "professor_employee_id": professor_emp_by_id.get(int(cop.professor_id)) if cop.professor_id else None,
                }
            )

        rules = db.query(models.ViolationRule).order_by(models.ViolationRule.rule_code.asc()).all()
        for r in rules:
            payload["violation_rules"].append(
                {
                    "rule_code": r.rule_code,
                    "rule_name": r.rule_name,
                    "constraint_type": r.constraint_type,
                    "enabled": bool(r.enabled),
                    "penalty_points": int(r.penalty_points) if r.penalty_points is not None else 0,
                    "description": r.description,
                }
            )

        if include_solver_outputs:
            # Keep this intentionally minimal (counts + a marker), because solver output can be large.
            payload["solver_outputs"] = {
                "solver_runs": db.query(models.SolverRun).count(),
                "generated_schedules": db.query(models.GeneratedSchedule).count(),
                "schedule_violations": db.query(models.ScheduleViolation).count(),
                "manual_schedule_uploads": db.query(models.ManualScheduleUpload).count(),
                "unmatched_solver_entries": db.query(models.UnmatchedSolverEntry).count(),
            }

        _dump_json(out_path, payload)
        return payload
    finally:
        db.close()


def _purge_seeded_tables(db) -> None:
    # Import locally to avoid import-time DB work.
    from app import models

    # Delete in FK-safe order.
    db.query(models.ScheduleViolation).delete(synchronize_session=False)
    db.query(models.GeneratedSchedule).delete(synchronize_session=False)
    db.query(models.UnmatchedSolverEntry).delete(synchronize_session=False)
    db.query(models.ManualScheduleUpload).delete(synchronize_session=False)
    db.query(models.SolverRun).delete(synchronize_session=False)

    db.query(models.CourseTimeslot).delete(synchronize_session=False)
    db.query(models.ProfessorTimeslot).delete(synchronize_session=False)
    db.query(models.CourseRoom).delete(synchronize_session=False)
    db.query(models.CourseOfferingProfessor).delete(synchronize_session=False)

    db.query(models.CourseOffering).delete(synchronize_session=False)
    db.query(models.CourseDepartment).delete(synchronize_session=False)
    db.query(models.RoomDepartment).delete(synchronize_session=False)

    db.query(models.Course).delete(synchronize_session=False)
    db.query(models.Professor).delete(synchronize_session=False)
    db.query(models.Room).delete(synchronize_session=False)
    db.query(models.Custodian).delete(synchronize_session=False)
    db.query(models.Timeslot).delete(synchronize_session=False)
    db.query(models.Department).delete(synchronize_session=False)
    if hasattr(models, 'DepartmentGroup'):
        db.query(models.DepartmentGroup).delete(synchronize_session=False)

    db.query(models.ViolationRule).delete(synchronize_session=False)

    db.flush()


def _ensure_seed_schema(db) -> None:
    """Best-effort schema patching for older MySQL volumes.

    Docker Compose only applies `database/schema.sql` the first time the DB volume is created.
    When users pull new code with an existing volume, missing columns can break both seeding
    and normal API queries.
    """

    # Import locally to avoid import-time DB work.
    from sqlalchemy import text

    # Ensure courses.pay_units exists (introduced in older snapshots/migrations).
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
        # Backfill pay_units when missing.
        db.execute(text("UPDATE courses SET pay_units = units WHERE pay_units IS NULL"))
        db.commit()

    # Ensure course_offering_professors table exists (introduced 2026-01 updates).
    cop_exists = db.execute(
        text(
            """
            SELECT COUNT(*)
            FROM INFORMATION_SCHEMA.TABLES
            WHERE TABLE_SCHEMA = DATABASE()
              AND TABLE_NAME = 'course_offering_professors'
            """
        )
    ).scalar_one()
    if int(cop_exists or 0) == 0:
        db.execute(
            text(
                """
                CREATE TABLE course_offering_professors (
                  offering_professor_id INT AUTO_INCREMENT PRIMARY KEY,
                  offering_id INT NOT NULL,
                  professor_id INT NOT NULL,
                  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                  FOREIGN KEY (offering_id) REFERENCES course_offerings(offering_id) ON DELETE CASCADE,
                  FOREIGN KEY (professor_id) REFERENCES professors(professor_id) ON DELETE RESTRICT,
                  UNIQUE KEY unique_offering_professor (offering_id, professor_id),
                  INDEX idx_offering (offering_id),
                  INDEX idx_professor (professor_id)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                """
            )
        )
        db.commit()


def apply_seed_snapshot(*, in_path: Path, purge: bool) -> None:
    from app.database import SessionLocal
    from app import models

    snapshot = _load_json(in_path)

    db = SessionLocal()
    try:
        _ensure_seed_schema(db)

        if purge:
            _purge_seeded_tables(db)
            db.commit()

        # 0) Department Groups (before departments, since departments reference them)
        for dg in snapshot.get("department_groups", []):
            existing = db.query(models.DepartmentGroup).filter_by(group_id=dg["group_id"]).one_or_none()
            if existing is None:
                existing = models.DepartmentGroup(**{k: dg.get(k) for k in ["group_id", "group_code", "group_name", "description"]})
                db.add(existing)
            else:
                existing.group_code = dg.get("group_code")
                existing.group_name = dg.get("group_name")
                existing.description = dg.get("description")
        db.flush()

        # 1) Departments
        for d in snapshot.get("departments", []):
            existing = db.query(models.Department).filter_by(department_id=d["department_id"]).one_or_none()
            if existing is None:
                existing = models.Department(**{k: d.get(k) for k in ["department_id", "department_code", "department_name", "description", "department_group_id"]})
                db.add(existing)
            else:
                existing.department_code = d.get("department_code")
                existing.department_name = d.get("department_name")
                existing.description = d.get("description")
                existing.department_group_id = d.get("department_group_id")
        db.flush()

        # 2) Timeslots
        def parse_time(s: str | None) -> time | None:
            if not s:
                return None
            # HH:MM:SS
            return time.fromisoformat(s)

        for t in snapshot.get("timeslots", []):
            day = t["day_of_week"]
            start = parse_time(t["start_time"])
            end = parse_time(t["end_time"])
            if start is None or end is None:
                continue

            existing = (
                db.query(models.Timeslot)
                .filter_by(day_of_week=day, start_time=start, end_time=end)
                .one_or_none()
            )
            if existing is None:
                existing = models.Timeslot(
                    day_of_week=day,
                    start_time=start,
                    end_time=end,
                    duration_hours=t.get("duration_hours"),
                    is_blocked=bool(t.get("is_blocked", False)),
                    notes=t.get("notes"),
                )
                db.add(existing)
            else:
                existing.duration_hours = t.get("duration_hours")
                existing.is_blocked = bool(t.get("is_blocked", False))
                existing.notes = t.get("notes")
        db.flush()

        # Lookup maps
        timeslot_by_key: dict[tuple[str, str, str], models.Timeslot] = {
            (
                ts.day_of_week,
                ts.start_time.isoformat(timespec="seconds"),
                ts.end_time.isoformat(timespec="seconds"),
            ): ts
            for ts in db.query(models.Timeslot).all()
        }

        # 3) Custodians
        for c in snapshot.get("custodians", []):
            emp = c["employee_id"]
            existing = db.query(models.Custodian).filter_by(employee_id=emp).one_or_none()
            values = {
                "employee_id": emp,
                "first_name": c.get("first_name") or "Custodian",
                "last_name": c.get("last_name") or emp,
                "department_id": c.get("department_id"),
                "work_start_time": parse_time(c.get("work_start_time")) or time(8, 0),
                "work_end_time": parse_time(c.get("work_end_time")) or time(16, 0),
                "max_daily_hours": c.get("max_daily_hours") or 8.0,
                "notes": c.get("notes"),
            }
            if existing is None:
                db.add(models.Custodian(**values))
            else:
                for k, v in values.items():
                    setattr(existing, k, v)
        db.flush()

        cust_by_emp = {c.employee_id: c for c in db.query(models.Custodian).all()}

        # 4) Rooms
        for r in snapshot.get("rooms", []):
            code = r["room_code"]
            existing = db.query(models.Room).filter_by(room_code=code).one_or_none()
            cust_emp = r.get("custodian_employee_id")
            cust_id = cust_by_emp.get(cust_emp).custodian_id if cust_emp and cust_emp in cust_by_emp else None
            values = {
                "room_code": code,
                "room_name": r.get("room_name") or code,
                "capacity": int(r.get("capacity") or 0) or 1,
                "is_lab": bool(r.get("is_lab", False)),
                "custodian_id": cust_id,
                "notes": r.get("notes"),
            }
            if existing is None:
                db.add(models.Room(**values))
            else:
                for k, v in values.items():
                    setattr(existing, k, v)
        db.flush()

        room_by_code = {r.room_code: r for r in db.query(models.Room).all()}

        # 5) RoomDepartment
        for rd in snapshot.get("room_department", []):
            room = room_by_code.get(rd.get("room_code"))
            if room is None:
                continue
            dept_id = rd.get("department_id")
            if not dept_id:
                continue
            existing = (
                db.query(models.RoomDepartment)
                .filter_by(room_id=room.room_id, department_id=dept_id)
                .one_or_none()
            )
            if existing is None:
                db.add(models.RoomDepartment(room_id=room.room_id, department_id=dept_id, is_primary=bool(rd.get("is_primary", False))))
            else:
                existing.is_primary = bool(rd.get("is_primary", False))
        db.flush()

        # 6) Professors
        for p in snapshot.get("professors", []):
            emp = p["employee_id"]
            existing = db.query(models.Professor).filter_by(employee_id=emp).one_or_none()
            values = {
                "employee_id": emp,
                "first_name": p.get("first_name") or "Faculty",
                "last_name": p.get("last_name") or emp,
                "department_id": p.get("department_id"),
                "max_teaching_units": p.get("max_teaching_units") or 15,
                "min_teaching_units": p.get("min_teaching_units") or 0,
                "max_consecutive_classes": p.get("max_consecutive_classes") or 3,
                "notes": p.get("notes"),
            }
            if existing is None:
                db.add(models.Professor(**values))
            else:
                for k, v in values.items():
                    setattr(existing, k, v)
        db.flush()

        prof_by_emp = {p.employee_id: p for p in db.query(models.Professor).all()}

        # 6.5) ProfessorDepartment (many-to-many memberships)
        db.query(models.ProfessorDepartment).delete(synchronize_session=False)
        db.flush()

        professor_departments = snapshot.get("professor_departments", []) or []
        if professor_departments:
            for pd in professor_departments:
                prof_emp = pd.get("professor_employee_id")
                dept_id = pd.get("department_id")
                if not prof_emp or not dept_id:
                    continue
                prof = prof_by_emp.get(str(prof_emp))
                if prof is None:
                    continue
                db.add(
                    models.ProfessorDepartment(
                        professor_id=prof.professor_id,
                        department_id=str(dept_id),
                        is_primary=bool(pd.get("is_primary", False)),
                    )
                )
        else:
            # Backward-compatible fallback for snapshots without explicit memberships.
            for prof in prof_by_emp.values():
                if not prof.department_id:
                    continue
                db.add(
                    models.ProfessorDepartment(
                        professor_id=prof.professor_id,
                        department_id=str(prof.department_id),
                        is_primary=True,
                    )
                )
        db.flush()

        # 7) ProfessorTimeslot
        # Clear & re-add for deterministic idempotence.
        db.query(models.ProfessorTimeslot).delete(synchronize_session=False)
        db.flush()
        # Guard against duplicate (professor_id, timeslot_id) rows in snapshots.
        # The DB unique key ignores constraint_type, so we collapse conflicts here.
        constraint_priority = {
            "forbidden": 3,
            "fixed": 2,
            "preferred": 1,
        }
        best_prof_timeslot: dict[tuple[int, int], tuple[str, str | None]] = {}

        for pt in snapshot.get("professor_timeslots", []):
            prof_emp = pt.get("professor_employee_id")
            ts = pt.get("timeslot")
            if not prof_emp or not ts:
                continue
            prof = prof_by_emp.get(prof_emp)
            if prof is None:
                continue
            ts_obj = timeslot_by_key.get((ts.get("day_of_week"), ts.get("start_time"), ts.get("end_time")))
            if ts_obj is None:
                continue

            key = (int(prof.professor_id), int(ts_obj.timeslot_id))
            constraint_type = (pt.get("constraint_type") or "preferred").strip().lower()
            notes = pt.get("notes")

            existing = best_prof_timeslot.get(key)
            if existing is None:
                best_prof_timeslot[key] = (constraint_type, notes)
                continue

            existing_type, _ = existing
            if constraint_priority.get(constraint_type, 0) > constraint_priority.get(existing_type, 0):
                best_prof_timeslot[key] = (constraint_type, notes)

        for (professor_id, timeslot_id), (constraint_type, notes) in best_prof_timeslot.items():
            db.add(
                models.ProfessorTimeslot(
                    professor_id=professor_id,
                    timeslot_id=timeslot_id,
                    constraint_type=constraint_type or "preferred",
                    notes=notes,
                )
            )
        db.flush()

        # 8) Courses
        for c in snapshot.get("courses", []):
            code = c["course_code"]
            existing = db.query(models.Course).filter_by(course_code=code).one_or_none()
            values = {
                "course_code": code,
                "course_name": c.get("course_name") or code,
                "year_level": c.get("year_level") or 1,
                "is_lab": bool(c.get("is_lab", False)),
                "units": c.get("units") or 3,
                "pay_units": c.get("pay_units"),
                "lecture_hours": c.get("lecture_hours") or 0,
                "lab_hours": c.get("lab_hours") or 0,
                "description": c.get("description"),
            }
            if existing is None:
                db.add(models.Course(**values))
            else:
                for k, v in values.items():
                    setattr(existing, k, v)
        db.flush()

        course_by_code = {c.course_code: c for c in db.query(models.Course).all()}

        # 9) CourseDepartment
        db.query(models.CourseDepartment).delete(synchronize_session=False)
        db.flush()
        for cd in snapshot.get("course_departments", []):
            course = course_by_code.get(cd.get("course_code"))
            dept_id = cd.get("department_id")
            if course is None or not dept_id:
                continue
            db.add(models.CourseDepartment(course_id=course.course_id, department_id=dept_id, is_primary=bool(cd.get("is_primary", False))))
        db.flush()

        # 10) CourseRoom
        db.query(models.CourseRoom).delete(synchronize_session=False)
        db.flush()
        for cr in snapshot.get("course_rooms", []):
            course = course_by_code.get(cr.get("course_code"))
            room = room_by_code.get(cr.get("room_code"))
            if course is None or room is None:
                continue
            db.add(
                models.CourseRoom(
                    course_id=course.course_id,
                    room_id=room.room_id,
                    meeting_type=cr.get("meeting_type") or "any",
                    is_preferred=bool(cr.get("is_preferred", False)),
                    priority=int(cr.get("priority") or 0),
                    notes=cr.get("notes"),
                )
            )
        db.flush()

        # 11) CourseTimeslot
        db.query(models.CourseTimeslot).delete(synchronize_session=False)
        db.flush()
        for ct in snapshot.get("course_timeslots", []):
            course = course_by_code.get(ct.get("course_code"))
            ts = ct.get("timeslot")
            if course is None or not ts:
                continue
            ts_obj = timeslot_by_key.get((ts.get("day_of_week"), ts.get("start_time"), ts.get("end_time")))
            if ts_obj is None:
                continue
            db.add(
                models.CourseTimeslot(
                    course_id=course.course_id,
                    timeslot_id=ts_obj.timeslot_id,
                    meeting_type=ct.get("meeting_type") or "lecture",
                    is_required=bool(ct.get("is_required", False)),
                )
            )
        db.flush()

        # 12) Violation rules
        db.query(models.ViolationRule).delete(synchronize_session=False)
        db.flush()
        for r in snapshot.get("violation_rules", []):
            db.add(
                models.ViolationRule(
                    rule_code=r.get("rule_code"),
                    rule_name=r.get("rule_name"),
                    constraint_type=r.get("constraint_type"),
                    enabled=bool(r.get("enabled", True)),
                    penalty_points=int(r.get("penalty_points") or 0),
                    description=r.get("description"),
                )
            )
        db.flush()

        # 13) Offerings
        db.query(models.CourseOffering).delete(synchronize_session=False)
        db.flush()
        for o in snapshot.get("course_offerings", []):
            course = course_by_code.get(o.get("course_code"))
            if course is None:
                continue
            prof_emp = o.get("professor_employee_id")
            prof = prof_by_emp.get(prof_emp) if prof_emp else None

            locked_lecture_room = room_by_code.get(o.get("locked_lecture_room_code")) if o.get("locked_lecture_room_code") else None
            locked_lab_room = room_by_code.get(o.get("locked_lab_room_code")) if o.get("locked_lab_room_code") else None

            ll_ts = o.get("locked_lecture_timeslot")
            lb_ts = o.get("locked_lab_timeslot")
            locked_lecture_timeslot = timeslot_by_key.get((ll_ts.get("day_of_week"), ll_ts.get("start_time"), ll_ts.get("end_time"))) if ll_ts else None
            locked_lab_timeslot = timeslot_by_key.get((lb_ts.get("day_of_week"), lb_ts.get("start_time"), lb_ts.get("end_time"))) if lb_ts else None

            db.add(
                models.CourseOffering(
                    course_id=course.course_id,
                    professor_id=prof.professor_id if prof else None,
                    is_professor_locked=bool(o.get("is_professor_locked", True)),
                    locked_lecture_room_id=locked_lecture_room.room_id if locked_lecture_room else None,
                    locked_lab_room_id=locked_lab_room.room_id if locked_lab_room else None,
                    locked_lecture_timeslot_id=locked_lecture_timeslot.timeslot_id if locked_lecture_timeslot else None,
                    locked_lab_timeslot_id=locked_lab_timeslot.timeslot_id if locked_lab_timeslot else None,
                    lecture_pattern=o.get("lecture_pattern"),
                    lab_pattern=o.get("lab_pattern"),
                    department_id=o.get("department_id"),
                    curriculum_note=o.get("curriculum_note"),
                    academic_year=int(o.get("academic_year")),
                    semester=int(o.get("semester")),
                    section_id=o.get("section_id"),
                    expected_student_count=o.get("expected_student_count"),
                    notes=o.get("notes"),
                )
            )

        db.flush()

        # 14) Eligible professors per offering (course_offering_professors)
        # Clear & re-add for deterministic idempotence.
        db.query(models.CourseOfferingProfessor).delete(synchronize_session=False)
        db.flush()

        course_code_by_id: dict[int, str] = {int(c.course_id): str(c.course_code) for c in course_by_code.values() if c.course_id is not None}

        offering_by_key: dict[tuple[str, int, int, str, str], models.CourseOffering] = {}
        for off in db.query(models.CourseOffering).all():
            cc = course_code_by_id.get(int(off.course_id))
            if not cc:
                continue
            offering_by_key[(cc, int(off.academic_year), int(off.semester), str(off.section_id), str(off.department_id))] = off

        for cop in snapshot.get("course_offering_professors", []) or []:
            cc = str(cop.get("course_code") or "").strip()
            dept_id = str(cop.get("department_id") or "").strip()
            section_id = str(cop.get("section_id") or "").strip()
            ay = int(cop.get("academic_year") or 0)
            sem = int(cop.get("semester") or 0)
            prof_emp = cop.get("professor_employee_id")
            if not (cc and dept_id and section_id and ay and sem and prof_emp):
                continue

            off = offering_by_key.get((cc, ay, sem, section_id, dept_id))
            prof = prof_by_emp.get(str(prof_emp))
            if off is None or prof is None:
                continue
            db.add(models.CourseOfferingProfessor(offering_id=int(off.offering_id), professor_id=int(prof.professor_id)))

        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Export/apply a seed snapshot JSON")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_exp = sub.add_parser("export", help="Export current DB to a snapshot JSON")
    p_exp.add_argument("--out", dest="out", required=True)
    p_exp.add_argument("--include-solver-outputs", action="store_true")

    p_apply = sub.add_parser("apply", help="Apply snapshot JSON into the DB")
    p_apply.add_argument("--in", dest="inp", required=True)
    p_apply.add_argument("--purge", action="store_true")

    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    if args.cmd == "export":
        export_seed_snapshot(
            out_path=Path(args.out),
            include_solver_outputs=bool(getattr(args, "include_solver_outputs", False)),
        )
        return 0

    if args.cmd == "apply":
        apply_seed_snapshot(in_path=Path(args.inp), purge=bool(args.purge))
        return 0

    raise SystemExit(2)


if __name__ == "__main__":
    raise SystemExit(main())
