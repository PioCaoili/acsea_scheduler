"""
Courses API endpoints
"""
from fastapi import APIRouter, Depends, HTTPException, status, Query
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from typing import List, Optional

from app.database import get_db
from app import models, schemas


def _normalize_course_fields(data: dict) -> dict:
    """Apply domain policies for course fields.

    - If `pay_units` is omitted/null, default to lecture+lab hours when available.
    - Policy: 4-unit courses meet 6 contact-hours/week as 3h lecture + 3h lab.
    """

    def _as_int(value):
        try:
            return int(value) if value is not None else None
        except Exception:
            return None

    units_int = _as_int(data.get("units"))
    lecture_hours_int = _as_int(data.get("lecture_hours"))
    lab_hours_int = _as_int(data.get("lab_hours"))

    if units_int == 4:
        data["lecture_hours"] = 3
        data["lab_hours"] = 3
        data["is_lab"] = True
        lecture_hours_int = 3
        lab_hours_int = 3

    if data.get("pay_units", None) is None:
        if lecture_hours_int is not None or lab_hours_int is not None:
            data["pay_units"] = (lecture_hours_int or 0) + (lab_hours_int or 0)
        elif units_int is not None:
            data["pay_units"] = units_int

    return data

router = APIRouter()

# ============================================================================
# COURSES
# ============================================================================

@router.get("", response_model=List[schemas.CourseResponse])
def list_courses(
    skip: int = 0,
    limit: int = 100,
    year_level: Optional[int] = Query(None),
    is_lab: Optional[bool] = Query(None),
    db: Session = Depends(get_db)
):
    """Get all courses with optional filters"""
    query = db.query(models.Course)
    
    if year_level is not None:
        query = query.filter(models.Course.year_level == year_level)
    
    if is_lab is not None:
        query = query.filter(models.Course.is_lab == is_lab)
    
    courses = query.offset(skip).limit(limit).all()
    return courses

@router.get("/{course_id}", response_model=schemas.CourseResponse)
def get_course(course_id: int, db: Session = Depends(get_db)):
    """Get a specific course"""
    course = db.query(models.Course).filter(models.Course.course_id == course_id).first()
    
    if not course:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Course with id {course_id} not found"
        )
    
    return course

@router.post("", response_model=schemas.CourseResponse, status_code=status.HTTP_201_CREATED)
def create_course(course: schemas.CourseCreate, db: Session = Depends(get_db)):
    """Create a new course"""
    # NOTE: course_code is not globally unique; it is unique per department.
    # If a department_id is provided, create + assign atomically and enforce
    # uniqueness within that department.
    department_id = getattr(course, "department_id", None)
    is_primary = bool(getattr(course, "is_primary", True))

    if department_id:
        dept = db.query(models.Department).filter(models.Department.department_id == department_id).first()
        if not dept:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Department with id {department_id} not found",
            )

        normalized_code = (course.course_code or "").strip()
        duplicate_in_dept = (
            db.query(models.Course.course_id)
            .join(models.CourseDepartment, models.CourseDepartment.course_id == models.Course.course_id)
            .filter(models.CourseDepartment.department_id == department_id)
            .filter(models.Course.course_code == normalized_code)
            .first()
        )
        if duplicate_in_dept:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Course with code {normalized_code} already exists in department {department_id}",
            )

        payload = _normalize_course_fields(course.dict(exclude={"department_id", "is_primary"}))
        payload["course_code"] = normalized_code
        db_course = models.Course(**payload)
        db.add(db_course)
        db.flush()  # assign course_id

        db_assignment = models.CourseDepartment(
            course_id=db_course.course_id,
            department_id=department_id,
            is_primary=is_primary,
        )
        db.add(db_assignment)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Course creation conflicted with existing data. Please refresh and retry.",
            )
        db.refresh(db_course)
        return db_course

    payload = _normalize_course_fields(course.dict())
    payload["course_code"] = (payload.get("course_code") or "").strip()
    db_course = models.Course(**payload)
    db.add(db_course)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Course creation conflicted with existing data. Please refresh and retry.",
        )
    db.refresh(db_course)
    return db_course

