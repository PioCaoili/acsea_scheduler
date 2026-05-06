"""
Course Offerings API endpoints
"""
from fastapi import APIRouter, Depends, HTTPException, status, Query
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from typing import List, Optional
import math

from app.database import get_db
from app import models, schemas
from app.auth import get_current_user, get_allowed_department_ids, ensure_department_access

router = APIRouter()


def _normalize_professor_ids(value: object | None) -> list[int]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        raw = list(value)
    else:
        raw = [value]
    out: list[int] = []
    for v in raw:
        if v is None or v == "":
            continue
        try:
            out.append(int(v))
        except Exception:
            continue
    # de-dupe, stable
    seen: set[int] = set()
    uniq: list[int] = []
    for x in out:
        if x in seen:
            continue
        seen.add(x)
        uniq.append(x)
    return uniq


def _set_offering_eligible_professors(db: Session, *, offering_id: int, professor_ids: list[int]) -> None:
    # Replace the mapping (simple + deterministic).
    db.query(models.CourseOfferingProfessor).filter(models.CourseOfferingProfessor.offering_id == int(offering_id)).delete()
    for pid in professor_ids:
        db.add(models.CourseOfferingProfessor(offering_id=int(offering_id), professor_id=int(pid)))


def _normalize_section_id(section_id: str | None) -> str:
    return str(section_id or "").strip().upper()


def _pick_default_department_id(db: Session, *, course_id: int) -> str:
    """Pick a deterministic department for a course when the client does not provide one.

    Strategy:
    - If exactly one primary department exists, use it.
    - If the course is mapped to exactly one department, use it.
    - Otherwise, refuse to guess and require the client to provide department_id.
    """
    course_depts = (
        db.query(models.CourseDepartment)
        .filter(models.CourseDepartment.course_id == course_id)
        .order_by(models.CourseDepartment.is_primary.desc(), models.CourseDepartment.department_id.asc())
        .all()
    )
    if not course_depts:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Course {course_id} is not assigned to any department; cannot auto-select department.",
        )

    primary = [cd for cd in course_depts if bool(getattr(cd, "is_primary", False))]
    if len(primary) == 1:
        return str(primary[0].department_id)
    if len(primary) > 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Course {course_id} is assigned to multiple PRIMARY departments; "
                "please specify department_id explicitly (or fix course_departments primary flags)."
            ),
        )
    if len(course_depts) == 1:
        return str(course_depts[0].department_id)

    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=(
            f"Course {course_id} is assigned to multiple departments; "
            "please specify department_id explicitly."
        ),
    )


def _compute_capacity_limits(db: Session) -> tuple[int, int]:
    rooms = db.query(models.Room).all()
    if not rooms:
        return 0, 0
    max_any_capacity = max(int(r.capacity or 0) for r in rooms)
    max_lab_capacity = max((int(r.capacity or 0) for r in rooms if bool(r.is_lab)), default=0)
    return max_any_capacity, max_lab_capacity


def _default_expected_students(
    *,
    course: models.Course | None,
    max_any_capacity: int,
    max_lab_capacity: int,
) -> int:
    if max_any_capacity <= 0:
        return 0

    has_lab = bool(course and int(getattr(course, "lab_hours", 0) or 0) > 0)
    limit = max_lab_capacity if has_lab else max_any_capacity
    if limit <= 0:
        return 0

    year_level = int(getattr(course, "year_level", 0) or 0) if course else 0
    if year_level <= 1:
        base = 40
    elif year_level == 2:
        base = 35
    elif year_level == 3:
        base = 30
    else:
        base = 25
    return int(min(base, limit))


def _generate_next_section_id(*, existing: set[str], base: str) -> str:
    base = (base or "S")
    for n in range(1, 1000):
        suffix = str(n)
        trimmed = base[: max(1, 10 - len(suffix))]
        candidate = f"{trimmed}{suffix}"
        if candidate not in existing and len(candidate) <= 10:
            return candidate

    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    for ch in letters:
        if ch not in existing:
            return ch

    candidate = (base[:9] + "X") if len(base) >= 9 else (base + "X")
    if len(candidate) > 10:
        candidate = candidate[:10]
    return candidate


