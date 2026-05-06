"""Custodians API endpoints.

Custodians are used primarily for SC3 (custodian working hours) and room assignment.
"""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from typing import List

from app.database import get_db
from app import models, schemas

router = APIRouter()


@router.get("", response_model=List[schemas.CustodianResponse])
def list_custodians(skip: int = 0, limit: int = 100, db: Session = Depends(get_db)):
    custodians = db.query(models.Custodian).offset(skip).limit(limit).all()
    return custodians


@router.get("/{custodian_id}", response_model=schemas.CustodianResponse)
def get_custodian(custodian_id: int, db: Session = Depends(get_db)):
    custodian = db.query(models.Custodian).filter(models.Custodian.custodian_id == custodian_id).first()
    if not custodian:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Custodian with id {custodian_id} not found",
        )
    return custodian


@router.post("", response_model=schemas.CustodianResponse, status_code=status.HTTP_201_CREATED)
def create_custodian(payload: schemas.CustodianCreate, db: Session = Depends(get_db)):
    # Check for duplicate employee_id
    existing = db.query(models.Custodian).filter(models.Custodian.employee_id == payload.employee_id).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Custodian with employee_id {payload.employee_id} already exists",
        )

    # Validate department_id when provided
    if payload.department_id:
        dept = db.query(models.Department).filter(models.Department.department_id == payload.department_id).first()
        if not dept:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Department with id {payload.department_id} not found",
            )

    custodian = models.Custodian(**payload.model_dump())
    db.add(custodian)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Custodian creation conflicted with existing data. Please refresh and retry.",
        )
    db.refresh(custodian)
    return custodian


@router.put("/{custodian_id}", response_model=schemas.CustodianResponse)
def update_custodian(custodian_id: int, payload: schemas.CustodianUpdate, db: Session = Depends(get_db)):
    custodian = db.query(models.Custodian).filter(models.Custodian.custodian_id == custodian_id).first()
    if not custodian:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Custodian with id {custodian_id} not found",
        )

    update_data = payload.model_dump(exclude_unset=True)

    if "employee_id" in update_data:
        employee_id = str(update_data["employee_id"] or "").strip()
        if not employee_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="employee_id is required",
            )
        duplicate = (
            db.query(models.Custodian)
            .filter(models.Custodian.employee_id == employee_id)
            .filter(models.Custodian.custodian_id != custodian_id)
            .first()
        )
        if duplicate:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Custodian with employee_id {employee_id} already exists",
            )
        update_data["employee_id"] = employee_id

    if "department_id" in update_data and update_data["department_id"]:
        dept = db.query(models.Department).filter(models.Department.department_id == update_data["department_id"]).first()
        if not dept:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Department with id {update_data['department_id']} not found",
            )

    for field, value in update_data.items():
        setattr(custodian, field, value)

    db.add(custodian)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Custodian update conflicted with existing data. Please refresh and retry.",
        )
    db.refresh(custodian)
    return custodian


@router.delete("/{custodian_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_custodian(custodian_id: int, db: Session = Depends(get_db)):
    custodian = db.query(models.Custodian).filter(models.Custodian.custodian_id == custodian_id).first()
    if not custodian:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Custodian with id {custodian_id} not found",
        )

    room_count = db.query(models.Room).filter(models.Room.custodian_id == custodian_id).count()
    if room_count > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot delete custodian assigned to {room_count} room(s)",
        )

    db.delete(custodian)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Custodian cannot be deleted because it is still referenced.",
        )
    return None