@router.put("/{course_id}", response_model=schemas.CourseResponse)
def update_course(course_id: int, course: schemas.CourseUpdate, db: Session = Depends(get_db)):
    """Update a course"""
    db_course = db.query(models.Course).filter(models.Course.course_id == course_id).first()
    
    if not db_course:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Course with id {course_id} not found"
        )
    
    update_data = course.dict(exclude_unset=True)

    # Allow updating course_code (normalized + uniqueness within each assigned department).
    if "course_code" in update_data:
        normalized_code = (update_data.get("course_code") or "").strip()
        if not normalized_code:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="course_code cannot be empty",
            )

        dept_ids = [
            r[0]
            for r in db.query(models.CourseDepartment.department_id)
            .filter(models.CourseDepartment.course_id == course_id)
            .all()
        ]
        for dept_id in dept_ids:
            duplicate_code = (
                db.query(models.Course.course_id)
                .join(models.CourseDepartment, models.CourseDepartment.course_id == models.Course.course_id)
                .filter(models.CourseDepartment.department_id == dept_id)
                .filter(models.Course.course_code == normalized_code)
                .filter(models.Course.course_id != course_id)
                .first()
            )
            if duplicate_code:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Course with code {normalized_code} already exists in department {dept_id}",
                )

        update_data["course_code"] = normalized_code

    effective_data = {
        "course_code": db_course.course_code,
        "course_name": db_course.course_name,
        "year_level": db_course.year_level,
        "is_lab": db_course.is_lab,
        "units": db_course.units,
        "pay_units": db_course.pay_units,
        "lecture_hours": db_course.lecture_hours,
        "lab_hours": db_course.lab_hours,
        "description": db_course.description,
    }
    effective_data.update(update_data)
    effective_data = _normalize_course_fields(effective_data)

    keys_to_apply = set(update_data.keys())
    if "pay_units" not in update_data and any(k in update_data for k in ("units", "lecture_hours", "lab_hours")):
        keys_to_apply.add("pay_units")
    if "units" in update_data:
        try:
            if int(update_data["units"]) == 4:
                keys_to_apply.update({"lecture_hours", "lab_hours", "is_lab", "pay_units"})
        except Exception:
            pass

    for field in keys_to_apply:
        value = effective_data.get(field)
        setattr(db_course, field, value)
    
    db.add(db_course)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Course update conflicted with existing data. Please refresh and retry.",
        )
    db.refresh(db_course)
    
    return db_course


@router.post(
    "/{course_id}/clone-for-department",
    response_model=schemas.CourseResponse,
    status_code=status.HTTP_201_CREATED,
)
def clone_course_for_department(
    course_id: int,
    payload: schemas.CourseCloneForDepartmentRequest,
    db: Session = Depends(get_db),
):
    """Clone a course into a department-specific copy.

    If the course is assigned to multiple departments and a user needs to edit
    it for just one department, we create a new `courses` row, move the
    `course_departments` link for that department, and (optionally) move that
    department's offerings. This prevents edits from affecting other
    departments.
    """

    department_id = (payload.department_id or "").strip()
    if not department_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="department_id is required",
        )

    course = db.query(models.Course).filter(models.Course.course_id == course_id).first()
    if not course:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Course with id {course_id} not found",
        )

    dept = db.query(models.Department).filter(models.Department.department_id == department_id).first()
    if not dept:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Department with id {department_id} not found",
        )

    assignment = (
        db.query(models.CourseDepartment)
        .filter(
            models.CourseDepartment.course_id == course_id,
            models.CourseDepartment.department_id == department_id,
        )
        .first()
    )
    if not assignment:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Course {course_id} is not assigned to department {department_id}",
        )

    dept_count = (
        db.query(models.CourseDepartment.course_department_id)
        .filter(models.CourseDepartment.course_id == course_id)
        .count()
    )
    # If it's already department-specific, nothing to do.
    if dept_count <= 1:
        return course

    # Clone the course row
    db_course = models.Course(
        course_code=course.course_code,
        course_name=course.course_name,
        year_level=course.year_level,
        is_lab=course.is_lab,
        units=course.units,
        pay_units=course.pay_units,
        lecture_hours=course.lecture_hours,
        lab_hours=course.lab_hours,
        description=course.description,
    )
    db.add(db_course)
    db.flush()  # assign course_id

    # Move the department assignment to the cloned course
    assignment.course_id = db_course.course_id
    db.add(assignment)

    # Clone course policies so the new course starts identical but can diverge.
    if payload.clone_policies:
        for row in (
            db.query(models.CourseTimeslot)
            .filter(models.CourseTimeslot.course_id == course_id)
            .all()
        ):
            db.add(
                models.CourseTimeslot(
                    course_id=db_course.course_id,
                    timeslot_id=row.timeslot_id,
                    meeting_type=row.meeting_type,
                    is_required=row.is_required,
                )
            )

        for row in (
            db.query(models.CourseRoom)
            .filter(models.CourseRoom.course_id == course_id)
            .all()
        ):
            db.add(
                models.CourseRoom(
                    course_id=db_course.course_id,
                    room_id=row.room_id,
                    meeting_type=row.meeting_type,
                    is_preferred=row.is_preferred,
                    priority=row.priority,
                    notes=row.notes,
                )
            )

    # Move offerings for this department only.
    if payload.move_offerings:
        (
            db.query(models.CourseOffering)
            .filter(models.CourseOffering.course_id == course_id)
            .filter(models.CourseOffering.department_id == department_id)
            .update({models.CourseOffering.course_id: db_course.course_id}, synchronize_session=False)
        )

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Course clone operation conflicted with existing data. Please retry.",
        )
    db.refresh(db_course)
    return db_course

