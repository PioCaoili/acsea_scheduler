"""
Scheduler (Solver Integration) API endpoints
"""
import sys
import os
import subprocess
import json
import tempfile
import re
from pathlib import Path
from datetime import datetime, date as dt_date, time as dt_time
from typing import List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from sqlalchemy import desc, func
from sqlalchemy.orm import Session

from app.database import get_db
from app.database import SessionLocal
from app import models, schemas
from app.auth import get_current_user, get_allowed_department_ids, ensure_department_access
from app.utils.scoring import compute_constraint_satisfaction_rate, sum_thesis_rule_penalty_points
from app.validators import ScheduleValidator
from app.utils.solver_error_classifier import classify_solver_error

# Solver implementations live in app.solvers.* (router keeps thin wrappers).
from app.solvers.lp_solver import run_lp_solver_from_db as _run_lp_solver_impl
from app.solvers.asp_solver import run_asp_solver_from_db as _run_asp_solver_impl
from app.utils.solver_mapping import get_course_code_from_item, get_room_code_from_item, parse_time_range

router = APIRouter()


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
    # Same-day overlaps only
    ts_sorted = sorted(timeslots, key=lambda t: (str(t.day_of_week), t.start_time, t.end_time, t.timeslot_id))
    for i in range(len(ts_sorted)):
        for j in range(i + 1, len(ts_sorted)):
            t1 = ts_sorted[i]
            t2 = ts_sorted[j]
            if t1.day_of_week != t2.day_of_week:
                # sorted by day; safe to break once day changes
                break
            if _times_overlap(t1.start_time, t1.end_time, t2.start_time, t2.end_time):
                pairs.append((t1.timeslot_id, t2.timeslot_id))
    return pairs


def _build_adjacent_timeslot_pairs(timeslots: list[models.Timeslot]) -> list[tuple[int, int]]:
    """Return (t1, t2) where t1 ends exactly when t2 starts on the same day."""
    pairs: list[tuple[int, int]] = []
    ts_sorted = sorted(timeslots, key=lambda t: (str(t.day_of_week), t.start_time, t.end_time, t.timeslot_id))
    by_day: dict[str, list[models.Timeslot]] = {}
    for t in ts_sorted:
        by_day.setdefault(str(t.day_of_week), []).append(t)

    for day, day_ts in by_day.items():
        for i in range(len(day_ts) - 1):
            t1 = day_ts[i]
            t2 = day_ts[i + 1]
            if t1.end_time == t2.start_time:
                pairs.append((t1.timeslot_id, t2.timeslot_id))
    return pairs


def _shared_vars(a: list, b: list) -> list:
    """Return variables that appear in both lists (preserves duplicates in neither)."""
    if not a or not b:
        return []
    b_ids = {id(v) for v in b}
    return [v for v in a if id(v) in b_ids]


def _build_consecutive_triplets(timeslots: list[models.Timeslot]) -> list[tuple[int, int, int]]:
    """Return (t1, t2, t3) where t1->t2 and t2->t3 are adjacent on the same day."""
    triplets: list[tuple[int, int, int]] = []
    ts_sorted = sorted(timeslots, key=lambda t: (str(t.day_of_week), t.start_time, t.end_time, t.timeslot_id))
    by_day: dict[str, list[models.Timeslot]] = {}
    for t in ts_sorted:
        by_day.setdefault(str(t.day_of_week), []).append(t)

    for day, day_ts in by_day.items():
        for i in range(len(day_ts) - 2):
            t1 = day_ts[i]
            t2 = day_ts[i + 1]
            t3 = day_ts[i + 2]
            if t1.end_time == t2.start_time and t2.end_time == t3.start_time:
                triplets.append((t1.timeslot_id, t2.timeslot_id, t3.timeslot_id))
    return triplets


def _term_start_date(academic_year: int, semester: int) -> dt_date:
    """Convert (academic_year start, semester) to an approximate term start date.

    Assumption (can be adjusted):
    - Semester 1 starts on Sep 1 of academic_year (AY YYYY-YYYY+1)
    - Semester 2 starts on Jan 1 of academic_year+1
    """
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
    """Offerings for the requested academic year and semester.

    Note: we do not filter by any “active range” metadata here.
    Solver runs for historical terms should still be able to schedule the offerings that
    exist in that term.
    """
    query = db.query(models.CourseOffering).filter(
        models.CourseOffering.academic_year == academic_year,
        models.CourseOffering.semester == semester,
    )

    if department_id is not None:
        query = query.filter(models.CourseOffering.department_id == department_id)
    elif department_ids:
        query = query.filter(models.CourseOffering.department_id.in_(department_ids))

    return query.all()


def _serialize_solver_run(run: models.SolverRun) -> schemas.SolverRunResponse:
    error_info = classify_solver_error(run.error_message)
    return schemas.SolverRunResponse(
        solver_run_id=run.solver_run_id,
        academic_year=run.academic_year,
        semester=run.semester,
        department_id=run.department_id,
        department_ids=run.department_ids,
        solver_type=run.solver_type,
        run_timestamp=run.run_timestamp,
        solver_time_seconds=float(run.solver_time_seconds) if run.solver_time_seconds is not None else None,
        total_violations=int(run.total_violations or 0),
        total_penalty_points=int(run.total_penalty_points or 0),
        status=run.status,
        error_message=run.error_message,
        error_category=error_info.get("error_category"),
        error_title=error_info.get("error_title"),
        simplified_error_message=error_info.get("simplified_error_message"),
        suggested_causes=list(error_info.get("suggested_causes") or []),
        triggered_by_user_id=run.triggered_by_user_id,
        triggered_by_display_name=(run.triggered_by_user.display_name if run.triggered_by_user else None),
        created_at=run.created_at,
        updated_at=run.updated_at,
    )


def _get_scope_department_ids(
    *,
    department_id: str | None = None,
    department_ids: list[str] | None = None,
    run: models.SolverRun | None = None,
) -> set[str] | None:
    if run is not None:
        if run.department_ids:
            return set(run.department_ids)
        return None

    if department_id is not None:
        return {department_id}
    if department_ids:
        return set(department_ids)
    return None


def _scopes_overlap(left_scope: set[str] | None, right_scope: set[str] | None) -> bool:
    if left_scope is None or right_scope is None:
        return True
    return bool(left_scope.intersection(right_scope))


def _format_scope_label(scope_department_ids: set[str] | None) -> str:
    if scope_department_ids is None:
        return "all departments"
    return ", ".join(sorted(scope_department_ids))