def _auto_split_offering_if_needed(db: Session, offering: models.CourseOffering) -> int:
    """Split a newly-created offering into multiple sections when expected students exceed capacity.

    Returns the number of additional offerings created.
    """
    course = offering.course
    if not course:
        return 0

    max_any_capacity, max_lab_capacity = _compute_capacity_limits(db)
    if max_any_capacity <= 0:
        return 0

    has_lab = bool(int(getattr(course, "lab_hours", 0) or 0) > 0)
    capacity_limit = max_lab_capacity if has_lab else max_any_capacity
    if capacity_limit <= 0:
        return 0

    expected = int(getattr(offering, "expected_student_count", 0) or 0)
    if expected <= 0:
        expected = _default_expected_students(
            course=course,
            max_any_capacity=max_any_capacity,
            max_lab_capacity=max_lab_capacity,
        )
        if expected > 0:
            offering.expected_student_count = expected
            db.add(offering)
            db.commit()
            db.refresh(offering)

    if expected <= capacity_limit:
        return 0

    sections_needed = int(math.ceil(expected / float(capacity_limit)))
    if sections_needed <= 1:
        return 0

    base_size = expected // sections_needed
    remainder = expected % sections_needed
    sizes = [base_size + (1 if i < remainder else 0) for i in range(sections_needed)]

    # Collect existing section ids for this (course, term)
    existing_sections = {
        _normalize_section_id(s)
        for (s,) in (
            db.query(models.CourseOffering.section_id)
            .filter(
                models.CourseOffering.course_id == offering.course_id,
                models.CourseOffering.academic_year == offering.academic_year,
                models.CourseOffering.semester == offering.semester,
            )
            .all()
        )
    }

    # Update original offering size
    offering.expected_student_count = int(sizes[0])
    db.add(offering)

    created = 0
    base_section = _normalize_section_id(offering.section_id)
    for idx in range(1, sections_needed):
        new_section_id = _generate_next_section_id(existing=existing_sections, base=base_section)
        existing_sections.add(new_section_id)

        new_off = models.CourseOffering(
            course_id=offering.course_id,
            professor_id=offering.professor_id,
            is_professor_locked=bool(getattr(offering, "is_professor_locked", True)),
            locked_lecture_room_id=None,
            locked_lecture_timeslot_id=None,
            locked_lab_room_id=None,
            locked_lab_timeslot_id=None,
            lecture_pattern=getattr(offering, "lecture_pattern", None),
            lab_pattern=getattr(offering, "lab_pattern", None),
            department_id=offering.department_id,
            curriculum_note=getattr(offering, "curriculum_note", None),
            academic_year=offering.academic_year,
            semester=offering.semester,
            section_id=new_section_id,
            expected_student_count=int(sizes[idx]),
            notes=getattr(offering, "notes", None),
        )
        db.add(new_off)
        created += 1

    db.commit()
    return created

# ============================================================================
# COURSE_OFFERINGS
# ============================================================================

