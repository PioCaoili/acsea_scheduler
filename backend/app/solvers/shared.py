"""Shared scheduling helpers.

This module exists to keep solver implementations (LP/ASP) out of the FastAPI router.
It must not import the router to avoid circular imports.
"""

from __future__ import annotations

from datetime import date as dt_date, time as dt_time
from typing import Iterable, TypedDict

from sqlalchemy import desc, func
from sqlalchemy.orm import Session

from app import models


def is_selected(v: float | None, *, threshold: float = 0.5) -> bool:
    """Return True when a solver 'binary' value should be treated as selected.

    MILP solvers often return values like 0.999999 or 1.0000001 for binary vars due to
    numerical tolerances. Persisting schedules must not depend on exact equality to 1.
    """

    try:
        if v is None:
            return False
        return float(v) > float(threshold)
    except Exception:
        return False


class SnapshotData(TypedDict):
    """Snapshot of offering data at schedule generation time."""
    professor_id_snapshot: int | None
    professor_name_snapshot: str | None
    course_code_snapshot: str | None
    course_name_snapshot: str | None
    section_id_snapshot: str | None


def _offering_teaching_load(offering: models.CourseOffering | None) -> float:
    if offering is None:
        return 1.0

    course = getattr(offering, "course", None)
    if course is None:
        return 1.0

    for attr in ("pay_units", "units"):
        try:
            value = float(getattr(course, attr, 0) or 0)
        except Exception:
            value = 0.0
        if value > 0:
            return value

    return 1.0


def build_professor_override_map(
    offerings: Iterable[models.CourseOffering],
    all_professors: Iterable[models.Professor],
    db: Session | None = None,
) -> tuple[dict[int, int], dict[int, str]]:
    """Choose in-memory fallback professors for unlocked offerings.

    Strategy:
    - Respect explicit eligible-professor lists when present.
    - Otherwise prefer professors in the same department as the offering.
    - Balance assignments by current teaching load in the term, then by how many
      fallback assignments have already been given in this pass.
    - Use professor_id as the final tie-breaker for determinism.
    """

    offering_rows = list(offerings)
    professor_rows = list(all_professors)

    prof_names: dict[int, str] = {}
    for professor in professor_rows:
        first = (professor.first_name or "").strip()
        last = (professor.last_name or "").strip()
        prof_names[int(professor.professor_id)] = (
            f"{last}, {first}".strip(", ") if (first or last) else f"professor_id={int(professor.professor_id)}"
        )

    if not professor_rows:
        return {}, prof_names

    load_by_professor: dict[int, float] = {int(p.professor_id): 0.0 for p in professor_rows}
    historical_fallback_load_by_professor: dict[int, float] = {int(p.professor_id): 0.0 for p in professor_rows}
    fallback_count_by_professor: dict[int, int] = {int(p.professor_id): 0 for p in professor_rows}
    historical_pair_count_by_offering_professor: dict[tuple[int, int], int] = {}

    for offering in offering_rows:
        prof_id = getattr(offering, "professor_id", None)
        if prof_id is None:
            continue
        prof_key = int(prof_id)
        load_by_professor[prof_key] = load_by_professor.get(prof_key, 0.0) + _offering_teaching_load(offering)

    if db is not None and offering_rows:
        first_offering = offering_rows[0]
        academic_year = int(getattr(first_offering, "academic_year", 0) or 0)
        semester = int(getattr(first_offering, "semester", 0) or 0)
        try:
            historical_rows = (
                db.query(
                    models.GeneratedSchedule.professor_id_snapshot,
                    models.GeneratedSchedule.offering_id,
                    func.coalesce(models.Course.pay_units, models.Course.units).label("teaching_units"),
                )
                .join(models.CourseOffering, models.CourseOffering.offering_id == models.GeneratedSchedule.offering_id)
                .join(models.Course, models.Course.course_id == models.CourseOffering.course_id)
                .filter(
                    models.CourseOffering.academic_year == academic_year,
                    models.CourseOffering.semester == semester,
                    models.CourseOffering.professor_id.is_(None),
                    models.GeneratedSchedule.professor_id_snapshot.is_not(None),
                )
                .group_by(
                    models.GeneratedSchedule.professor_id_snapshot,
                    models.GeneratedSchedule.offering_id,
                    models.Course.pay_units,
                    models.Course.units,
                )
                .all()
            )
            for professor_id_snapshot, _offering_id, teaching_units in historical_rows:
                if professor_id_snapshot is None:
                    continue
                prof_key = int(professor_id_snapshot)
                historical_fallback_load_by_professor[prof_key] = historical_fallback_load_by_professor.get(prof_key, 0.0) + float(teaching_units or 1.0)

            historical_pair_rows = (
                db.query(
                    models.GeneratedSchedule.offering_id,
                    models.GeneratedSchedule.professor_id_snapshot,
                    func.count().label("pair_count"),
                )
                .join(models.CourseOffering, models.CourseOffering.offering_id == models.GeneratedSchedule.offering_id)
                .filter(
                    models.CourseOffering.academic_year == academic_year,
                    models.CourseOffering.semester == semester,
                    models.CourseOffering.professor_id.is_(None),
                    models.GeneratedSchedule.professor_id_snapshot.is_not(None),
                )
                .group_by(models.GeneratedSchedule.offering_id, models.GeneratedSchedule.professor_id_snapshot)
                .all()
            )
            for offering_id, professor_id_snapshot, pair_count in historical_pair_rows:
                if offering_id is None or professor_id_snapshot is None:
                    continue
                historical_pair_count_by_offering_professor[(int(offering_id), int(professor_id_snapshot))] = int(pair_count or 0)
        except Exception:
            historical_fallback_load_by_professor = {int(p.professor_id): 0.0 for p in professor_rows}
            historical_pair_count_by_offering_professor = {}

    overrides: dict[int, int] = {}
    for offering in offering_rows:
        if getattr(offering, "professor_id", None) is not None:
            continue
        if bool(getattr(offering, "is_professor_locked", True)):
            continue

        eligible_ids = list(getattr(offering, "eligible_professor_ids", []) or [])
        if eligible_ids:
            eligible_set = {int(x) for x in eligible_ids}
            candidates = [p for p in professor_rows if int(p.professor_id) in eligible_set]
        else:
            offering_department_id = str(offering.department_id) if getattr(offering, "department_id", None) else None
            if offering_department_id:
                candidates = [p for p in professor_rows if offering_department_id in (p.department_ids or [])]
            else:
                candidates = []
            if not candidates:
                candidates = list(professor_rows)

        if not candidates:
            continue

        candidates.sort(
            key=lambda professor: (
                int(historical_pair_count_by_offering_professor.get((int(offering.offering_id), int(professor.professor_id)), 0)),
                float(historical_fallback_load_by_professor.get(int(professor.professor_id), 0.0))
                + float(load_by_professor.get(int(professor.professor_id), 0.0)),
                float(load_by_professor.get(int(professor.professor_id), 0.0)),
                int(fallback_count_by_professor.get(int(professor.professor_id), 0)),
                int(professor.professor_id),
            )
        )
        chosen_professor_id = int(candidates[0].professor_id)
        overrides[int(offering.offering_id)] = chosen_professor_id
        load_by_professor[chosen_professor_id] = load_by_professor.get(chosen_professor_id, 0.0) + _offering_teaching_load(offering)
        fallback_count_by_professor[chosen_professor_id] = fallback_count_by_professor.get(chosen_professor_id, 0) + 1

    return overrides, prof_names