@router.delete("/{course_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_course(course_id: int, db: Session = Depends(get_db)):
    """Delete a course (if not in use)"""
    db_course = db.query(models.Course).filter(models.Course.course_id == course_id).first()
    
    if not db_course:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Course with id {course_id} not found"
        )
    
    # Check for references
    offering_count = db.query(models.CourseOffering).filter(
        models.CourseOffering.course_id == course_id
    ).count()
    
    if offering_count > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot delete course with {offering_count} offerings"
        )
    
    db.delete(db_course)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Course cannot be deleted because it is still referenced by related records.",
        )
    
    return None

@router.get("/{course_id}/departments", response_model=List[schemas.DepartmentResponse])
def get_course_departments(course_id: int, db: Session = Depends(get_db)):
    """Get departments that own/offer this course"""
    course_departments = db.query(models.CourseDepartment).filter(
        models.CourseDepartment.course_id == course_id
    ).all()
    
    departments = [cd.department for cd in course_departments]
    return departments

@router.post("/{course_id}/departments", response_model=schemas.CourseDepartmentResponse,
            status_code=status.HTTP_201_CREATED)
def assign_course_to_department(course_id: int, assignment: schemas.CourseDepartmentCreate,
                               db: Session = Depends(get_db)):
    """Assign a course to a department"""
    # Verify course exists
    course = db.query(models.Course).filter(models.Course.course_id == course_id).first()
    if not course:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Course with id {course_id} not found"
        )
    
    # Verify department exists
    dept = db.query(models.Department).filter(
        models.Department.department_id == assignment.department_id
    ).first()
    if not dept:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Department with id {assignment.department_id} not found"
        )
    
    # Check for duplicate
    existing = db.query(models.CourseDepartment).filter(
        models.CourseDepartment.course_id == course_id,
        models.CourseDepartment.department_id == assignment.department_id
    ).first()
    
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Course {course_id} is already assigned to department {assignment.department_id}"
        )

    # Enforce uniqueness of course_code within a department.
    normalized_code = (course.course_code or "").strip()
    if normalized_code:
        duplicate_code = (
            db.query(models.Course.course_id)
            .join(models.CourseDepartment, models.CourseDepartment.course_id == models.Course.course_id)
            .filter(models.CourseDepartment.department_id == assignment.department_id)
            .filter(models.Course.course_code == normalized_code)
            .filter(models.Course.course_id != course_id)
            .first()
        )
        if duplicate_code:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Course with code {normalized_code} already exists in department {assignment.department_id}",
            )
    
    # `course_id` is provided by the path. The request schema also includes `course_id`
    # for historical reasons / client convenience; ignore it to avoid passing it twice.
    db_assignment = models.CourseDepartment(course_id=course_id, **assignment.dict(exclude={"course_id"}))
    db.add(db_assignment)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Course-department assignment conflicted with existing data.",
        )
    db.refresh(db_assignment)
    
    return db_assignment

@router.delete("/{course_id}/departments/{department_id}", status_code=status.HTTP_204_NO_CONTENT)
def unassign_course_from_department(course_id: int, department_id: str, db: Session = Depends(get_db)):
    """Remove course from department"""
    assignment = db.query(models.CourseDepartment).filter(
        models.CourseDepartment.course_id == course_id,
        models.CourseDepartment.department_id == department_id
    ).first()
    
    if not assignment:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Course {course_id} is not assigned to department {department_id}"
        )
    
    db.delete(assignment)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Course-department unassignment failed because related records still depend on it.",
        )
    
    return None