@router.get("", response_model=List[schemas.CourseOfferingResponse])
def list_course_offerings(
    skip: int = 0,
    limit: int = 100,
    academic_year: Optional[int] = Query(None),
    semester: Optional[int] = Query(None),
    course_id: Optional[int] = Query(None),
    professor_id: Optional[int] = Query(None),
    department_id: Optional[str] = Query(None),
    department_ids_csv: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """Get all course offerings with optional filters"""
    query = db.query(models.CourseOffering)
    
    if academic_year is not None:
        query = query.filter(models.CourseOffering.academic_year == academic_year)
    
    if semester is not None:
        query = query.filter(models.CourseOffering.semester == semester)
    
    if course_id is not None:
        query = query.filter(models.CourseOffering.course_id == course_id)
    
    if professor_id is not None:
        query = query.filter(models.CourseOffering.professor_id == professor_id)

    if department_id is not None:
        query = query.filter(models.CourseOffering.department_id == department_id)
    elif department_ids_csv:
        department_ids = [str(item).strip() for item in str(department_ids_csv).split(',') if str(item).strip()]
        if department_ids:
            query = query.filter(models.CourseOffering.department_id.in_(department_ids))

    allowed = get_allowed_department_ids(db, current_user)
    if allowed is not None:
        query = query.filter(models.CourseOffering.department_id.in_(sorted(allowed)))
    
    offerings = query.offset(skip).limit(limit).all()
    return offerings

@router.get("/{offering_id}", response_model=schemas.CourseOfferingResponse)
def get_course_offering(
    offering_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """Get a specific course offering"""
    offering = db.query(models.CourseOffering).filter(
        models.CourseOffering.offering_id == offering_id
    ).first()
    
    if not offering:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Course offering with id {offering_id} not found"
        )

    ensure_department_access(db, current_user, offering.department_id)
    
    return offering

@router.post("", response_model=schemas.CourseOfferingResponse, status_code=status.HTTP_201_CREATED)
def create_course_offering(
    offering: schemas.CourseOfferingCreate,
    auto_split: bool = Query(False, description="If true, split oversized expected_student_count into multiple sections"),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """Create a new course offering"""
    # Verify all references exist
    course = db.query(models.Course).filter(models.Course.course_id == offering.course_id).first()
    if not course:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Course with id {offering.course_id} not found"
        )
    
    professor = None
    if offering.is_professor_locked and offering.professor_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="professor_id is required when is_professor_locked is true",
        )
    if offering.professor_id is not None:
        professor = db.query(models.Professor).filter(
            models.Professor.professor_id == offering.professor_id
        ).first()
        if not professor:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Professor with id {offering.professor_id} not found"
            )

    eligible_ids = _normalize_professor_ids(getattr(offering, "eligible_professor_ids", None))
    # Backward compatible default: if a professor is assigned but no eligible list is provided, include them.
    if offering.professor_id is not None and not eligible_ids:
        eligible_ids = [int(offering.professor_id)]

    # Validate eligible professor ids exist
    if eligible_ids:
        found = {
            int(x)
            for (x,) in (
                db.query(models.Professor.professor_id)
                .filter(models.Professor.professor_id.in_([int(p) for p in eligible_ids]))
                .all()
            )
        }
        missing = [int(p) for p in eligible_ids if int(p) not in found]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid eligible_professor_ids (not found): {missing}",
            )

    # Enforce: if professor is assigned, they must be in the eligible list
    if offering.professor_id is not None:
        if not eligible_ids:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="eligible_professor_ids is required when professor_id is set",
            )
        if int(offering.professor_id) not in set(int(x) for x in eligible_ids):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Assigned professor_id must be included in eligible_professor_ids",
            )

    department_id = offering.department_id
    if not department_id:
        department_id = _pick_default_department_id(db, course_id=offering.course_id)

    dept = db.query(models.Department).filter(models.Department.department_id == str(department_id)).first()
    if not dept:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Department with id {department_id} not found",
        )

    ensure_department_access(db, current_user, str(department_id))

    # NOTE: HC10 (Professor Mastery) is now based on offering.eligible_professor_ids and does NOT
    # consider professor.department_id.
    
    # Check for duplicate
    normalized_section_id = _normalize_section_id(getattr(offering, "section_id", None))
    if not normalized_section_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="section_id is required",
        )

    existing = db.query(models.CourseOffering).filter(
        models.CourseOffering.course_id == offering.course_id,
        models.CourseOffering.academic_year == offering.academic_year,
        models.CourseOffering.semester == offering.semester,
        models.CourseOffering.section_id == normalized_section_id,
    ).first()
    
    if existing:
        conflict_schedules = (
            db.query(models.GeneratedSchedule)
            .filter(models.GeneratedSchedule.offering_id == int(existing.offering_id))
            .count()
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Course offering already exists for that course/year/semester/section. "
                f"Conflicts with offering_id={int(existing.offering_id)} (has {int(conflict_schedules)} schedule entry/entries). "
                "If this is a duplicate section label, delete/merge the conflicting offering first."
            ),
        )
    
    payload = offering.dict()
    payload.pop("eligible_professor_ids", None)
    payload["department_id"] = str(department_id)
    payload["section_id"] = normalized_section_id
    db_offering = models.CourseOffering(**payload)
    db.add(db_offering)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Offering creation conflicted with an existing or concurrent section. Please refresh and retry.",
        )
    db.refresh(db_offering)

    _set_offering_eligible_professors(db, offering_id=int(db_offering.offering_id), professor_ids=eligible_ids)
    db.commit()
    db.refresh(db_offering)

    if auto_split:
        _auto_split_offering_if_needed(db, db_offering)
        db.refresh(db_offering)

    return db_offering

