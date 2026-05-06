"""
Violation Rules API endpoints
"""
from fastapi import APIRouter, Depends, HTTPException, status, Query
from sqlalchemy.orm import Session
from typing import List, Optional

from app.database import get_db
from app import models, schemas

router = APIRouter()

# ============================================================================
# VIOLATION_RULES
# ============================================================================

@router.get("", response_model=List[schemas.ViolationRuleResponse])
def list_violation_rules(
    skip: int = 0,
    limit: int = 100,
    constraint_type: Optional[str] = Query(None),
    db: Session = Depends(get_db)
):
    """Get all violation rules with optional filters"""
    query = db.query(models.ViolationRule)
    
    if constraint_type:
        query = query.filter(models.ViolationRule.constraint_type == constraint_type)
    
    rules = query.offset(skip).limit(limit).all()
    return rules

@router.get("/{rule_id}", response_model=schemas.ViolationRuleResponse)
def get_violation_rule(rule_id: int, db: Session = Depends(get_db)):
    """Get a specific violation rule"""
    rule = db.query(models.ViolationRule).filter(
        models.ViolationRule.rule_id == rule_id
    ).first()
    
    if not rule:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Violation rule with id {rule_id} not found"
        )
    
    return rule

@router.post("", response_model=schemas.ViolationRuleResponse, status_code=status.HTTP_201_CREATED)
def create_violation_rule(rule: schemas.ViolationRuleCreate, db: Session = Depends(get_db)):
    """Create a new violation rule"""
    # Check for duplicate code
    existing = db.query(models.ViolationRule).filter(
        models.ViolationRule.rule_code == rule.rule_code
    ).first()
    
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Violation rule with code {rule.rule_code} already exists"
        )
    
    db_rule = models.ViolationRule(**rule.dict())
    db.add(db_rule)
    db.commit()
    db.refresh(db_rule)
    
    return db_rule

@router.put("/{rule_id}", response_model=schemas.ViolationRuleResponse)
def update_violation_rule(rule_id: int, rule: schemas.ViolationRuleUpdate,
                         db: Session = Depends(get_db)):
    """Update a violation rule"""
    db_rule = db.query(models.ViolationRule).filter(
        models.ViolationRule.rule_id == rule_id
    ).first()
    
    if not db_rule:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Violation rule with id {rule_id} not found"
        )
    
    update_data = rule.dict(exclude_unset=True)
    for field, value in update_data.items():
        setattr(db_rule, field, value)
    
    db.add(db_rule)
    db.commit()
    db.refresh(db_rule)
    
    return db_rule

@router.delete("/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_violation_rule(rule_id: int, db: Session = Depends(get_db)):
    """Delete a violation rule"""
    db_rule = db.query(models.ViolationRule).filter(
        models.ViolationRule.rule_id == rule_id
    ).first()
    
    if not db_rule:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Violation rule with id {rule_id} not found"
        )
    
    # Check for references
    violation_count = db.query(models.ScheduleViolation).filter(
        models.ScheduleViolation.rule_id == rule_id
    ).count()
    
    if violation_count > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot delete rule with {violation_count} violations recorded"
        )
    
    db.delete(db_rule)
    db.commit()
    
    return None
