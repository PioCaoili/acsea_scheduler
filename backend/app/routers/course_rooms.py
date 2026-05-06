"""
Course-Room Assignment API endpoints.

Allows users to assign multiple allowed rooms to a course for scheduling.
If a course has NO entries in course_rooms, all compatible rooms are allowed.
If a course has entries, ONLY those rooms are considered during scheduling.
"""
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.database import get_db
from app import models, schemas

router = APIRouter()


@router.get("/", response_model=List[schemas.CourseRoomWithDetails])
def list_course_rooms(
    course_id: Optional[int] = Query(None, description="Filter by course ID"),
    room_id: Optional[int] = Query(None, description="Filter by room ID"),
    meeting_type: Optional[str] = Query(None, description="Filter by meeting type (lecture/lab/any)"),
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
):
    """List course-room assignments with optional filters."""
    query = db.query(models.CourseRoom)
    
    if course_id is not None:
        query = query.filter(models.CourseRoom.course_id == course_id)
    if room_id is not None:
        query = query.filter(models.CourseRoom.room_id == room_id)
    if meeting_type:
        query = query.filter(models.CourseRoom.meeting_type == meeting_type)
    
    items = query.order_by(models.CourseRoom.course_id, models.CourseRoom.priority.desc()).offset(skip).limit(limit).all()
    
    # Enrich with course and room details
    result = []
    for cr in items:
        course = db.query(models.Course).filter(models.Course.course_id == cr.course_id).first()
        room = db.query(models.Room).filter(models.Room.room_id == cr.room_id).first()
        result.append(schemas.CourseRoomWithDetails(
            course_room_id=cr.course_room_id,
            course_id=cr.course_id,
            room_id=cr.room_id,
            meeting_type=cr.meeting_type,
            is_preferred=cr.is_preferred,
            priority=cr.priority,
            notes=cr.notes,
            created_at=cr.created_at,
            updated_at=cr.updated_at,
            course_code=course.course_code if course else None,
            course_name=course.course_name if course else None,
            room_code=room.room_code if room else None,
            room_name=room.room_name if room else None,
            room_is_lab=room.is_lab if room else None,
            room_capacity=room.capacity if room else None,
        ))
    
    return result


@router.get("/courses-with-rooms")
def list_courses_with_room_assignments(
    db: Session = Depends(get_db),
):
    """Get all courses with their assigned room count (for overview display)."""
    courses = db.query(models.Course).order_by(models.Course.course_code).all()
    
    result = []
    for course in courses:
        room_count = db.query(models.CourseRoom).filter(
            models.CourseRoom.course_id == course.course_id
        ).count()
        
        result.append({
            "course_id": course.course_id,
            "course_code": course.course_code,
            "course_name": course.course_name,
            "is_lab": course.is_lab,
            "lecture_hours": course.lecture_hours,
            "lab_hours": course.lab_hours,
            "assigned_room_count": room_count,
            "uses_all_rooms": room_count == 0,
        })
    
    return result


@router.get("/{course_room_id}", response_model=schemas.CourseRoomWithDetails)
def get_course_room(
    course_room_id: int,
    db: Session = Depends(get_db),
):
    """Get a specific course-room assignment."""
    cr = db.query(models.CourseRoom).filter(models.CourseRoom.course_room_id == course_room_id).first()
    if not cr:
        raise HTTPException(status_code=404, detail="Course-room assignment not found")
    
    course = db.query(models.Course).filter(models.Course.course_id == cr.course_id).first()
    room = db.query(models.Room).filter(models.Room.room_id == cr.room_id).first()
    
    return schemas.CourseRoomWithDetails(
        course_room_id=cr.course_room_id,
        course_id=cr.course_id,
        room_id=cr.room_id,
        meeting_type=cr.meeting_type,
        is_preferred=cr.is_preferred,
        priority=cr.priority,
        notes=cr.notes,
        created_at=cr.created_at,
        updated_at=cr.updated_at,
        course_code=course.course_code if course else None,
        course_name=course.course_name if course else None,
        room_code=room.room_code if room else None,
        room_name=room.room_name if room else None,
        room_is_lab=room.is_lab if room else None,
        room_capacity=room.capacity if room else None,
    )


