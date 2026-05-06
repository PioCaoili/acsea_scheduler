"""
Department Groups API endpoints (the "real" academic departments that group programs).
"""
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from typing import List

from app.database import get_db
from app import models, schemas

router = APIRouter()


@router.get("", response_model=List[schemas.DepartmentGroupResponse])
def list_department_groups(skip: int = 0, limit: int = 100, db: Session = Depends(get_db)):
    """Get all department groups with pagination."""
    return db.query(models.DepartmentGroup).offset(skip).limit(limit).all()


@router.get("/{group_id}", response_model=schemas.DepartmentGroupResponse)
def get_department_group(group_id: str, db: Session = Depends(get_db)):
    """Get a specific department group."""
    group = db.query(models.DepartmentGroup).filter(
        models.DepartmentGroup.group_id == group_id
    ).first()
    if not group:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=f"Department group with id {group_id} not found")
    return group


@router.post("", response_model=schemas.DepartmentGroupResponse, status_code=status.HTTP_201_CREATED)
def create_department_group(payload: schemas.DepartmentGroupCreate, db: Session = Depends(get_db)):
    """Create a new department group."""
    existing = db.query(models.DepartmentGroup).filter(
        models.DepartmentGroup.group_code == payload.group_code
    ).first()
    if existing:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"Department group with code {payload.group_code} already exists")

    db_group = models.DepartmentGroup(group_id=payload.group_code, **payload.dict())
    db.add(db_group)
    db.commit()
    db.refresh(db_group)
    return db_group


@router.put("/{group_id}", response_model=schemas.DepartmentGroupResponse)
def update_department_group(group_id: str, payload: schemas.DepartmentGroupUpdate,
                            db: Session = Depends(get_db)):
    """Update a department group."""
    db_group = db.query(models.DepartmentGroup).filter(
        models.DepartmentGroup.group_id == group_id
    ).first()
    if not db_group:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=f"Department group with id {group_id} not found")

    for field, value in payload.dict(exclude_unset=True).items():
        setattr(db_group, field, value)

    db.add(db_group)
    db.commit()
    db.refresh(db_group)
    return db_group


@router.delete("/{group_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_department_group(group_id: str, db: Session = Depends(get_db)):
    """Delete a department group (if no programs reference it)."""
    db_group = db.query(models.DepartmentGroup).filter(
        models.DepartmentGroup.group_id == group_id
    ).first()
    if not db_group:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=f"Department group with id {group_id} not found")

    program_count = db.query(models.Department).filter(
        models.Department.department_group_id == group_id
    ).count()
    if program_count > 0:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail=f"Cannot delete department with {program_count} programs assigned")

    db.delete(db_group)
    db.commit()
    return None


@router.get("/{group_id}/programs", response_model=List[schemas.DepartmentResponse])
def get_department_group_programs(group_id: str, db: Session = Depends(get_db)):
    """Get all programs belonging to a department group."""
    return (
        db.query(models.Department)
        .filter(models.Department.department_group_id == group_id)
        .all()
    )
