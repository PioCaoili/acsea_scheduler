"""
Database management helpers for applying raw schema SQL.
Usage:
  python manage_db.py --apply-schema --path ../database/schema.sql
"""
import argparse
import sys
from pathlib import Path
from app.database import engine


TABLES_IN_DROP_ORDER = [
    # children first
    "manual_schedule_reconstruction_logs",
    "manual_schedule_raw_rows",
    "schedule_violations",
    "generated_schedules",
    "unmatched_solver_entries",
    "manual_schedule_uploads",
    "course_offering_professors",
    "solver_runs",
    "users",
    "violation_rules",
    "course_timeslots",
    "course_offerings",
    "course_rooms",
    "course_departments",
    "courses",
    "room_department",
    "rooms",
    "custodians",
    "professor_timeslots",
    "timeslots",
    "professor_departments",
    "professors",
    "departments",
    "department_groups",
]


def apply_schema(schema_path: Path) -> None:
    """Apply the given SQL schema file to the configured database."""
    schema_path = schema_path.expanduser()
    if not schema_path.exists():
        raise FileNotFoundError(f"Schema file not found: {schema_path}")

    sql = schema_path.read_text(encoding="utf-8")

    # PyMySQL (and many MySQL drivers) disallow executing multiple statements
    # in a single call unless multi-statements are enabled.
    # This schema file is plain DDL, so a lightweight splitter is sufficient.
    statements: list[str] = []
    buf: list[str] = []
    for raw_line in sql.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("--"):
            continue
        # strip inline comments introduced with --
        if "--" in line:
            line = line.split("--", 1)[0].strip()
            if not line:
                continue
        buf.append(line)
        if line.endswith(";"):
            stmt = " ".join(buf).strip()
            stmt = stmt[:-1].strip()  # drop trailing semicolon
            if stmt:
                statements.append(stmt)
            buf = []

    # trailing statement without semicolon
    tail = " ".join(buf).strip()
    if tail:
        statements.append(tail)

    with engine.begin() as conn:
        for stmt in statements:
            conn.exec_driver_sql(stmt)


def reset_database() -> None:
    """Drop all known tables so schema changes (PK/FK type changes) can be reapplied."""
    with engine.begin() as conn:
        conn.exec_driver_sql("SET FOREIGN_KEY_CHECKS=0;")
        for table in TABLES_IN_DROP_ORDER:
            conn.exec_driver_sql(f"DROP TABLE IF EXISTS {table};")
        conn.exec_driver_sql("SET FOREIGN_KEY_CHECKS=1;")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Manage database schema operations")
    parser.add_argument("--apply-schema", dest="apply_schema", action="store_true", help="Apply the raw SQL schema file to the DB")
    parser.add_argument("--reset", dest="reset", action="store_true", help="Drop all known tables before applying schema")
    parser.add_argument("--path", dest="path", default="../../database/schema.sql", help="Path to the SQL schema file (relative to this script)")
    args = parser.parse_args()

    if args.apply_schema:
        try:
            schema_file = Path(__file__).parent / args.path
            if args.reset:
                reset_database()
            apply_schema(schema_file)
            print(f"Applied schema: {schema_file}")
        except Exception as e:
            print(f"Error applying schema: {e}")
            sys.exit(1)
    else:
        parser.print_help()
