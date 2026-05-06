"""Authentication helpers and FastAPI dependencies."""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError, jwt
from passlib.context import CryptContext
from sqlalchemy.orm import Session

from app import models
from app.database import get_db

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login")

JWT_SECRET_KEY = os.getenv("JWT_SECRET_KEY", "change-this-in-production")
JWT_ALGORITHM = os.getenv("JWT_ALGORITHM", "HS256")
JWT_EXPIRE_HOURS = int(os.getenv("JWT_EXPIRE_HOURS", "8") or 8)


def hash_password(plain: str) -> str:
    return pwd_context.hash(plain)


def verify_password(plain: str, hashed: str) -> bool:
    return pwd_context.verify(plain, hashed)


def create_access_token(*, user: models.User) -> str:
    expire = datetime.now(timezone.utc) + timedelta(hours=max(1, JWT_EXPIRE_HOURS))
    payload: dict[str, Any] = {
        "sub": str(user.user_id),
        "username": user.username,
        "role": user.role,
        "department_group": user.department_group,
        "exp": expire,
    }
    return jwt.encode(payload, JWT_SECRET_KEY, algorithm=JWT_ALGORITHM)


def get_current_user(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)) -> models.User:
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid authentication credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(token, JWT_SECRET_KEY, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub"))
    except (JWTError, ValueError, TypeError):
        raise unauthorized

    user = db.query(models.User).filter(models.User.user_id == user_id).first()
    if not user or not user.is_active:
        raise unauthorized
    return user


def require_admin(current_user: models.User = Depends(get_current_user)) -> models.User:
    if current_user.role != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required")
    return current_user


def get_effective_chair_mode(user: models.User) -> str:
    if user.role == "admin":
        return "all"
    return (user.department_group or "").strip().lower()


def _chair_group_to_department_group_ids(chair_group: str) -> list[str]:
    group = (chair_group or "").strip().lower()
    if group == "ece-cpe":
        return ["ECE_CPE"]
    if group == "ce-arch":
        return ["CIVIL_ARCH", "CE_ARCH"]
    if group == "bio":
        return ["NATSCI", "BIO"]
    if group == "math":
        return ["MATH"]
    return []


def get_allowed_department_ids(db: Session, user: models.User) -> set[str] | None:
    if user.role == "admin":
        return None

    group_ids = _chair_group_to_department_group_ids(user.department_group or "")
    if not group_ids:
        return set()

    rows = (
        db.query(models.Department.department_id)
        .filter(models.Department.department_group_id.in_(group_ids))
        .all()
    )
    return {str(dep_id) for (dep_id,) in rows if dep_id}


def ensure_department_access(db: Session, user: models.User, department_id: str | None) -> None:
    if user.role == "admin":
        return
    allowed = get_allowed_department_ids(db, user)
    if department_id is None or (allowed is not None and str(department_id) not in allowed):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Department access denied")