def get_offering_snapshot(
    offering: models.CourseOffering | None,
    *,
    professor_id_override: int | None = None,
    professor_name_override: str | None = None,
) -> SnapshotData:
    """
    Extract snapshot data from an offering for storing in GeneratedSchedule.
    
    This ensures historical schedules preserve the professor/course data
    as it was at generation time, even if the offering is later edited.

    When *professor_id_override* / *professor_name_override* are supplied they
    take precedence over the offering's own professor data.  This is used by the
    solvers for in-memory professor auto-assignment (no DB mutation).
    """
    if offering is None:
        return SnapshotData(
            professor_id_snapshot=professor_id_override,
            professor_name_snapshot=professor_name_override,
            course_code_snapshot=None,
            course_name_snapshot=None,
            section_id_snapshot=None,
        )
    
    # Get professor name
    prof_name = None
    prof_id = professor_id_override if professor_id_override is not None else offering.professor_id
    if professor_name_override is not None:
        prof_name = professor_name_override
    elif offering.professor:
        prof = offering.professor
        first = (prof.first_name or "").strip()
        last = (prof.last_name or "").strip()
        prof_name = f"{last}, {first}".strip(", ") if (first or last) else None
    
    # Get course info
    course_code = None
    course_name = None
    if offering.course:
        course_code = (offering.course.course_code or "").strip() or None
        course_name = (offering.course.course_name or "").strip() or None
    
    # Get section
    section_id = str(getattr(offering, "section_id", "") or "").strip().upper() or None
    
    return SnapshotData(
        professor_id_snapshot=prof_id,
        professor_name_snapshot=prof_name,
        course_code_snapshot=course_code,
        course_name_snapshot=course_name,
        section_id_snapshot=section_id,
    )