@router.get("/{course_id}/timeslots", response_model=List[schemas.CourseTimeslotResponse])
def get_course_timeslots(course_id: int, db: Session = Depends(get_db)):
    """Get timeslot requirements for a course"""
    course_timeslots = db.query(models.CourseTimeslot).filter(
        models.CourseTimeslot.course_id == course_id
    ).all()
    
    return course_timeslots

@router.post("/{course_id}/timeslots", response_model=schemas.CourseTimeslotResponse,
            status_code=status.HTTP_201_CREATED)
def add_course_timeslot(course_id: int, timeslot: schemas.CourseTimeslotCreate,
                       db: Session = Depends(get_db)):
    """Add timeslot requirement for a course"""
    # Verify course exists
    course = db.query(models.Course).filter(models.Course.course_id == course_id).first()
    if not course:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Course with id {course_id} not found"
        )
    
    # Verify timeslot exists
    ts = db.query(models.Timeslot).filter(
        models.Timeslot.timeslot_id == timeslot.timeslot_id
    ).first()
    if not ts:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Timeslot with id {timeslot.timeslot_id} not found"
        )
    
    # Check for duplicate
    existing = db.query(models.CourseTimeslot).filter(
        models.CourseTimeslot.course_id == course_id,
        models.CourseTimeslot.timeslot_id == timeslot.timeslot_id,
        models.CourseTimeslot.meeting_type == timeslot.meeting_type
    ).first()
    
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Timeslot requirement already exists"
        )
    
    db_timeslot = models.CourseTimeslot(course_id=course_id, **timeslot.dict(exclude={"course_id"}))
    db.add(db_timeslot)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Course timeslot creation conflicted with existing data.",
        )
    db.refresh(db_timeslot)
    
    return db_timeslot


@router.put("/{course_id}/timeslots/bulk", response_model=List[schemas.CourseTimeslotResponse])
def bulk_sync_course_timeslots(
    course_id: int,
    payload: schemas.CourseTimeslotBulkRequest,
    db: Session = Depends(get_db),
):
    """Bulk create / update / delete course-timeslot requirements in one transaction."""
    course = db.query(models.Course).filter(models.Course.course_id == course_id).first()
    if not course:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Course with id {course_id} not found",
        )

    current_rows = db.query(models.CourseTimeslot).filter(
        models.CourseTimeslot.course_id == course_id,
    ).all()
    existing_by_id = {int(row.course_timeslot_id): row for row in current_rows}

    seen_item_ids: set[int] = set()
    missing_row_ids: list[int] = []
    referenced_timeslot_ids: set[int] = set()
    desired_state_by_id: dict[int, dict] = {}

    for item in payload.items:
        row_id = int(item.course_timeslot_id)
        if row_id in seen_item_ids:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Duplicate bulk item for course_timeslot_id={row_id}",
            )
        seen_item_ids.add(row_id)

        current = existing_by_id.get(row_id)
        if current is None:
            missing_row_ids.append(row_id)
            continue

        if bool(item.delete):
            desired_state_by_id[row_id] = {"delete": True}
            continue

        next_timeslot_id = int(item.timeslot_id if item.timeslot_id is not None else current.timeslot_id)
        next_meeting_type = str(item.meeting_type or current.meeting_type)
        next_required = bool(item.is_required) if item.is_required is not None else bool(current.is_required)

        referenced_timeslot_ids.add(next_timeslot_id)
        desired_state_by_id[row_id] = {
            "delete": False,
            "timeslot_id": next_timeslot_id,
            "meeting_type": next_meeting_type,
            "is_required": next_required,
            "key_changed": (
                int(current.timeslot_id) != next_timeslot_id
                or str(current.meeting_type) != next_meeting_type
            ),
        }

    if missing_row_ids:
        missing_label = ", ".join(str(x) for x in sorted(set(missing_row_ids)))
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Course timeslot row(s) not found: {missing_label}",
        )

    if referenced_timeslot_ids:
        existing_timeslot_ids = {
            int(row.timeslot_id)
            for row in db.query(models.Timeslot.timeslot_id).filter(
                models.Timeslot.timeslot_id.in_(referenced_timeslot_ids)
            ).all()
        }
        missing_timeslot_ids = sorted(referenced_timeslot_ids - existing_timeslot_ids)
        if missing_timeslot_ids:
            missing_label = ", ".join(str(x) for x in missing_timeslot_ids)
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Timeslot(s) not found: {missing_label}",
            )

    final_keys: set[tuple[int, str]] = set()
    for row in current_rows:
        row_id = int(row.course_timeslot_id)
        desired = desired_state_by_id.get(row_id)
        if desired and bool(desired.get("delete")):
            continue

        if desired:
            key = (int(desired["timeslot_id"]), str(desired["meeting_type"]))
        else:
            key = (int(row.timeslot_id), str(row.meeting_type))

        if key in final_keys:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Bulk update would create duplicate timeslot requirements for this course.",
            )
        final_keys.add(key)

    rows_to_delete: list[models.CourseTimeslot] = []
    for row_id, desired in desired_state_by_id.items():
        current = existing_by_id[row_id]
        if bool(desired.get("delete")) or bool(desired.get("key_changed")):
            rows_to_delete.append(current)

    for row in rows_to_delete:
        db.delete(row)

    if rows_to_delete:
        db.flush()

    for row_id, desired in desired_state_by_id.items():
        if bool(desired.get("delete")):
            continue

        current = existing_by_id[row_id]
        if bool(desired.get("key_changed")):
            db.add(
                models.CourseTimeslot(
                    course_id=course_id,
                    timeslot_id=int(desired["timeslot_id"]),
                    meeting_type=str(desired["meeting_type"]),
                    is_required=bool(desired["is_required"]),
                )
            )
            continue

        current.is_required = bool(desired["is_required"])
        db.add(current)

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Bulk course timeslot update conflicted with existing data.",
        )

    return db.query(models.CourseTimeslot).filter(
        models.CourseTimeslot.course_id == course_id,
    ).order_by(models.CourseTimeslot.course_timeslot_id.asc()).all()


