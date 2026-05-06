"""
Rooms API endpoints
"""
from fastapi import APIRouter, Depends, HTTPException, status, Query
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from typing import List, Optional

from app.database import get_db
from app import models, schemas

router = APIRouter()

# ============================================================================
# ROOMS
# ============================================================================

@router.get("", response_model=List[schemas.RoomResponse])
def list_rooms(
    skip: int = 0,
    limit: int = 100,
    is_lab: Optional[bool] = Query(None),
    capacity_min: Optional[int] = Query(None),
    capacity_max: Optional[int] = Query(None),
    db: Session = Depends(get_db)
):
    """Get all rooms with optional filters"""
    query = db.query(models.Room)
    
    if is_lab is not None:
        query = query.filter(models.Room.is_lab == is_lab)
    
    if capacity_min is not None:
        query = query.filter(models.Room.capacity >= capacity_min)
    
    if capacity_max is not None:
        query = query.filter(models.Room.capacity <= capacity_max)
    
    rooms = query.offset(skip).limit(limit).all()
    return rooms

@router.get("/{room_id}", response_model=schemas.RoomResponse)
def get_room(room_id: int, db: Session = Depends(get_db)):
    """Get a specific room"""
    room = db.query(models.Room).filter(models.Room.room_id == room_id).first()
    
    if not room:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Room with id {room_id} not found"
        )
    
    return room

@router.post("", response_model=schemas.RoomResponse, status_code=status.HTTP_201_CREATED)
def create_room(room: schemas.RoomCreate, db: Session = Depends(get_db)):
    """Create a new room"""
    # Check for duplicate code
    existing = db.query(models.Room).filter(models.Room.room_code == room.room_code).first()
    
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Room with code {room.room_code} already exists"
        )
    
    db_room = models.Room(**room.dict())
    db.add(db_room)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Room creation conflicted with existing data. Please refresh and retry.",
        )
    db.refresh(db_room)
    
    return db_room

@router.put("/{room_id}", response_model=schemas.RoomResponse)
def update_room(room_id: int, room: schemas.RoomUpdate, db: Session = Depends(get_db)):
    """Update a room"""
    db_room = db.query(models.Room).filter(models.Room.room_id == room_id).first()
    
    if not db_room:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Room with id {room_id} not found"
        )
    
    update_data = room.dict(exclude_unset=True)
    for field, value in update_data.items():
        setattr(db_room, field, value)
    
    db.add(db_room)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Room update conflicted with existing data. Please refresh and retry.",
        )
    db.refresh(db_room)
    
    return db_room

@router.delete("/{room_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_room(room_id: int, db: Session = Depends(get_db)):
    """Delete a room (if not in use)"""
    db_room = db.query(models.Room).filter(models.Room.room_id == room_id).first()
    
    if not db_room:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Room with id {room_id} not found"
        )
    
    # Check for references
    schedule_count = db.query(models.GeneratedSchedule).filter(
        models.GeneratedSchedule.room_id == room_id
    ).count()
    
    if schedule_count > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot delete room with {schedule_count} schedule entries"
        )
    
    db.delete(db_room)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Room cannot be deleted because it is still referenced by other records.",
        )
    
    return None

@router.get("/{room_id}/departments", response_model=List[schemas.DepartmentResponse])
def get_room_departments(room_id: int, db: Session = Depends(get_db)):
    """Get all departments this room belongs to"""
    room_departments = db.query(models.RoomDepartment).filter(
        models.RoomDepartment.room_id == room_id
    ).all()
    
    departments = [rd.department for rd in room_departments]
    return departments

@router.post("/{room_id}/departments", response_model=schemas.RoomDepartmentResponse,
            status_code=status.HTTP_201_CREATED)
def assign_room_to_department(room_id: int, assignment: schemas.RoomDepartmentCreate,
                             db: Session = Depends(get_db)):
    """Assign a room to a department"""
    # Verify room exists
    room = db.query(models.Room).filter(models.Room.room_id == room_id).first()
    if not room:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Room with id {room_id} not found"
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
    existing = db.query(models.RoomDepartment).filter(
        models.RoomDepartment.room_id == room_id,
        models.RoomDepartment.department_id == assignment.department_id
    ).first()
    
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Room {room_id} is already assigned to department {assignment.department_id}"
        )
    
    db_assignment = models.RoomDepartment(room_id=room_id, **assignment.dict())
    db.add(db_assignment)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Room-department assignment conflicted with existing data.",
        )
    db.refresh(db_assignment)
    
    return db_assignment

@router.delete("/{room_id}/departments/{department_id}", status_code=status.HTTP_204_NO_CONTENT)
def unassign_room_from_department(room_id: int, department_id: str, db: Session = Depends(get_db)):
    """Remove room from department"""
    assignment = db.query(models.RoomDepartment).filter(
        models.RoomDepartment.room_id == room_id,
        models.RoomDepartment.department_id == department_id
    ).first()
    
    if not assignment:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Room {room_id} is not assigned to department {department_id}"
        )
    
    db.delete(assignment)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Room-department unassignment failed due to related records.",
        )
    
    return None
