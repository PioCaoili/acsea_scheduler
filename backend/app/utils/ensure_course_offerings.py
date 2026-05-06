"""Data repair: ensure every course has at least one CourseOffering for a term."""

from __future__ import annotations

from app.database import get_db_session
from app import models


def _infer_latest_term(db) -> tuple[int, int] | None:
    latest_year = (
        db.query(models.CourseOffering.academic_year)
        .order_by(models.CourseOffering.academic_year.desc())
        .limit(1)
        .scalar()
    )
    if latest_year is None:
        return None

    latest_semester = (
        db.query(models.CourseOffering.semester)
        .filter(models.CourseOffering.academic_year == int(latest_year))
        .order_by(models.CourseOffering.semester.desc())
        .limit(1)
        .scalar()
    )
    if latest_semester is None:
        return None

    return int(latest_year), int(latest_semester)


def ensure_course_offerings(
    *,
    academic_year: int | None,
    semester: int | None,
    section_id: str,
    dry_run: bool,
) -> int:
    """Create missing course_offerings so every course has one for the target term.

    If academic_year/semester are None, infer the latest term in course_offerings.
    """

    if (academic_year is None) != (semester is None):
        raise SystemExit("Provide both academic_year and semester, or neither (to auto-infer).")

    section_id = str(section_id or "").strip()
    if not section_id:
        raise SystemExit("section_id cannot be blank")

    with get_db_session() as db:
        if academic_year is None and semester is None:
            inferred = _infer_latest_term(db)
            if inferred is None:
                raise SystemExit(
                    "No existing course_offerings found to infer a term. "
                    "Provide academic_year and semester explicitly."
                )
            academic_year, semester = inferred

        if int(semester) not in (1, 2):
            raise SystemExit("semester must be 1 or 2")

        academic_year = int(academic_year)
        semester = int(semester)

        total_courses = int(db.query(models.Course.course_id).count())

        existing_course_ids = {
            int(row[0])
            for row in (
                db.query(models.CourseOffering.course_id)
                .filter(models.CourseOffering.academic_year == academic_year)
                .filter(models.CourseOffering.semester == semester)
                .distinct()
                .all()
            )
        }

        all_courses = (
            db.query(models.Course.course_id, models.Course.course_code)
            .order_by(models.Course.course_id.asc())
            .all()
        )

        missing_course_rows = [
            (int(cid), str(code or ""))
            for (cid, code) in all_courses
            if int(cid) not in existing_course_ids
        ]
        missing_course_ids = [cid for (cid, _code) in missing_course_rows]

        dept_by_course: dict[int, str] = {}
        if missing_course_ids:
            dept_rows = (
                db.query(
                    models.CourseDepartment.course_id,
                    models.CourseDepartment.department_id,
                    models.CourseDepartment.is_primary,
                    models.CourseDepartment.course_department_id,
                )
                .filter(models.CourseDepartment.course_id.in_(missing_course_ids))
                .order_by(
                    models.CourseDepartment.course_id.asc(),
                    models.CourseDepartment.is_primary.desc(),
                    models.CourseDepartment.course_department_id.asc(),
                )
                .all()
            )
            for course_id, department_id, _is_primary, _cdid in dept_rows:
                cid = int(course_id)
                if cid not in dept_by_course and department_id is not None:
                    dept_by_course[cid] = str(department_id)

        to_create: list[models.CourseOffering] = []
        skipped_no_department: list[tuple[int, str]] = []
        for cid, code in missing_course_rows:
            department_id = dept_by_course.get(cid)
            if not department_id:
                skipped_no_department.append((cid, code))
                continue

            to_create.append(
                models.CourseOffering(
                    course_id=cid,
                    department_id=department_id,
                    academic_year=academic_year,
                    semester=semester,
                    section_id=section_id,
                    professor_id=None,
                    is_professor_locked=True,
                )
            )

        print(f"Ensure offerings for AY={academic_year}, Sem={semester}")
        print(f"Courses total: {total_courses}")
        print(f"Courses with offerings in term: {len(existing_course_ids)}")
        print(f"Courses missing offerings in term: {len(missing_course_rows)}")
        print(f"Will create offerings: {len(to_create)}")
        if skipped_no_department:
            print(f"Skipped (no course_departments row): {len(skipped_no_department)}")
            for cid, code in skipped_no_department[:50]:
                label = f"{code} (course_id={cid})" if code else f"course_id={cid}"
                print(f"- {label}")
            if len(skipped_no_department) > 50:
                print("... (truncated)")

        if dry_run:
            print("DRY RUN: no changes will be applied")
            return 0

        if not to_create:
            print("No offerings to create.")
            return 0

        for off in to_create:
            db.add(off)

        db.commit()
        print("Created offerings committed.")
        return 0