@router.put("/{course_id}/timeslots/{timeslot_id}/{meeting_type}", response_model=schemas.CourseTimeslotResponse)
def update_course_timeslot(
    course_id: int,
    timeslot_id: int,
    meeting_type: str,
    payload: schemas.CourseTimeslotUpdate,
    db: Session = Depends(get_db),
):
    """Update timeslot requirement details for a course.

    Identity lookup still uses (course_id, timeslot_id, meeting_type), but the row may
    be moved to a different timeslot / meeting_type as part of the update.
    """
    course_timeslot = db.query(models.CourseTimeslot).filter(
        models.CourseTimeslot.course_id == course_id,
        models.CourseTimeslot.timeslot_id == timeslot_id,
        models.CourseTimeslot.meeting_type == meeting_type,
    ).first()

    if not course_timeslot:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Timeslot requirement not found",
        )

    update_data = payload.dict(exclude_unset=True)
    next_timeslot_id = int(update_data.get("timeslot_id", course_timeslot.timeslot_id) or course_timeslot.timeslot_id)
    next_meeting_type = str(update_data.get("meeting_type") or course_timeslot.meeting_type)

    if next_timeslot_id != int(course_timeslot.timeslot_id):
        ts = db.query(models.Timeslot).filter(
            models.Timeslot.timeslot_id == next_timeslot_id,
        ).first()
        if not ts:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Timeslot with id {next_timeslot_id} not found",
            )

    duplicate = db.query(models.CourseTimeslot).filter(
        models.CourseTimeslot.course_id == course_id,
        models.CourseTimeslot.timeslot_id == next_timeslot_id,
        models.CourseTimeslot.meeting_type == next_meeting_type,
        models.CourseTimeslot.course_timeslot_id != course_timeslot.course_timeslot_id,
    ).first()
    if duplicate:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Timeslot requirement already exists",
        )

    course_timeslot.timeslot_id = next_timeslot_id
    course_timeslot.meeting_type = next_meeting_type
    if "is_required" in update_data:
        course_timeslot.is_required = bool(update_data["is_required"])

    db.add(course_timeslot)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Course timeslot update conflicted with existing data.",
        )
    db.refresh(course_timeslot)
    return course_timeslot

@router.delete("/{course_id}/timeslots/{timeslot_id}/{meeting_type}", status_code=status.HTTP_204_NO_CONTENT)
def remove_course_timeslot(course_id: int, timeslot_id: int, meeting_type: str, db: Session = Depends(get_db)):
    """Remove timeslot requirement from course"""
    course_timeslot = db.query(models.CourseTimeslot).filter(
        models.CourseTimeslot.course_id == course_id,
        models.CourseTimeslot.timeslot_id == timeslot_id,
        models.CourseTimeslot.meeting_type == meeting_type
    ).first()
    
    if not course_timeslot:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Timeslot requirement not found"
        )
    
    db.delete(course_timeslot)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Course timeslot delete failed because related records still depend on it.",
        )
    
    return None