@router.put("/{offering_id}", response_model=schemas.CourseOfferingResponse)
def update_course_offering(offering_id: int, offering: schemas.CourseOfferingUpdate,
                          db: Session = Depends(get_db),
                          current_user: models.User = Depends(get_current_user)):
    """Update a course offering"""
    db_offering = db.query(models.CourseOffering).filter(
        models.CourseOffering.offering_id == offering_id
    ).first()
    
    if not db_offering:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Course offering with id {offering_id} not found"
        )

    ensure_department_access(db, current_user, db_offering.department_id)
    
    update_data = offering.dict(exclude_unset=True)

    eligible_ids_raw = update_data.pop("eligible_professor_ids", None) if "eligible_professor_ids" in update_data else None
    eligible_ids = _normalize_professor_ids(eligible_ids_raw) if eligible_ids_raw is not None else None

    if "section_id" in update_data:
        update_data["section_id"] = _normalize_section_id(update_data.get("section_id"))
        if not update_data["section_id"]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="section_id is required",
            )

    # If the course_id is being changed, ensure it exists.
    next_course_id = update_data.get("course_id", db_offering.course_id)
    if "course_id" in update_data:
        course = db.query(models.Course).filter(models.Course.course_id == int(next_course_id)).first()
        if not course:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Course with id {next_course_id} not found",
            )

    # If department_id is provided, validate it exists; if course_id changed and department omitted,
    # auto-pick a department for the new course.
    if "department_id" in update_data and update_data["department_id"] is not None:
        dept = (
            db.query(models.Department)
            .filter(models.Department.department_id == str(update_data["department_id"]))
            .first()
        )
        if not dept:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Department with id {update_data['department_id']} not found",
            )
        ensure_department_access(db, current_user, str(update_data["department_id"]))
    elif "course_id" in update_data:
        # course_id changed, but department not specified
        update_data["department_id"] = _pick_default_department_id(db, course_id=int(next_course_id))
        ensure_department_access(db, current_user, str(update_data["department_id"]))

    # Validate professor reference if being updated
    if "professor_id" in update_data and update_data["professor_id"] is not None:
        professor = db.query(models.Professor).filter(
            models.Professor.professor_id == update_data["professor_id"]
        ).first()
        if not professor:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Professor with id {update_data['professor_id']} not found"
            )

    # Validate eligible professor ids (if provided)
    if eligible_ids is not None:
        if eligible_ids:
            found = {
                int(x)
                for (x,) in (
                    db.query(models.Professor.professor_id)
                    .filter(models.Professor.professor_id.in_([int(p) for p in eligible_ids]))
                    .all()
                )
            }
            missing = [int(p) for p in eligible_ids if int(p) not in found]
            if missing:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Invalid eligible_professor_ids (not found): {missing}",
                )

    # Enforce required professor_id when locking is enabled
    if "is_professor_locked" in update_data:
        new_locked = bool(update_data["is_professor_locked"])
        new_prof_id = update_data.get("professor_id", db_offering.professor_id)
        if new_locked and new_prof_id is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="professor_id is required when is_professor_locked is true",
            )
    # NOTE: HC10 (Professor Mastery) is now based on offering.eligible_professor_ids and does NOT
    # consider professor.department_id.

    # Uniqueness check if identity fields change
    next_academic_year = update_data.get("academic_year", db_offering.academic_year)
    next_semester = update_data.get("semester", db_offering.semester)
    next_section_id = update_data.get("section_id", db_offering.section_id)
    next_section_id_norm = _normalize_section_id(str(next_section_id) if next_section_id is not None else None)
    if any(k in update_data for k in ("course_id", "academic_year", "semester", "section_id")):
        duplicate = (
            db.query(models.CourseOffering)
            .filter(
                models.CourseOffering.offering_id != offering_id,
                models.CourseOffering.course_id == int(next_course_id),
                models.CourseOffering.academic_year == int(next_academic_year),
                models.CourseOffering.semester == int(next_semester),
                models.CourseOffering.section_id == str(next_section_id_norm),
            )
            .first()
        )
        if duplicate:
            conflict_schedules = (
                db.query(models.GeneratedSchedule)
                .filter(models.GeneratedSchedule.offering_id == int(duplicate.offering_id))
                .count()
            )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "Cannot save: another offering already uses that course/year/semester/section. "
                    f"Conflicts with offering_id={int(duplicate.offering_id)} (has {int(conflict_schedules)} schedule entry/entries). "
                    "Delete/merge the conflicting offering, or choose a different section_id."
                ),
            )

    # Enforce: if professor is/will be assigned, they must be in the eligible list (authoritative mastery list).
    next_prof_id = update_data.get("professor_id", db_offering.professor_id)
    next_eligible_ids = (
        eligible_ids
        if eligible_ids is not None
        else list(getattr(db_offering, "eligible_professor_ids", []) or [])
    )
    if next_prof_id is not None:
        if not next_eligible_ids:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="eligible_professor_ids is required when professor_id is set",
            )
        if int(next_prof_id) not in set(int(x) for x in next_eligible_ids):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Assigned professor_id must be included in eligible_professor_ids",
            )

    for field, value in update_data.items():
        setattr(db_offering, field, value)
    
    db.add(db_offering)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Offering update conflicted with another concurrent change. Please refresh and retry.",
        )
    db.refresh(db_offering)

    if eligible_ids is not None:
        _set_offering_eligible_professors(db, offering_id=int(db_offering.offering_id), professor_ids=eligible_ids)
        db.commit()
        db.refresh(db_offering)
    
    return db_offering