def _fmt_time(t: dt_time | None) -> str:
    if not t:
        return "?"
    try:
        return t.strftime("%H:%M")
    except Exception:
        return str(t)


def _fmt_professor_name(prof: models.Professor | None) -> str:
    if not prof:
        return "(no professor)"
    first = (prof.first_name or "").strip()
    last = (prof.last_name or "").strip()
    full = (first + " " + last).strip()
    if full:
        return full
    return f"professor_id={prof.professor_id}"


def _fmt_course_name(course: models.Course | None) -> str:
    if not course:
        return "(unknown course)"
    code = (course.course_code or "").strip()
    name = (course.course_name or "").strip()
    if code and name:
        return f"{code} – {name}"
    if code:
        return code
    if name:
        return name
    return f"course_id={course.course_id}"


def _fmt_room_name(room: models.Room | None) -> str:
    if not room:
        return "(unknown room)"
    code = (room.room_code or "").strip()
    name = (room.room_name or "").strip()
    label = code if code else f"room_id={room.room_id}"
    if name:
        label = f"{label} ({name})"
    return f"{label}, cap={int(room.capacity or 0)}" + (", lab" if bool(room.is_lab) else "")


def _fmt_timeslot_name(ts: models.Timeslot | None) -> str:
    if not ts:
        return "(unknown timeslot)"
    return f"{ts.day_of_week} {_fmt_time(ts.start_time)}-{_fmt_time(ts.end_time)}"


def _fmt_schedule_time(sched: models.GeneratedSchedule | None) -> str:
    if not sched:
        return "(unknown time)"
    return f"{sched.day_of_week} {_fmt_time(getattr(sched, 'start_time', None))}-{_fmt_time(getattr(sched, 'end_time', None))}"


def _fmt_meeting_name(off: models.CourseOffering | None, meeting_type: str) -> str:
    if not off:
        return f"(unknown offering) [{meeting_type}]"

    course = off.course
    prof = off.professor
    section = (str(getattr(off, "section_id", "")) or "").strip()
    sec_part = f" (Section {section})" if section else ""
    prof_part = _fmt_professor_name(prof) if off.professor_id is not None else "(unassigned professor)"
    return f"{_fmt_course_name(course)}{sec_part} [{meeting_type}] – {prof_part}"


def _summarize_hard_violations_for_run(db: Session, solver_run_id: int) -> str:
    """Return a compact, human-readable summary of HARD violations for a run.

    NOTE: Must be called BEFORE deleting generated_schedules (and cascading schedule_violations).
    """

    rows = (
        db.query(
            models.ViolationRule.rule_code,
            models.ViolationRule.rule_name,
            func.count(models.ScheduleViolation.violation_id).label("cnt"),
        )
        .join(models.ScheduleViolation, models.ScheduleViolation.rule_id == models.ViolationRule.rule_id)
        .join(models.GeneratedSchedule, models.ScheduleViolation.schedule_id == models.GeneratedSchedule.schedule_id)
        .filter(
            models.GeneratedSchedule.solver_run_id == solver_run_id,
            models.ViolationRule.constraint_type == "hard",
        )
        .group_by(models.ViolationRule.rule_code, models.ViolationRule.rule_name)
        .order_by(desc("cnt"))
        .limit(5)
        .all()
    )

    if not rows:
        return ""

    lines: list[str] = ["Top hard violations:"]
    for rule_code, rule_name, cnt in rows:
        lines.append(f"- {rule_code} {rule_name}: {int(cnt)}")

        examples = (
            db.query(models.ScheduleViolation, models.GeneratedSchedule)
            .join(models.ViolationRule, models.ScheduleViolation.rule_id == models.ViolationRule.rule_id)
            .join(models.GeneratedSchedule, models.ScheduleViolation.schedule_id == models.GeneratedSchedule.schedule_id)
            .filter(
                models.GeneratedSchedule.solver_run_id == solver_run_id,
                models.ViolationRule.rule_code == rule_code,
            )
            .limit(2)
            .all()
        )
        for sv, sched in examples:
            off = db.query(models.CourseOffering).filter(models.CourseOffering.offering_id == sched.offering_id).first()
            room = db.query(models.Room).filter(models.Room.room_id == sched.room_id).first()
            lines.append(
                f"  • {_fmt_meeting_name(off, str(getattr(sched, 'meeting_type', '')))} @ {_fmt_room_name(room)} / {_fmt_schedule_time(sched)}"
            )

    return "\n".join(lines)


def _times_overlap(a_start: dt_time, a_end: dt_time, b_start: dt_time, b_end: dt_time) -> bool:
    return not (a_end <= b_start or b_end <= a_start)