@router.post("/", response_model=schemas.CourseRoomResponse, status_code=status.HTTP_201_CREATED)
def create_course_room(
    data: schemas.CourseRoomCreate,
    db: Session = Depends(get_db),
):
    """Create a new course-room assignment."""
    # Validate course exists
    course = db.query(models.Course).filter(models.Course.course_id == data.course_id).first()
    if not course:
        raise HTTPException(status_code=404, detail=f"Course {data.course_id} not found")
    
    # Validate room exists
    room = db.query(models.Room).filter(models.Room.room_id == data.room_id).first()
    if not room:
        raise HTTPException(status_code=404, detail=f"Room {data.room_id} not found")
    
    # Check for duplicate
    existing = db.query(models.CourseRoom).filter(
        models.CourseRoom.course_id == data.course_id,
        models.CourseRoom.room_id == data.room_id,
        models.CourseRoom.meeting_type == data.meeting_type,
    ).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Room {room.room_code} is already assigned to course {course.course_code} for {data.meeting_type}"
        )
    
    cr = models.CourseRoom(**data.model_dump())
    db.add(cr)
    db.commit()
    db.refresh(cr)
    return cr


@router.put("/{course_room_id}", response_model=schemas.CourseRoomResponse)
def update_course_room(
    course_room_id: int,
    data: schemas.CourseRoomUpdate,
    db: Session = Depends(get_db),
):
    """Update a course-room assignment."""
    cr = db.query(models.CourseRoom).filter(models.CourseRoom.course_room_id == course_room_id).first()
    if not cr:
        raise HTTPException(status_code=404, detail="Course-room assignment not found")
    
    update_data = data.model_dump(exclude_unset=True)
    for key, value in update_data.items():
        setattr(cr, key, value)
    
    db.commit()
    db.refresh(cr)
    return cr


@router.delete("/{course_room_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_course_room(
    course_room_id: int,
    db: Session = Depends(get_db),
):
    """Delete a course-room assignment."""
    cr = db.query(models.CourseRoom).filter(models.CourseRoom.course_room_id == course_room_id).first()
    if not cr:
        raise HTTPException(status_code=404, detail="Course-room assignment not found")
    
    db.delete(cr)
    db.commit()


@router.post("/bulk-assign", response_model=List[schemas.CourseRoomResponse])
def bulk_assign_rooms(
    data: schemas.CourseRoomBulkAssign,
    db: Session = Depends(get_db),
):
    """Bulk assign multiple rooms to a course (append-only for that meeting_type)."""
    # Validate course exists
    course = db.query(models.Course).filter(models.Course.course_id == data.course_id).first()
    if not course:
        raise HTTPException(status_code=404, detail=f"Course {data.course_id} not found")

    # Deduplicate requested room IDs while preserving user-provided order.
    normalized_room_ids: List[int] = []
    seen_room_ids = set()
    for room_id in data.room_ids:
        rid = int(room_id)
        if rid in seen_room_ids:
            continue
        seen_room_ids.add(rid)
        normalized_room_ids.append(rid)

    # Validate all requested rooms exist.
    existing_rooms = db.query(models.Room).filter(models.Room.room_id.in_(normalized_room_ids)).all() if normalized_room_ids else []
    existing_room_ids = {int(r.room_id) for r in existing_rooms}
    missing_room_ids = [rid for rid in normalized_room_ids if rid not in existing_room_ids]
    if missing_room_ids:
        missing = ', '.join(str(x) for x in missing_room_ids)
        raise HTTPException(status_code=404, detail=f"Room(s) not found: {missing}")

    # Keep existing rows and only append new ones for this course + meeting type.
    existing_assignments = db.query(models.CourseRoom).filter(
        models.CourseRoom.course_id == data.course_id,
        models.CourseRoom.meeting_type == data.meeting_type,
    ).all()
    existing_by_room = {int(cr.room_id): cr for cr in existing_assignments}
    next_priority = max((int(cr.priority or 0) for cr in existing_assignments), default=0)

    for room_id in normalized_room_ids:
        if room_id in existing_by_room:
            continue
        next_priority += 1
        cr = models.CourseRoom(
            course_id=data.course_id,
            room_id=room_id,
            meeting_type=data.meeting_type,
            is_preferred=data.is_preferred,
            priority=next_priority,
        )
        db.add(cr)

    db.commit()

    return db.query(models.CourseRoom).filter(
        models.CourseRoom.course_id == data.course_id,
        models.CourseRoom.meeting_type == data.meeting_type,
    ).order_by(models.CourseRoom.priority.desc(), models.CourseRoom.course_room_id.asc()).all()


@router.delete("/course/{course_id}", status_code=status.HTTP_204_NO_CONTENT)
def clear_course_rooms(
    course_id: int,
    meeting_type: Optional[str] = Query(None, description="Clear only for this meeting type"),
    db: Session = Depends(get_db),
):
    """Clear all room assignments for a course (makes it use all compatible rooms)."""
    query = db.query(models.CourseRoom).filter(models.CourseRoom.course_id == course_id)
    if meeting_type:
        query = query.filter(models.CourseRoom.meeting_type == meeting_type)
    
    count = query.delete(synchronize_session=False)
    db.commit()
    
    if count == 0:
        raise HTTPException(status_code=404, detail="No room assignments found for this course")
