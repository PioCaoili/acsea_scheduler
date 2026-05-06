"""
Timeslots API endpoints
"""
from fastapi import APIRouter, Depends, HTTPException, status, Query
from sqlalchemy import case
from sqlalchemy.orm import Session
from typing import List, Optional
from datetime import time

from app.database import get_db
from app import models, schemas

router = APIRouter()

# ============================================================================
# TIMESLOTS
# ============================================================================

@router.get("", response_model=List[schemas.TimeslotResponse])
def list_timeslots(
    skip: int = 0,
    limit: int = 100,
    day_of_week: Optional[str] = Query(None),
    is_blocked: Optional[bool] = Query(None),
    db: Session = Depends(get_db)
):
    """Get all timeslots with optional filters"""
    query = db.query(models.Timeslot)
    
    if day_of_week:
        query = query.filter(models.Timeslot.day_of_week == day_of_week)
    
    if is_blocked is not None:
        query = query.filter(models.Timeslot.is_blocked == is_blocked)

    day_order = case(
        (models.Timeslot.day_of_week == "Monday", 1),
        (models.Timeslot.day_of_week == "Tuesday", 2),
        (models.Timeslot.day_of_week == "Wednesday", 3),
        (models.Timeslot.day_of_week == "Thursday", 4),
        (models.Timeslot.day_of_week == "Friday", 5),
        (models.Timeslot.day_of_week == "Saturday", 6),
        (models.Timeslot.day_of_week == "Sunday", 7),
        else_=99,
    )
    query = query.order_by(day_order, models.Timeslot.start_time, models.Timeslot.end_time)
    
    timeslots = query.offset(skip).limit(limit).all()
    return timeslots

@router.get("/{timeslot_id}", response_model=schemas.TimeslotResponse)
def get_timeslot(timeslot_id: int, db: Session = Depends(get_db)):
    """Get a specific timeslot"""
    timeslot = db.query(models.Timeslot).filter(
        models.Timeslot.timeslot_id == timeslot_id
    ).first()
    
    if not timeslot:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Timeslot with id {timeslot_id} not found"
        )
    
    return timeslot

@router.post("", response_model=schemas.TimeslotResponse, status_code=status.HTTP_201_CREATED)
def create_timeslot(timeslot: schemas.TimeslotCreate, db: Session = Depends(get_db)):
    """Create a new timeslot"""
    # Check for duplicate
    existing = db.query(models.Timeslot).filter(
        models.Timeslot.day_of_week == timeslot.day_of_week,
        models.Timeslot.start_time == timeslot.start_time,
        models.Timeslot.end_time == timeslot.end_time
    ).first()
    
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Timeslot already exists for {timeslot.day_of_week} {timeslot.start_time}-{timeslot.end_time}"
        )
    
    db_timeslot = models.Timeslot(**timeslot.dict())
    db.add(db_timeslot)
    db.commit()
    db.refresh(db_timeslot)
    
    return db_timeslot

@router.put("/{timeslot_id}", response_model=schemas.TimeslotResponse)
def update_timeslot(timeslot_id: int, timeslot: schemas.TimeslotUpdate,
                   db: Session = Depends(get_db)):
    """Update a timeslot"""
    db_timeslot = db.query(models.Timeslot).filter(
        models.Timeslot.timeslot_id == timeslot_id
    ).first()
    
    if not db_timeslot:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Timeslot with id {timeslot_id} not found"
        )
    
    update_data = timeslot.dict(exclude_unset=True)

    # If day/start/end are being changed, ensure the unique constraint won't be violated.
    next_day = update_data.get("day_of_week", db_timeslot.day_of_week)
    next_start = update_data.get("start_time", db_timeslot.start_time)
    next_end = update_data.get("end_time", db_timeslot.end_time)

    if (
        ("day_of_week" in update_data)
        or ("start_time" in update_data)
        or ("end_time" in update_data)
    ):
        existing = (
            db.query(models.Timeslot)
            .filter(
                models.Timeslot.day_of_week == next_day,
                models.Timeslot.start_time == next_start,
                models.Timeslot.end_time == next_end,
                models.Timeslot.timeslot_id != timeslot_id,
            )
            .first()
        )
        if existing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Timeslot already exists for {next_day} {next_start}-{next_end}",
            )

        # If duration isn't explicitly provided, recompute it from times.
        if "duration_hours" not in update_data:
            start_minutes = int(next_start.hour) * 60 + int(next_start.minute)
            end_minutes = int(next_end.hour) * 60 + int(next_end.minute)
            if end_minutes <= start_minutes:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="end_time must be after start_time",
                )
            update_data["duration_hours"] = (end_minutes - start_minutes) / 60.0
    for field, value in update_data.items():
        setattr(db_timeslot, field, value)

    # Keep generated schedules consistent if the underlying timeslot time/day changed.
    if any(k in update_data for k in ("day_of_week", "start_time", "end_time")):
        db.query(models.GeneratedSchedule).filter(
            models.GeneratedSchedule.timeslot_id == timeslot_id
        ).update(
            {
                models.GeneratedSchedule.day_of_week: db_timeslot.day_of_week,
                models.GeneratedSchedule.start_time: db_timeslot.start_time,
                models.GeneratedSchedule.end_time: db_timeslot.end_time,
            },
            synchronize_session=False,
        )
    
    db.add(db_timeslot)
    db.commit()
    db.refresh(db_timeslot)
    
    return db_timeslot

@router.delete("/{timeslot_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_timeslot(timeslot_id: int, db: Session = Depends(get_db)):
    """Delete a timeslot"""
    db_timeslot = db.query(models.Timeslot).filter(
        models.Timeslot.timeslot_id == timeslot_id
    ).first()
    
    if not db_timeslot:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Timeslot with id {timeslot_id} not found"
        )
    
    # Check for references
    schedule_count = db.query(models.GeneratedSchedule).filter(
        models.GeneratedSchedule.timeslot_id == timeslot_id
    ).count()
    
    if schedule_count > 0:
        # Soft-delete by blocking the timeslot so it stops being selectable,
        # but keep existing schedules intact.
        db_timeslot.is_blocked = True
        db.add(db_timeslot)
        db.commit()
        return None
    
    db.delete(db_timeslot)
    db.commit()
    
    return None
