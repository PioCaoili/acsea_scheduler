"""
Schedule Viewing and Query API endpoints
"""
from fastapi import APIRouter, Depends, HTTPException, status, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from sqlalchemy import and_, or_
from typing import List, Optional

from io import BytesIO

import openpyxl

from app.database import get_db
from app import models, schemas
from app.validators import ViolationScorer
from app.auth import get_current_user, get_allowed_department_ids

router = APIRouter()


def _get_allowed_department_set(db: Session, current_user: models.User) -> set[str] | None:
    allowed = get_allowed_department_ids(db, current_user)
    if allowed is None:
        return None
    return {str(dep_id) for dep_id in allowed}


def _ensure_schedule_access(db: Session, current_user: models.User, schedule: models.GeneratedSchedule) -> None:
    allowed = _get_allowed_department_set(db, current_user)
    if allowed is None:
        return
    off = getattr(schedule, "offering", None)
    dep_id = str(getattr(off, "department_id", "") or "") if off is not None else ""
    if not dep_id or dep_id not in allowed:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Schedule is outside your department access")

# ============================================================================
# GENERATED_SCHEDULES - READ/QUERY ONLY
# ============================================================================

@router.get("", response_model=List[schemas.GeneratedScheduleResponse])
def list_schedules(
    skip: int = 0,
    limit: int = 100,
    academic_year: Optional[int] = Query(None),
    semester: Optional[int] = Query(None),
    schedule_source: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """Get all generated schedules with optional filters"""
    query = db.query(models.GeneratedSchedule)
    
    if academic_year is not None or semester is not None:
        query = query.join(models.CourseOffering)
        if academic_year is not None:
            query = query.filter(models.CourseOffering.academic_year == academic_year)
        if semester is not None:
            query = query.filter(models.CourseOffering.semester == semester)
    
    if schedule_source:
        query = query.filter(models.GeneratedSchedule.schedule_source == schedule_source)

    allowed = get_allowed_department_ids(db, current_user)
    if allowed is not None:
        query = query.join(models.CourseOffering, models.GeneratedSchedule.offering_id == models.CourseOffering.offering_id)
        query = query.filter(models.CourseOffering.department_id.in_(sorted(allowed)))
    
    schedules = query.offset(skip).limit(limit).all()
    return schedules


# ============================================================================
# GENERATED_SCHEDULES - BULK DELETE & EXPORT
#
# NOTE: These must be declared BEFORE the dynamic "/{schedule_id}" route.
# Otherwise, requests like "/schedules/export/excel" can be captured by the
# schedule_id path parameter and return a 422.
# ============================================================================


@router.delete("/generated")
def bulk_delete_generated_schedules(
    solver_run_id: Optional[int] = Query(None),
    academic_year: Optional[int] = Query(None),
    semester: Optional[int] = Query(None),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """Bulk delete generated (automated) schedules.

    - If solver_run_id is provided: deletes only schedules from that run.
    - If academic_year/semester are provided: deletes only schedules for that term.
    - Manual schedules are never deleted by this endpoint.
    """

    id_query = db.query(models.GeneratedSchedule.schedule_id).filter(
        models.GeneratedSchedule.schedule_source == "automated"
    )

    if solver_run_id is not None:
        id_query = id_query.filter(models.GeneratedSchedule.solver_run_id == solver_run_id)

    if academic_year is not None or semester is not None:
        id_query = id_query.join(models.CourseOffering)
        if academic_year is not None:
            id_query = id_query.filter(models.CourseOffering.academic_year == academic_year)
        if semester is not None:
            id_query = id_query.filter(models.CourseOffering.semester == semester)

    allowed = get_allowed_department_ids(db, current_user)
    if allowed is not None:
        id_query = id_query.join(models.CourseOffering, models.GeneratedSchedule.offering_id == models.CourseOffering.offering_id)
        id_query = id_query.filter(models.CourseOffering.department_id.in_(sorted(allowed)))

    schedule_ids = [row[0] for row in id_query.all()]
    if not schedule_ids:
        return {"deleted": 0}

    deleted = (
        db.query(models.GeneratedSchedule)
        .filter(models.GeneratedSchedule.schedule_id.in_(schedule_ids))
        .delete(synchronize_session=False)
    )
    db.commit()
    return {"deleted": int(deleted or 0)}


@router.get("/export/excel")
def export_schedules_excel(
    solver_run_id: Optional[int] = Query(None),
    academic_year: Optional[int] = Query(None),
    semester: Optional[int] = Query(None),
    schedule_source: Optional[str] = Query(None, description="'automated' or 'manual'"),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """Export schedules to an Excel (.xlsx) file.

    By default, exports all schedules. Provide filters to narrow the export.
    """

    query = db.query(models.GeneratedSchedule)

    if schedule_source:
        query = query.filter(models.GeneratedSchedule.schedule_source == schedule_source)

    if solver_run_id is not None:
        query = query.filter(models.GeneratedSchedule.solver_run_id == solver_run_id)

    if academic_year is not None or semester is not None:
        query = query.join(models.CourseOffering)
        if academic_year is not None:
            query = query.filter(models.CourseOffering.academic_year == academic_year)
        if semester is not None:
            query = query.filter(models.CourseOffering.semester == semester)

    allowed = get_allowed_department_ids(db, current_user)
    if allowed is not None:
        query = query.join(models.CourseOffering, models.GeneratedSchedule.offering_id == models.CourseOffering.offering_id)
        query = query.filter(models.CourseOffering.department_id.in_(sorted(allowed)))

    schedules = query.all()

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Schedules"

    headers = [
        "PROGRAM",
        "YEAR_LEVEL",
        "SUBJ_CODE",
        "SECTION",
        "SUBJECT_TITLE",
        "UNIT",
        "PAY_UNIT",
        "LEC",
        "LAB",
        "DAY",
        "TIMEFROM",
        "TIMETO",
        "ROOM",
        "TEACHER",
        "NO_OF_ENLISTED",
    ]
    ws.append(headers)

    day_order = {
        "Monday": 1,
        "Tuesday": 2,
        "Wednesday": 3,
        "Thursday": 4,
        "Friday": 5,
        "Saturday": 6,
        "Sunday": 7,
    }

    def _fmt_time(t) -> str:
        try:
            return t.strftime("%H:%M")
        except Exception:
            return str(t)

    def _fmt_professor(off: models.CourseOffering) -> str:
        prof = getattr(off, "professor", None)
        if not prof:
            return ""
        first = (getattr(prof, "first_name", "") or "").strip()
        last = (getattr(prof, "last_name", "") or "").strip()
        return (first + " " + last).strip()

    # Sort for readability
    schedules_sorted = sorted(
        schedules,
        key=lambda s: (
            int(day_order.get(str(s.day_of_week), 99)),
            getattr(s, "start_time", None),
            getattr(s, "end_time", None),
            int(getattr(s, "solver_run_id", 0) or 0),
            int(getattr(s, "offering_id", 0) or 0),
        ),
    )

    for s in schedules_sorted:
        off = getattr(s, "offering", None)
        course = getattr(off, "course", None) if off else None
        room = getattr(s, "room", None)

        course_code = (getattr(s, "course_code_snapshot", None) or "")
        course_name = (getattr(s, "course_name_snapshot", None) or "")
        section_id = (getattr(s, "section_id_snapshot", None) or "")
        professor_name = (getattr(s, "professor_name_snapshot", None) or "")

        # Fallback to live offering/course if snapshot is missing
        if not course_code and course is not None:
            course_code = (getattr(course, "course_code", "") or "")
        if not course_name and course is not None:
            course_name = (getattr(course, "course_name", "") or "")
        if not section_id and off is not None:
            section_id = (getattr(off, "section_id", "") or "")
        if not professor_name and off is not None:
            professor_name = _fmt_professor(off)

        if off is not None:
            dept = getattr(off, "department", None)
            program = (
                (getattr(dept, "department_name", None) if dept is not None else None)
                or (getattr(dept, "department_code", None) if dept is not None else None)
                or (getattr(off, "department_id", "") or "")
            )
        else:
            program = ""
        year_level = int(getattr(course, "year_level", 0) or 0) if course else ""
        unit = int(getattr(course, "units", 0) or 0) if course else ""
        lec = int(getattr(course, "lecture_hours", 0) or 0) if course else ""
        lab = int(getattr(course, "lab_hours", 0) or 0) if course else ""

        if course:
            pay_unit_raw = getattr(course, "pay_units", None)
            if pay_unit_raw is None:
                pay_unit_raw = (int(getattr(course, "lecture_hours", 0) or 0) + int(getattr(course, "lab_hours", 0) or 0))
                if not pay_unit_raw:
                    pay_unit_raw = int(getattr(course, "units", 0) or 0)
            pay_unit = int(pay_unit_raw or 0)
        else:
            pay_unit = ""

        no_of_enlisted = int(getattr(off, "expected_student_count", 0) or 0) if off else ""

        ws.append(
            [
                program,
                year_level,
                course_code,
                section_id,
                course_name,
                unit,
                pay_unit,
                lec,
                lab,
                str(s.day_of_week),
                _fmt_time(s.start_time),
                _fmt_time(s.end_time),
                (getattr(room, "room_code", "") or "") if room else "",
                professor_name,
                no_of_enlisted,
            ]
        )

    # Basic column sizing
    for col_idx, header in enumerate(headers, start=1):
        max_len = len(header)
        for cell in ws.iter_cols(min_col=col_idx, max_col=col_idx, min_row=2, values_only=True):
            for v in cell:
                if v is None:
                    continue
                max_len = max(max_len, len(str(v)))
        ws.column_dimensions[openpyxl.utils.get_column_letter(col_idx)].width = min(max_len + 2, 50)

    bio = BytesIO()
    wb.save(bio)
    bio.seek(0)

    parts: list[str] = ["schedules"]
    if schedule_source:
        parts.append(schedule_source)
    if solver_run_id is not None:
        parts.append(f"run-{solver_run_id}")
    if academic_year is not None and semester is not None:
        parts.append(f"AY{academic_year}-S{semester}")

    filename = "_".join(parts) + ".xlsx"
    headers_resp = {"Content-Disposition": f'attachment; filename="{filename}"'}
    return StreamingResponse(
        bio,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers=headers_resp,
    )


@router.get("/export/instructor/{professor_id}/excel")
def export_instructor_schedule_excel(
    professor_id: int,
    solver_run_id: Optional[int] = Query(None),
    academic_year: Optional[int] = Query(None),
    semester: Optional[int] = Query(None),
    schedule_source: Optional[str] = Query(None, description="'automated' or 'manual'"),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """Export one instructor's schedule to an Excel (.xlsx) file.

    Includes all schedule entries for the instructor (across departments) matching the filters,
    using a column layout compatible with the requested Excel template.
    """

    professor = db.query(models.Professor).filter(models.Professor.professor_id == professor_id).first()
    if not professor:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Professor with id {professor_id} not found",
        )

    # Some instructors may be duplicated across departments (e.g., ECE and CPE) as separate
    # Professor rows. Treat same employee_id as the same instructor for export.
    prof_ids = [professor_id]
    emp_id = (getattr(professor, "employee_id", None) or "").strip()
    if emp_id:
        prof_ids = [
            int(pid)
            for (pid,) in db.query(models.Professor.professor_id)
            .filter(models.Professor.employee_id == emp_id)
            .all()
        ] or [professor_id]

    # Snapshot-aware selection:
    # - Prefer professor_id_snapshot (historical truth)
    # - Fallback to current offering professor_id only when snapshot is missing
    query = db.query(models.GeneratedSchedule).outerjoin(
        models.CourseOffering,
        models.GeneratedSchedule.offering_id == models.CourseOffering.offering_id,
    ).filter(
        or_(
            models.GeneratedSchedule.professor_id_snapshot.in_(prof_ids),
            and_(
                models.GeneratedSchedule.professor_id_snapshot.is_(None),
                models.CourseOffering.professor_id.in_(prof_ids),
            ),
        )
    )

    if schedule_source:
        query = query.filter(models.GeneratedSchedule.schedule_source == schedule_source)

    if solver_run_id is not None:
        query = query.filter(models.GeneratedSchedule.solver_run_id == solver_run_id)

    if academic_year is not None or semester is not None:
        # Term filtering still comes from the offering record.
        if academic_year is not None:
            query = query.filter(models.CourseOffering.academic_year == academic_year)
        if semester is not None:
            query = query.filter(models.CourseOffering.semester == semester)

    allowed = _get_allowed_department_set(db, current_user)
    if allowed is not None:
        query = query.filter(models.CourseOffering.department_id.in_(sorted(allowed)))

    schedules = query.all()

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Instructor Schedule"

    headers = [
        "SECTION",
        "SUBJECT_TITLE",
        "UNITS",
        "LEC",
        "LAB",
        "DAY",
        "TIMEFROM",
        "TIMETO",
        "ROOM",
        "TEACHER",
        "SUBJECT_ID",
        "TYPE",
        "MAXSLOT",
    ]
    ws.append(headers)

    day_order = {
        "Monday": 1,
        "Tuesday": 2,
        "Wednesday": 3,
        "Thursday": 4,
        "Friday": 5,
        "Saturday": 6,
        "Sunday": 7,
    }

    def _fmt_time(t) -> str:
        try:
            return t.strftime("%H:%M")
        except Exception:
            return str(t)

    def _fmt_professor(p: models.Professor) -> str:
        first = (getattr(p, "first_name", "") or "").strip()
        last = (getattr(p, "last_name", "") or "").strip()
        return (first + " " + last).strip()

    def _maxslot_hours(s: models.GeneratedSchedule) -> float | str:
        ts = getattr(s, "timeslot", None)
        if ts and getattr(ts, "duration_hours", None) is not None:
            try:
                return float(ts.duration_hours)
            except Exception:
                return str(ts.duration_hours)
        # Fallback: compute from start/end times.
        try:
            start = getattr(s, "start_time", None)
            end = getattr(s, "end_time", None)
            if start is None or end is None:
                return ""
            start_min = start.hour * 60 + start.minute
            end_min = end.hour * 60 + end.minute
            if end_min <= start_min:
                return ""
            return round((end_min - start_min) / 60.0, 2)
        except Exception:
            return ""

    schedules_sorted = sorted(
        schedules,
        key=lambda s: (
            int(day_order.get(str(s.day_of_week), 99)),
            getattr(s, "start_time", None),
            getattr(s, "end_time", None),
            int(getattr(s, "solver_run_id", 0) or 0),
            int(getattr(s, "offering_id", 0) or 0),
        ),
    )

    teacher_name = _fmt_professor(professor)
    for idx, s in enumerate(schedules_sorted):
        off = getattr(s, "offering", None)
        course = getattr(off, "course", None) if off else None
        room = getattr(s, "room", None)

        section_id = (getattr(s, "section_id_snapshot", None) or "")
        course_name = (getattr(s, "course_name_snapshot", None) or "")
        course_code = (getattr(s, "course_code_snapshot", None) or "")
        row_teacher = (getattr(s, "professor_name_snapshot", None) or "")

        # Fallbacks
        if not section_id and off is not None:
            section_id = (getattr(off, "section_id", "") or "")
        if not course_name and course is not None:
            course_name = (getattr(course, "course_name", "") or "")
        if not course_code and course is not None:
            course_code = (getattr(course, "course_code", "") or "")
        if not row_teacher:
            row_teacher = teacher_name

        ws.append(
            [
                section_id,
                course_name,
                int(getattr(course, "pay_units", None) or getattr(course, "units", 0) or 0) if course else "",
                int(getattr(course, "lecture_hours", 0) or 0) if course else "",
                int(getattr(course, "lab_hours", 0) or 0) if course else "",
                str(s.day_of_week),
                _fmt_time(s.start_time),
                _fmt_time(s.end_time),
                (getattr(room, "room_code", "") or "") if room else "",
                row_teacher,
                course_code,
                str(s.meeting_type),
                _maxslot_hours(s),
            ]
        )

    for col_idx, header in enumerate(headers, start=1):
        max_len = len(header)
        for cell in ws.iter_cols(min_col=col_idx, max_col=col_idx, min_row=2, values_only=True):
            for v in cell:
                if v is None:
                    continue
                max_len = max(max_len, len(str(v)))
        ws.column_dimensions[openpyxl.utils.get_column_letter(col_idx)].width = min(max_len + 2, 50)

    bio = BytesIO()
    wb.save(bio)
    bio.seek(0)

    parts: list[str] = ["instructor_schedule", f"prof-{professor_id}"]
    if schedule_source:
        parts.append(schedule_source)
    if solver_run_id is not None:
        parts.append(f"run-{solver_run_id}")
    if academic_year is not None and semester is not None:
        parts.append(f"AY{academic_year}-S{semester}")

    filename = "_".join(parts) + ".xlsx"
    headers_resp = {"Content-Disposition": f'attachment; filename="{filename}"'}
    return StreamingResponse(
        bio,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers=headers_resp,
    )

@router.get("/{schedule_id}", response_model=schemas.GeneratedScheduleResponse)
def get_schedule(
    schedule_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """Get a specific schedule entry"""
    schedule = db.query(models.GeneratedSchedule).filter(
        models.GeneratedSchedule.schedule_id == schedule_id
    ).first()
    
    if not schedule:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Schedule with id {schedule_id} not found"
        )

    _ensure_schedule_access(db, current_user, schedule)
    
    return schedule

@router.get("/{schedule_id}/violations", response_model=List[schemas.ScheduleViolationResponse])
def get_schedule_violations(
    schedule_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """Get all violations for a schedule entry"""
    schedule = db.query(models.GeneratedSchedule).filter(
        models.GeneratedSchedule.schedule_id == schedule_id
    ).first()
    
    if not schedule:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Schedule with id {schedule_id} not found"
        )

    _ensure_schedule_access(db, current_user, schedule)
    
    violations = db.query(models.ScheduleViolation).filter(
        models.ScheduleViolation.schedule_id == schedule_id
    ).all()
    
    return violations

# ============================================================================
# SCHEDULE QUERIES BY ENTITY
# ============================================================================

@router.get("/by-professor/{professor_id}", response_model=List[schemas.GeneratedScheduleResponse])
def get_professor_schedule(
    professor_id: int,
    academic_year: Optional[int] = Query(None),
    semester: Optional[int] = Query(None),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """Get schedule for a professor"""
    # Snapshot-aware selection:
    # - Prefer professor_id_snapshot (historical truth)
    # - Fallback to current offering professor_id only when snapshot is missing
    query = db.query(models.GeneratedSchedule).outerjoin(
        models.CourseOffering,
        models.GeneratedSchedule.offering_id == models.CourseOffering.offering_id,
    ).filter(
        or_(
            models.GeneratedSchedule.professor_id_snapshot == professor_id,
            and_(
                models.GeneratedSchedule.professor_id_snapshot.is_(None),
                models.CourseOffering.professor_id == professor_id,
            ),
        )
    )
    
    if academic_year is not None:
        query = query.filter(models.CourseOffering.academic_year == academic_year)
    
    if semester is not None:
        query = query.filter(models.CourseOffering.semester == semester)

    allowed = _get_allowed_department_set(db, current_user)
    if allowed is not None:
        query = query.filter(models.CourseOffering.department_id.in_(sorted(allowed)))
    
    schedules = query.all()
    
    if not schedules:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No schedules found for professor {professor_id}"
        )
    
    return schedules

@router.get("/by-room/{room_id}", response_model=List[schemas.GeneratedScheduleResponse])
def get_room_schedule(
    room_id: int,
    academic_year: Optional[int] = Query(None),
    semester: Optional[int] = Query(None),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """Get schedule for a room"""
    query = db.query(models.GeneratedSchedule).join(
        models.CourseOffering,
        models.GeneratedSchedule.offering_id == models.CourseOffering.offering_id,
    ).filter(models.GeneratedSchedule.room_id == room_id)
    
    if academic_year is not None or semester is not None:
        query = query.join(models.CourseOffering)
        if academic_year is not None:
            query = query.filter(models.CourseOffering.academic_year == academic_year)
        if semester is not None:
            query = query.filter(models.CourseOffering.semester == semester)

    allowed = _get_allowed_department_set(db, current_user)
    if allowed is not None:
        query = query.filter(models.CourseOffering.department_id.in_(sorted(allowed)))
    
    schedules = query.all()
    
    if not schedules:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No schedules found for room {room_id}"
        )
    
    return schedules

@router.get("/by-course/{course_id}", response_model=List[schemas.GeneratedScheduleResponse])
def get_course_schedule(
    course_id: int,
    academic_year: Optional[int] = Query(None),
    semester: Optional[int] = Query(None),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """Get schedule for all offerings of a course"""
    query = db.query(models.GeneratedSchedule).join(
        models.CourseOffering, models.GeneratedSchedule.offering_id == models.CourseOffering.offering_id
    ).filter(models.CourseOffering.course_id == course_id)
    if academic_year is not None:
        query = query.filter(models.CourseOffering.academic_year == academic_year)
    
    if semester is not None:
        query = query.filter(models.CourseOffering.semester == semester)

    allowed = _get_allowed_department_set(db, current_user)
    if allowed is not None:
        query = query.filter(models.CourseOffering.department_id.in_(sorted(allowed)))
    
    schedules = query.all()
    
    if not schedules:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No schedules found for course {course_id}"
        )
    
    return schedules

@router.get("/by-offering/{offering_id}", response_model=List[schemas.GeneratedScheduleResponse])
def get_offering_schedule(
    offering_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """Get schedule for a specific course offering"""
    offering = db.query(models.CourseOffering).filter(models.CourseOffering.offering_id == offering_id).first()
    if not offering:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Offering with id {offering_id} not found"
        )

    allowed = _get_allowed_department_set(db, current_user)
    if allowed is not None and str(offering.department_id) not in allowed:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Offering is outside your department access")

    schedules = db.query(models.GeneratedSchedule).filter(
        models.GeneratedSchedule.offering_id == offering_id
    ).all()
    
    if not schedules:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No schedules found for offering {offering_id}"
        )
    
    return schedules

@router.get("/by-department/{department_id}", response_model=List[schemas.GeneratedScheduleResponse])
def get_department_schedule(
    department_id: str,
    academic_year: Optional[int] = Query(None),
    semester: Optional[int] = Query(None),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """Get schedule for all offerings in a department"""
    allowed = _get_allowed_department_set(db, current_user)
    if allowed is not None and str(department_id) not in allowed:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Department is outside your access")

    query = db.query(models.GeneratedSchedule).join(
        models.CourseOffering, models.GeneratedSchedule.offering_id == models.CourseOffering.offering_id
    ).filter(models.CourseOffering.department_id == department_id)
    
    if academic_year is not None:
        query = query.filter(models.CourseOffering.academic_year == academic_year)
    
    if semester is not None:
        query = query.filter(models.CourseOffering.semester == semester)
    
    schedules = query.all()
    
    if not schedules:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No schedules found for department {department_id}"
        )
    
    return schedules


@router.get("/by-curriculum/{curriculum_id}")
def get_curriculum_schedule_removed(curriculum_id: int):
    raise HTTPException(
        status_code=status.HTTP_410_GONE,
        detail="Curriculum schedules endpoint removed; use /by-department/{department_id}.",
    )

# ============================================================================
# VIOLATION ANALYSIS
# ============================================================================

@router.get("/violations/by-schedule/{schedule_id}")
def get_schedule_violation_details(schedule_id: int, db: Session = Depends(get_db)):
    """Get detailed violation information for a schedule"""
    schedule = db.query(models.GeneratedSchedule).filter(
        models.GeneratedSchedule.schedule_id == schedule_id
    ).first()
    
    if not schedule:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Schedule with id {schedule_id} not found"
        )
    
    scorer = ViolationScorer(db)
    violations = db.query(models.ScheduleViolation).filter(
        models.ScheduleViolation.schedule_id == schedule_id
    ).all()
    
    violation_list = []
    total_penalty = 0
    
    for violation in violations:
        rule = violation.rule
        penalty = rule.penalty_points if rule else 0
        total_penalty += penalty
        
        violation_list.append({
            "violation_id": violation.violation_id,
            "rule_code": rule.rule_code if rule else None,
            "rule_name": rule.rule_name if rule else None,
            "constraint_type": rule.constraint_type if rule else None,
            "details": violation.violation_details,
            "penalty_points": penalty,
            "detected_at": violation.detected_at
        })
    
    return {
        "schedule_id": schedule_id,
        "violation_count": len(violation_list),
        "total_penalty_points": total_penalty,
        "violations": violation_list
    }

@router.get("/report/by-year-semester")
def get_schedule_report(
    academic_year: int,
    semester: int,
    db: Session = Depends(get_db)
):
    """Get comprehensive report for schedules in an academic year/semester"""
    schedules = db.query(models.GeneratedSchedule).join(
        models.CourseOffering, models.GeneratedSchedule.offering_id == models.CourseOffering.offering_id
    ).filter(
        and_(
            models.CourseOffering.academic_year == academic_year,
            models.CourseOffering.semester == semester
        )
    ).all()
    
    if not schedules:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No schedules found for {academic_year}-{semester}"
        )
    
    total_violations = 0
    total_hard_violations = 0
    total_soft_violations = 0
    total_penalty = 0
    
    for schedule in schedules:
        violations = db.query(models.ScheduleViolation).filter(
            models.ScheduleViolation.schedule_id == schedule.schedule_id
        ).all()
        
        total_violations += len(violations)
        
        for violation in violations:
            rule = violation.rule
            if rule:
                if rule.constraint_type == 'hard':
                    total_hard_violations += 1
                else:
                    total_soft_violations += 1
                total_penalty += rule.penalty_points
    
    return {
        "academic_year": academic_year,
        "semester": semester,
        "total_schedules": len(schedules),
        "total_violations": total_violations,
        "total_hard_violations": total_hard_violations,
        "total_soft_violations": total_soft_violations,
        "total_penalty_points": total_penalty
    }