@router.delete("/{offering_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_course_offering(
    offering_id: int,
    force: bool = Query(False, description="If true, also delete generated schedules for this offering"),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """Delete a course offering.

    By default, this refuses to delete offerings that already have generated schedules.
    Set `force=true` to delete the offering and its generated schedules.
    """
    db_offering = db.query(models.CourseOffering).filter(
        models.CourseOffering.offering_id == offering_id
    ).first()
    
    if not db_offering:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Course offering with id {offering_id} not found"
        )

    ensure_department_access(db, current_user, db_offering.department_id)
    
    # Check for references
    schedule_count = db.query(models.GeneratedSchedule).filter(
        models.GeneratedSchedule.offering_id == offering_id
    ).count()
    
    if schedule_count > 0 and not force:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot delete offering with {schedule_count} schedule entries"
        )

    if schedule_count > 0 and force:
        # Best-effort cleanup for DBs without cascades.
        schedule_ids = [
            int(sid)
            for (sid,) in (
                db.query(models.GeneratedSchedule.schedule_id)
                .filter(models.GeneratedSchedule.offering_id == offering_id)
                .all()
            )
        ]
        if schedule_ids:
            db.query(models.ScheduleViolation).filter(
                models.ScheduleViolation.schedule_id.in_(schedule_ids)
            ).delete(synchronize_session=False)
        db.query(models.GeneratedSchedule).filter(
            models.GeneratedSchedule.offering_id == offering_id
        ).delete(synchronize_session=False)
    
    db.delete(db_offering)
    db.commit()
    
    return None

@router.get("/{offering_id}/schedules", response_model=List[schemas.GeneratedScheduleResponse])
def get_offering_schedules(
    offering_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """Get all schedules for a course offering"""
    offering = db.query(models.CourseOffering).filter(models.CourseOffering.offering_id == offering_id).first()
    if not offering:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Course offering with id {offering_id} not found"
        )

    ensure_department_access(db, current_user, offering.department_id)

    schedules = db.query(models.GeneratedSchedule).filter(
        models.GeneratedSchedule.offering_id == offering_id
    ).all()
    
    return schedules
