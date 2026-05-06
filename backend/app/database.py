"""
Database configuration and connection management
"""
from sqlalchemy import create_engine, event
from urllib.parse import quote_plus
from sqlalchemy.orm import sessionmaker, Session, declarative_base
from contextlib import contextmanager
from typing import Generator
import os
from pathlib import Path
try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv():
        pass

try:
    # Prefer an explicit .env file if present.
    # This supports both:
    # - Running from backend/ (cwd has .env)
    # - Running from repo root with --app-dir .\backend (backend/.env exists)
    backend_dir = Path(__file__).resolve().parents[1]
    candidates = [Path.cwd() / ".env", backend_dir / ".env"]
    for env_path in candidates:
        if env_path.exists():
            load_dotenv(env_path)
            break
    else:
        load_dotenv()
except Exception:
    load_dotenv()

# Database connection URL
DB_USER = os.getenv("DB_USER", "root")
DB_PASSWORD = os.getenv("DB_PASSWORD", "password")
DB_HOST = os.getenv("DB_HOST", "localhost")
DB_PORT = os.getenv("DB_PORT", "3306")
DB_NAME = os.getenv("DB_NAME", "scheduling_system")

# Trim whitespace and safely encode any special characters in the password
DB_USER = DB_USER.strip() if isinstance(DB_USER, str) else DB_USER
DB_PASSWORD = DB_PASSWORD.strip() if isinstance(DB_PASSWORD, str) else DB_PASSWORD
DB_HOST = DB_HOST.strip() if isinstance(DB_HOST, str) else DB_HOST
DB_PORT = DB_PORT.strip() if isinstance(DB_PORT, str) else DB_PORT
DB_NAME = DB_NAME.strip() if isinstance(DB_NAME, str) else DB_NAME
DB_PASSWORD_ENC = quote_plus(DB_PASSWORD) if DB_PASSWORD is not None else ''

DATABASE_URL = f"mysql+pymysql://{DB_USER}:{DB_PASSWORD_ENC}@{DB_HOST}:{DB_PORT}/{DB_NAME}"

# Create engine with connection pool
engine = create_engine(
    DATABASE_URL,
    echo=False,
    pool_size=10,
    max_overflow=20,
    pool_pre_ping=True,
    pool_recycle=3600,
)

# Session factory
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# Base class for ORM models
Base = declarative_base()

# Ensure ORM models are created in the database if they don't already exist.
# IMPORTANT: we must import models first so Base.metadata contains all tables.
try:
    # Import side-effect: registers all ORM models on Base.metadata
    from app import models  # noqa: F401

    Base.metadata.create_all(bind=engine)
except Exception:
    # Defer to application/runtime to surface connection issues; avoid noisy failures at import time
    pass


def get_db() -> Generator[Session, None, None]:
    """Dependency for FastAPI to get database session"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def get_db_session():
    """Context manager for database operations outside FastAPI"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@event.listens_for(engine, "connect")
def set_mysql_pragma(dbapi_conn, connection_record):
    """Enable foreign key constraints for MySQL"""
    if "pymysql" in str(dbapi_conn):
        cursor = dbapi_conn.cursor()
        cursor.execute("SET FOREIGN_KEY_CHECKS=1")
        cursor.close()