def _build_overlapping_timeslot_pairs(timeslots: list[models.Timeslot]) -> list[tuple[int, int]]:
    pairs: list[tuple[int, int]] = []
    ts_sorted = sorted(timeslots, key=lambda t: (str(t.day_of_week), t.start_time, t.end_time, t.timeslot_id))
    for i in range(len(ts_sorted)):
        for j in range(i + 1, len(ts_sorted)):
            t1 = ts_sorted[i]
            t2 = ts_sorted[j]
            if t1.day_of_week != t2.day_of_week:
                break
            if _times_overlap(t1.start_time, t1.end_time, t2.start_time, t2.end_time):
                pairs.append((t1.timeslot_id, t2.timeslot_id))
    return pairs


def _build_adjacent_timeslot_pairs(timeslots: list[models.Timeslot]) -> list[tuple[int, int]]:
    """Return (t1, t2) where t1 ends exactly when t2 starts on the same day."""

    # NOTE: With mixed-duration timeslots, many slots can share the same start_time.
    # A simple sorted-neighbor scan misses valid adjacencies (e.g., 07:30-09:00 adjacent to 09:00-10:30)
    # because 07:30-08:30 and 07:30-09:30 may sit between them in sort order.
    pairs: list[tuple[int, int]] = []

    by_day: dict[str, list[models.Timeslot]] = {}
    for t in timeslots:
        by_day.setdefault(str(t.day_of_week), []).append(t)

    for _day, day_ts in by_day.items():
        start_map: dict[dt_time, list[models.Timeslot]] = {}
        for t in day_ts:
            start_map.setdefault(t.start_time, []).append(t)

        for t1 in day_ts:
            next_list = start_map.get(t1.end_time) or []
            for t2 in next_list:
                pairs.append((int(t1.timeslot_id), int(t2.timeslot_id)))

    # Deterministic order (helps debug output + stable grounding).
    pairs = sorted(set(pairs))
    return pairs


def _build_consecutive_triplets(timeslots: list[models.Timeslot]) -> list[tuple[int, int, int]]:
    """Return (t1, t2, t3) where t1->t2 and t2->t3 are adjacent on the same day."""

    triplets: list[tuple[int, int, int]] = []

    by_day: dict[str, list[models.Timeslot]] = {}
    for t in timeslots:
        by_day.setdefault(str(t.day_of_week), []).append(t)

    for _day, day_ts in by_day.items():
        start_map: dict[dt_time, list[models.Timeslot]] = {}
        for t in day_ts:
            start_map.setdefault(t.start_time, []).append(t)

        for t1 in day_ts:
            for t2 in start_map.get(t1.end_time) or []:
                for t3 in start_map.get(t2.end_time) or []:
                    triplets.append((int(t1.timeslot_id), int(t2.timeslot_id), int(t3.timeslot_id)))

    triplets = sorted(set(triplets))
    return triplets


def split_lecture_hours_to_slot_durations(lecture_hours: float) -> list[float]:
    """Split total lecture hours into meeting durations (in hours).

    This is used when the timetable has mixed-length timeslots (e.g., 1h, 1.5h, 2h).

    Explicit patterns requested:
    - 2 hours -> [1, 1]
    - 5 hours -> [1.5, 1.5, 2]

    For other values, it falls back to a greedy decomposition using 2h/1.5h/1h.
    """

    try:
        h = float(lecture_hours)
    except Exception:
        return []

    if h <= 0:
        return []

    # Normalize tiny floating error.
    def _near(a: float, b: float, tol: float = 1e-6) -> bool:
        return abs(a - b) <= tol

    if _near(h, 2.0):
        return [1.0, 1.0]
    if _near(h, 6.0):
        return [3.0, 3.0]
    if _near(h, 5.0):
        return [1.5, 1.5, 2.0]
    if _near(h, 3.0):
        return [1.5, 1.5]
    if _near(h, 4.0):
        return [2.0, 2.0]

    # Greedy fallback.
    remaining = h
    out: list[float] = []
    for chunk in (2.0, 1.5, 1.0):
        while remaining >= chunk - 1e-6:
            out.append(chunk)
            remaining -= chunk

    # If something small remains (e.g., 0.5), round up to one more hour.
    if remaining > 1e-6:
        out.append(1.0)

    return out