def _validate_offerings_mastery(db: Session, offerings: list[models.CourseOffering]) -> list[str]:
    """Validate HC10 mastery for offerings.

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


def _run_asp_solver_from_db(
    db: Session,
    *,
    academic_year: int,
    semester: int,
    solver_run: models.SolverRun,
    time_limit_seconds: int = 60,
    asp_random_seed: int | None = None,
    asp_rand_freq: float | None = None,
) -> models.SolverRun:
    return _run_asp_solver_impl(
        db,
        academic_year=academic_year,
        semester=semester,
        solver_run=solver_run,
        time_limit_seconds=time_limit_seconds,
        asp_random_seed=asp_random_seed,
        asp_rand_freq=asp_rand_freq,
    )


def _run_lp_solver_from_db(
    db: Session,
    *,
    academic_year: int,
    semester: int,
    solver_run: models.SolverRun,
    time_limit_seconds: int = 1200,
    lp_random_seed: int | None = None,
    lp_tiebreak_eps: float | None = None,
) -> models.SolverRun:
    return _run_lp_solver_impl(
        db,
        academic_year=academic_year,
        semester=semester,
        solver_run=solver_run,
        time_limit_seconds=time_limit_seconds,
        lp_random_seed=lp_random_seed,
        lp_tiebreak_eps=lp_tiebreak_eps,
    )

# ============================================================================
# SOLVER INTEGRATION
# ============================================================================

@router.post("/runs", response_model=schemas.SolverRunResponse, status_code=status.HTTP_201_CREATED)
def trigger_solver_run(
    academic_year: int, 
    semester: int, 
    department_id: Optional[str] = Query(None),
    department_ids: Optional[List[str]] = Query(None),
    solver_type: str = "lp",
    # Default to 10 minutes; allow callers to increase up to the max.
    time_limit_seconds: int = Query(600, ge=5, le=7200),
    # ASP-only optional randomization controls.
    # If omitted, ASP behavior remains deterministic (unless the backend is configured via env vars).
    asp_random_seed: Optional[str] = Query(None),
    asp_rand_freq: Optional[float] = Query(None, ge=0.0, le=1.0),
    # LP-only optional randomization controls.
    # If omitted, LP remains deterministic.
    lp_random_seed: Optional[str] = Query(None),
    # Tiny objective tie-break coefficient (must be > 0 to enable tie-breaking).
    lp_tiebreak_eps: Optional[float] = Query(None, gt=0.0, le=0.01),
    # LP-only: force relaxation mode (useful for diagnostics / "always produce something").
    # Default False to keep strict behavior.
    relax_hard_constraints: bool = Query(False),
    # Force-start: auto-cancel any overlapping active runs instead of returning 409.
    force: bool = Query(False),
    background_tasks: BackgroundTasks = None,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """
    Trigger automatic scheduling solver run for a given academic year/semester.
    
    Parameters:
    - academic_year: Academic year (e.g., 2024)
    - semester: Semester (1 or 2)
    - solver_type: Type of solver to use ('asp' for Answer Set Programming or 'lp' for Linear Programming)
    
    This endpoint:
    1. Reads all required data from the database
    2. Exports to solver input format (ASP/ILP)
    3. Runs the solver
    4. Parses results
    5. Stores in generated_schedules and schedule_violations
    6. Records metadata in solver_runs
    """
    
    # Validate solver_type
    if solver_type not in ['asp', 'lp']:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="solver_type must be either 'asp' or 'lp'"
        )

    normalized_department_ids: list[str] | None = None
    if not isinstance(department_id, str):
        department_id = None

    if department_id is not None:
        department_id = str(department_id).strip() or None

    if isinstance(department_ids, (list, tuple, set)) and department_ids:
        normalized_department_ids = []
        seen_department_ids: set[str] = set()
        for raw_department_id in department_ids:
            normalized = str(raw_department_id).strip()
            if not normalized or normalized in seen_department_ids:
                continue
            seen_department_ids.add(normalized)
            normalized_department_ids.append(normalized)
        if not normalized_department_ids:
            normalized_department_ids = None

    if department_id is not None and normalized_department_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Provide either department_id or department_ids, not both"
        )

    if normalized_department_ids and len(normalized_department_ids) == 1:
        department_id = normalized_department_ids[0]
        normalized_department_ids = None

    effective_current_user = current_user if isinstance(current_user, models.User) else None

    allowed_department_ids = (
        get_allowed_department_ids(db, effective_current_user)
        if effective_current_user is not None
        else None
    )
    if allowed_department_ids is not None:
        requested = set([department_id] if department_id else (normalized_department_ids or []))
        if not requested:
            normalized_department_ids = sorted(allowed_department_ids)
            if len(normalized_department_ids) == 1:
                department_id = normalized_department_ids[0]
                normalized_department_ids = None
        elif not requested.issubset(allowed_department_ids):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Requested scope is outside your department access")

    department_ids_to_validate = [department_id] if department_id else (normalized_department_ids or [])
    for department_id_to_validate in department_ids_to_validate:
        department = db.query(models.Department).filter(models.Department.department_id == department_id_to_validate).first()
        if department is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Department with id {department_id_to_validate} not found"
            )

    requested_scope_department_ids = _get_scope_department_ids(
        department_id=department_id,
        department_ids=normalized_department_ids,
    )
    
    # Auto-fail stale runs that have been stuck in running/pending for too long.
    _STALE_RUN_THRESHOLD_SECONDS = 1800  # 30 minutes
    stale_runs = db.query(models.SolverRun).filter(
        models.SolverRun.academic_year == academic_year,
        models.SolverRun.semester == semester,
        models.SolverRun.status.in_(['pending', 'running']),
    ).all()
    now = datetime.utcnow()
    for sr in stale_runs:
        started = sr.run_timestamp or sr.created_at
        if started and (now - started).total_seconds() > _STALE_RUN_THRESHOLD_SECONDS:
            sr.status = "failed"
            sr.error_message = "Auto-failed: run exceeded stale threshold (30 min)."
            db.commit()

    # Only overlapping scopes should block each other. Global runs still block everything.
    active_runs = db.query(models.SolverRun).filter(
        models.SolverRun.academic_year == academic_year,
        models.SolverRun.semester == semester,
        models.SolverRun.status.in_(['pending', 'running'])
    ).all()

    for active_run in active_runs:
        active_scope_department_ids = _get_scope_department_ids(run=active_run)
        if not _scopes_overlap(active_scope_department_ids, requested_scope_department_ids):
            continue
        if force:
            # Auto-cancel the overlapping run so the new one can proceed.
            active_run.status = "failed"
            active_run.error_message = (
                f"Auto-cancelled: superseded by new run (force=true)."
            )
            db.commit()
            continue
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Solver already running for {academic_year}-{semester} "
                f"with overlapping scope: {_format_scope_label(active_scope_department_ids)}. "
                f"Run #{active_run.solver_run_id} by "
                f"{(active_run.triggered_by_user.display_name if active_run.triggered_by_user else 'unknown user')}."
            ),
        )
    
    # Create solver run record
    solver_run = models.SolverRun(
        academic_year=academic_year,
        semester=semester,
        department_id=department_id,
        department_scope_json=json.dumps(normalized_department_ids) if normalized_department_ids else None,
        solver_type=solver_type,
        triggered_by_user_id=(effective_current_user.user_id if effective_current_user is not None else None),
        status="pending"
    )
    db.add(solver_run)
    db.commit()
    db.refresh(solver_run)
    
    # Update status to running and dispatch in background so the request returns immediately.
    solver_run.status = "running"
    db.commit()

    # Parse ASP randomization params once so the background worker uses stable values.
    asp_seed_int: int | None = None
    asp_freq_float: float | None = None
    if solver_type == "asp":
        try:
            raw = (asp_random_seed or "").strip().lower()
            if raw in {"", "0", "false", "none"}:
                asp_seed_int = None
            elif raw in {"time", "auto"}:
                import time as _time

                # Use high-resolution clock to avoid identical seeds when multiple runs
                # are triggered within the same second.
                # Mix in the solver_run_id to make collisions even less likely.
                asp_seed_int = int((_time.time_ns() ^ int(solver_run.solver_run_id)) % 2147483647)
            else:
                asp_seed_int = int(raw)
        except Exception:
            asp_seed_int = None

        try:
            if asp_rand_freq is not None:
                # FastAPI already validates range via Query, but keep this defensive.
                asp_freq_float = float(asp_rand_freq)
        except Exception:
            asp_freq_float = None

    # Parse LP randomization params once so the background worker uses stable values.
    lp_seed_int: int | None = None
    lp_eps_float: float | None = None
    if solver_type == "lp":
        try:
            raw = (lp_random_seed or "").strip().lower()
            if raw in {"", "0", "false", "none"}:
                lp_seed_int = None
            elif raw in {"time", "auto"}:
                import time as _time

                lp_seed_int = int(_time.time())
            else:
                lp_seed_int = int(raw)
        except Exception:
            lp_seed_int = None

        try:
            if lp_tiebreak_eps is not None:
                lp_eps_float = float(lp_tiebreak_eps)
        except Exception:
            lp_eps_float = None

        # If a seed is provided but eps is omitted, enable a safe default.
        if lp_seed_int is not None and lp_eps_float is None:
            lp_eps_float = 0.000001

    def _run_in_background(
        run_id: int,
        year: int,
        sem: int,
        stype: str,
        *,
        asp_seed: int | None,
        asp_freq: float | None,
        lp_seed: int | None,
        lp_eps: float | None,
        lp_relax: bool,
    ) -> None:
        bg_db = None
        try:
            bg_db = SessionLocal()
            run = bg_db.query(models.SolverRun).filter(models.SolverRun.solver_run_id == run_id).first()
            if not run:
                return

            # If already cancelled/failed/deleted, do nothing.
            if run.status != "running":
                return

            # Reuse existing DB-driven solvers.
            if stype == "lp":
                from app.solvers.shared import _summarize_hard_violations_for_run

                def _hard_summary() -> str:
                    try:
                        return _summarize_hard_violations_for_run(bg_db, int(run_id))
                    except Exception:
                        return ""

                # IMPORTANT: run LP in a separate process so we can enforce a hard wall-clock timeout.
                # LP model construction can be heavy and (in some environments) CBC/PuLP subprocesses
                # can outlive the intended timeLimit. A subprocess gives us a reliable kill switch.
                import subprocess

                limit_s = int(time_limit_seconds)
                cmd = [
                    sys.executable,
                    "-m",
                    "app.solvers.lp_worker",
                    str(run_id),
                    str(year),
                    str(sem),
                    str(limit_s),
                ]

                proc = subprocess.Popen(
                    cmd,
                    cwd=str(Path(__file__).resolve().parents[2]),
                    env={
                        **os.environ.copy(),
                        **({"LP_RANDOM_SEED": str(int(lp_seed))} if lp_seed is not None else {}),
                        **({"LP_TIEBREAK_EPS": str(float(lp_eps))} if lp_eps is not None else {}),
                        **({"LP_RELAX_HARD_CONSTRAINTS": "1"} if bool(lp_relax) else {}),
                    },
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                try:
                    # Cushion for Python startup/DB connection/model export and (critically)
                    # post-solve DB persistence/validation. HiGHS timeLimit is best-effort;
                    # we still enforce a hard wall-clock kill to prevent stuck runs.
                    #
                    # Default cushion is intentionally generous so a solver that stops close
                    # to timeLimit still has time to write schedules + violations.
                    try:
                        raw = (os.getenv("LP_WORKER_HARD_TIMEOUT_CUSHION_SECONDS", "") or "").strip()
                        cushion = float(raw) if raw else None
                    except Exception:
                        cushion = None
                    if cushion is None:
                        cushion = max(30.0, min(120.0, float(limit_s) * 0.20))

                    out, err = proc.communicate(timeout=float(limit_s) + float(cushion))
                except subprocess.TimeoutExpired:
                    try:
                        proc.kill()
                    finally:
                        try:
                            out, err = proc.communicate(timeout=5.0)
                        except Exception:
                            out, err = "", ""

                    # Mark as failed if it's still running.
                    try:
                        bg_db.refresh(run)
                        if run.status == "running":
                            run.status = "failed"
                            # Include stage timings and model size from stderr if available
                            stage_info = ""
                            if err:
                                info_lines = [
                                    l
                                    for l in (err or "").split("\n")
                                    if l.strip().startswith("[LP stage]")
                                    or l.strip().startswith("[LP model]")
                                    or l.strip().startswith("[LP solver]")
                                ]
                                if info_lines:
                                    stage_info = "\n" + "\n".join(info_lines[-12:])
                            run.error_message = (
                                f"LP solver hard timeout exceeded ({limit_s}s). "
                                f"(worker killed after ~{int(limit_s + float(cushion))}s wall-clock)"
                                f".{stage_info}"
                                + ("\n" + _hard_summary() if _hard_summary() else "")
                            )
                            bg_db.commit()
                    except Exception:
                        pass
                    return

                if proc.returncode != 0:
                    # Worker failed/crashed. Mark run as failed unless worker already did.
                    try:
                        # IMPORTANT: end any long-lived transaction snapshot (MySQL default
                        # isolation is REPEATABLE READ). Without a rollback here, this
                        # session may not see the worker's committed status update.
                        try:
                            bg_db.rollback()
                        except Exception:
                            pass
                        bg_db.refresh(run)
                        if run.status == "running":
                            run.status = "failed"
                            msg = (err or out or "").strip()
                            summary = _hard_summary()
                            run.error_message = (
                                (msg[:4000] if msg else "LP solver worker failed")
                                + ("\n" + summary if summary else "")
                            )
                            bg_db.commit()
                    except Exception:
                        pass
                    return

                # Worker exited successfully. Ensure it finalized the run status.
                # (If the API server restarts mid-run, BackgroundTasks are not durable and
                # the run can otherwise remain stuck in 'running'.)
                try:
                    # See note above: avoid stale transaction snapshot.
                    try:
                        bg_db.rollback()
                    except Exception:
                        pass
                    bg_db.refresh(run)
                    if run.status == "running":
                        stage_info = ""
                        if err:
                            info_lines = [
                                l
                                for l in (err or "").split("\n")
                                if l.strip().startswith("[LP stage]")
                                or l.strip().startswith("[LP model]")
                                or l.strip().startswith("[LP solver]")
                            ]
                            if info_lines:
                                stage_info = "\n" + "\n".join(info_lines[-12:])

                        run.status = "failed"
                        run.error_message = (
                            "LP worker exited without finalizing the run status (still 'running'). "
                            "This typically indicates the backend process was restarted or the worker crashed after returning."
                            + stage_info
                            + ("\n" + _hard_summary() if _hard_summary() else "")
                        )
                        bg_db.commit()
                except Exception:
                    pass
            else:
                _run_asp_solver_from_db(
                    bg_db,
                    academic_year=year,
                    semester=sem,
                    solver_run=run,
                    time_limit_seconds=int(time_limit_seconds),
                    asp_random_seed=asp_seed,
                    asp_rand_freq=asp_freq,
                )
        except Exception as e:
            # Best-effort: mark run as failed. If DB session creation failed, we may not
            # be able to update the record, but we should not silently swallow.
            try:
                if bg_db is None:
                    bg_db = SessionLocal()
                run = bg_db.query(models.SolverRun).filter(models.SolverRun.solver_run_id == run_id).first()
                if run and run.status == "running":
                    run.status = "failed"
                    run.error_message = f"Solver execution crashed: {type(e).__name__}: {e}" if str(e) else f"Solver execution crashed: {type(e).__name__}"
                    bg_db.commit()
            except Exception:
                pass
        finally:
            try:
                if bg_db is not None:
                    bg_db.close()
            except Exception:
                pass

    # Use BackgroundTasks if provided (FastAPI will always provide it), fallback to sync if not.
    if background_tasks is not None:
        background_tasks.add_task(
            _run_in_background,
            solver_run.solver_run_id,
            academic_year,
            semester,
            solver_type,
            asp_seed=asp_seed_int,
            asp_freq=asp_freq_float,
            lp_seed=lp_seed_int,
            lp_eps=lp_eps_float,
            lp_relax=bool(relax_hard_constraints),
        )
        db.refresh(solver_run)
        return _serialize_solver_run(solver_run)

    # Fallback: synchronous execution (should rarely happen)
    try:
        offerings = _query_offerings_for_term(
            db,
            academic_year=academic_year,
            semester=semester,
            department_id=department_id,
            department_ids=normalized_department_ids,
        )

        if not offerings:
            available_years = [y for (y,) in db.query(models.CourseOffering.academic_year).distinct().order_by(models.CourseOffering.academic_year).all()]
            available_terms = [
                {"academic_year": int(y), "semester": int(s)}
                for (y, s) in db.query(models.CourseOffering.academic_year, models.CourseOffering.semester)
                .distinct()
                .order_by(models.CourseOffering.academic_year, models.CourseOffering.semester)
                .all()
            ]
            available_semesters_for_year = [
                int(s)
                for (s,) in db.query(models.CourseOffering.semester)
                .filter(models.CourseOffering.academic_year == academic_year)
                .distinct()
                .order_by(models.CourseOffering.semester)
                .all()
            ]

            parts: list[str] = []
            if available_years:
                parts.append(f"Available academic_year values in course_offerings: {available_years}")
            if available_semesters_for_year:
                parts.append(
                    f"Available semester values for academic_year={academic_year}: {available_semesters_for_year}"
                )
            if available_terms:
                parts.append(f"Available (academic_year, semester) pairs: {available_terms}")

            hint = (" " + " | ".join(parts)) if parts else ""
            solver_run.status = "failed"
            base_message = (
                f"No course offerings found for department {department_id} in this academic year/semester."
                if department_id
                else f"No course offerings found for departments {', '.join(normalized_department_ids)} in this academic year/semester."
                if normalized_department_ids
                else "No course offerings found for this academic year/semester."
            )
            solver_run.error_message = base_message + hint
            db.commit()

            # Treat this as a normal (expected) failure and still return the run record.
            db.refresh(solver_run)
            return _serialize_solver_run(solver_run)

        mastery_errors = _validate_offerings_mastery(db, offerings)
        if mastery_errors:
            solver_run.status = "failed"
            preview = "; ".join(mastery_errors[:5])
            extra = f" (+{len(mastery_errors) - 5} more)" if len(mastery_errors) > 5 else ""
            solver_run.error_message = "Offerings violate professor mastery/curriculum mapping: " + preview + extra
            db.commit()
            db.refresh(solver_run)
            return _serialize_solver_run(solver_run)

        # HC11 is omitted from active enforcement. Oversize offerings will be attempted "as is".
        
        # We manually fill defaults if needed, but do NOT call the splitter.
        # (The splitter function was doing both; we can refactor later if we want the defaults without splitting,
        # but for now we just skip the whole step because HC11 is omitted.
        
        # Actually, simpler: just remove the calls. If we want defaults we'd need a separate helper,
        # but the users requested removing the constraint logic entirely.

        
        # Preflight dependency checks so we fail fast with a clear message.
        if solver_type == "lp":
            try:
                import pulp  # noqa: F401
            except Exception:
                solver_run.status = "failed"
                solver_run.error_message = "Missing dependency 'pulp'. Install it in the backend environment (pip install pulp) to run the LP solver."
                db.commit()
                db.refresh(solver_run)
                return _serialize_solver_run(solver_run)
            # Use a DB-driven LP solver so produced schedules map to real DB IDs/codes.
            return _run_lp_solver_from_db(
                db,
                academic_year=academic_year,
                semester=semester,
                solver_run=solver_run,
                time_limit_seconds=int(time_limit_seconds),
                lp_random_seed=lp_seed_int,
                lp_tiebreak_eps=lp_eps_float,
            )
        elif solver_type == "asp":
            # Use a DB-driven ASP solver so produced schedules map to real DB IDs.
            return _run_asp_solver_from_db(
                db,
                academic_year=academic_year,
                semester=semester,
                solver_run=solver_run,
                time_limit_seconds=int(time_limit_seconds),
                asp_random_seed=asp_seed_int,
                asp_rand_freq=asp_freq_float,
            )

        # Attempt to invoke the existing solver runner scripts
        # The project includes `codes/asp/main.py` and `codes/lp/main.py` as runners.
        repo_root = Path(__file__).resolve().parents[3]
        runner_script = repo_root / "codes" / solver_type / "main.py"

        if not runner_script.exists():
            solver_run.status = "failed"
            solver_run.error_message = f"Runner script not found: {runner_script}"
            db.commit()
            db.refresh(solver_run)

            return _serialize_solver_run(solver_run)

        # Execute the runner (it is responsible for reading templates / LP files in its folder)
        import time as _time
        start = _time.time()
        try:
            # Use a deterministic working directory and interpreter.
            # - cwd keeps any relative file accesses stable.
            # - sys.executable ensures we use the same venv as the API server.
            env = os.environ.copy()
            env.setdefault("PYTHONUTF8", "1")
            res = subprocess.run(
                [sys.executable, str(runner_script)],
                cwd=str(runner_script.parent),
                env=env,
                capture_output=True,
                text=True,
                check=False,
                timeout=300,
            )
            duration = _time.time() - start

            solver_run.solver_time_seconds = round(duration, 2)
            solver_run.total_violations = 0
            solver_run.total_penalty_points = 0

            if res.returncode == 0:
                # Try to parse solver outputs and persist schedules/violations
                try:
                    total_violations = 0
                    total_penalty = 0
                    validator = ScheduleValidator(db)
                    unmatched = []

                    if solver_type == 'asp':
                        out_json = repo_root / 'codes' / 'asp' / 'output' / 'schedule_output.json'
                        if out_json.exists():
                            with open(out_json, 'r', encoding='utf-8') as f:
                                data = json.load(f)

                            schedule_items = data.get('schedule', [])

                            for item in schedule_items:
                                # item: course_id or course_name etc.
                                day = item.get('day')
                                time_str = item.get('time') or ''
                                # attempt to parse start_time and end_time
                                start_time, end_time = parse_time_range(time_str)

                                # Map to DB entities - try multiple matching strategies
                                course = None
                                offering = None
                                code_val = get_course_code_from_item(item)
                                if code_val:
                                    # Try matching by course_code first
                                    course = db.query(models.Course).filter(models.Course.course_code == code_val).first()
                                    # If not found, try matching by course_name
                                    if not course:
                                        course = db.query(models.Course).filter(models.Course.course_name == code_val).first()
                                    # Also try with course_name field from item directly
                                    if not course and item.get('course_name'):
                                        course = db.query(models.Course).filter(models.Course.course_name == item.get('course_name')).first()
                                if course:
                                    offering = db.query(models.CourseOffering).filter(
                                        models.CourseOffering.course_id == course.course_id,
                                        models.CourseOffering.academic_year == academic_year,
                                        models.CourseOffering.semester == semester
                                    ).first()

                                # Room mapping - try multiple matching strategies
                                room = None
                                room_code_val = get_room_code_from_item(item)
                                if room_code_val:
                                    # Try matching by room_code first
                                    room = db.query(models.Room).filter(models.Room.room_code == room_code_val).first()
                                    # If not found, try matching by room_name
                                    if not room:
                                        room = db.query(models.Room).filter(models.Room.room_name == room_code_val).first()
                                    # Also try with room_name field from item directly
                                    if not room and item.get('room_name'):
                                        room = db.query(models.Room).filter(models.Room.room_code == item.get('room_name')).first()
                                        if not room:
                                            room = db.query(models.Room).filter(models.Room.room_name == item.get('room_name')).first()

                                # Timeslot lookup
                                timeslot = None
                                if day and start_time and end_time:
                                    try:
                                        st = dt_time.fromisoformat(start_time)
                                        et = dt_time.fromisoformat(end_time)
                                        timeslot = db.query(models.Timeslot).filter(
                                            models.Timeslot.day_of_week == day,
                                            models.Timeslot.start_time == st,
                                            models.Timeslot.end_time == et
                                        ).first()
                                    except Exception:
                                        timeslot = None

                                if offering and room:
                                    schedule = models.GeneratedSchedule(
                                        offering_id=offering.offering_id,
                                        room_id=room.room_id,
                                        day_of_week=day or 'Monday',
                                        start_time=timeslot.start_time if timeslot else None,
                                        end_time=timeslot.end_time if timeslot else None,
                                        timeslot_id=timeslot.timeslot_id if timeslot else None,
                                        meeting_type=item.get('meeting_type') or 'lecture',
                                        schedule_source='automated',
                                        solver_run_id=solver_run.solver_run_id
                                    )
                                    db.add(schedule)
                                    db.commit()
                                    db.refresh(schedule)

                                    # Validate and record violations
                                    val = validator.validate_schedule_entry(
                                        offering.offering_id,
                                        room.room_id,
                                        schedule.day_of_week,
                                        schedule.start_time,
                                        schedule.end_time,
                                        schedule.timeslot_id,
                                        schedule.meeting_type,
                                        solver_run_id=solver_run.solver_run_id,
                                        exclude_schedule_id=schedule.schedule_id,
                                    )
                                    # record violations
                                    for v in val.get('violations', []):
                                        rule_code = v.get('rule_code') if isinstance(v, dict) else None
                                        message = v.get('message') if isinstance(v, dict) else str(v)
                                        rule = None
                                        if rule_code:
                                            rule = db.query(models.ViolationRule).filter(models.ViolationRule.rule_code == rule_code).first()
                                        if not rule:
                                            rule = db.query(models.ViolationRule).filter(models.ViolationRule.constraint_type == 'hard').first()
                                        try:
                                            if rule is not None and hasattr(rule, "enabled") and bool(getattr(rule, "enabled")) is False:
                                                continue
                                        except Exception:
                                            pass
                                        if rule:
                                            sv = models.ScheduleViolation(schedule_id=schedule.schedule_id, rule_id=rule.rule_id, violation_details=message)
                                            db.add(sv)
                                            total_violations += 1
                                            total_penalty += rule.penalty_points

                                    for w in val.get('warnings', []):
                                        rule_code = w.get('rule_code') if isinstance(w, dict) else None
                                        message = w.get('message') if isinstance(w, dict) else str(w)
                                        rule = None
                                        if rule_code:
                                            rule = db.query(models.ViolationRule).filter(models.ViolationRule.rule_code == rule_code).first()
                                        if not rule:
                                            rule = db.query(models.ViolationRule).filter(models.ViolationRule.constraint_type == 'soft').first()
                                        try:
                                            if rule is not None and hasattr(rule, "enabled") and bool(getattr(rule, "enabled")) is False:
                                                continue
                                        except Exception:
                                            pass
                                        if rule:
                                            sv = models.ScheduleViolation(schedule_id=schedule.schedule_id, rule_id=rule.rule_id, violation_details=message)
                                            db.add(sv)
                                            total_violations += 1
                                            total_penalty += rule.penalty_points
                                    db.commit()
                                else:
                                    # persist unmatched ASP entry
                                    try:
                                        ue = models.UnmatchedSolverEntry(
                                            solver_run_id=solver_run.solver_run_id,
                                            raw_entry=json.dumps(item),
                                            mapped_course_code=course.course_code if course else None,
                                            mapped_room_code=room.room_code if room else None,
                                            offering_found=bool(offering),
                                            room_found=bool(room)
                                        )
                                        db.add(ue)
                                        db.commit()
                                    except Exception:
                                        try:
                                            db.rollback()
                                        except Exception:
                                            pass
                                        unmatched.append({
                                            "item": item,
                                            "course_matched": course.course_code if course else None,
                                            "room_matched": room.room_code if room else None,
                                            "offering_found": bool(offering),
                                            "room_found": bool(room)
                                        })

                    elif solver_type == 'lp':
                        out_csv = repo_root / 'codes' / 'lp' / 'output' / 'schedule_detailed.csv'
                        if out_csv.exists():
                            import csv as _csv

                            with open(out_csv, 'r', encoding='utf-8') as f:
                                reader = _csv.DictReader(f)
                                for row in reader:
                                    # row contains course_id, course_name, professor_id, room_id, day, start_time, end_time
                                    day = row.get('day')
                                    start_time = row.get('start_time')
                                    end_time = row.get('end_time')

                                    # Map using codes only via helper
                                    course = None
                                    offering = None
                                    code_val = get_course_code_from_item(row)
                                    if code_val:
                                        course = db.query(models.Course).filter(models.Course.course_code == code_val).first()
                                    if course:
                                        offering = db.query(models.CourseOffering).filter(
                                            models.CourseOffering.course_id == course.course_id,
                                            models.CourseOffering.academic_year == academic_year,
                                            models.CourseOffering.semester == semester
                                        ).first()

                                    # Room mapping
                                    room = None
                                    room_code_val = get_room_code_from_item(row)
                                    if room_code_val:
                                        room = db.query(models.Room).filter(models.Room.room_code == room_code_val).first()

                                    timeslot = None
                                    if day and start_time and end_time:
                                        try:
                                            st = dt_time.fromisoformat(start_time)
                                            et = dt_time.fromisoformat(end_time)
                                            timeslot = db.query(models.Timeslot).filter(
                                                models.Timeslot.day_of_week == day,
                                                models.Timeslot.start_time == st,
                                                models.Timeslot.end_time == et
                                            ).first()
                                        except Exception:
                                            timeslot = None

                                    if offering and room:
                                        schedule = models.GeneratedSchedule(
                                            offering_id=offering.offering_id,
                                            room_id=room.room_id,
                                            day_of_week=day or 'Monday',
                                            start_time=timeslot.start_time if timeslot else None,
                                            end_time=timeslot.end_time if timeslot else None,
                                            timeslot_id=timeslot.timeslot_id if timeslot else None,
                                            meeting_type='lecture',
                                            schedule_source='automated',
                                            solver_run_id=solver_run.solver_run_id
                                        )
                                        db.add(schedule)
                                        db.commit()
                                        db.refresh(schedule)

                                        # Validate and record violations
                                        val = validator.validate_schedule_entry(
                                            offering.offering_id,
                                            room.room_id,
                                            schedule.day_of_week,
                                            schedule.start_time,
                                            schedule.end_time,
                                            schedule.timeslot_id,
                                            schedule.meeting_type,
                                            solver_run_id=solver_run.solver_run_id,
                                            exclude_schedule_id=schedule.schedule_id,
                                        )
                                        for v in val.get('violations', []):
                                            rule_code = v.get('rule_code') if isinstance(v, dict) else None
                                            message = v.get('message') if isinstance(v, dict) else str(v)
                                            rule = None
                                            if rule_code:
                                                rule = db.query(models.ViolationRule).filter(models.ViolationRule.rule_code == rule_code).first()
                                            if not rule:
                                                rule = db.query(models.ViolationRule).filter(models.ViolationRule.constraint_type == 'hard').first()
                                            try:
                                                if rule is not None and hasattr(rule, "enabled") and bool(getattr(rule, "enabled")) is False:
                                                    continue
                                            except Exception:
                                                pass
                                            if rule:
                                                sv = models.ScheduleViolation(schedule_id=schedule.schedule_id, rule_id=rule.rule_id, violation_details=message)
                                                db.add(sv)
                                                total_violations += 1
                                                total_penalty += rule.penalty_points
                                        for w in val.get('warnings', []):
                                            rule_code = w.get('rule_code') if isinstance(w, dict) else None
                                            message = w.get('message') if isinstance(w, dict) else str(w)
                                            rule = None
                                            if rule_code:
                                                rule = db.query(models.ViolationRule).filter(models.ViolationRule.rule_code == rule_code).first()
                                            if not rule:
                                                rule = db.query(models.ViolationRule).filter(models.ViolationRule.constraint_type == 'soft').first()
                                            try:
                                                if rule is not None and hasattr(rule, "enabled") and bool(getattr(rule, "enabled")) is False:
                                                    continue
                                            except Exception:
                                                pass
                                            if rule:
                                                sv = models.ScheduleViolation(schedule_id=schedule.schedule_id, rule_id=rule.rule_id, violation_details=message)
                                                db.add(sv)
                                                total_violations += 1
                                                total_penalty += rule.penalty_points
                                        db.commit()
                                    else:
                                        # persist unmatched LP entry
                                        try:
                                            ue = models.UnmatchedSolverEntry(
                                                solver_run_id=solver_run.solver_run_id,
                                                raw_entry=json.dumps(row),
                                                mapped_course_code=course.course_code if course else None,
                                                mapped_room_code=room.room_code if room else None,
                                                offering_found=bool(offering),
                                                room_found=bool(room)
                                            )
                                            db.add(ue)
                                            db.commit()
                                        except Exception:
                                            try:
                                                db.rollback()
                                            except Exception:
                                                pass
                                            unmatched.append({
                                                "row": row,
                                                "course_matched": course.course_code if course else None,
                                                "room_matched": room.room_code if room else None,
                                                "offering_found": bool(offering),
                                                "room_found": bool(room)
                                            })

                    # If there are unmatched entries, write them to a log file for review
                    try:
                        if unmatched:
                            log_dir = repo_root / 'backend' / 'solver_logs'
                            log_dir.mkdir(parents=True, exist_ok=True)
                            ts = datetime.utcnow().strftime('%Y%m%dT%H%M%SZ')
                            out_path = log_dir / f'unmatched_solver_entries_{solver_run.solver_run_id}_{ts}.json'
                            with open(out_path, 'w', encoding='utf-8') as lf:
                                json.dump(unmatched, lf, indent=2, default=str)
                    except Exception:
                        # non-fatal; continue to update totals
                        pass

                    # Update solver run totals — recount from persisted violations
                    # to include SC2 overflow multiplier consistently.
                    recounted = validator.recount_run_totals(solver_run.solver_run_id)
                    solver_run.total_violations = recounted["total_violations"]
                    solver_run.total_penalty_points = recounted["total_penalty_points"]
                    db.commit()

                except Exception:
                    # If parsing/persisting fails, still mark run completed but record note
                    solver_run.status = "completed"
                    db.commit()
                    db.refresh(solver_run)
                    return _serialize_solver_run(solver_run)

                solver_run.status = "completed"
                db.commit()
                db.refresh(solver_run)
                return _serialize_solver_run(solver_run)
            else:
                solver_run.status = "failed"
                # store stderr for debugging
                solver_run.error_message = (res.stderr or res.stdout)[:2000]
                db.commit()
                db.refresh(solver_run)
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail=f"Solver execution failed: see solver_run.error_message for details"
                )
        except HTTPException as e:
            # Preserve HTTPException details (str(HTTPException) is often empty).
            solver_run.status = "failed"
            solver_run.error_message = str(getattr(e, "detail", "")) or "Solver failed"
            db.commit()
            db.refresh(solver_run)
            return _serialize_solver_run(solver_run)
        except Exception as e:
            solver_run.status = "failed"
            solver_run.error_message = f"{type(e).__name__}: {e}" if str(e) else f"{type(e).__name__}"
            db.commit()
            db.refresh(solver_run)

            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Solver execution failed: {solver_run.error_message}"
            )
        
    except HTTPException as e:
        solver_run.status = "failed"
        solver_run.error_message = str(getattr(e, "detail", "")) or "Solver failed"
        db.commit()
        db.refresh(solver_run)
        return _serialize_solver_run(solver_run)


@router.post("/runs/{solver_run_id}/cancel", response_model=schemas.SolverRunResponse)
def cancel_solver_run(
    solver_run_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """Cancel a running solver run.

    Note: status enum does not include 'cancelled', so we mark it as 'failed' with a clear message.
    Background solver execution will periodically check status and stop early.
    """
    run = db.query(models.SolverRun).filter(models.SolverRun.solver_run_id == solver_run_id).first()
    if not run:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Solver run not found")

    if current_user.role != "admin":
        allowed_department_ids = get_allowed_department_ids(db, current_user) or set()
        run_scope = set(run.department_ids or ([] if not run.department_id else [run.department_id]))
        in_scope = bool(run_scope and not run_scope.isdisjoint(allowed_department_ids))
        is_owner = int(getattr(run, "triggered_by_user_id", 0) or 0) == int(current_user.user_id)
        if not (in_scope and is_owner):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are not allowed to cancel this run")

    if run.status in ("completed", "failed"):
        return _serialize_solver_run(run)

    run.status = "failed"
    run.error_message = "Cancelled by user."
    db.commit()
    db.refresh(run)
    return _serialize_solver_run(run)

@router.get("/runs", response_model=List[schemas.SolverRunResponse])
def list_solver_runs(
    academic_year: int = None,
    semester: int = None,
    department_id: str = None,
    status: str = None,
    skip: int = 0,
    limit: int = 100,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """Get all solver runs with optional filters"""
    query = db.query(models.SolverRun)
    
    if academic_year:
        query = query.filter(models.SolverRun.academic_year == academic_year)
    
    if semester:
        query = query.filter(models.SolverRun.semester == semester)

    if department_id:
        query = query.filter(models.SolverRun.department_id == department_id)
    
    if status:
        query = query.filter(models.SolverRun.status == status)

    runs = query.order_by(models.SolverRun.run_timestamp.desc()).all()

    allowed_department_ids = get_allowed_department_ids(db, current_user)
    if allowed_department_ids is not None:
        allowed_set = set(str(d) for d in allowed_department_ids)
        scoped_runs: list[models.SolverRun] = []
        for run in runs:
            run_scope = set(run.department_ids or ([] if not run.department_id else [run.department_id]))
            # Chairs should only see runs with explicit scope that intersects their allowed departments.
            if run_scope and not run_scope.isdisjoint(allowed_set):
                scoped_runs.append(run)
        runs = scoped_runs

    runs = runs[skip : (skip + limit)]
    return [_serialize_solver_run(run) for run in runs]

@router.get("/runs/{solver_run_id}", response_model=schemas.SolverRunResponse)
def get_solver_run(
    solver_run_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """Get details of a specific solver run"""
    run = db.query(models.SolverRun).filter(
        models.SolverRun.solver_run_id == solver_run_id
    ).first()
    
    if not run:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Solver run with id {solver_run_id} not found"
        )

    allowed_department_ids = get_allowed_department_ids(db, current_user)
    if allowed_department_ids is not None:
        run_scope = set(run.department_ids or ([] if not run.department_id else [run.department_id]))
        if run_scope and run_scope.isdisjoint(allowed_department_ids):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Run is outside your department access")
    
    return _serialize_solver_run(run)

@router.get("/runs/{solver_run_id}/schedules", response_model=List[schemas.GeneratedScheduleResponse])
def get_solver_run_schedules(
    solver_run_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """Get all schedules generated by a solver run"""
    run = db.query(models.SolverRun).filter(
        models.SolverRun.solver_run_id == solver_run_id
    ).first()

    if not run:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Solver run with id {solver_run_id} not found"
        )

    allowed_department_ids = get_allowed_department_ids(db, current_user)
    if allowed_department_ids is not None:
        run_scope = set(run.department_ids or ([] if not run.department_id else [run.department_id]))
        if run_scope and run_scope.isdisjoint(allowed_department_ids):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Run is outside your department access")

    schedules = db.query(models.GeneratedSchedule).filter(
        models.GeneratedSchedule.solver_run_id == solver_run_id
    ).all()

    # If the solver run exists but hasn't produced schedules yet, return an empty list.
    return schedules

@router.get("/runs/{solver_run_id}/statistics")
def get_solver_run_statistics(
    solver_run_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """Get statistics for a solver run"""
    run = db.query(models.SolverRun).filter(
        models.SolverRun.solver_run_id == solver_run_id
    ).first()
    
    if not run:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Solver run with id {solver_run_id} not found"
        )

    allowed_department_ids = get_allowed_department_ids(db, current_user)
    if allowed_department_ids is not None:
        run_scope = set(run.department_ids or ([] if not run.department_id else [run.department_id]))
        if run_scope and run_scope.isdisjoint(allowed_department_ids):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Run is outside your department access")
    
    schedules = db.query(models.GeneratedSchedule).filter(
        models.GeneratedSchedule.solver_run_id == solver_run_id
    ).all()
    
    total_violations = 0
    hard_violations = 0
    soft_violations = 0
    schedules_with_no_violations = 0
    
    for schedule in schedules:
        violations = db.query(models.ScheduleViolation).filter(
            models.ScheduleViolation.schedule_id == schedule.schedule_id
        ).all()
        
        total_violations += len(violations)
        
        for violation in violations:
            rule = violation.rule
            if rule and rule.constraint_type == 'hard':
                hard_violations += 1
            else:
                soft_violations += 1
        if len(violations) == 0:
            schedules_with_no_violations += 1
    
    # CSR (Constraint Satisfaction Rate) keeps the point metric but scales it
    # down based on hard-violation density.
    rules = db.query(models.ViolationRule).all()
    sum_rule_penalties = sum_thesis_rule_penalty_points(rules)
    max_penalty_points = len(schedules) * sum_rule_penalties
    csr = compute_constraint_satisfaction_rate(
        evaluated_count=len(schedules),
        hard_violation_count=hard_violations,
        total_penalty_points=int(run.total_penalty_points or 0),
        max_penalty_points=max_penalty_points,
    )

    return {
        "solver_run_id": solver_run_id,
        "status": run.status,
        "academic_year": run.academic_year,
        "semester": run.semester,
        "schedule_count": len(schedules),
        "total_violations": total_violations,
        "hard_violations": hard_violations,
        "soft_violations": soft_violations,
        "total_penalty_points": run.total_penalty_points,
        "max_penalty_points": max_penalty_points,
        "solver_time_seconds": run.solver_time_seconds,
        "run_timestamp": run.run_timestamp,
        "compliance_percentage": csr,
    }


@router.get("/runs/{solver_run_id}/violations")
def get_solver_run_violations(solver_run_id: int, db: Session = Depends(get_db)):
    """Get all violations for a solver run, grouped by rule code."""
    run = db.query(models.SolverRun).filter(
        models.SolverRun.solver_run_id == solver_run_id
    ).first()

    if not run:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Solver run with id {solver_run_id} not found"
        )

    # Get all schedules for this run
    schedules = db.query(models.GeneratedSchedule).filter(
        models.GeneratedSchedule.solver_run_id == solver_run_id
    ).all()

    schedule_ids = [s.schedule_id for s in schedules]
    if not schedule_ids:
        return {
            "solver_run_id": solver_run_id,
            "total_violations": 0,
            "overall_total_penalty_points": 0,
            "overall_max_penalty_points": 0,
            "violations": [],
            "summary": [],
            "respected_hc": [],
            "respected_sc": [],
            "course_reports": [],
        }

    # Get all violations for these schedules
    violations = (
        db.query(models.ScheduleViolation, models.ViolationRule, models.GeneratedSchedule)
        .join(models.ViolationRule, models.ScheduleViolation.rule_id == models.ViolationRule.rule_id)
        .join(models.GeneratedSchedule, models.ScheduleViolation.schedule_id == models.GeneratedSchedule.schedule_id)
        .filter(models.ScheduleViolation.schedule_id.in_(schedule_ids))
        .all()
    )

    # Build detailed list and summary
    violation_list = []
    summary: dict = {}

    # Precompute SC2 teaching-load display data (per professor across distinct offerings)
    sc2_by_prof_off_ids: dict[int, set[int]] = {}
    for sched in schedules:
        try:
            off = sched.offering
        except Exception:
            off = None
        if not off or getattr(off, "professor_id", None) is None:
            continue
        try:
            prof_id = int(off.professor_id)
            off_id = int(off.offering_id)
        except Exception:
            continue
        sc2_by_prof_off_ids.setdefault(prof_id, set()).add(off_id)

    sc2_prof_totals: dict[int, int] = {}
    sc2_prof_caps: dict[int, int] = {}
    sc2_prof_names: dict[int, str] = {}
    sc2_units_by_off_id: dict[int, int] = {}
    sc2_prof_overflow_counts: dict[int, int] = {}

    if sc2_by_prof_off_ids:
        offering_ids = sorted({off_id for off_ids in sc2_by_prof_off_ids.values() for off_id in off_ids})
        offerings = (
            db.query(models.CourseOffering)
            .filter(models.CourseOffering.offering_id.in_(offering_ids))
            .all()
        )
        offerings_by_id = {int(o.offering_id): o for o in offerings}

        prof_ids = sorted(sc2_by_prof_off_ids.keys())
        professors = db.query(models.Professor).filter(models.Professor.professor_id.in_(prof_ids)).all()
        professors_by_id = {int(p.professor_id): p for p in professors}

        for prof_id, off_ids in sc2_by_prof_off_ids.items():
            total_units = 0
            for off_id in off_ids:
                off = offerings_by_id.get(int(off_id))
                if not off or not getattr(off, "course", None):
                    continue
                course = off.course
                pay_units = getattr(course, "pay_units", None)
                if pay_units is None:
                    pay_units = getattr(course, "units", 0)
                units = int(pay_units or 0)
                total_units += units
                # store for overflow computation
                try:
                    sc2_units_by_off_id[int(off_id)] = int(units)
                except Exception:
                    pass

            prof = professors_by_id.get(int(prof_id))
            try:
                name = ((getattr(prof, "last_name", "") or "").strip() or (getattr(prof, "first_name", "") or "").strip()) if prof else ""
            except Exception:
                name = ""
            if not name:
                name = "Unknown"

            try:
                cap = int(getattr(prof, "max_teaching_units", 27) or 27) if prof else 27
            except Exception:
                cap = 27

            sc2_prof_totals[int(prof_id)] = int(total_units)
            sc2_prof_caps[int(prof_id)] = int(cap)
            sc2_prof_names[int(prof_id)] = str(name)

        # Compute deterministic overflow counts: how many distinct offerings exceed the cap
        for prof_id, off_ids in sc2_by_prof_off_ids.items():
            try:
                cap = int(sc2_prof_caps.get(int(prof_id), 27) or 27)
            except Exception:
                cap = 27
            running = 0
            overflow = 0
            try:
                for off_id in sorted({int(x) for x in (off_ids or set())}):
                    running += int(sc2_units_by_off_id.get(int(off_id), 0) or 0)
                    if running > cap:
                        overflow += 1
            except Exception:
                overflow = 1
            try:
                total_units = int(sc2_prof_totals.get(int(prof_id), 0) or 0)
            except Exception:
                total_units = 0
            if total_units > cap and overflow <= 0:
                overflow = 1
            sc2_prof_overflow_counts[int(prof_id)] = int(overflow)

    for v, rule, schedule in violations:
        offering = schedule.offering
        course_code = offering.course.course_code if offering and offering.course else "Unknown"

        professor_id = None
        try:
            if offering is not None and getattr(offering, "professor_id", None) is not None:
                professor_id = int(getattr(offering, "professor_id"))
        except Exception:
            professor_id = None

        violation_details = v.violation_details
        violation_start_time: str | None = None
        violation_end_time: str | None = None
        if str(getattr(rule, "rule_code", "")) == "SC2":
            try:
                prof_id = int(getattr(offering, "professor_id", 0) or 0) if offering else 0
            except Exception:
                prof_id = 0
            if prof_id:
                name = sc2_prof_names.get(prof_id) or "Unknown"
                total_units = sc2_prof_totals.get(prof_id)
                cap = sc2_prof_caps.get(prof_id, 27)
                if total_units is not None:
                    violation_details = f"{name} total teaching pay units {int(total_units)} exceeds {int(cap)}"

        effective_penalty_points = int(getattr(rule, "penalty_points", 0) or 0)

        # SC5 (Professor long idle gap): show the IDLE slot time (not the occupied class time).
        # The validator formats SC5 details with an "idle HH:MM-HH:MM" segment.
        if str(getattr(rule, "rule_code", "")) == "SC5" and isinstance(violation_details, str):
            try:
                m = re.search(r"\bidle\s+(\d{2}:\d{2})-(\d{2}:\d{2})\b", violation_details)
                if m:
                    violation_start_time = m.group(1)
                    violation_end_time = m.group(2)
            except Exception:
                violation_start_time = None
                violation_end_time = None

        violation_list.append({
            "violation_id": v.violation_id,
            "schedule_id": v.schedule_id,
            "professor_id": professor_id,
            "rule_code": rule.rule_code,
            "rule_name": rule.rule_name,
            "constraint_type": rule.constraint_type,
            "penalty_points": int(effective_penalty_points),
            "violation_details": violation_details,
            "course_code": course_code,
            "day_of_week": schedule.day_of_week,
            "start_time": str(schedule.start_time) if schedule.start_time else None,
            "end_time": str(schedule.end_time) if schedule.end_time else None,
            "violation_start_time": violation_start_time,
            "violation_end_time": violation_end_time,
        })

        # Build summary by rule_code
        key = rule.rule_code
        if key not in summary:
            summary[key] = {
                "rule_code": rule.rule_code,
                "rule_name": rule.rule_name,
                "constraint_type": rule.constraint_type,
                "penalty_points": rule.penalty_points,
                "count": 0,
            }
        summary[key]["count"] += 1

    # If SC4/SC7 are already persisted as ScheduleViolation rows for this run,
    # do not add synthetic copies below. This keeps history totals and modal totals consistent.
    existing_rule_codes = {
        str(k or "").strip().upper()
        for k in summary.keys()
        if str(k or "").strip()
    }

    # ------------------------------------------------------------------
    # Synthetic SC4: discourage/forbid 1st/2nd-year late classes
    # This preference/constraint may be implemented inside the solver objective
    # (LP) or inside the ASP program (soft or hard), and therefore may not be
    # stored as ViolationRule/ScheduleViolation rows. We expose it here so the
    # violations modal can display it alongside other constraints.
    # ------------------------------------------------------------------
    try:
        solver_type = str(getattr(run, "solver_type", "") or "").strip().lower()
    except Exception:
        solver_type = ""

    sc4_active = False
    sc4_display_name: str | None = None
    sc4_display_type: str | None = None
    sc4_display_penalty: int | None = None

    if solver_type in {"lp", "asp"}:
        try:
            raw_cutoff = (os.getenv("LP_FIRST_YEAR_LATE_CUTOFF", "18:00") or "18:00").strip()
            hh, mm = raw_cutoff.split(":", 1)
            cutoff = dt_time(int(hh), int(mm))
        except Exception:
            cutoff = dt_time(18, 0)

        # Prefer using the configured ViolationRule for display (SC4), falling back to env defaults (LP).
        # Historical run views should not change when the rule is toggled later.
        sc4_rule = db.query(models.ViolationRule).filter(models.ViolationRule.rule_code == "SC4").first()

        try:
            sc4_enabled_for_report = bool(getattr(sc4_rule, "enabled")) if sc4_rule is not None else True
        except Exception:
            sc4_enabled_for_report = True

        try:
            penalty_points = int(getattr(sc4_rule, "penalty_points", None) or 0)
        except Exception:
            penalty_points = 0
        if penalty_points <= 0 and solver_type == "lp":
            try:
                penalty_points = int(os.getenv("LP_FIRST_YEAR_LATE_PENALTY", "50") or 50)
            except Exception:
                penalty_points = 50

        # For ASP, SC4 is driven by the ViolationRule. If it is soft but has no penalty,
        # use a sensible default so the UI can still show it.
        try:
            sc4_type_for_gate = str(getattr(sc4_rule, "constraint_type", "soft") or "soft").strip().lower() if sc4_rule is not None else "soft"
        except Exception:
            sc4_type_for_gate = "soft"
        if solver_type == "asp" and sc4_rule is not None and sc4_type_for_gate == "soft" and int(penalty_points) <= 0:
            penalty_points = 50

        if (
            sc4_enabled_for_report
            and
            ((sc4_type_for_gate == "hard") or (int(penalty_points) > 0))
            and ("SC4" not in existing_rule_codes)
        ):
            sc4_active = True
            synthetic_code = "SC4"
            try:
                synthetic_name = str(getattr(sc4_rule, "rule_name", "") or "").strip() or f"Avoid 1st/2nd-year classes at/after {cutoff.strftime('%H:%M')}"
            except Exception:
                synthetic_name = f"Avoid 1st/2nd-year classes at/after {cutoff.strftime('%H:%M')}"

            try:
                synthetic_type = str(getattr(sc4_rule, "constraint_type", "soft") or "soft") if sc4_rule is not None else "soft"
            except Exception:
                synthetic_type = "soft"

            sc4_display_name = synthetic_name
            sc4_display_type = synthetic_type
            sc4_display_penalty = int(penalty_points)
            fy_late_count = 0

            for s in schedules:
                off = getattr(s, "offering", None)
                course = getattr(off, "course", None) if off is not None else None
                try:
                    yl = int(getattr(course, "year_level", 0) or 0) if course is not None else 0
                except Exception:
                    yl = 0

                st = getattr(s, "start_time", None)
                if yl not in (1, 2) or st is None:
                    continue
                try:
                    if st < cutoff:
                        continue
                except Exception:
                    continue

                fy_late_count += 1
                course_code = getattr(course, "course_code", None) or "Unknown"
                violation_list.append({
                    "violation_id": None,
                    "schedule_id": s.schedule_id,
                    "rule_code": synthetic_code,
                    "rule_name": synthetic_name,
                    "constraint_type": synthetic_type,
                    "penalty_points": int(penalty_points),
                    "violation_details": f"1st/2nd-year scheduled at/after {cutoff.strftime('%H:%M')}.",
                    "course_code": course_code,
                    "day_of_week": s.day_of_week,
                    "start_time": str(s.start_time) if s.start_time else None,
                    "end_time": str(s.end_time) if s.end_time else None,
                })

            if fy_late_count > 0:
                summary[synthetic_code] = {
                    "rule_code": synthetic_code,
                    "rule_name": synthetic_name,
                    "constraint_type": synthetic_type,
                    "penalty_points": int(penalty_points),
                    "count": int(fy_late_count),
                }

        # Synthetic SC7: discourage Saturday classes for all year levels.
        sc7_rule = (
            db.query(models.ViolationRule)
            .filter(models.ViolationRule.rule_code.in_(["SC7", "S7"]))
            .order_by(models.ViolationRule.rule_code.desc())
            .first()
        )

        try:
            sc7_enabled_for_report = bool(getattr(sc7_rule, "enabled")) if sc7_rule is not None else True
        except Exception:
            sc7_enabled_for_report = True

        try:
            sc7_penalty_points = int(getattr(sc7_rule, "penalty_points", None) or 0)
        except Exception:
            sc7_penalty_points = 0
        if sc7_penalty_points <= 0 and solver_type == "lp":
            try:
                sc7_penalty_points = int(os.getenv("LP_SATURDAY_CLASS_PENALTY", "3") or 3)
            except Exception:
                sc7_penalty_points = 3

        if sc7_enabled_for_report and int(sc7_penalty_points) > 0 and ("SC7" not in existing_rule_codes) and ("S7" not in existing_rule_codes):
            synthetic_code = "SC7"
            try:
                synthetic_name = str(getattr(sc7_rule, "rule_name", "") or "").strip() or "Avoid Saturday classes"
            except Exception:
                synthetic_name = "Avoid Saturday classes"
            synthetic_type = "soft"

            sc7_sat_pref_professor_ids: set[int] = set()
            try:
                sat_pref_rows = (
                    db.query(models.ProfessorTimeslot.professor_id)
                    .join(models.Timeslot, models.Timeslot.timeslot_id == models.ProfessorTimeslot.timeslot_id)
                    .filter(
                        models.ProfessorTimeslot.constraint_type == "preferred",
                        models.Timeslot.day_of_week == "Saturday",
                    )
                    .all()
                )
                sc7_sat_pref_professor_ids = {int(r[0]) for r in sat_pref_rows if r and r[0] is not None}
            except Exception:
                sc7_sat_pref_professor_ids = set()

            sc7_count = 0
            for s in schedules:
                if str(getattr(s, "day_of_week", "") or "") != "Saturday":
                    continue

                off = getattr(s, "offering", None)
                course = getattr(off, "course", None) if off is not None else None
                try:
                    prof_id = int(getattr(off, "professor_id", 0) or 0) if off is not None else 0
                except Exception:
                    prof_id = 0
                if prof_id and int(prof_id) in sc7_sat_pref_professor_ids:
                    continue

                sc7_count += 1
                course_code = getattr(course, "course_code", None) or "Unknown"
                violation_list.append({
                    "violation_id": None,
                    "schedule_id": s.schedule_id,
                    "rule_code": synthetic_code,
                    "rule_name": synthetic_name,
                    "constraint_type": synthetic_type,
                    "penalty_points": int(sc7_penalty_points),
                    "violation_details": "Scheduled on Saturday.",
                    "course_code": course_code,
                    "day_of_week": s.day_of_week,
                    "start_time": str(s.start_time) if s.start_time else None,
                    "end_time": str(s.end_time) if s.end_time else None,
                })

            if sc7_count > 0:
                summary[synthetic_code] = {
                    "rule_code": synthetic_code,
                    "rule_name": synthetic_name,
                    "constraint_type": synthetic_type,
                    "penalty_points": int(sc7_penalty_points),
                    "count": int(sc7_count),
                }

    # ------------------------------------------------------------------
    # Respected constraints (HC/SC)
    # "Respected" here means: HC*/SC* rule with zero detected violations in the
    # stored solver run history. Read-time rule toggles must not change old runs.
    # ------------------------------------------------------------------

    def _rule_sort_key(code: str) -> tuple[int, int, str]:
        c = (code or "").strip().upper()
        prefix_rank = 0 if c.startswith("HC") else 1
        num = 10**9
        try:
            if len(c) >= 3:
                num = int("".join(ch for ch in c[2:] if ch.isdigit()) or num)
        except Exception:
            num = 10**9
        return (prefix_rank, num, c)

    violated_codes: set[str] = set()
    for item in violation_list:
        try:
            code = str(item.get("rule_code") or "").strip().upper()
        except Exception:
            code = ""
        if code:
            violated_codes.add(code)

    thesis_rules_for_history: list = []
    try:
        all_rules = db.query(models.ViolationRule).all()
        for r in all_rules:
            try:
                rc = str(getattr(r, "rule_code", "") or "").strip().upper()
            except Exception:
                rc = ""
            if not rc:
                continue
            if not (rc.startswith("HC") or rc.startswith("SC")):
                continue
            thesis_rules_for_history.append(r)
    except Exception:
        thesis_rules_for_history = []

    # Include synthetic SC4 in the historical rule universe when present for this run.
    if sc4_active and "SC4" not in {str(getattr(r, "rule_code", "") or "").strip().upper() for r in thesis_rules_for_history}:
        class _Synthetic:
            rule_code = "SC4"
            rule_name = sc4_display_name or "SC4"
            constraint_type = sc4_display_type or "soft"
            penalty_points = int(sc4_display_penalty or 0)
            enabled = True

        thesis_rules_for_history.append(_Synthetic())

    respected_hc: list[dict] = []
    respected_sc: list[dict] = []
    seen_codes: set[str] = set()

    for r in thesis_rules_for_history:
        try:
            rc = str(getattr(r, "rule_code", "") or "").strip().upper()
        except Exception:
            continue
        if not rc or rc in seen_codes:
            continue
        seen_codes.add(rc)
        if rc in violated_codes:
            continue

        item = {
            "rule_code": rc,
            "rule_name": str(getattr(r, "rule_name", "") or "").strip() or rc,
            "constraint_type": str(getattr(r, "constraint_type", "") or "").strip().lower() or "soft",
            "penalty_points": int(getattr(r, "penalty_points", 0) or 0),
        }
        if rc.startswith("HC"):
            respected_hc.append(item)
        else:
            respected_sc.append(item)

    respected_hc.sort(key=lambda x: _rule_sort_key(str(x.get("rule_code") or "")))
    respected_sc.sort(key=lambda x: _rule_sort_key(str(x.get("rule_code") or "")))

    # ------------------------------------------------------------------
    # Per-course/per-schedule report (similar to violations view)
    # ------------------------------------------------------------------
    enabled_codes_hc = [str(getattr(r, "rule_code", "") or "").strip().upper() for r in thesis_rules_for_history if str(getattr(r, "rule_code", "") or "").strip().upper().startswith("HC")]
    enabled_codes_sc = [str(getattr(r, "rule_code", "") or "").strip().upper() for r in thesis_rules_for_history if str(getattr(r, "rule_code", "") or "").strip().upper().startswith("SC")]
    enabled_codes_hc = sorted({c for c in enabled_codes_hc if c}, key=_rule_sort_key)
    enabled_codes_sc = sorted({c for c in enabled_codes_sc if c}, key=_rule_sort_key)

    rule_meta: dict[str, dict] = {}
    for r in thesis_rules_for_history:
        try:
            rc = str(getattr(r, "rule_code", "") or "").strip().upper()
        except Exception:
            continue
        if not rc:
            continue
        if rc in rule_meta:
            continue
        rule_meta[rc] = {
            "rule_code": rc,
            "rule_name": str(getattr(r, "rule_name", "") or "").strip() or rc,
            "constraint_type": str(getattr(r, "constraint_type", "") or "").strip().lower() or "soft",
            "penalty_points": int(getattr(r, "penalty_points", 0) or 0),
        }

    max_penalty_points_per_schedule = sum_thesis_rule_penalty_points(rule_meta.values())

    overall_total_penalty_points = 0
    for v in violation_list:
        try:
            overall_total_penalty_points += int(v.get("penalty_points") or 0)
        except Exception:
            pass

    overall_max_penalty_points = int(len(schedules)) * int(max_penalty_points_per_schedule)

    per_schedule_violated: dict[int, list[dict]] = {}
    for item in violation_list:
        try:
            sid = int(item.get("schedule_id"))
        except Exception:
            continue
        per_schedule_violated.setdefault(sid, []).append(item)

    course_reports: list[dict] = []
    for s in schedules:
        sid = int(s.schedule_id)
        violated_items = per_schedule_violated.get(sid, [])
        violated_codes = []
        total_penalty_points = 0
        for v in violated_items:
            try:
                code = str(v.get("rule_code") or "").strip().upper()
            except Exception:
                code = ""
            if code:
                violated_codes.append(code)
            try:
                total_penalty_points += int(v.get("penalty_points") or 0)
            except Exception:
                pass

        violated_set = {c for c in violated_codes if c}
        violated_hc = sorted([c for c in violated_set if c.startswith("HC")], key=_rule_sort_key)
        violated_sc = sorted([c for c in violated_set if c.startswith("SC")], key=_rule_sort_key)
        respected_hc_codes = [c for c in enabled_codes_hc if c not in violated_set]
        respected_sc_codes = [c for c in enabled_codes_sc if c not in violated_set]

        hard_violations_for_schedule = sum(
            1
            for item in violated_items
            if str(item.get("constraint_type") or "").strip().lower() == "hard"
        )
        compliance_pct = compute_constraint_satisfaction_rate(
            evaluated_count=1,
            hard_violation_count=hard_violations_for_schedule,
            total_penalty_points=total_penalty_points,
            max_penalty_points=int(max_penalty_points_per_schedule),
        )

        off = getattr(s, "offering", None)
        course = getattr(off, "course", None) if off is not None else None
        course_code = (getattr(course, "course_code", None) or "Unknown") if course is not None else "Unknown"

        course_reports.append(
            {
                "schedule_id": sid,
                "course_code": course_code,
                "day_of_week": getattr(s, "day_of_week", None),
                "start_time": str(getattr(s, "start_time", None)) if getattr(s, "start_time", None) else None,
                "end_time": str(getattr(s, "end_time", None)) if getattr(s, "end_time", None) else None,
                "meeting_type": getattr(s, "meeting_type", None),
                "violated_hc": violated_hc,
                "violated_sc": violated_sc,
                "respected_hc": respected_hc_codes,
                "respected_sc": respected_sc_codes,
                "total_penalty_points": int(total_penalty_points),
                "max_penalty_points": int(max_penalty_points_per_schedule),
                "compliance_percentage": float(round(compliance_pct, 2)),
            }
        )

    course_reports.sort(key=lambda r: (
        str(r.get("course_code") or ""),
        str(r.get("day_of_week") or ""),
        str(r.get("start_time") or ""),
        str(r.get("meeting_type") or ""),
        int(r.get("schedule_id") or 0),
    ))

    return {
        "solver_run_id": solver_run_id,
        "total_violations": len(violation_list),
        "overall_total_penalty_points": int(overall_total_penalty_points),
        "overall_max_penalty_points": int(overall_max_penalty_points),
        "violations": violation_list,
        "summary": list(summary.values()),
        "respected_hc": respected_hc,
        "respected_sc": respected_sc,
        "course_reports": course_reports,
    }


@router.delete("/runs/{solver_run_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_solver_run(solver_run_id: int, db: Session = Depends(get_db)):
    """Delete a solver run and its generated schedules.

    Important: In the schema, generated_schedules.solver_run_id uses ON DELETE SET NULL,
    so deleting the run alone would leave schedules behind (they would still appear in
    the View Schedules page). We explicitly delete the generated schedules for the run.
    """
    run = db.query(models.SolverRun).filter(
        models.SolverRun.solver_run_id == solver_run_id
    ).first()
    
    if not run:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Solver run with id {solver_run_id} not found"
        )
    
    # Explicitly delete schedules for this run (and their violations), then delete the run.
    schedule_ids = [
        sid
        for (sid,) in db.query(models.GeneratedSchedule.schedule_id)
        .filter(models.GeneratedSchedule.solver_run_id == solver_run_id)
        .all()
    ]

    if schedule_ids:
        db.query(models.ScheduleViolation).filter(
            models.ScheduleViolation.schedule_id.in_(schedule_ids)
        ).delete(synchronize_session=False)

    db.query(models.GeneratedSchedule).filter(
        models.GeneratedSchedule.solver_run_id == solver_run_id
    ).delete(synchronize_session=False)

    # Also remove any unmatched entries tied to this run (defensive; should CASCADE).
    db.query(models.UnmatchedSolverEntry).filter(
        models.UnmatchedSolverEntry.solver_run_id == solver_run_id
    ).delete(synchronize_session=False)

    db.delete(run)
    db.commit()
    
    return None

# ============================================================================
# HELPER FUNCTIONS (To be implemented)
# ============================================================================

def generate_solver_input(db: Session, academic_year: int, semester: int) -> str:
    """
    Generate solver input format (ASP/ILP) from database.
    
    Should extract:
    - Courses, professors, rooms, timeslots
    - Professor availability constraints
    - Course timeslot requirements
    - Room constraints
    - Curriculum rules
    - Violation rules
    """
    # TODO: Implement solver input generation
    return ""

def execute_solver(input_data: str) -> dict:
    """
    Execute solver with generated input and parse results.
    
    Returns dict with:
    - status: success/failure
    - schedules: list of scheduled entries
    - violations: list of violations
    - runtime: solver execution time
    """
    # TODO: Implement solver execution
    return {
        "status": "success",
        "schedules": [],
        "violations": [],
        "runtime": 0
    }

def parse_solver_output(output: str) -> dict:
    """Parse solver output into structured format"""
    # TODO: Implement output parsing
    return {}

def store_solver_results(db: Session, solver_run_id: int, schedules: List[dict], 
                        violations: List[dict]):
    """Store solver results in database"""
    # TODO: Implement result storage
    pass