def lecture_day_patterns_for_count(n: int) -> dict[str, set[str]]:
    """Allowed lecture day patterns by number of lecture meetings.

    This supports both:
    - Classic 2-day pairings (MW / TTh / FriSat)
    - 3-day patterns for split lectures (e.g., 5 units -> 3 meetings)

    Notes:
    - Day strings must match `Timeslot.day_of_week` values.
    - Return {} for counts where we do not enforce a pattern.
    """

    try:
        count = int(n)
    except Exception:
        return {}

    if count == 2:
        return {
            "MW": {"Monday", "Wednesday"},
            "TTh": {"Tuesday", "Thursday"},
            "FS": {"Friday", "Saturday"},
            "FriSat": {"Friday", "Saturday"},
        }

    if count == 3:
        # Include MTW explicitly (requested) and common alternatives.
        # Now expanded to include all consecutive 3-day blocks + alternating patterns.
        return {
            # Consecutive
            "MTW": {"Monday", "Tuesday", "Wednesday"},
            "TWTh": {"Tuesday", "Wednesday", "Thursday"},
            "WThF": {"Wednesday", "Thursday", "Friday"},
            "ThFS": {"Thursday", "Friday", "Saturday"},
        }

    return {}


def lab_day_patterns_for_count(n: int) -> dict[str, set[str]]:
    """Allowed lab day patterns by number of lab meetings.

    Labs follow paired-day logic:
    - 2 labs: MW / TTh / FriSat (classic pairs)
    - 3 labs: pair + one extra day (e.g., MW + F)
    - 4 labs: two complete pairs (e.g., MW + TTh)

    Day strings must match `Timeslot.day_of_week` values.
    """
    try:
        count = int(n)
    except Exception:
        return {}

    if count == 2:
        return {
            "MW": {"Monday", "Wednesday"},
            "TTh": {"Tuesday", "Thursday"},
            "FriSat": {"Friday", "Saturday"},
        }

    if count == 3:
        # A pair + one extra day from another pair.
        return {
            "MWF": {"Monday", "Wednesday", "Friday"},
            "MWSat": {"Monday", "Wednesday", "Saturday"},
            "MWTh": {"Monday", "Wednesday", "Thursday"},
            "MWTu": {"Monday", "Tuesday", "Wednesday"},
            "TThM": {"Monday", "Tuesday", "Thursday"},
            "TThF": {"Tuesday", "Thursday", "Friday"},
            "TThSat": {"Tuesday", "Thursday", "Saturday"},
            "TThW": {"Tuesday", "Wednesday", "Thursday"},
            "FSatM": {"Monday", "Friday", "Saturday"},
            "FSatW": {"Wednesday", "Friday", "Saturday"},
            "FSatTh": {"Thursday", "Friday", "Saturday"},
        }

    if count == 4:
        # Two complete pairs.
        return {
            "MWTTh": {"Monday", "Tuesday", "Wednesday", "Thursday"},
            "MWFSat": {"Monday", "Wednesday", "Friday", "Saturday"},
            "TThFSat": {"Tuesday", "Thursday", "Friday", "Saturday"},
        }

    return {}


def _term_start_date(academic_year: int, semester: int) -> dt_date:
    """Convert (academic_year start, semester) to an approximate term start date."""

    if semester == 2:
        return dt_date(academic_year + 1, 1, 1)
    return dt_date(academic_year, 9, 1)


def _query_offerings_for_term(
    db: Session,
    *,
    academic_year: int,
    semester: int,
    department_id: str | None = None,
    department_ids: list[str] | None = None,
) -> list[models.CourseOffering]:
    """Offerings for the requested academic year and semester."""

    query = db.query(models.CourseOffering).filter(
        models.CourseOffering.academic_year == academic_year,
        models.CourseOffering.semester == semester,
    )

    if department_id is not None:
        query = query.filter(models.CourseOffering.department_id == department_id)
    elif department_ids:
        query = query.filter(models.CourseOffering.department_id.in_(department_ids))

    return query.all()


def _validate_offerings_mastery(db: Session, offerings: list[models.CourseOffering]) -> list[str]:
    """Validate HC10 mastery per offering.

    Rule: if an offering has professor_id assigned, they must be included in offering.eligible_professor_ids.
    Professor department is ignored.
    """

    if not offerings:
        return []

    errors: list[str] = []
    for off in offerings:
        if off.professor_id is None:
            continue
        eligible_ids = list(getattr(off, "eligible_professor_ids", []) or [])
        if not eligible_ids:
            errors.append(
                f"offering_id={off.offering_id}: professor_id={off.professor_id} but eligible_professor_ids is empty"
            )
            continue
        if int(off.professor_id) not in set(int(x) for x in eligible_ids):
            errors.append(
                f"offering_id={off.offering_id}: professor_id={off.professor_id} not in eligible_professor_ids={sorted(set(int(x) for x in eligible_ids))}"
            )

    return errors


