"""LP (PuLP) scheduling solver implementation.

This module is intentionally solver-only: it accepts a SQLAlchemy Session and a SolverRun
record and writes results back to the DB. It imports shared helper utilities from
`app.solvers.shared` to avoid importing FastAPI router code (and thus avoid circular imports).
"""

from __future__ import annotations

from datetime import time as dt_time
from datetime import datetime

from sqlalchemy.orm import Session, joinedload

from app import models
from app.validators import ScheduleValidator

from .shared import (
    _build_adjacent_timeslot_pairs,
    _build_consecutive_triplets,
    _build_overlapping_timeslot_pairs,
    build_professor_override_map,
    _fmt_meeting_name,
    _query_offerings_for_term,
    _summarize_hard_violations_for_run,
    is_selected,
    get_offering_snapshot,
    lab_day_patterns_for_count,
    lecture_day_patterns_for_count,
    split_lecture_hours_to_slot_durations,
)


def run_lp_solver_from_db(
    db: Session,
    *,
    academic_year: int,
    semester: int,
    solver_run: models.SolverRun,
    time_limit_seconds: int = 1200,
    relax_hard_constraints: bool = False,
    lp_random_seed: int | None = None,
    lp_tiebreak_eps: float | None = None,
    enforce_lecture_pair_same_room_time: bool | None = None,
    enforce_lecture_day_patterns: bool | None = None,
    enforce_6unit_lect_lab_pairing: bool | None = None,
    enforce_lab_pair_by_count: bool | None = None,
    _attempt_history: list[str] | None = None,
) -> models.SolverRun:
    """Public entry-point for the LP solver.

    For unlocked offerings with professor_id=NULL the core solver picks an
    eligible professor *in memory only* — no database rows are mutated.
    """
    return _run_lp_solver_core(
        db,
        academic_year=academic_year,
        semester=semester,
        solver_run=solver_run,
        time_limit_seconds=time_limit_seconds,
        relax_hard_constraints=relax_hard_constraints,
        lp_random_seed=lp_random_seed,
        lp_tiebreak_eps=lp_tiebreak_eps,
        enforce_lecture_pair_same_room_time=enforce_lecture_pair_same_room_time,
        enforce_lecture_day_patterns=enforce_lecture_day_patterns,
        enforce_6unit_lect_lab_pairing=enforce_6unit_lect_lab_pairing,
        enforce_lab_pair_by_count=enforce_lab_pair_by_count,
        _attempt_history=_attempt_history,
    )


def _run_lp_solver_core(
    db: Session,
    *,
    academic_year: int,
    semester: int,
    solver_run: models.SolverRun,
    time_limit_seconds: int = 1200,
    relax_hard_constraints: bool = False,
    lp_random_seed: int | None = None,
    lp_tiebreak_eps: float | None = None,
    enforce_lecture_pair_same_room_time: bool | None = None,
    enforce_lecture_day_patterns: bool | None = None,
    enforce_6unit_lect_lab_pairing: bool | None = None,
    enforce_lab_pair_by_count: bool | None = None,
    _attempt_history: list[str] | None = None,
) -> models.SolverRun:
    import sys
    import time as _time
    import os
    import pulp as lp

    # Optional run-to-run diversity: add a tiny seeded tie-break objective term.
    # Priority:
    # 1) API overrides: lp_random_seed / lp_tiebreak_eps
    # 2) Env vars: LP_RANDOM_SEED (supports 'time'/'auto' or int), LP_TIEBREAK_EPS (float)
    seed_val: int | None = None
    eps_val: float | None = None
    try:
        if lp_random_seed is not None:
            seed_val = int(lp_random_seed)
        else:
            raw_seed = (os.getenv("LP_RANDOM_SEED", "") or "").strip().lower()
            if raw_seed in {"", "0", "false", "none"}:
                seed_val = None
            elif raw_seed in {"time", "auto"}:
                seed_val = int(_time.time())
            else:
                seed_val = int(raw_seed)
    except Exception:
        seed_val = None

    try:
        if lp_tiebreak_eps is not None:
            eps_val = float(lp_tiebreak_eps)
        else:
            raw_eps = (os.getenv("LP_TIEBREAK_EPS", "") or "").strip()
            eps_val = float(raw_eps) if raw_eps else None
    except Exception:
        eps_val = None

    if seed_val is not None and eps_val is None:
        eps_val = 0.000001

    enable_tiebreak = bool(seed_val is not None and eps_val is not None and float(eps_val) > 0.0)

    strict_mw_tth_pairing = (os.getenv("LP_STRICT_MW_TTH_PAIRING", "0") or "").strip().lower() in {"1", "true", "yes"}

    # Extra coupling constraint for 2-meeting lectures:
    # enforce same room + same time block across the paired lecture meetings.
    # This is NOT part of the paper's hard constraints; it improves schedule consistency but
    # can make some real datasets infeasible. We allow disabling via env var or auto-retry.
    if enforce_lecture_pair_same_room_time is None:
        enforce_lecture_pair_same_room_time = (os.getenv("LP_LECTURE_PAIR_SAME_ROOM_TIME", "1") or "1").strip().lower() not in {
            "0",
            "false",
            "no",
        }

    # Lecture day-pattern constraints (MW/TTh/FriSat style patterns).
    # These are schedule-shaping guidelines rather than thesis hard constraints; some datasets
    # become infeasible under strict patterns, so allow disabling via env var or auto-retry.
    if enforce_lecture_day_patterns is None:
        enforce_lecture_day_patterns = (os.getenv("LP_ENFORCE_LECTURE_DAY_PATTERNS", "1") or "1").strip().lower() not in {
            "0",
            "false",
            "no",
        }

    # 6-unit course policy: enforce pairing between the 3h lecture block and 3h lab block.
    # This is a domain policy (not a paper hard constraint) and can make some datasets infeasible.
    if enforce_6unit_lect_lab_pairing is None:
        enforce_6unit_lect_lab_pairing = (os.getenv("LP_ENFORCE_6UNIT_LECT_LAB_PAIRING", "1") or "1").strip().lower() not in {
            "0",
            "false",
            "no",
        }

    # Lab multi-meeting pairing policy:
    # for offerings with 2+ equal-duration lab meetings, enforce day pattern + same time block.
    if enforce_lab_pair_by_count is None:
        enforce_lab_pair_by_count = (os.getenv("LP_ENFORCE_LAB_PAIR_BY_COUNT", "1") or "1").strip().lower() not in {
            "0",
            "false",
            "no",
        }

    allow_disable_lecture_pair_same_room_time_on_infeasible = (
        os.getenv("LP_ALLOW_DISABLE_LECTURE_PAIR_SAME_ROOM_TIME_ON_INFEASIBLE", "0") or "0"
    ).strip().lower() in {"1", "true", "yes"}
    allow_disable_lecture_day_patterns_on_infeasible = (
        os.getenv("LP_ALLOW_DISABLE_LECTURE_DAY_PATTERNS_ON_INFEASIBLE", "0") or "0"
    ).strip().lower() in {"1", "true", "yes"}
    allow_disable_6unit_lect_lab_pairing_on_infeasible = (
        os.getenv("LP_ALLOW_DISABLE_6UNIT_LECT_LAB_PAIRING_ON_INFEASIBLE", "0") or "0"
    ).strip().lower() in {"1", "true", "yes"}
    allow_disable_lab_pair_by_count_on_infeasible = (
        os.getenv("LP_ALLOW_DISABLE_LAB_PAIR_BY_COUNT_ON_INFEASIBLE", "0") or "0"
    ).strip().lower() in {"1", "true", "yes"}

    # HC17 (standard lecture day pairing) can be too restrictive for some departments
    # that often need non-standard day layouts (e.g., Architecture/Civil studio patterns).
    # Keep HC17 as default behavior, but allow department-level exemptions.
    hc17_exempt_depts: set[str] = set()
    try:
        raw_hc17_exempt = (os.getenv("LP_HC17_EXEMPT_DEPARTMENTS", "ARCH,CE") or "").strip()
        if raw_hc17_exempt:
            hc17_exempt_depts = {d.strip().upper() for d in raw_hc17_exempt.split(",") if d.strip()}
    except Exception:
        hc17_exempt_depts = set()
    hc17_soft_for_exempt = (os.getenv("LP_HC17_SOFT_FOR_EXEMPT", "1") or "1").strip().lower() in {"1", "true", "yes"}
    try:
        hc17_exempt_bad_day_penalty = int((os.getenv("LP_HC17_EXEMPT_BAD_DAY_PENALTY", "60") or "60").strip())
        hc17_exempt_bad_day_penalty = max(0, int(hc17_exempt_bad_day_penalty))
    except Exception:
        hc17_exempt_bad_day_penalty = 60
    try:
        hc17_exempt_extra_day_penalty = int((os.getenv("LP_HC17_EXEMPT_EXTRA_DAY_PENALTY", "80") or "80").strip())
        hc17_exempt_extra_day_penalty = max(0, int(hc17_exempt_extra_day_penalty))
    except Exception:
        hc17_exempt_extra_day_penalty = 80

    # 3-hour lecture policy:
    # - split (default): prefer 2×1.5h meetings (classic meeting pattern)
    # - block: prefer a single 3.0h meeting when the grid supports it
    # - auto: prefer split if possible, else block
    lp_3h_policy = (os.getenv("LP_3H_POLICY", "split") or "split").strip().lower()
    if lp_3h_policy not in {"split", "block", "auto"}:
        lp_3h_policy = "split"

    start = _time.time()
    # We keep a strict deadline for model building + solve (user-specified), but allow
    # additional wall-clock cushion for post-solve DB persistence/validation.
    deadline_solve = start + float(time_limit_seconds)

    # Match the router's worker hard-timeout cushion defaults so the solver can
    # actually use that reserved time for persisting schedules.
    try:
        raw = (os.getenv("LP_WORKER_HARD_TIMEOUT_CUSHION_SECONDS", "") or "").strip()
        post_solve_cushion = float(raw) if raw else None
    except Exception:
        post_solve_cushion = None
    if post_solve_cushion is None:
        # Keep in sync with scheduler.py: max(30, min(120, limit*0.20))
        post_solve_cushion = max(30.0, min(120.0, float(time_limit_seconds) * 0.20))

    deadline_post = deadline_solve + float(post_solve_cushion)
    last_heartbeat = 0.0

    # Optional relaxation mode: keep constraints, but allow violations via slack vars
    # with a very large penalty so the solver only violates them if necessary.
    # This is useful when the strict model is infeasible but you still want a usable schedule.
    auto_relax_on_infeasible = os.getenv("LP_AUTO_RELAX_ON_INFEASIBLE", "1").strip().lower() not in {"0", "false", "no"}
    relax_hard_constraints = bool(relax_hard_constraints or (os.getenv("LP_RELAX_HARD_CONSTRAINTS", "0").strip().lower() in {"1", "true", "yes"}))
    RELAX_PENALTY = int(os.getenv("LP_RELAX_PENALTY", "100000") or 100000)
    relax_terms: list = []

    # Additional objective terms for soft preferences not modeled as per-assignment penalties.
    lecture_pattern_terms: list = []
    hc17_soft_terms: list = []
    lecture_start_compact_terms: list = []
    lab_compact_day_terms: list = []
    lab_layout_terms: list = []

    try:
        pairing_standalone_penalty = int((os.getenv("LP_PAIRING_STANDALONE_PENALTY", "12") or "12").strip())
        pairing_standalone_penalty = max(0, int(pairing_standalone_penalty))
    except Exception:
        pairing_standalone_penalty = 12
    try:
        lecture_distinct_start_penalty = int((os.getenv("LP_LECTURE_DISTINCT_START_PENALTY", "8") or "8").strip())
        lecture_distinct_start_penalty = max(0, int(lecture_distinct_start_penalty))
    except Exception:
        lecture_distinct_start_penalty = 8
    try:
        lab_compact_days_penalty = int((os.getenv("LP_LAB_COMPACT_DAYS_PENALTY", "3") or "3").strip())
        lab_compact_days_penalty = max(0, int(lab_compact_days_penalty))
    except Exception:
        lab_compact_days_penalty = 3
    try:
        lab_9h_one_day_penalty = int((os.getenv("LP_LAB_9H_ONE_DAY_PENALTY", "0") or "0").strip())
        lab_9h_one_day_penalty = max(0, int(lab_9h_one_day_penalty))
    except Exception:
        lab_9h_one_day_penalty = 0
    try:
        lab_9h_mwf_reward = int((os.getenv("LP_LAB_9H_MWF_REWARD", "16") or "16").strip())
        lab_9h_mwf_reward = max(0, int(lab_9h_mwf_reward))
    except Exception:
        lab_9h_mwf_reward = 16
    try:
        lab_9h_tthsat_reward = int((os.getenv("LP_LAB_9H_TTHSAT_REWARD", "10") or "10").strip())
        lab_9h_tthsat_reward = max(0, int(lab_9h_tthsat_reward))
    except Exception:
        lab_9h_tthsat_reward = 10
    try:
        lab_12h_weekpair_reward = int((os.getenv("LP_LAB_12H_WEEKPAIR_REWARD", "16") or "16").strip())
        lab_12h_weekpair_reward = max(0, int(lab_12h_weekpair_reward))
    except Exception:
        lab_12h_weekpair_reward = 16
    try:
        lab_12h_frisat_reward = int((os.getenv("LP_LAB_12H_FRISAT_REWARD", "8") or "8").strip())
        lab_12h_frisat_reward = max(0, int(lab_12h_frisat_reward))
    except Exception:
        lab_12h_frisat_reward = 8

    if _attempt_history is None:
        _attempt_history = []

    def _attempt_label() -> str:
        try:
            return (
                f"relax={int(bool(relax_hard_constraints))}, auto_relax={int(bool(auto_relax_on_infeasible))}, "
                f"pair={int(bool(enforce_lecture_pair_same_room_time))}, daypat={int(bool(enforce_lecture_day_patterns))}, "
                f"pair6={int(bool(enforce_6unit_lect_lab_pairing))}, pairlab={int(bool(enforce_lab_pair_by_count))}, 3h={str(lp_3h_policy)}, "
                f"hc17_exempt={','.join(sorted(hc17_exempt_depts)) if hc17_exempt_depts else 'none'}, "
                f"hc17_soft={int(bool(hc17_soft_for_exempt))}, hc17_pbad={int(hc17_exempt_bad_day_penalty)}, hc17_pday={int(hc17_exempt_extra_day_penalty)}, "
                f"seed={seed_val if seed_val is not None else 'none'}, eps={eps_val if eps_val is not None else 'none'}"
            )
        except Exception:
            return "(attempt config unavailable)"

    try:
        cur = _attempt_label()
        if not _attempt_history or _attempt_history[-1] != cur:
            _attempt_history.append(cur)
    except Exception:
        pass

    # Stage tracing (to stderr so lp_worker can capture it)
    _stage_times: dict[str, float] = {}
    _prev_stage_end = start

    def _mark_stage(stage: str) -> None:
        nonlocal _prev_stage_end
        now = _time.time()
        _stage_times[stage] = now - _prev_stage_end
        _prev_stage_end = now
        print(f"[LP stage] {stage}: {_stage_times[stage]:.2f}s (elapsed {now - start:.2f}s)", file=sys.stderr)

    _post_solve_stages = {"post_solve", "persist_schedules", "validate_schedules"}

    def _tick(stage: str, *, heartbeat_every_seconds: float = 30.0) -> bool:
        """Return True if caller should stop (cancelled or timed out)."""
        nonlocal last_heartbeat

        # Allow user cancellation.
        try:
            db.refresh(solver_run)
        except Exception:
            pass
        if str(getattr(solver_run, "status", "")) != "running":
            return True

        now = _time.time()
        deadline = deadline_post if str(stage) in _post_solve_stages else deadline_solve
        if now > deadline:
            solver_run.status = "failed"
            solver_run.error_message = f"Time limit exceeded during LP stage: {stage}."
            try:
                db.commit()
                db.refresh(solver_run)
            except Exception:
                pass
            return True

        # Heartbeat to show the run is alive (also helps cancellation propagate).
        if (now - last_heartbeat) >= float(heartbeat_every_seconds):
            last_heartbeat = now
            try:
                solver_run.updated_at = datetime.utcnow()
                db.commit()
            except Exception:
                # Heartbeat failures shouldn't kill the run.
                try:
                    db.rollback()
                except Exception:
                    pass
        return False

    if _tick("init"):
        return solver_run
    _mark_stage("init")

    department_id = getattr(solver_run, "department_id", None)
    department_ids = getattr(solver_run, "department_ids", None)
    offerings = _query_offerings_for_term(
        db,
        academic_year=academic_year,
        semester=semester,
        department_id=department_id,
        department_ids=department_ids,
    )
    # Defensive: defaults for missing expected student counts?
    # HC11 is omitted from active enforcement; oversize offerings are scheduled as provided.
    if not offerings:

        solver_run.status = "failed"
        solver_run.error_message = (
            f"No course offerings found for department {department_id} in this academic year/semester"
            if department_id
            else f"No course offerings found for departments {', '.join(department_ids)} in this academic year/semester"
            if department_ids
            else "No course offerings found for this academic year/semester"
        )
        db.commit()
        db.refresh(solver_run)
        return solver_run

    if _tick("loaded_offerings"):
        return solver_run
    _mark_stage("loaded_offerings")

    # HC14 (schema-backed): offerings may be unlocked from a fixed professor.
    # The current LP model assumes professor is fixed per offering, so we do a minimal
    # deterministic assignment for unlocked offerings with professor_id=NULL.
    any_missing_professor = any(o.professor_id is None for o in offerings)
    # In-memory professor overrides — maps offering_id -> (professor_id, professor_name).
    # These are used for offerings with professor_id=NULL; the DB is NEVER mutated.
    _prof_overrides: dict[int, int] = {}
    _prof_names: dict[int, str] = {}  # professor_id -> display name

    if any_missing_professor:
        all_professors = db.query(models.Professor).all()
        if not all_professors:
            solver_run.status = "failed"
            solver_run.error_message = "No professors found to assign to unlocked offerings."
            db.commit()
            db.refresh(solver_run)
            return solver_run

        for off in offerings:
            if off.professor_id is not None:
                continue
            if bool(getattr(off, "is_professor_locked", True)):
                solver_run.status = "failed"
                solver_run.error_message = (
                    f"{_fmt_meeting_name(off, 'lecture')}: offering is locked to a professor but professor is not assigned."
                )
                db.commit()
                db.refresh(solver_run)
                return solver_run

        _prof_overrides, _prof_names = build_professor_override_map(offerings, all_professors, db)

        for off in offerings:
            if off.professor_id is not None or bool(getattr(off, "is_professor_locked", True)):
                continue
            if int(off.offering_id) not in _prof_overrides:
                solver_run.status = "failed"
                solver_run.error_message = (
                    f"{_fmt_meeting_name(off, 'lecture')}: no eligible professors found (eligible_professor_ids is empty or invalid)."
                )
                db.commit()
                db.refresh(solver_run)
                return solver_run

    if _tick("assigned_missing_professors"):
        return solver_run
    _mark_stage("assigned_missing_professors")

    # Eager-load custodian to avoid N+1 queries during candidate generation (SC3).
    rooms = db.query(models.Room).options(joinedload(models.Room.custodian)).all()
    timeslots = db.query(models.Timeslot).filter(models.Timeslot.is_blocked == False).all()  # noqa: E712
    if not rooms or not timeslots:
        solver_run.status = "failed"
        solver_run.error_message = "Missing rooms or available timeslots to schedule."
        db.commit()
        db.refresh(solver_run)
        return solver_run

    if _tick("loaded_rooms_timeslots"):
        return solver_run
    _mark_stage("loaded_rooms_timeslots")

    overlap_pairs = _build_overlapping_timeslot_pairs(timeslots)

    # Day-pairing patterns: prefer MW / TTh / FriSat when possible.
    # Standalone meetings are still allowed on any day.
    timeslot_by_id: dict[int, models.Timeslot] = {int(t.timeslot_id): t for t in timeslots}
    timeslot_key_to_id: dict[tuple[str, dt_time, dt_time], int] = {
        (str(t.day_of_week), t.start_time, t.end_time): int(t.timeslot_id) for t in timeslots
    }
    pair_start_to_other_day: dict[str, str] = {
        "Monday": "Wednesday",
        "Tuesday": "Thursday",
        "Friday": "Saturday",
    }
    pair_pattern_by_start_day: dict[str, str] = {
        "Monday": "MW",
        "Tuesday": "TTh",
        "Friday": "FriSat",
    }

    # Preload restrictions/preferences
    course_ids = {o.course_id for o in offerings}
    professor_ids = {o.professor_id for o in offerings if o.professor_id is not None} | set(_prof_overrides.values())

    course_timeslots = db.query(models.CourseTimeslot).filter(models.CourseTimeslot.course_id.in_(course_ids)).all()
    course_ts_map: dict[tuple[int, str], list[models.CourseTimeslot]] = {}
    for row in course_timeslots:
        course_ts_map.setdefault((row.course_id, str(row.meeting_type)), []).append(row)

    # Preload course-room assignments (for restricting which rooms a course can use)
    course_room_rows = db.query(models.CourseRoom).filter(models.CourseRoom.course_id.in_(course_ids)).all()
    course_room_map: dict[tuple[int, str], set[int]] = {}  # (course_id, meeting_type) -> set of allowed room_ids
    course_room_preferred: dict[tuple[int, str], set[int]] = {}  # preferred rooms
    for cr in course_room_rows:
        key = (cr.course_id, str(cr.meeting_type))
        course_room_map.setdefault(key, set()).add(cr.room_id)
        if cr.is_preferred:
            course_room_preferred.setdefault(key, set()).add(cr.room_id)
        # Also add to 'any' type rooms
        key_any = (cr.course_id, "any")
        course_room_map.setdefault(key_any, set()).add(cr.room_id)
        if cr.is_preferred:
            course_room_preferred.setdefault(key_any, set()).add(cr.room_id)

    # Exception list: allow selected lab courses to use non-lab rooms for lab
    # and linked lecture meetings when lab-only room filtering is too strict.
    raw_nonlab_courses = (os.getenv("ASP_ALLOW_LAB_IN_LECTURE_ROOM_COURSES", "QCPP620,QECC040,CENG324") or "").strip()
    allow_nonlab_course_codes: set[str] = set()
    for token in raw_nonlab_courses.split(","):
        code = str(token or "").strip().upper()
        if code:
            allow_nonlab_course_codes.add(code)

    def _allow_nonlab_for_course(offering: models.CourseOffering | None) -> bool:
        if offering is None or offering.course is None or not allow_nonlab_course_codes:
            return False
        code = str(getattr(offering.course, "course_code", "") or "").strip().upper()
        return bool(code and code in allow_nonlab_course_codes)

    prof_ts = db.query(models.ProfessorTimeslot).filter(models.ProfessorTimeslot.professor_id.in_(professor_ids)).all()
    forbidden_set: set[tuple[int, int]] = set()
    for pt in prof_ts:
        if pt.constraint_type != "forbidden":
            continue
        try:
            forbidden_set.add((int(pt.professor_id), int(pt.timeslot_id)))
        except Exception:
            continue
    fixed_map: dict[int, set[int]] = {}
    preferred_map: dict[int, set[int]] = {}
    for pt in prof_ts:
        if pt.constraint_type == "preferred":
            preferred_map.setdefault(pt.professor_id, set()).add(pt.timeslot_id)
        elif pt.constraint_type == "fixed":
            fixed_map.setdefault(pt.professor_id, set()).add(pt.timeslot_id)

    # Note: room primary-owner preference is intentionally not modeled here because the thesis soft constraints
    # list only SC1–SC3.

    # SC3 (Custodian Availability): penalize assignments outside custodian hours.
    # Keep this SOFT (matches validator behavior) but allow tuning via ViolationRule penalty_points.
    sc3_enabled = True
    sc3_is_hard = False  # kept for backward-compat; SC3 should remain soft in LP
    sc3_penalty_points = 5  # hardcoded low weight to match ASP solver

    apply_sc3 = bool(sc3_enabled and int(sc3_penalty_points) > 0)
    # Optimize SC3 by default so custodian-availability violations are actively minimized.
    # Set LP_OPTIMIZE_SC3=0 to disable optimization while keeping validator reporting.
    optimize_sc3 = False
    try:
        optimize_sc3 = apply_sc3 and ((os.getenv("LP_OPTIMIZE_SC3", "1") or "1").strip().lower() in {"1", "true", "yes"})
    except Exception:
        optimize_sc3 = bool(apply_sc3)

    # SC1 (Professor Preference): penalize assignments outside professor's preferred timeslots.
    sc1_enabled = True
    sc1_penalty_points = 10
    try:
        sc1_rule = db.query(models.ViolationRule).filter(models.ViolationRule.rule_code == "SC1").first()
    except Exception:
        sc1_rule = None
    if sc1_rule is not None:
        try:
            if hasattr(sc1_rule, "enabled") and bool(getattr(sc1_rule, "enabled")) is False:
                sc1_enabled = False
            try:
                sc1_pen = int(getattr(sc1_rule, "penalty_points", None) or 0)
            except Exception:
                sc1_pen = 0
            if sc1_pen > 0:
                sc1_penalty_points = sc1_pen
        except Exception:
            pass
    apply_sc1 = bool(sc1_enabled and int(sc1_penalty_points) > 0)

    # Additional SC1 count-minimization weight multiplier.
    # SC1 is case-heavy on some datasets; this adds explicit pressure to reduce
    # professor non-preferred assignment cases.
    try:
        SC1_COUNT_BASE_POINTS = int(os.getenv("LP_SC1_COUNT_BASE_POINTS", "8") or 8)
    except Exception:
        SC1_COUNT_BASE_POINTS = 8
    if SC1_COUNT_BASE_POINTS < 0:
        SC1_COUNT_BASE_POINTS = 0

    # SC2 (Room-Capacity Overflow / Non-Preferred Room): optimization weight
    # kept at 5 (low priority in the objective); stored penalty uses DB value.
    sc2_penalty_points = 5

    # SC6 (Teaching Days Gap): prefer <=4 distinct teaching days per professor and
    # prefer teaching days to be consecutive (clustered into a continuous block).
    # This is SOFT in the validator, so keep it SOFT here as well.
    sc6_enabled = True
    sc6_penalty_points = 10
    try:
        sc6_rule = db.query(models.ViolationRule).filter(models.ViolationRule.rule_code == "SC6").first()
    except Exception:
        sc6_rule = None

    if sc6_rule is not None:
        try:
            if hasattr(sc6_rule, "enabled") and bool(getattr(sc6_rule, "enabled")) is False:
                sc6_enabled = False
            try:
                sc6_pen = int(getattr(sc6_rule, "penalty_points", None) or 0)
            except Exception:
                sc6_pen = 0
            if sc6_pen > 0:
                sc6_penalty_points = sc6_pen
        except Exception:
            pass

    apply_sc6 = bool(sc6_enabled and int(sc6_penalty_points) > 0)

    # Optional department-focused boost for time-gap minimization (SC5/SC6).
    # Use this to strongly discourage gap-heavy schedules for selected departments
    # (e.g., Architecture) without making those rules hard.
    sc_gap_boost_departments: set[str] = set()
    try:
        raw_gap_boost_depts = (os.getenv("LP_SC_GAP_BOOST_DEPARTMENTS", "ARCH") or "").strip()
        if raw_gap_boost_depts:
            sc_gap_boost_departments = {d.strip().upper() for d in raw_gap_boost_depts.split(",") if d.strip()}
    except Exception:
        sc_gap_boost_departments = set()
    try:
        sc_gap_boost_multiplier = int((os.getenv("LP_SC_GAP_BOOST_MULTIPLIER", "2") or "2").strip())
        sc_gap_boost_multiplier = max(1, int(sc_gap_boost_multiplier))
    except Exception:
        sc_gap_boost_multiplier = 2

    # Soft preference: minimize Saturday classes when feasible.
    # Default semantics align with validator/ASP SC7: any Saturday class counts
    # unless the professor explicitly prefers Saturday. Set
    # LP_SC7_ONLY_AFTER_CUTOFF=1 to use legacy cutoff-only behavior.
    # This is intentionally soft to avoid infeasibility.
    try:
        saturday_class_penalty = int((os.getenv("LP_SATURDAY_CLASS_PENALTY", "5") or "5").strip())
        saturday_class_penalty = max(0, int(saturday_class_penalty))
    except Exception:
        saturday_class_penalty = 5
    try:
        raw_sat_cutoff = (os.getenv("LP_SATURDAY_MORNING_CUTOFF", "12:00") or "12:00").strip()
        hh, mm = raw_sat_cutoff.split(":", 1)
        saturday_morning_cutoff_minutes = max(0, (int(hh) * 60) + int(mm))
    except Exception:
        saturday_morning_cutoff_minutes = 12 * 60

    # SC7 (Saturday avoidance): keep LP behavior aligned with ViolationRule config
    # when available (enabled + penalty_points), while preserving env fallback.
    sc7_enabled = True
    sc7_penalty_points = int(saturday_class_penalty)
    try:
        sc7_rule = db.query(models.ViolationRule).filter(models.ViolationRule.rule_code.in_(["SC7", "S7"])).first()
    except Exception:
        sc7_rule = None
    if sc7_rule is not None:
        try:
            sc7_enabled = bool(getattr(sc7_rule, "enabled", True))
        except Exception:
            sc7_enabled = True
        try:
            sc7_penalty_points = int(getattr(sc7_rule, "penalty_points", sc7_penalty_points) or 0)
        except Exception:
            sc7_penalty_points = int(saturday_class_penalty)
    saturday_class_penalty = max(0, int(sc7_penalty_points)) if bool(sc7_enabled) else 0

    sc7_only_after_cutoff = (os.getenv("LP_SC7_ONLY_AFTER_CUTOFF", "0") or "0").strip().lower() in {"1", "true", "yes"}
    sc7_respect_sat_prof_pref = (os.getenv("LP_SC7_RESPECT_SATURDAY_PROF_PREFERENCE", "1") or "1").strip().lower() in {"1", "true", "yes"}
    try:
        sc7_count_base_points = int((os.getenv("LP_SC7_COUNT_BASE_POINTS", "12") or "12").strip())
        sc7_count_base_points = max(1, int(sc7_count_base_points))
    except Exception:
        sc7_count_base_points = 12

    # ASP-aligned schedule aesthetics: discourage night classes globally when the
    # assigned timeslot is outside professor preference.
    try:
        night_class_penalty = int((os.getenv("LP_NIGHT_CLASS_PENALTY", os.getenv("ASP_NIGHT_CLASS_PENALTY", "4")) or "4").strip())
        night_class_penalty = max(0, int(night_class_penalty))
    except Exception:
        night_class_penalty = 4
    try:
        raw_night_cutoff = (os.getenv("LP_NIGHT_CLASS_CUTOFF", os.getenv("LP_FIRST_YEAR_LATE_CUTOFF", "18:00")) or "18:00").strip()
        hh, mm = raw_night_cutoff.split(":", 1)
        night_cutoff_minutes = max(0, (int(hh) * 60) + int(mm))
    except Exception:
        night_cutoff_minutes = 18 * 60

    # Keep in sync with validator semantics: prefer <= 4 distinct teaching days.
    try:
        SC6_MAX_DAYS = int(os.getenv("LP_SC6_MAX_DAYS", "4") or 4)
    except Exception:
        SC6_MAX_DAYS = 4
    if SC6_MAX_DAYS < 0:
        SC6_MAX_DAYS = 0

    # SC5 (Professor time gap): prefer breaks (class–free–class) but avoid long idle gaps.
    # Validator semantics: emit a violation for a consecutive triplet (t1,t2,t3) when
    # professor occupies t1 and t3, does NOT occupy t2, and duration(t2) > SC5_MAX_GAP_MINUTES.
    sc5_enabled = True
    sc5_penalty_points = 10
    try:
        sc5_rule = db.query(models.ViolationRule).filter(models.ViolationRule.rule_code == "SC5").first()
    except Exception:
        sc5_rule = None

    if sc5_rule is not None:
        try:
            if hasattr(sc5_rule, "enabled") and bool(getattr(sc5_rule, "enabled")) is False:
                sc5_enabled = False
            try:
                sc5_pen = int(getattr(sc5_rule, "penalty_points", None) or 0)
            except Exception:
                sc5_pen = 0
            if sc5_pen > 0:
                sc5_penalty_points = sc5_pen
        except Exception:
            pass

    apply_sc5 = bool(sc5_enabled and int(sc5_penalty_points) > 0)

    # Prefer to use the validator's env var name, but allow an LP-specific override.
    try:
        SC5_MAX_GAP_MINUTES = int((os.getenv("LP_SC5_MAX_GAP_MINUTES", os.getenv("SC5_MAX_GAP_MINUTES", "90")) or "90").strip())
        SC5_MAX_GAP_MINUTES = max(0, int(SC5_MAX_GAP_MINUTES))
    except Exception:
        SC5_MAX_GAP_MINUTES = 90

    # Objective shaping: add a fixed base cost per SC5 violation to reduce violation count,
    # plus a per-minute excess cost for larger-than-allowed gaps.
    try:
        SC5_BASE_MINUTES = int(os.getenv("LP_SC5_BASE_MINUTES", "60") or 60)
    except Exception:
        SC5_BASE_MINUTES = 60
    if SC5_BASE_MINUTES < 0:
        SC5_BASE_MINUTES = 0

    try:
        SC5_COUNT_BASE_MINUTES = int(os.getenv("LP_SC5_COUNT_BASE_MINUTES", "60") or 60)
    except Exception:
        SC5_COUNT_BASE_MINUTES = 60
    if SC5_COUNT_BASE_MINUTES < 0:
        SC5_COUNT_BASE_MINUTES = 0

    # Additional SC6 count-minimization weight multiplier.
    # SC6 violations are count-based (extra days + internal day-gaps), so this directly
    # increases pressure to reduce violation *cases*.
    try:
        SC6_COUNT_BASE_POINTS = int(os.getenv("LP_SC6_COUNT_BASE_POINTS", "5") or 5)
    except Exception:
        SC6_COUNT_BASE_POINTS = 5
    if SC6_COUNT_BASE_POINTS < 0:
        SC6_COUNT_BASE_POINTS = 0

    # Add a fixed base penalty for ANY SC3 violation to reduce violation *count*.
    # This is expressed in "base minutes" and then multiplied by SC3 penalty points.
    # Default 60 means any violation costs at least 60 * penalty_points.
    try:
        SC3_BASE_MINUTES = int(os.getenv("LP_SC3_BASE_MINUTES", "60") or 60)
    except Exception:
        SC3_BASE_MINUTES = 60
    if SC3_BASE_MINUTES < 0:
        SC3_BASE_MINUTES = 0

    # Additional SC3 count-minimization term: apply a fixed penalty (in minutes)
    # ONCE per violating meeting assignment (x/y/z variable), not per violating timeslot.
    # This helps reduce the *number* of SC3 violations while keeping SC3 soft.
    # Multiplied by SC3 penalty_points so ViolationRule weighting is preserved.
    try:
        SC3_COUNT_BASE_MINUTES = int(os.getenv("LP_SC3_COUNT_BASE_MINUTES", "90") or 90)
    except Exception:
        SC3_COUNT_BASE_MINUTES = 90
    if SC3_COUNT_BASE_MINUTES < 0:
        SC3_COUNT_BASE_MINUTES = 0

    def _tmin(t: dt_time) -> int:
        return int(t.hour) * 60 + int(t.minute)

    def _sc3_minutes_outside(ts: models.Timeslot, room: models.Room) -> int:
        if not apply_sc3:
            return 0
        if not getattr(room, "custodian_id", None):
            return 0
        cust = getattr(room, "custodian", None)
        if not cust:
            return 0
        ws = getattr(cust, "work_start_time", None)
        we = getattr(cust, "work_end_time", None)
        if ws is None or we is None:
            return 0
        try:
            before = max(0, _tmin(ws) - _tmin(ts.start_time))
            after = max(0, _tmin(ts.end_time) - _tmin(we))
            return int(before + after)
        except Exception:
            return 0

    def _sc3_penalty_for(ts: models.Timeslot, room: models.Room) -> int:
        """Return SC3 penalty for assigning this (room, timeslot)."""
        if not apply_sc3:
            return 0
        mins_out = int(_sc3_minutes_outside(ts, room) or 0)
        if mins_out <= 0:
            return 0
        base = int(SC3_BASE_MINUTES) if int(SC3_BASE_MINUTES) > 0 else 0
        return int((base + mins_out) * int(sc3_penalty_points))

    # NOTE: the workspace can contain mixed-duration timeslots (e.g., 1.0h, 1.5h, 2.0h, 3.0h).
    # For modeling consecutive blocks, we need a stable "base" slot duration that is actually
    # chainable (i.e., there exist adjacent timeslots of that duration).
    durations: list[float] = []
    for _ts in timeslots:
        try:
            d = getattr(_ts, "duration_hours", None)
            if d is None:
                continue
            d = float(d)
            if d > 0:
                durations.append(d)
        except Exception:
            continue

    available_durations: list[float] = sorted({round(float(d), 6) for d in durations if float(d) > 0})

    def _near(a: float, b: float, tol: float = 1e-6) -> bool:
        return abs(float(a) - float(b)) <= tol

    base_slot_hours = 1.5
    if durations:
        # Prefer the smallest duration that has at least one adjacent pair of the same duration.
        chainable: set[float] = set()
        for a_id, b_id in _build_adjacent_timeslot_pairs(timeslots):
            ts_a = timeslot_by_id.get(int(a_id))
            ts_b = timeslot_by_id.get(int(b_id))
            if not ts_a or not ts_b:
                continue
            try:
                da = float(getattr(ts_a, "duration_hours", 0) or 0)
                dur_b = float(getattr(ts_b, "duration_hours", 0) or 0)
            except Exception:
                continue
            if da > 0 and dur_b > 0 and _near(da, dur_b):
                chainable.add(round(float(da), 6))

        if chainable:
            base_slot_hours = float(min(chainable))
        else:
            # Fallback: no chainable pairs found; use smallest duration present.
            base_slot_hours = float(min(durations))

    # Whether we can model consecutive base-slot blocks (z variables).
    # This requires at least one adjacent same-duration pair at base_slot_hours.
    can_use_consecutive_double = False
    try:
        can_use_consecutive_double = bool(any(_near(float(d), float(base_slot_hours)) for d in chainable))
    except Exception:
        can_use_consecutive_double = False

    def _supports_duration(required: float) -> bool:
        try:
            r = float(required)
        except Exception:
            return False
        if r <= 0:
            return False
        if any(_near(float(d), r) for d in available_durations):
            return True
        # Support 2x base-slot as a consecutive double-slot block.
        if can_use_consecutive_double and _near(r, 2.0 * float(base_slot_hours)):
            return True
        return False

    def _meeting_needs_double(required_hours: float) -> bool:
        """Return True if a meeting must be modeled as a consecutive double-slot block.

        We only use consecutive blocks when there is no single timeslot of the required duration.
        """

        try:
            r = float(required_hours)
        except Exception:
            return False
        if r <= 0:
            return False
        if any(_near(float(d), r) for d in available_durations):
            return False
        return bool(can_use_consecutive_double and _near(r, 2.0 * float(base_slot_hours)))

    def _pack_with_exact_timeslots(total_hours: float) -> list[float] | None:
        """Return an exact packing using only single-timeslot durations when possible.

        Prefer fewer meetings, then larger blocks, so a 6-hour lab becomes 3+3 when
        exact 3-hour timeslots exist instead of falling back to smaller chunks.
        """

        try:
            target_minutes = int(round(float(total_hours) * 60.0))
        except Exception:
            return None
        if target_minutes <= 0:
            return None

        candidate_minutes = sorted(
            {
                int(round(float(d) * 60.0))
                for d in available_durations
                if float(d) > 0 and int(round(float(d) * 60.0)) <= target_minutes
            },
            reverse=True,
        )
        if not candidate_minutes:
            return None

        best: dict[int, tuple[int, tuple[int, ...], tuple[int, ...]]] = {
            0: (0, tuple(), tuple())
        }
        for used_minutes in range(target_minutes + 1):
            current = best.get(int(used_minutes))
            if current is None:
                continue
            count_so_far, _key_so_far, parts_so_far = current
            for dur_minutes in candidate_minutes:
                next_minutes = int(used_minutes) + int(dur_minutes)
                if next_minutes > target_minutes:
                    continue
                next_parts = tuple(sorted(parts_so_far + (int(dur_minutes),), reverse=True))
                next_key = tuple(-int(part) for part in next_parts)
                candidate_state = (count_so_far + 1, next_key, next_parts)
                existing_state = best.get(next_minutes)
                if existing_state is None or candidate_state[:2] < existing_state[:2]:
                    best[next_minutes] = candidate_state

        packed = best.get(target_minutes)
        if packed is None or not packed[2]:
            return None
        return [float(minutes) / 60.0 for minutes in packed[2]]

    def _split_lecture_hours_for_grid(total_hours: float) -> list[float]:
        """Split lecture hours into meeting durations that match the current timeslot grid.

        The shared splitter assumes a 1.5h-friendly grid (e.g., 3h -> 1.5+1.5). Some datasets
        use 1.0h grids; in those cases we must split 3h into 3×1h to avoid generating zero
        feasible lecture candidates.
        """

        try:
            h = float(total_hours)
        except Exception:
            return []
        if h <= 0:
            return []

        def _near(a: float, b: float, tol: float = 1e-6) -> bool:
            return abs(float(a) - float(b)) <= tol

        # Special-case 3-hour lectures:
        # - Default behavior: split into 2×1.5h meetings (preferred in many curricula)
        # - Optional: allow a single 3.0h block when requested via LP_3H_POLICY
        if _near(h, 3.0):
            can_split = bool(_supports_duration(1.5) and _supports_duration(1.5))
            can_block = bool(_supports_duration(3.0))
            if lp_3h_policy == "block":
                if can_block:
                    return [3.0]
                # fallback
                if can_split:
                    return [1.5, 1.5]
            elif lp_3h_policy == "auto":
                if can_split:
                    return [1.5, 1.5]
                if can_block:
                    return [3.0]
            else:  # split
                if can_split:
                    return [1.5, 1.5]
                if can_block:
                    return [3.0]

        # Special-case 2-hour lectures:
        # Prefer 2×1h when the grid supports 1h slots; otherwise allow a single 2h block.
        if _near(h, 2.0):
            can_split = bool(_supports_duration(1.0) and _supports_duration(1.0))
            can_block = bool(_supports_duration(2.0))
            if can_split:
                return [1.0, 1.0]
            if can_block:
                return [2.0]

        # Prefer the legacy patterns (including explicit 5h -> 1.5+1.5+2) when the
        # resulting durations are actually schedulable on this grid.
        parts = split_lecture_hours_to_slot_durations(h)
        if parts and all(_supports_duration(p) for p in parts):
            return parts

        # If the grid supports 1-hour slots, decompose into integer hours.
        if any(_near(d, 1.0) for d in available_durations) and _near(h, round(h)):
            return [1.0] * int(round(h))

        # If the grid has an exact slot for the full meeting (or we can represent it
        # via consecutive base-slot blocks), keep it as one.
        if _supports_duration(h):
            return [h]

        # Fallback: pack into base-slot chunks (ceil).
        try:
            bs = float(base_slot_hours) if float(base_slot_hours) > 0 else 1.5
        except Exception:
            bs = 1.5
        n = int((h / bs) + 0.999999)
        return [bs] * max(1, n)

    def _split_lab_hours_for_grid(total_hours: float) -> list[float]:
        """Split lab hours into meeting durations that this LP model can represent.

        This LP model supports consecutive *double-slot* blocks (z-vars) for meetings
        of duration 2*base_slot_hours.

        Therefore, a 6-hour lab on a 1.5-hour grid must be represented as two 3-hour
        lab meetings (each a 2-slot block), not one 6-hour meeting.
        """

        try:
            h = float(total_hours)
        except Exception:
            return []
        if h <= 0:
            return []

        try:
            block = 2.0 * float(base_slot_hours)
        except Exception:
            block = 3.0

        if _supports_duration(h):
            return [h]

        exact_pack = _pack_with_exact_timeslots(h)
        if exact_pack:
            return exact_pack

        # Prefer 3h blocks (standard lab duration), then largest first.
        # This prevents 9h labs from being split into 9x1h or 6x1.5h instead of 3x3h
        # on mixed-duration grids where base_slot_hours is small (e.g., 1.0h).
        for candidate in sorted(available_durations, key=lambda d: (0 if abs(float(d) - 3.0) < 0.01 else 1, -float(d))):
            try:
                c = float(candidate)
                if c <= 0:
                    continue
                k = int(round(h / c))
                if k >= 1 and _near(float(k) * c, h):
                    return [c] * k
            except Exception:
                continue

        # Prefer packing into 2*base-slot blocks when possible (e.g., 1.5h base -> 3h blocks).
        try:
            if can_use_consecutive_double and block > 0 and h >= block:
                k = int(round(h / block))
                if k >= 1 and _near(float(k) * block, h):
                    return [block] * k
        except Exception:
            pass

        # Fallback: pack into base-slot chunks (ceil).
        try:
            bs = float(base_slot_hours) if float(base_slot_hours) > 0 else 1.5
        except Exception:
            bs = 1.5
        n = int((h / bs) + 0.999999)
        return [bs] * max(1, n)

    def _base_mtype(mtype: str) -> str:
        mt = str(mtype or "")
        if mt.startswith("lecture_"):
            return "lecture"
        if mt.startswith("lab_"):
            return "lab"
        return mt

    def _meeting_instance(mtype: str) -> int:
        """Return 1-based meeting instance index for a meeting label.

        We encode split meetings as `lecture_#` / `lab_#` in the LP model, but persist
        them as `meeting_type` = `lecture`/`lab` plus `meeting_instance` = #.

        This prevents multiple split meetings from collapsing into instance=1 and
        triggering HC1 ("offering assigned to multiple rooms") in upload validation.
        """

        mt = str(mtype or "")
        if mt in {"lecture", "lab"}:
            return 1
        if mt.startswith("lecture_") or mt.startswith("lab_"):
            try:
                return max(1, int(mt.split("_", 1)[1]))
            except Exception:
                return 1
        return 1

    def _effective_lecture_hours(course: models.Course) -> float:
        """Hours for lecture scheduling.

        Policy: Pay units is the basis for total weekly contact hours.
        - If lab_hours > 0: lecture hours should come from lecture_hours (seeded split).
        - If lab_hours == 0: lecture hours should come from pay_units.
        """
        try:
            pay_units = int(getattr(course, "pay_units", 0) or 0)
        except Exception:
            pay_units = 0
        try:
            lecture_hours = int(getattr(course, "lecture_hours", 0) or 0)
        except Exception:
            lecture_hours = 0
        try:
            lab_hours = int(getattr(course, "lab_hours", 0) or 0)
        except Exception:
            lab_hours = 0

        # If this is a lab-only course (no lecture_hours but has lab_hours), do NOT
        # invent lecture meetings.
        if lecture_hours <= 0:
            if lab_hours > 0:
                return 0.0
            return float(pay_units)

        # Lecture-only: use pay_units as the basis.
        if lab_hours <= 0:
            return float(pay_units)
        return float(lecture_hours)

    def _dur_matches(ts: models.Timeslot, required_hours: float) -> bool:
        """Return True if a timeslot matches the required duration.

        Backward-compatible behavior: if `duration_hours` is missing/null in the DB,
        assume the legacy base slot duration.
        """
        try:
            ts_dur = getattr(ts, "duration_hours", None)
            if ts_dur is None:
                return abs(float(base_slot_hours) - float(required_hours)) <= 0.01
            return abs(float(ts_dur) - float(required_hours)) <= 0.01
        except Exception:
            return False

    # Build candidate assignments per meeting component
    # meeting_key = (offering_id, meeting_type_label)
    # - meeting_type_label is "lecture_#" for multiple lecture slots, "lecture" for single-slot,
    #   and "lab" for lab.
    meeting_keys: list[tuple[int, str]] = []
    meeting_required_hours: dict[tuple[int, str], float] = {}
    meeting_professor: dict[tuple[int, str], int] = {}
    meeting_section: dict[tuple[int, str], str] = {}
    meeting_locked_room: dict[tuple[int, str], int | None] = {}
    meeting_locked_timeslot: dict[tuple[int, str], int | None] = {}

    for off in offerings:
        course = off.course
        if not course:
            continue

        prof_id = _prof_overrides.get(int(off.offering_id), off.professor_id)
        section_id = str(getattr(off, "section_id", "") or "").strip().upper()

        # Lecture meeting decomposition (duration-aware).
        # Policy (pay-units based): pay_units=6 courses commonly meet 6 contact-hours/week
        # as 3h lecture + 3h lab, which we represent as two 3-hour blocks.
        try:
            pay_units = int(getattr(course, "pay_units", 0) or 0)
        except Exception:
            pay_units = 0

        if pay_units == 6 and int(getattr(course, "lecture_hours", 0) or 0) == 3 and int(getattr(course, "lab_hours", 0) or 0) == 3:
            lecture_parts = [float(getattr(course, "lecture_hours", 3) or 3)]
        else:
            lecture_hours = _effective_lecture_hours(course)
            lecture_parts = _split_lecture_hours_for_grid(float(lecture_hours))
        if lecture_parts:
            for i, dur_h in enumerate(lecture_parts, start=1):
                mk = (off.offering_id, f"lecture_{i}" if len(lecture_parts) > 1 else "lecture")
                meeting_keys.append(mk)
                meeting_required_hours[mk] = float(dur_h)
                meeting_professor[mk] = prof_id
                meeting_section[mk] = section_id

        lab_hours_val = float(getattr(course, "lab_hours", 0) or 0)
        if lab_hours_val > 0:
            # If an offering has both lecture and lab components, they must share the same
            # laboratory room. If both are explicitly locked to different rooms, we can
            # fail early with a clear error.
            if lecture_parts:
                lect_locked = getattr(off, "locked_lecture_room_id", None)
                lab_locked = getattr(off, "locked_lab_room_id", None)
                if lect_locked and lab_locked and int(lect_locked) != int(lab_locked):
                    solver_run.status = "failed"
                    solver_run.error_message = (
                        "Conflicting locked rooms for offering with both lecture and lab. "
                        f"locked_lecture_room_id={int(lect_locked)} != locked_lab_room_id={int(lab_locked)} "
                        f"(offering_id={int(off.offering_id)})."
                    )
                    db.commit()
                    db.refresh(solver_run)
                    return solver_run
            lab_parts = _split_lab_hours_for_grid(lab_hours_val)
            for i, dur_h in enumerate(lab_parts, start=1):
                mk = (off.offering_id, f"lab_{i}" if len(lab_parts) > 1 else "lab")
                meeting_keys.append(mk)
                meeting_required_hours[mk] = float(dur_h)
                meeting_professor[mk] = prof_id
                meeting_section[mk] = section_id

        # If no hours are encoded anywhere, fall back to pay_units as lecture-hours.
        if not lecture_parts and int(getattr(course, "lab_hours", 0) or 0) == 0:
            fallback_hours = float(getattr(course, "pay_units", 0) or 0)
            fallback_parts = split_lecture_hours_to_slot_durations(float(fallback_hours)) or []
            for i, dur_h in enumerate(fallback_parts, start=1):
                mk = (off.offering_id, f"lecture_{i}" if len(fallback_parts) > 1 else "lecture")
                meeting_keys.append(mk)
                meeting_required_hours[mk] = float(dur_h)
                meeting_professor[mk] = prof_id
                meeting_section[mk] = section_id

        if _tick("build_meeting_keys"):
            return solver_run

    _mark_stage("build_meeting_keys")

    if not meeting_keys:
        solver_run.status = "failed"
        solver_run.error_message = "No schedulable meeting components found for offerings (missing lecture_hours/lab_hours)."
        db.commit()
        db.refresh(solver_run)
        return solver_run

    # Consecutive constraints (HC7-HC9) are defined over a canonical "base-slot" grid.
    # The DB timeslot set can include many overlapping/mixed-duration options; building
    # adjacency/triplets over *all* timeslots creates spurious consecutive chains and can
    # make otherwise-feasible instances infeasible.
    #
    # We therefore:
    # 1) pick a per-day base-slot duration (prefer base_slot_hours when possible)
    # 2) build adjacency/triplets only on that base grid
    # 3) count occupancy on those base slots by mapping each chosen timeslot to the set
    #    of base slots it overlaps.
    #
    # Rationale: some datasets mix 1.0h and 1.5h grids across days. If we pick only a
    # single global base_slot_hours, days without that duration would effectively skip
    # HC7/HC8/HC9 enforcement.

    def _ts_duration_hours(ts: models.Timeslot) -> float | None:
        try:
            d = getattr(ts, "duration_hours", None)
            if d is None:
                return None
            d = float(d)
            if d <= 0:
                return None
            return d
        except Exception:
            return None

    def _dur_matches_explicit(ts: models.Timeslot, required_hours: float) -> bool:
        try:
            d = _ts_duration_hours(ts)
            if d is None:
                # Backward-compat: when duration is missing, treat it as the current base slot.
                d = float(base_slot_hours)
            return abs(float(d) - float(required_hours)) <= 0.01
        except Exception:
            return False

    by_day_all: dict[str, list[models.Timeslot]] = {}
    for _ts in timeslots:
        by_day_all.setdefault(str(_ts.day_of_week), []).append(_ts)

    base_timeslots: list[models.Timeslot] = []
    for _day, day_ts in by_day_all.items():
        if not day_ts:
            continue

        chainable_day: set[float] = set()
        day_by_id: dict[int, models.Timeslot] = {int(t.timeslot_id): t for t in day_ts}
        for a_id, b_id in _build_adjacent_timeslot_pairs(day_ts):
            ta = day_by_id.get(int(a_id))
            tb = day_by_id.get(int(b_id))
            if not ta or not tb:
                continue
            dur_a = _ts_duration_hours(ta)
            dur_b = _ts_duration_hours(tb)
            if dur_a is None or dur_b is None:
                continue
            if _near(float(dur_a), float(dur_b)):
                chainable_day.add(round(float(dur_a), 6))

        if any(_near(float(d), float(base_slot_hours)) for d in chainable_day):
            day_base = float(base_slot_hours)
        elif chainable_day:
            day_base = float(min(chainable_day))
        else:
            day_durs = [float(d) for d in (_ts_duration_hours(t) for t in day_ts) if d is not None]
            day_base = float(min(day_durs)) if day_durs else float(base_slot_hours)

        base_timeslots.extend([t for t in day_ts if _dur_matches_explicit(t, day_base)])

    adjacent_pairs = _build_adjacent_timeslot_pairs(base_timeslots)
    triplets = _build_consecutive_triplets(base_timeslots)

    def _times_overlap_local(a_start: dt_time, a_end: dt_time, b_start: dt_time, b_end: dt_time) -> bool:
        return not (a_end <= b_start or b_end <= a_start)

    # Map every timeslot_id (any duration) to the base-slot ids it overlaps (same day).
    base_by_day: dict[str, list[models.Timeslot]] = {}
    for bts in base_timeslots:
        base_by_day.setdefault(str(bts.day_of_week), []).append(bts)
    for day, day_ts in base_by_day.items():
        base_by_day[day] = sorted(day_ts, key=lambda t: (t.start_time, t.end_time, int(t.timeslot_id)))

    base_overlaps: dict[int, list[int]] = {}
    for ts in timeslots:
        day = str(ts.day_of_week)
        lst = base_by_day.get(day) or []
        if not lst:
            continue
        overl: list[int] = []
        for bts in lst:
            if _times_overlap_local(ts.start_time, ts.end_time, bts.start_time, bts.end_time):
                overl.append(int(bts.timeslot_id))
        # Fallback: if no base slot overlaps (should be rare), treat the slot as its own unit
        # so we don't accidentally drop it from consecutive reasoning.
        if not overl:
            overl = [int(ts.timeslot_id)]
        base_overlaps[int(ts.timeslot_id)] = overl
    adjacent_nexts_pre: dict[int, list[int]] = {}
    for a, b in adjacent_pairs:
        adjacent_nexts_pre.setdefault(int(a), []).append(int(b))

    # candidates[(offering_id, meeting_type)] -> list[(room_id, timeslot_id)]
    candidates: dict[tuple[int, str], list[tuple[int, int]]] = {}
    # soft penalties per assignment
    penalty_nonpreferred: dict[tuple[int, str, int, int], int] = {}
    # track SC1-specific nonpreferred assignment keys (professor preference only)
    penalty_prof_nonpreferred: dict[tuple[int, str, int, int], int] = {}
    penalty_custodian: dict[tuple[int, str, int, int], int] = {}
    # room-level soft penalties (e.g., course preferred rooms)
    penalty_room_nonpreferred: dict[tuple[int, str, int], int] = {}

    offering_by_id: dict[int, models.CourseOffering] = {o.offering_id: o for o in offerings}

    def _constrained_meetings_summary(limit: int = 10) -> str:
        items = sorted(((k, len(v)) for k, v in candidates.items()), key=lambda x: x[1])
        items = items[:limit]
        if not items:
            return ""
        lines = ["Most constrained meetings (fewest options):"]
        for (off_id, mtype), n in items:
            off = offering_by_id.get(off_id)
            lines.append(f"- {_fmt_meeting_name(off, mtype)}: {int(n)} option(s)")
        return "\n".join(lines)

    def _diagnose_infeasibility(limit: int = 10) -> str:
        """Best-effort diagnostics for LP infeasibility.

        This is intentionally heuristic (necessary-but-not-sufficient checks) but aims to surface
        obvious hard conflicts like forced timeslot collisions for a professor/section or locked
        room+timeslot clashes.
        """

        def mk_label(mk: tuple[int, str]) -> str:
            off_id, mtype = mk
            return _fmt_meeting_name(offering_by_id.get(off_id), mtype)

        if not candidates:
            return ""

        def fmt_time(t: dt_time) -> str:
            try:
                return t.strftime("%H:%M")
            except Exception:
                return str(t)

        timeslot_label_by_id: dict[int, str] = {}
        for ts in timeslots:
            timeslot_label_by_id[int(ts.timeslot_id)] = f"{ts.day_of_week} {fmt_time(ts.start_time)}-{fmt_time(ts.end_time)}"

        room_label_by_id: dict[int, str] = {int(r.room_id): str(getattr(r, "room_code", r.room_id)) for r in rooms}

        def ts_label(ts_id: int) -> str:
            return timeslot_label_by_id.get(int(ts_id), f"timeslot_id={int(ts_id)}")

        total_pairs = sum(len(v) for v in candidates.values())
        meeting_count = len(candidates)
        avg_options = (total_pairs / meeting_count) if meeting_count else 0

        lecture_meetings = sum(1 for _off_id, mt in candidates.keys() if _base_mtype(str(mt)) == "lecture")
        lab_meetings = sum(1 for _off_id, mt in candidates.keys() if _base_mtype(str(mt)) == "lab")
        required_occupied_slots_min = int(lecture_meetings + 2 * lab_meetings)
        room_timeslot_capacity = int(len(rooms) * len(timeslots))

        def _compute_day_chain_stats(day_ts: list[models.Timeslot]) -> tuple[int, int, int]:
            """Compute chain statistics for a day using actual adjacency pairs.
            
            Returns: (hc7_max, hc9_lab_max, lab_2slot_blocks)
            - hc7_max: max slots usable with no-3-consecutive constraint
            - hc9_lab_max: max slots usable with no-2-consecutive-lab constraint
            - lab_2slot_blocks: number of 2-slot blocks available for labs
            """
            if not day_ts:
                return (0, 0, 0)
            
            day_ids = {int(ts.timeslot_id) for ts in day_ts}
            
            # Build adjacency graph for this day from actual adjacent pairs
            adj_graph: dict[int, list[int]] = {tid: [] for tid in day_ids}
            for a_id, b_id in adjacent_pairs:
                if a_id in day_ids and b_id in day_ids:
                    adj_graph[a_id].append(b_id)
            
            # Count 2-slot blocks (pairs where t1 -> t2)
            lab_2slot_blocks = sum(len(adj_graph[tid]) for tid in day_ids)
            
            # For HC7/HC9, we need to find connected chains
            # A chain is a path in the adjacency graph
            # Use the number of timeslots and adjacent pairs to estimate capacity
            
            # Simple heuristic: each timeslot can be used, but with constraints
            # For no-3-consecutive: we can use at most ceil(2n/3) slots in a chain of n
            # For no-2-consecutive-lab: we can use at most ceil(n/2) slots
            
            # Count the longest chain by finding paths
            visited = set()
            chains = []
            
            # Build reverse graph too for finding chain starts
            has_incoming = set()
            for tid, neighbors in adj_graph.items():
                for n in neighbors:
                    has_incoming.add(n)
            
            # Chain starts are nodes with no incoming edges
            chain_starts = [tid for tid in day_ids if tid not in has_incoming]
            if not chain_starts:
                # Might have cycles or all disconnected, use all nodes
                chain_starts = list(day_ids)
            
            for start in chain_starts:
                if start in visited:
                    continue
                # Follow the chain
                chain_len = 0
                current = start
                while current is not None and current not in visited:
                    visited.add(current)
                    chain_len += 1
                    # Find next in chain (first unvisited neighbor)
                    next_node = None
                    for n in adj_graph.get(current, []):
                        if n not in visited:
                            next_node = n
                            break
                    current = next_node
                if chain_len > 0:
                    chains.append(chain_len)
            
            # Add any unvisited nodes as single-slot chains
            for tid in day_ids:
                if tid not in visited:
                    chains.append(1)
            
            # Compute capacities from chains
            hc7_max = sum(int(n - (n // 3)) for n in chains)  # no 3 consecutive
            hc9_lab_max = sum(int((n + 1) // 2) for n in chains)  # no 2 consecutive
            
            return (hc7_max, hc9_lab_max, lab_2slot_blocks)

        def _max_no_three_consecutive(n: int) -> int:
            if n <= 0:
                return 0
            return int(n - (n // 3))

        def _max_no_two_consecutive(n: int) -> int:
            if n <= 0:
                return 0
            return int((n + 1) // 2)

        by_day: dict[str, list[models.Timeslot]] = {}
        for ts in timeslots:
            by_day.setdefault(str(ts.day_of_week), []).append(ts)

        hc7_capacity_week = 0
        hc9_lab_capacity_week = 0
        lab_double_block_slots_per_week = 0
        chains_debug: list[str] = []
        for day, day_ts in sorted(by_day.items(), key=lambda kv: kv[0]):
            hc7_day, hc9_day, lab_blocks_day = _compute_day_chain_stats(day_ts)
            hc7_capacity_week += hc7_day
            hc9_lab_capacity_week += hc9_day
            lab_double_block_slots_per_week += lab_blocks_day
            chains_debug.append(
                f"- {day}: timeslots={len(day_ts)}, HC7max={hc7_day}, HC9labmax={hc9_day}, Lab2SlotBlocksMax={lab_blocks_day}"
            )

        prof_meeting_counts: dict[int, int] = {}
        prof_lab_counts: dict[int, int] = {}
        prof_lecture_counts: dict[int, int] = {}
        section_meeting_counts: dict[str, int] = {}
        section_lab_counts: dict[str, int] = {}
        section_lecture_counts: dict[str, int] = {}
        for mk in candidates.keys():
            _, mtype = mk
            prof_id = meeting_professor.get(mk)
            section_id = meeting_section.get(mk)
            base = _base_mtype(str(mtype))
            if prof_id is not None:
                pid = int(prof_id)
                prof_meeting_counts[pid] = prof_meeting_counts.get(pid, 0) + 1
                if base == "lab":
                    prof_lab_counts[pid] = prof_lab_counts.get(pid, 0) + 1
                elif base == "lecture":
                    prof_lecture_counts[pid] = prof_lecture_counts.get(pid, 0) + 1
            if section_id is not None:
                sid = str(section_id)
                section_meeting_counts[sid] = section_meeting_counts.get(sid, 0) + 1
                if base == "lab":
                    section_lab_counts[sid] = section_lab_counts.get(sid, 0) + 1
                elif base == "lecture":
                    section_lecture_counts[sid] = section_lecture_counts.get(sid, 0) + 1

        prof_required_slots: dict[int, int] = {}
        for pid in prof_meeting_counts.keys():
            prof_required_slots[pid] = int(prof_lecture_counts.get(pid, 0) + 2 * prof_lab_counts.get(pid, 0))

        section_required_slots: dict[str, int] = {}
        for sid in section_meeting_counts.keys():
            section_required_slots[sid] = int(section_lecture_counts.get(sid, 0) + 2 * section_lab_counts.get(sid, 0))

        def _top_over_capacity(items: list[tuple[str, int, int]], header: str) -> list[str]:
            over = [it for it in items if it[1] > it[2]]
            if not over:
                return []
            over.sort(key=lambda x: (x[1] - x[2]), reverse=True)
            lines = [header]
            for label, cnt, cap in over[:limit]:
                lines.append(f"- {label}: meetings={cnt} > capacity={cap}")
            return lines

        ts_options: dict[tuple[int, str], set[int]] = {}
        for mk, pairs in candidates.items():
            ts_options[mk] = {int(ts_id) for _, ts_id in pairs}

        forced_ts_meetings = [mk for mk, ts_set in ts_options.items() if len(ts_set) == 1]
        forced_pair_meetings = [mk for mk, pairs in candidates.items() if len(pairs) == 1]
        locked_ts_meetings = [mk for mk, ts_id in meeting_locked_timeslot.items() if ts_id is not None]
        locked_room_meetings = [mk for mk, room_id in meeting_locked_room.items() if room_id is not None]

        prof_forced: dict[str, list[tuple[int, str]]] = {}
        sect_forced: dict[str, list[tuple[int, str]]] = {}
        for mk in forced_ts_meetings:
            ts_id = next(iter(ts_options[mk]))
            prof_id = meeting_professor.get(mk)
            section_id = meeting_section.get(mk)
            if prof_id is not None:
                prof_forced.setdefault(f"professor_id={int(prof_id)}, timeslot={ts_label(int(ts_id))}", []).append(mk)
            if section_id is not None:
                sect_forced.setdefault(f"section_id={str(section_id)}, timeslot={ts_label(int(ts_id))}", []).append(mk)

        room_forced: dict[str, list[tuple[int, str]]] = {}
        for mk in forced_pair_meetings:
            room_id, ts_id = candidates[mk][0]
            room_forced.setdefault(
                f"room={room_label_by_id.get(int(room_id), int(room_id))}, timeslot={ts_label(int(ts_id))}",
                [],
            ).append(mk)

        def _top_conflicts(conflicts: dict[object, list[tuple[int, str]]], header: str) -> list[str]:
            items = [(k, v) for k, v in conflicts.items() if len(v) > 1]
            if not items:
                return []
            items.sort(key=lambda kv: len(kv[1]), reverse=True)
            lines = [header]
            for k, v in items[:limit]:
                names = ", ".join(mk_label(mk) for mk in v[:5])
                extra = f" (+{len(v) - 5} more)" if len(v) > 5 else ""
                lines.append(f"- {k}: {len(v)} forced clash(es): {names}{extra}")
            return lines

        prof_meetings: dict[int, list[tuple[int, str]]] = {}
        prof_ts_union: dict[int, set[int]] = {}
        for mk in candidates.keys():
            prof_id = meeting_professor.get(mk)
            if prof_id is None:
                continue
            pid = int(prof_id)
            prof_meetings.setdefault(pid, []).append(mk)
            prof_ts_union.setdefault(pid, set()).update(ts_options.get(mk, set()))

        scarce_profs = []
        for pid, mks in prof_meetings.items():
            ts_cnt = len(prof_ts_union.get(pid, set()))
            scarce_profs.append((pid, len(mks), ts_cnt))
        scarce_profs.sort(key=lambda x: (x[2] - x[1], x[2]), reverse=False)

        lab_room_count = sum(1 for r in rooms if bool(getattr(r, "is_lab", False)))
        lab_2slot_block_capacity_total = int(lab_room_count * lab_double_block_slots_per_week)

        lines = [
            "Infeasibility diagnostics (heuristics):",
            f"- meetings={meeting_count}, total_candidate_pairs={total_pairs}, avg_options_per_meeting={avg_options:.1f}",
            f"- lecture_meetings={lecture_meetings}, lab_meetings={lab_meetings}, required_occupied_slots_min(lecture=1,lab=2)={required_occupied_slots_min}",
            f"- total_room_timeslot_capacity={room_timeslot_capacity} (=rooms*timeslots)",
            f"- lab_rooms={lab_room_count}, lab_2slot_block_capacity_total={lab_2slot_block_capacity_total} (=lab_rooms*sum_floor(chain/2))",
            f"- forced_timeslot_meetings={len(forced_ts_meetings)}, forced_single_pair_meetings={len(forced_pair_meetings)}",
            f"- locked_timeslot_meetings={len(locked_ts_meetings)}, locked_room_meetings={len(locked_room_meetings)}",
            f"- HC7/HC8 theoretical weekly capacity (no 3 consecutive)={hc7_capacity_week}",
            f"- HC9 theoretical weekly lab capacity (no consecutive labs)={hc9_lab_capacity_week}",
        ]

        if lab_meetings and lab_2slot_block_capacity_total and lab_meetings > lab_2slot_block_capacity_total:
            lines.append(
                f"Necessary infeasibility (lab room capacity, lab=2-slot): lab_meetings={lab_meetings} > lab_2slot_block_capacity_total={lab_2slot_block_capacity_total}"
            )

        if chains_debug:
            lines.append("Timeslot chains by day (for consecutive constraints):")
            lines += chains_debug[: min(len(chains_debug), limit)]

        lines += _top_conflicts(prof_forced, "Potential hard conflicts: professor forced-timeslot collisions")
        lines += _top_conflicts(sect_forced, "Potential hard conflicts: section forced-timeslot collisions")
        lines += _top_conflicts(room_forced, "Potential hard conflicts: room forced (room,timeslot) collisions")

        lines += _top_over_capacity(
            [(f"professor_id={pid}", cnt, hc7_capacity_week) for pid, cnt in prof_meeting_counts.items()],
            "Necessary infeasibility: professor meetings exceed HC7/HC8 capacity",
        )
        lines += _top_over_capacity(
            [(f"section_id={sid}", cnt, hc7_capacity_week) for sid, cnt in section_meeting_counts.items()],
            "Necessary infeasibility: section meetings exceed HC7/HC8 capacity",
        )
        lines += _top_over_capacity(
            [(f"professor_id={pid}", cnt, hc7_capacity_week) for pid, cnt in prof_required_slots.items()],
            "Necessary infeasibility: professor minimum required occupied slots (lecture=1, lab=2) exceed HC7/HC8 capacity",
        )
        lines += _top_over_capacity(
            [(f"section_id={sid}", cnt, hc7_capacity_week) for sid, cnt in section_required_slots.items()],
            "Necessary infeasibility: section minimum required occupied slots (lecture=1, lab=2) exceed HC7/HC8 capacity",
        )
        lines += _top_over_capacity(
            [(f"professor_id={pid}", cnt, hc9_lab_capacity_week) for pid, cnt in prof_lab_counts.items()],
            "Necessary infeasibility: professor lab meetings exceed HC9 capacity",
        )
        lines += _top_over_capacity(
            [(f"section_id={sid}", cnt, hc9_lab_capacity_week) for sid, cnt in section_lab_counts.items()],
            "Necessary infeasibility: section lab meetings exceed HC9 capacity",
        )

        scarcity_lines = []
        for pid, m_cnt, ts_cnt in [x for x in scarce_profs if x[1] > 1][:limit]:
            if ts_cnt == 0:
                continue
            if m_cnt > ts_cnt:
                scarcity_lines.append(
                    f"- professor_id={pid}: meetings={m_cnt} > unique_timeslots_available={ts_cnt} (necessary infeasibility condition)"
                )
        if scarcity_lines:
            lines.append("Scarcity warnings: professors with fewer unique timeslots than meetings")
            lines += scarcity_lines

        return "\n".join(lines)

    for mk in meeting_keys:
        if _tick("build_candidates"):
            return solver_run
        off_id, meeting_type_label = mk
        meeting_type = _base_mtype(meeting_type_label)
        off = offering_by_id.get(off_id)
        if not off or not off.course:
            continue
        allow_nonlab_for_off = _allow_nonlab_for_course(off)

        has_lab_component = float(getattr(off.course, "lab_hours", 0) or 0) > 0

        prof_id = meeting_professor[mk]
        required_hours = float(meeting_required_hours.get(mk, 0.0) or 0.0)
        expected_students = int(getattr(off, "expected_student_count", 0) or 0)

        locked_room_id = None
        locked_timeslot_id = None
        if meeting_type == "lecture":
            locked_room_id = getattr(off, "locked_lecture_room_id", None)
            locked_timeslot_id = getattr(off, "locked_lecture_timeslot_id", None)
        elif meeting_type == "lab":
            locked_room_id = getattr(off, "locked_lab_room_id", None)
            locked_timeslot_id = getattr(off, "locked_lab_timeslot_id", None)

        meeting_locked_room[mk] = int(locked_room_id) if locked_room_id else None
        meeting_locked_timeslot[mk] = int(locked_timeslot_id) if locked_timeslot_id else None

        # CourseTimeslot semantics:
        # - is_required=1 -> hard restriction (must be within these timeslots)
        # - is_required=0 -> soft preference only (allowed everywhere, but penalize outside preferred set)
        ts_rows = course_ts_map.get((off.course_id, meeting_type), [])
        required_ids: set[int] = set()
        preferred_ids: set[int] = set()
        if not ts_rows:
            allowed_ts_ids = {t.timeslot_id for t in timeslots}
        else:
            required_ids = {int(r.timeslot_id) for r in ts_rows if bool(r.is_required)}
            preferred_ids = {int(r.timeslot_id) for r in ts_rows}
            allowed_ts_ids = required_ids if required_ids else {t.timeslot_id for t in timeslots}

        # Block meetings that cannot be placed in a single timeslot are scheduled via consecutive
        # base-slot pairs (z vars) when supported by the grid.
        # Some datasets encode CourseTimeslot restrictions as *start times only* for these blocks.
        # If required_ids contain no base-slot timeslots, treat them as preferences to avoid
        # generating zero candidates.
        needs_double = _meeting_needs_double(required_hours)
        if needs_double and required_ids:
            any_required_base_slot = False
            for ts_id in required_ids:
                ts_obj = timeslot_by_id.get(int(ts_id))
                if ts_obj and _dur_matches(ts_obj, float(base_slot_hours)):
                    any_required_base_slot = True
                    break
            if not any_required_base_slot:
                preferred_ids = set(preferred_ids).union(required_ids)
                required_ids = set()
                allowed_ts_ids = {t.timeslot_id for t in timeslots}

        # Defensive: some datasets mark timeslots as "required" for a course even though those
        # timeslot durations do not match the meeting duration. In that case, treat those as
        # preferences instead of hard restrictions to avoid generating zero candidates.
        if meeting_type == "lecture" and required_hours > 0 and (not needs_double) and required_ids:
            required_duration_matches = False
            for ts_id in required_ids:
                ts_obj = timeslot_by_id.get(int(ts_id))
                if ts_obj and _dur_matches(ts_obj, required_hours):
                    required_duration_matches = True
                    break
            if not required_duration_matches:
                preferred_ids = set(preferred_ids).union(required_ids)
                required_ids = set()
                allowed_ts_ids = {t.timeslot_id for t in timeslots}

        fixed_allowed = fixed_map.get(prof_id)
        if fixed_allowed:
            before_fixed = set(allowed_ts_ids)
            allowed_ts_ids = allowed_ts_ids.intersection(fixed_allowed)
            if not allowed_ts_ids:
                allowed_ts_ids = before_fixed

        if locked_timeslot_id:
            allowed_ts_ids = allowed_ts_ids.intersection({int(locked_timeslot_id)})

        # Check for course-room restrictions
        # If course has assigned rooms for this meeting type, only those are allowed
        course_allowed_rooms: set[int] | None = None
        course_preferred_rooms: set[int] = set()
        
        # Check specific meeting type first, then 'any'
        cr_key = (off.course_id, meeting_type)
        cr_key_any = (off.course_id, "any")
        
        if cr_key in course_room_map:
            course_allowed_rooms = course_room_map[cr_key]
            course_preferred_rooms = course_room_preferred.get(cr_key, set())
        elif cr_key_any in course_room_map:
            course_allowed_rooms = course_room_map[cr_key_any]
            course_preferred_rooms = course_room_preferred.get(cr_key_any, set())

        room_candidates: list[models.Room] = []
        for room in rooms:
            if locked_room_id and room.room_id != int(locked_room_id):
                continue
            # If a course offering has a lab component, ALL of its meetings (lecture and lab)
            # must be scheduled in a laboratory room, unless explicitly locked otherwise.
            if _base_mtype(meeting_type) == "lecture" and has_lab_component and not bool(room.is_lab) and not locked_room_id and not allow_nonlab_for_off:
                continue
            # Lab meetings normally require lab-capable rooms (HC5). However, if the offering
            # explicitly locks its lab to a specific room, allow that room even if it is not
            # marked as lab-capable in the DB.
            if _base_mtype(meeting_type) == "lab" and not bool(room.is_lab) and not locked_room_id and not allow_nonlab_for_off:
                continue
            if expected_students and room.capacity < expected_students:
                continue
            # Apply course-room restrictions if any are defined
            if course_allowed_rooms is not None and room.room_id not in course_allowed_rooms:
                if not (allow_nonlab_for_off and not bool(room.is_lab)):
                    continue
            room_candidates.append(room)

        # ── Fallback: if no lab rooms found but course has assigned non-lab rooms ──
        # Priority: (1) try any lab room first (HC5 compliance), (2) fall back to
        # the assigned non-lab rooms only if no lab rooms work.
        _used_nonlab_fallback = False
        if not room_candidates and course_allowed_rooms is not None and not allow_nonlab_for_off:
            is_lab_meeting = _base_mtype(meeting_type) in ("lab",) or (_base_mtype(meeting_type) == "lecture" and has_lab_component)
            # (1) Any lab room with sufficient capacity (best-effort HC5 compliance)
            if is_lab_meeting:
                room_candidates = [
                    r for r in rooms
                    if bool(r.is_lab)
                    and (not expected_students or r.capacity >= expected_students)
                ]
            # (2) If still nothing, use the assigned non-lab rooms as last resort
            if not room_candidates:
                room_candidates = [
                    r for r in rooms
                    if r.room_id in course_allowed_rooms and not bool(r.is_lab)
                    and (not expected_students or r.capacity >= expected_students)
                ]
            if room_candidates:
                _used_nonlab_fallback = True

        # Soft preference: if the course has preferred rooms, penalize assigning other rooms.
        if course_preferred_rooms:
            for room in room_candidates:
                if int(room.room_id) not in course_preferred_rooms:
                    penalty_room_nonpreferred[(off_id, meeting_type_label, int(room.room_id))] = int(sc2_penalty_points)

        # Performance guard: optionally limit room candidates per meeting.
        # NOTE: Capping rooms can make the model infeasible even when a feasible schedule exists.
        # Default is unlimited (0). Set LP_MAX_ROOMS_PER_MEETING to a positive int to enable.
        try:
            max_rooms_per_meeting = int(os.getenv("LP_MAX_ROOMS_PER_MEETING", "0") or "0")
        except Exception:
            max_rooms_per_meeting = 0

        if (
            max_rooms_per_meeting > 0
            and (not locked_room_id)
            and len(room_candidates) > max_rooms_per_meeting
        ):
            try:
                if expected_students > 0:
                    room_candidates = sorted(
                        room_candidates,
                        key=lambda r: (int(r.capacity or 0) - int(expected_students), int(r.capacity or 0), int(r.room_id)),
                    )[:max_rooms_per_meeting]
                else:
                    room_candidates = sorted(room_candidates, key=lambda r: (int(r.capacity or 0), int(r.room_id)))[:max_rooms_per_meeting]
            except Exception:
                room_candidates = room_candidates[:max_rooms_per_meeting]

        if not room_candidates:
            max_lecture_cap = max((int(r.capacity or 0) for r in rooms if not bool(r.is_lab)), default=0)
            max_lab_cap = max((int(r.capacity or 0) for r in rooms if bool(r.is_lab)), default=0)
            requires_lab_room = bool((meeting_type == "lab" or (meeting_type == "lecture" and has_lab_component)) and not allow_nonlab_for_off)
            max_cap = max_lab_cap if requires_lab_room else max_lecture_cap
            # Build helpful detail about assigned non-lab rooms
            _assigned_nonlab_detail = ""
            if course_allowed_rooms is not None and requires_lab_room:
                _nonlab_names = [
                    f"{getattr(r, 'room_name', None) or f'room_id={r.room_id}'} (is_lab=False, cap={r.capacity})"
                    for r in rooms if r.room_id in course_allowed_rooms and not bool(r.is_lab)
                ]
                if _nonlab_names:
                    _assigned_nonlab_detail = (
                        f"\nNote: course has assigned rooms that are lecture rooms (not labs): {', '.join(_nonlab_names)}."
                        f"\nConsider adding the course to ASP_ALLOW_LAB_IN_LECTURE_ROOM_COURSES or marking the rooms as is_lab=True."
                    )
            solver_run.status = "failed"
            solver_run.error_message = (
                f"No compatible rooms for {_fmt_meeting_name(off, meeting_type)}.\n"
                f"Details: expected_students={expected_students}, requires_lab_room={requires_lab_room}, max_compatible_room_capacity={max_cap}."
                f"{_assigned_nonlab_detail}"
            )
            db.commit()
            db.refresh(solver_run)
            return solver_run

        pairs: list[tuple[int, int]] = []
        total_timeslots = len(timeslots)
        allowed_count = len(allowed_ts_ids)
        forbidden_within_allowed = sum(1 for ts_id in allowed_ts_ids if (prof_id, ts_id) in forbidden_set)
        fixed_allowed = fixed_map.get(prof_id)
        fixed_count = len(fixed_allowed) if fixed_allowed else 0
        locked_ts_part = f", locked_timeslot_id={int(locked_timeslot_id)}" if locked_timeslot_id else ""
        for room in room_candidates:
            for ts in timeslots:
                if ts.timeslot_id not in allowed_ts_ids:
                    continue
                if (prof_id, ts.timeslot_id) in forbidden_set:
                    continue

                sc3_pen = _sc3_penalty_for(ts, room) if optimize_sc3 else 0
                # Duration-aware lectures:
                # - Typical lectures use single timeslots matching required_hours.
                # - For block meetings (required_hours >= 2*base_slot_hours), we schedule a consecutive
                #   double-slot via z variables, so candidate timeslots must match base_slot_hours and
                #   have an adjacent follow-up slot.
                if meeting_type in ("lecture", "lab") and required_hours > 0:
                    if needs_double:
                        if not _dur_matches(ts, float(base_slot_hours)):
                            continue
                        ts1_id = int(ts.timeslot_id)
                        next_ids = adjacent_nexts_pre.get(ts1_id) or []
                        # Filter to successors that keep a true base-slot chain.
                        next_ids = [
                            int(nid)
                            for nid in next_ids
                            if (not prof_id or (prof_id, int(nid)) not in forbidden_set)
                            and (timeslot_by_id.get(int(nid)) is not None)
                            and _dur_matches(timeslot_by_id[int(nid)], float(base_slot_hours))
                        ]
                        if not next_ids:
                            continue
                    else:
                        if not _dur_matches(ts, required_hours):
                            continue

                if meeting_type in ("lecture", "lab") and required_hours > 0 and needs_double:
                    # Add both timeslots so z-variable generation can see the full block.
                    # NOTE: Multiple valid successors can exist when timeslots share the same start.
                    pairs.append((room.room_id, ts1_id))
                    for ts2_id in next_ids:
                        pairs.append((room.room_id, int(ts2_id)))
                else:
                    pairs.append((room.room_id, ts.timeslot_id))

                # Soft preference: if the course has preferred timeslots (non-required), penalize using others.
                if preferred_ids and not required_ids and int(ts.timeslot_id) not in preferred_ids:
                    penalty_nonpreferred[(off_id, meeting_type_label, room.room_id, ts.timeslot_id)] = max(
                        int(penalty_nonpreferred.get((off_id, meeting_type_label, room.room_id, ts.timeslot_id), 0)),
                        5,
                    )

                preferred = preferred_map.get(prof_id)
                if apply_sc1 and preferred and ts.timeslot_id not in preferred:
                    k_sc1 = (off_id, meeting_type_label, room.room_id, ts.timeslot_id)
                    penalty_nonpreferred[k_sc1] = int(sc1_penalty_points)
                    penalty_prof_nonpreferred[k_sc1] = 1

                if optimize_sc3 and sc3_pen > 0:
                    key_sc3 = (off_id, meeting_type_label, room.room_id, ts.timeslot_id)
                    penalty_custodian[key_sc3] = max(int(penalty_custodian.get(key_sc3, 0)), int(sc3_pen))

        if not pairs and required_ids and preferred_ids:
            pairs = []
            for room in room_candidates:
                for ts in timeslots:
                    if ts.timeslot_id not in preferred_ids:
                        continue
                    if (prof_id, ts.timeslot_id) in forbidden_set:
                        continue

                    sc3_pen = _sc3_penalty_for(ts, room) if optimize_sc3 else 0
                    if meeting_type in ("lecture", "lab") and required_hours > 0:
                        if needs_double:
                            if not _dur_matches(ts, float(base_slot_hours)):
                                continue
                            ts1_id = int(ts.timeslot_id)
                            next_ids = adjacent_nexts_pre.get(ts1_id) or []
                            next_ids = [
                                int(nid)
                                for nid in next_ids
                                if (not prof_id or (prof_id, int(nid)) not in forbidden_set)
                                and (timeslot_by_id.get(int(nid)) is not None)
                                and _dur_matches(timeslot_by_id[int(nid)], float(base_slot_hours))
                            ]
                            if not next_ids:
                                continue

                        else:
                            if not _dur_matches(ts, required_hours):
                                continue

                    if meeting_type in ("lecture", "lab") and required_hours > 0 and needs_double:
                        pairs.append((room.room_id, ts1_id))
                        for ts2_id in next_ids:
                            pairs.append((room.room_id, int(ts2_id)))
                    else:
                        pairs.append((room.room_id, ts.timeslot_id))

                    preferred = preferred_map.get(prof_id)
                    if apply_sc1 and preferred and ts.timeslot_id not in preferred:
                        k_sc1 = (off_id, meeting_type_label, room.room_id, ts.timeslot_id)
                        penalty_nonpreferred[k_sc1] = int(sc1_penalty_points)
                        penalty_prof_nonpreferred[k_sc1] = 1

                    if optimize_sc3 and sc3_pen > 0:
                        key_sc3 = (off_id, meeting_type_label, room.room_id, ts.timeslot_id)
                        penalty_custodian[key_sc3] = max(int(penalty_custodian.get(key_sc3, 0)), int(sc3_pen))

        if not pairs:
            solver_run.status = "failed"
            solver_run.error_message = (
                f"No feasible (room, timeslot) options for {_fmt_meeting_name(off, meeting_type)} after applying hard constraints.\n"
                f"Details: required_hours={required_hours}, base_slot_hours={base_slot_hours}, rooms={len(room_candidates)}, timeslots_total={total_timeslots}, timeslots_allowed_by_course={allowed_count}, "
                f"prof_fixed_timeslots={fixed_count}, forbidden_timeslots_within_allowed={forbidden_within_allowed}{locked_ts_part}."
            )
            db.commit()
            db.refresh(solver_run)
            return solver_run

        candidates[mk] = pairs

    _mark_stage("build_candidates")

    model = lp.LpProblem("Scheduling_DB_LP", sense=lp.LpMinimize)
    x: dict[tuple[int, str, int, int], lp.LpVariable] = {}

    y: dict[tuple[int, str, int, int, int], lp.LpVariable] = {}
    y_pattern: dict[tuple[int, str, int, int, int], str] = {}

    z: dict[tuple[int, str, int, int, int], lp.LpVariable] = {}

    meeting_x_vars: dict[tuple[int, str], list[lp.LpVariable]] = {}
    meeting_y_vars: dict[tuple[int, str], list[lp.LpVariable]] = {}
    meeting_z_vars: dict[tuple[int, str], list[lp.LpVariable]] = {}

    x_by_room_ts: dict[tuple[int, int], list[lp.LpVariable]] = {}
    y_by_room_ts: dict[tuple[int, int], list[lp.LpVariable]] = {}
    z_by_room_ts: dict[tuple[int, int], list[lp.LpVariable]] = {}
    # For room/same-timeslot constraints we need BOTH slots of a 2-slot meeting
    x_by_prof_ts: dict[tuple[int, int], list[lp.LpVariable]] = {}
    y_by_prof_ts: dict[tuple[int, int], list[lp.LpVariable]] = {}
    z_by_prof_ts: dict[tuple[int, int], list[lp.LpVariable]] = {}
    x_by_section_ts: dict[tuple[str, int], list[lp.LpVariable]] = {}
    y_by_section_ts: dict[tuple[str, int], list[lp.LpVariable]] = {}
    z_by_section_ts: dict[tuple[str, int], list[lp.LpVariable]] = {}

    # For triplet (no-3-consecutive) constraints we need only the PRIMARY (first) slot
    # of multi-slot meetings to count meetings, not slot-uses.
    # x vars are single-slot so they go in both.
    x_by_prof_ts_primary: dict[tuple[int, int], list[lp.LpVariable]] = {}
    y_by_prof_ts_primary: dict[tuple[int, int], list[lp.LpVariable]] = {}
    z_by_prof_ts_primary: dict[tuple[int, int], list[lp.LpVariable]] = {}
    x_by_section_ts_primary: dict[tuple[str, int], list[lp.LpVariable]] = {}
    y_by_section_ts_primary: dict[tuple[str, int], list[lp.LpVariable]] = {}
    z_by_section_ts_primary: dict[tuple[str, int], list[lp.LpVariable]] = {}

    x_lab_by_prof_ts: dict[tuple[int, int], list[lp.LpVariable]] = {}
    y_lab_by_prof_ts: dict[tuple[int, int], list[lp.LpVariable]] = {}
    z_lab_by_prof_ts: dict[tuple[int, int], list[lp.LpVariable]] = {}
    x_lab_by_section_ts: dict[tuple[str, int], list[lp.LpVariable]] = {}
    y_lab_by_section_ts: dict[tuple[str, int], list[lp.LpVariable]] = {}
    z_lab_by_section_ts: dict[tuple[str, int], list[lp.LpVariable]] = {}

    # Occupancy on the canonical base-slot grid (used for consecutive constraints).
    occ_by_prof_base: dict[tuple[int, int], list[lp.LpVariable]] = {}
    occ_by_section_base: dict[tuple[str, int], list[lp.LpVariable]] = {}
    occ_lab_by_prof_base: dict[tuple[int, int], list[lp.LpVariable]] = {}
    occ_lab_by_section_base: dict[tuple[str, int], list[lp.LpVariable]] = {}

    meeting_needs_consecutive_double: dict[tuple[int, str], bool] = {}
    for mk in meeting_keys:
        req_h = float(meeting_required_hours.get(mk, 0.0) or 0.0)
        meeting_needs_consecutive_double[mk] = _meeting_needs_double(req_h)

    adjacent_nexts: dict[int, list[int]] = {}
    for a, b in adjacent_pairs:
        adjacent_nexts.setdefault(int(a), []).append(int(b))

    def _dedupe_vars(vars_list: list[lp.LpVariable]) -> list[lp.LpVariable]:
        return list(dict.fromkeys(vars_list))

    def _tick_every(stage: str, i: int, *, every: int = 2500) -> bool:
        """Call _tick periodically inside large loops.

        The LP model build can be expensive; without periodic checks, the run can exceed
        the time limit before reaching the next coarse-grained stage boundary.
        """

        try:
            if every <= 0:
                return False
            if i % int(every) != 0:
                return False
        except Exception:
            return False
        return _tick(stage)

    # NOTE: lecture pairing (MW/TTh) is intentionally disabled when using multiple lecture slots.
    # This keeps each lecture slot as exactly one timeslot, so a 5-hour lecture becomes 5 slots.
    pair_candidates: dict[tuple[int, str], list[tuple[int, int, int, str]]] = {}

    _x_var_counter = 0
    for (off_id, mtype), pairs in candidates.items():
        mk = (off_id, mtype)
        base_type = _base_mtype(mtype)
        prof_id = int(meeting_professor.get(mk) or 0)
        section_id = str(meeting_section.get(mk) or "")
        if meeting_needs_consecutive_double.get(mk, False):
            continue
        for room_id, timeslot_id in pairs:
            _x_var_counter += 1
            if _tick_every("build_x_vars", _x_var_counter, every=5000):
                return solver_run
            key = (off_id, mtype, room_id, timeslot_id)
            var = lp.LpVariable(f"x_{off_id}_{mtype}_{room_id}_{timeslot_id}", cat=lp.LpBinary)
            x[key] = var
            meeting_x_vars.setdefault(mk, []).append(var)
            x_by_room_ts.setdefault((int(room_id), int(timeslot_id)), []).append(var)
            if prof_id:
                x_by_prof_ts.setdefault((prof_id, int(timeslot_id)), []).append(var)
                # x is single-slot, so it goes into primary lookup too
                x_by_prof_ts_primary.setdefault((prof_id, int(timeslot_id)), []).append(var)
            if section_id:
                x_by_section_ts.setdefault((section_id, int(timeslot_id)), []).append(var)
                x_by_section_ts_primary.setdefault((section_id, int(timeslot_id)), []).append(var)
            if base_type == "lab":
                if prof_id:
                    x_lab_by_prof_ts.setdefault((prof_id, int(timeslot_id)), []).append(var)
                if section_id:
                    x_lab_by_section_ts.setdefault((section_id, int(timeslot_id)), []).append(var)

            # Base-slot occupancy mapping
            for btid in base_overlaps.get(int(timeslot_id), [int(timeslot_id)]):
                if prof_id:
                    occ_by_prof_base.setdefault((prof_id, int(btid)), []).append(var)
                    if base_type == "lab":
                        occ_lab_by_prof_base.setdefault((prof_id, int(btid)), []).append(var)
                if section_id:
                    occ_by_section_base.setdefault((section_id, int(btid)), []).append(var)
                    if base_type == "lab":
                        occ_lab_by_section_base.setdefault((section_id, int(btid)), []).append(var)

    _y_var_counter = 0
    for mk, pcands in pair_candidates.items():
        off_id, mtype = mk
        prof_id = int(meeting_professor.get(mk) or 0)
        section_id = str(meeting_section.get(mk) or "")
        for room_id, ts1_id, ts2_id, pattern in pcands:
            _y_var_counter += 1
            if _tick_every("build_y_vars", _y_var_counter, every=5000):
                return solver_run
            key = (off_id, mtype, int(room_id), int(ts1_id), int(ts2_id))
            var = lp.LpVariable(f"y_{off_id}_{mtype}_{room_id}_{ts1_id}_{ts2_id}", cat=lp.LpBinary)
            y[key] = var
            y_pattern[key] = str(pattern)
            meeting_y_vars.setdefault(mk, []).append(var)
            y_by_room_ts.setdefault((int(room_id), int(ts1_id)), []).append(var)
            y_by_room_ts.setdefault((int(room_id), int(ts2_id)), []).append(var)
            if prof_id:
                # Both slots for overlap constraints
                y_by_prof_ts.setdefault((prof_id, int(ts1_id)), []).append(var)
                y_by_prof_ts.setdefault((prof_id, int(ts2_id)), []).append(var)
                # Only PRIMARY (first) slot for triplet constraints (count meetings, not slot-uses)
                y_by_prof_ts_primary.setdefault((prof_id, int(ts1_id)), []).append(var)
            if section_id:
                y_by_section_ts.setdefault((section_id, int(ts1_id)), []).append(var)
                y_by_section_ts.setdefault((section_id, int(ts2_id)), []).append(var)
                y_by_section_ts_primary.setdefault((section_id, int(ts1_id)), []).append(var)

            # Base-slot occupancy mapping (both slots)
            for btid in base_overlaps.get(int(ts1_id), [int(ts1_id)]):
                if prof_id:
                    occ_by_prof_base.setdefault((prof_id, int(btid)), []).append(var)
                if section_id:
                    occ_by_section_base.setdefault((section_id, int(btid)), []).append(var)
            for btid in base_overlaps.get(int(ts2_id), [int(ts2_id)]):
                if prof_id:
                    occ_by_prof_base.setdefault((prof_id, int(btid)), []).append(var)
                if section_id:
                    occ_by_section_base.setdefault((section_id, int(btid)), []).append(var)

    _z_var_counter = 0
    for mk in meeting_keys:
        if not meeting_needs_consecutive_double.get(mk, False):
            continue
        off_id, mtype = mk
        off = offering_by_id.get(int(off_id))
        if not off:
            continue
        prof_id = int(meeting_professor.get(mk) or 0)
        section_id = str(meeting_section.get(mk) or "")
        allowed_pairs = candidates.get(mk, []) or []
        allowed_set = {(int(rid), int(tid)) for rid, tid in allowed_pairs}

        for room_id, ts1_id in list(allowed_set):
            ts1 = timeslot_by_id.get(int(ts1_id))
            if ts1 is None or not _dur_matches(ts1, float(base_slot_hours)):
                continue

            for ts2_id in adjacent_nexts.get(int(ts1_id)) or []:
                _z_var_counter += 1
                if _tick_every("build_z_vars", _z_var_counter, every=5000):
                    return solver_run
                ts2 = timeslot_by_id.get(int(ts2_id))
                if ts2 is None or not _dur_matches(ts2, float(base_slot_hours)):
                    continue
                if (int(room_id), int(ts2_id)) not in allowed_set:
                    continue
                if prof_id and ((prof_id, int(ts2_id)) in forbidden_set):
                    continue
                key = (int(off_id), str(mtype), int(room_id), int(ts1_id), int(ts2_id))
                var = lp.LpVariable(f"z_{off_id}_{mtype}_{room_id}_{ts1_id}_{ts2_id}", cat=lp.LpBinary)
                z[key] = var
                meeting_z_vars.setdefault(mk, []).append(var)
                z_by_room_ts.setdefault((int(room_id), int(ts1_id)), []).append(var)
                z_by_room_ts.setdefault((int(room_id), int(ts2_id)), []).append(var)
                if prof_id:
                    # Both slots for overlap constraints
                    z_by_prof_ts.setdefault((prof_id, int(ts1_id)), []).append(var)
                    z_by_prof_ts.setdefault((prof_id, int(ts2_id)), []).append(var)
                    # Only PRIMARY (first) slot for triplet constraints (count meetings, not slot-uses)
                    z_by_prof_ts_primary.setdefault((prof_id, int(ts1_id)), []).append(var)
                if section_id:
                    z_by_section_ts.setdefault((section_id, int(ts1_id)), []).append(var)
                    z_by_section_ts.setdefault((section_id, int(ts2_id)), []).append(var)
                    z_by_section_ts_primary.setdefault((section_id, int(ts1_id)), []).append(var)
                if _base_mtype(mtype) == "lab":
                    if prof_id:
                        z_lab_by_prof_ts.setdefault((prof_id, int(ts1_id)), []).append(var)
                        z_lab_by_prof_ts.setdefault((prof_id, int(ts2_id)), []).append(var)
                    if section_id:
                        z_lab_by_section_ts.setdefault((section_id, int(ts1_id)), []).append(var)
                        z_lab_by_section_ts.setdefault((section_id, int(ts2_id)), []).append(var)

                # Base-slot occupancy mapping (both slots)
                base_type = _base_mtype(mtype)
                for btid in base_overlaps.get(int(ts1_id), [int(ts1_id)]):
                    if prof_id:
                        occ_by_prof_base.setdefault((prof_id, int(btid)), []).append(var)
                        if base_type == "lab":
                            occ_lab_by_prof_base.setdefault((prof_id, int(btid)), []).append(var)
                    if section_id:
                        occ_by_section_base.setdefault((section_id, int(btid)), []).append(var)
                        if base_type == "lab":
                            occ_lab_by_section_base.setdefault((section_id, int(btid)), []).append(var)
                for btid in base_overlaps.get(int(ts2_id), [int(ts2_id)]):
                    if prof_id:
                        occ_by_prof_base.setdefault((prof_id, int(btid)), []).append(var)
                        if base_type == "lab":
                            occ_lab_by_prof_base.setdefault((prof_id, int(btid)), []).append(var)
                    if section_id:
                        occ_by_section_base.setdefault((section_id, int(btid)), []).append(var)
                        if base_type == "lab":
                            occ_lab_by_section_base.setdefault((section_id, int(btid)), []).append(var)

    for mk in meeting_keys:
        vars_for_meeting = (meeting_x_vars.get(mk, []) or []) + (meeting_y_vars.get(mk, []) or []) + (meeting_z_vars.get(mk, []) or [])
        if not vars_for_meeting:
            off_id, meeting_type_label = mk
            off = offering_by_id.get(int(off_id))
            base_type = _base_mtype(meeting_type_label)
            req_h = float(meeting_required_hours.get(mk, 0.0) or 0.0)
            needs_double = bool(meeting_needs_consecutive_double.get(mk, False))
            cand_count = len(candidates.get(mk, []) or [])
            z_count = len(meeting_z_vars.get(mk, []) or [])
            solver_run.status = "failed"
            solver_run.error_message = (
                f"No feasible assignment variables were generated for meeting {mk}.\n"
                f"Details: meeting={_fmt_meeting_name(off, base_type) if off else mk}, required_hours={req_h}, needs_consecutive_double={needs_double}, "
                f"candidate_pairs={cand_count}, z_vars={z_count}."
            )
            db.commit()
            db.refresh(solver_run)
            return solver_run
        model += lp.lpSum(vars_for_meeting) == 1

    # ------------------------------------------------------------------
    # Lab-course room consistency:
    # If a course offering has both lecture and lab components, enforce that ALL lecture
    # meetings and ALL lab meetings use the same room (a laboratory room, by candidates).
    # ------------------------------------------------------------------
    meeting_room_vars: dict[tuple[int, str], dict[int, list[lp.LpVariable]]] = {}

    for (off_id, mtype, room_id, _timeslot_id), var in x.items():
        meeting_room_vars.setdefault((int(off_id), str(mtype)), {}).setdefault(int(room_id), []).append(var)
    for (off_id, mtype, room_id, _t1, _t2), var in y.items():
        meeting_room_vars.setdefault((int(off_id), str(mtype)), {}).setdefault(int(room_id), []).append(var)
    for (off_id, mtype, room_id, _t1, _t2), var in z.items():
        meeting_room_vars.setdefault((int(off_id), str(mtype)), {}).setdefault(int(room_id), []).append(var)

    room_ids_all = [int(r.room_id) for r in rooms]
    _room_link_counter = 0
    for off in offerings:
        _room_link_counter += 1
        if _tick_every("lab_course_room_link", _room_link_counter, every=200):
            return solver_run
        course = off.course
        if not course:
            continue
        has_lab_component = float(getattr(course, "lab_hours", 0) or 0) > 0
        if not has_lab_component:
            continue

        off_id = int(off.offering_id)
        lect_mks = [mk for mk in meeting_keys if int(mk[0]) == off_id and _base_mtype(mk[1]) == "lecture"]
        lab_mks = [mk for mk in meeting_keys if int(mk[0]) == off_id and _base_mtype(mk[1]) == "lab"]
        if not lect_mks or not lab_mks:
            continue

        anchor_mk = lab_mks[0]
        to_link = list(lect_mks) + list(lab_mks[1:])
        for mk in to_link:
            for rid in room_ids_all:
                lhs = lp.lpSum(meeting_room_vars.get(mk, {}).get(int(rid), []) or [])
                rhs = lp.lpSum(meeting_room_vars.get(anchor_mk, {}).get(int(rid), []) or [])
                model += lhs == rhs

    if bool(enforce_6unit_lect_lab_pairing):
        # ------------------------------------------------------------------
        # Generalized Lecture-Lab Pairing Policy
        # Replaces the old 6-unit-specific policy.
        #
        # Rule: If a course has exactly 1 Lecture meeting and 1 Lab meeting,
        # they must be scheduled on paired days (MW / TTh / FriSat) and
        # share the same start time (implied "paired" slots).
        # This prevents the solver from separating the components arbitrarily.
        # ------------------------------------------------------------------
        pair_other_day = {
            "Monday": "Wednesday",
            "Wednesday": "Monday",
            "Tuesday": "Thursday",
            "Thursday": "Tuesday",
            "Friday": "Saturday",
            "Saturday": "Friday",
        }
        if strict_mw_tth_pairing:
            # Strict mode: disallow Fri/Sat pairing for paired-day policies.
            pair_other_day = {
                "Monday": "Wednesday",
                "Wednesday": "Monday",
                "Tuesday": "Thursday",
                "Thursday": "Tuesday",
            }
        ts_info: dict[int, tuple[str, dt_time]] = {}
        for ts in timeslots:
            try:
                ts_info[int(ts.timeslot_id)] = (str(ts.day_of_week), ts.start_time)
            except Exception:
                continue

        # Precompute variable lookups for performance
        x_by_mk: dict[tuple[int, str], list[tuple[int, lp.LpVariable]]] = {}
        for (oid, mt, _rid, tid), var in x.items():
            x_by_mk.setdefault((int(oid), str(mt)), []).append((int(tid), var))

        z_by_mk: dict[tuple[int, str], list[tuple[int, lp.LpVariable]]] = {}
        for (oid, mt, _rid, t1, _t2), var in z.items():
            z_by_mk.setdefault((int(oid), str(mt)), []).append((int(t1), var))

        _policy_counter = 0
        for off in offerings:
            _policy_counter += 1
            if _tick_every("policy_constraints", _policy_counter, every=200):
                return solver_run
            
            # Identify single-lecture + single-lab courses
            lect_mks = [mk for mk in meeting_keys if int(mk[0]) == off.offering_id and _base_mtype(mk[1]) == "lecture"]
            lab_mks = [mk for mk in meeting_keys if int(mk[0]) == off.offering_id and _base_mtype(mk[1]) == "lab"]
            
            if len(lect_mks) != 1 or len(lab_mks) != 1:
                continue

            mk_lect = lect_mks[0]
            mk_lab = lab_mks[0]
            
            # Gather all variables (x and z) for lecture and lab
            # We care about the "Start Time" of the assignment.
            # For x: start time is ts_id.
            # For z: start time is ts1_id.
            
            lect_params = (x_by_mk.get((int(off.offering_id), str(mk_lect[1])), []) + 
                           z_by_mk.get((int(off.offering_id), str(mk_lect[1])), []))
            
            lab_params = (x_by_mk.get((int(off.offering_id), str(mk_lab[1])), []) + 
                          z_by_mk.get((int(off.offering_id), str(mk_lab[1])), []))
            
            if not lect_params or not lab_params:
                continue

            # Optimization: Index Lab variables by (day, start_time) for O(1) lookup
            lab_vars_by_time: dict[tuple[str, dt_time], list[lp.LpVariable]] = {}
            for tid, v in lab_params:
                info = ts_info.get(tid)
                if info:
                    lab_vars_by_time.setdefault(info, []).append(v)

            # Optimization: Index Lecture variables by (day, start_time)
            lect_vars_by_time: dict[tuple[str, dt_time], list[lp.LpVariable]] = {}
            for tid, v in lect_params:
                info = ts_info.get(tid)
                if info:
                    lect_vars_by_time.setdefault(info, []).append(v)

            # lecture -> compatible lab
            for lect_ts1, v_lect in lect_params:
                info = ts_info.get(int(lect_ts1))
                if not info:
                    model += v_lect == 0
                    continue
                day, slot_start = info
                other = pair_other_day.get(day)
                if not other:
                    model += v_lect == 0
                    continue
                
                # Use indexed lookup
                compat = lab_vars_by_time.get((other, slot_start), [])
                
                if relax_hard_constraints:
                    s = lp.LpVariable(f"slack_pair_lect_to_lab_{int(off.offering_id)}_{int(lect_ts1)}", lowBound=0)
                    relax_terms.append(int(RELAX_PENALTY) * s)
                    model += lp.lpSum(compat) + s >= v_lect
                else:
                    model += lp.lpSum(compat) >= v_lect

            # lab -> compatible lecture
            for lab_ts1, v_lab in lab_params:
                info = ts_info.get(int(lab_ts1))
                if not info:
                    model += v_lab == 0
                    continue
                day, slot_start = info
                other = pair_other_day.get(day)
                if not other:
                    model += v_lab == 0
                    continue

                # Use indexed lookup
                compat = lect_vars_by_time.get((other, slot_start), [])

                if relax_hard_constraints:
                    s = lp.LpVariable(f"slack_pair_lab_to_lect_{int(off.offering_id)}_{int(lab_ts1)}", lowBound=0)
                    relax_terms.append(int(RELAX_PENALTY) * s)
                    model += lp.lpSum(compat) + s >= v_lab
                else:
                    model += lp.lpSum(compat) >= v_lab

    if bool(enforce_lecture_day_patterns):
        # ------------------------------------------------------------------
        # Lecture day-pattern constraints (split lectures)
        #
        # Goal:
        # - Preserve classic 2-day pairings for 2-meeting lectures (MW/TTh/FriSat) AND keep
        #   same time block + same room across the two lecture meetings.
        # - Enable 3-day patterns for 3-meeting lectures, including M/T/W for 5-unit splits.
        #
        # This replaces the old y-pair model for multi-meeting lectures.
        # ------------------------------------------------------------------
        lecture_mks_by_off: dict[int, list[tuple[int, str]]] = {}
        for mk in meeting_keys:
            if _base_mtype(mk[1]) != "lecture":
                continue
            lecture_mks_by_off.setdefault(int(mk[0]), []).append(mk)

        # Precompute per-(offering, mk) assignment variables grouped by day/room/timeblock.
        # Only uses x-variables (lectures are always single-slot here).

        # Pre-index x and z vars by (offering_id, meeting_type) to avoid full scans.
        _x_vars_by_mk: dict[tuple[int, str], list[tuple[int, int, object]]] = {}
        for (o, mt, room_id, ts_id), var in x.items():
            _x_vars_by_mk.setdefault((int(o), str(mt)), []).append((int(ts_id), int(room_id), var))
        _z_vars_by_mk: dict[tuple[int, str], list[tuple[int, int, int, object]]] = {}
        for (o, mt, _rid, ts1_id, _ts2_id), var in z.items():
            _z_vars_by_mk.setdefault((int(o), str(mt)), []).append((int(ts1_id), int(_rid), int(_ts2_id), var))

        for off_id, lect_mks in lecture_mks_by_off.items():
            off = offering_by_id.get(int(off_id))
            off_dept = str(getattr(off, "department_id", "") or "").strip().upper()
            hc17_soft_mode = bool(off_dept and off_dept in hc17_exempt_depts and hc17_soft_for_exempt)

            lect_mks = sorted(lect_mks, key=lambda x: str(x[1]))
            n = len(lect_mks)
            patterns = lecture_day_patterns_for_count(n)

            # Enforce strict day pairing (MW/TTh/FriSat) for all 2-meeting lectures.
            # This ensures that split lectures always follow a standard pattern.
            if int(n) == 2 and patterns:
                if strict_mw_tth_pairing:
                     # Global strict mode overrides everything to just MW/TTh (no weekends)
                     patterns = {k: v for k, v in patterns.items() if str(k) in {"MW", "TTh"}}
                else:
                    # Default: Ensure we use the standard set {MW, TTh, FriSat}
                    patterns = {k: v for k, v in patterns.items() if str(k) in {"MW", "TTh", "FriSat"}}
            
            if not patterns:
                continue
            
            if not patterns:
                continue
            # Pattern selection variables (exactly one)
            pat_vars: dict[str, lp.LpVariable] = {}
            for pname in patterns.keys():
                sym = str(pname).replace("-", "_")
                pat_vars[pname] = lp.LpVariable(f"lectpat_{off_id}_{sym}", cat=lp.LpBinary)
            model += lp.lpSum(list(pat_vars.values())) == 1

            # Soft priority: prefer patterns that avoid Saturday (and, optionally, avoid Fri/Sat for 2-day pairings).
            # This nudges the solver toward classic/weekday patterns when multiple are feasible.
            try:
                PAT_PENALTY_INCLUDE_SATURDAY = int(os.getenv("LP_LECTURE_PATTERN_PENALTY_INCLUDE_SATURDAY", "2") or 2)
            except Exception:
                PAT_PENALTY_INCLUDE_SATURDAY = 2
            try:
                PAT_PENALTY_FRI_SAT = int(os.getenv("LP_LECTURE_PATTERN_PENALTY_FRI_SAT", "2") or 2)
            except Exception:
                PAT_PENALTY_FRI_SAT = 2

            if PAT_PENALTY_INCLUDE_SATURDAY > 0 or PAT_PENALTY_FRI_SAT > 0:
                for pname, days in patterns.items():
                    p = 0
                    if PAT_PENALTY_INCLUDE_SATURDAY > 0 and "Saturday" in set(days or set()):
                        p += int(PAT_PENALTY_INCLUDE_SATURDAY)
                    if PAT_PENALTY_FRI_SAT > 0 and str(pname) == "FriSat":
                        p += int(PAT_PENALTY_FRI_SAT)
                    if p > 0:
                        lecture_pattern_terms.append(int(p) * pat_vars[pname])

            # Enforce: each lecture meeting's chosen day must be within selected pattern.
            # sum_bad <= 1 - pat_var, where sum_bad is the sum of x vars that are outside the pattern.
            for mk in lect_mks:
                off_id_mk, mtype_label = mk
                mk_x_entries = _x_vars_by_mk.get((int(off_id_mk), str(mtype_label)), [])
                mk_z_entries = _z_vars_by_mk.get((int(off_id_mk), str(mtype_label)), [])
                for pname, days in patterns.items():
                    bad_vars: list[lp.LpVariable] = []
                    for ts_id, _rid, var in mk_x_entries:
                        ts = timeslot_by_id.get(int(ts_id))
                        if not ts:
                            continue
                        if str(ts.day_of_week) not in days:
                            bad_vars.append(var)
                    # Include z-vars (double-slot blocks) — use ts1 day.
                    for ts1_id, _rid, _ts2_id, var in mk_z_entries:
                        ts1 = timeslot_by_id.get(int(ts1_id))
                        if not ts1:
                            continue
                        if str(ts1.day_of_week) not in days:
                            bad_vars.append(var)
                    if bad_vars:
                        if hc17_soft_mode and int(hc17_exempt_bad_day_penalty) > 0:
                            safe_mt = str(mtype_label).replace("-", "_")
                            safe_pat = str(pname).replace("-", "_")
                            slack_bad = lp.LpVariable(
                                f"slack_hc17_bad_day_{int(off_id)}_{safe_mt}_{safe_pat}",
                                lowBound=0,
                                upBound=1,
                            )
                            model += lp.lpSum(bad_vars) <= 1 - pat_vars[pname] + slack_bad
                            hc17_soft_terms.append(int(hc17_exempt_bad_day_penalty) * slack_bad)
                        else:
                            # Keep lecture day-patterns hard for non-exempt departments.
                            model += lp.lpSum(bad_vars) <= 1 - pat_vars[pname]

            # Enforce distinct days across the lecture meetings (so MW means one on M and one on W).
            days_union: set[str] = set()
            for ds in patterns.values():
                days_union.update(ds)
            for day in sorted(days_union):
                vars_on_day: list[lp.LpVariable] = []
                for mk in lect_mks:
                    off_id_mk, mtype_label = mk
                    for ts_id, _rid, var in _x_vars_by_mk.get((int(off_id_mk), str(mtype_label)), []):
                        ts = timeslot_by_id.get(int(ts_id))
                        if not ts:
                            continue
                        if str(ts.day_of_week) == day:
                            vars_on_day.append(var)
                    # Include z-vars (double-slot blocks) — use ts1 day.
                    for ts1_id, _rid, _ts2_id, var in _z_vars_by_mk.get((int(off_id_mk), str(mtype_label)), []):
                        ts1 = timeslot_by_id.get(int(ts1_id))
                        if not ts1:
                            continue
                        if str(ts1.day_of_week) == day:
                            vars_on_day.append(var)
                if vars_on_day:
                    if hc17_soft_mode and int(hc17_exempt_extra_day_penalty) > 0:
                        safe_day = str(day).replace(" ", "_")
                        slack_day = lp.LpVariable(f"slack_hc17_day_distinct_{int(off_id)}_{safe_day}", lowBound=0, upBound=1)
                        model += lp.lpSum(vars_on_day) <= 1 + slack_day
                        hc17_soft_terms.append(int(hc17_exempt_extra_day_penalty) * slack_day)
                    else:
                        # Keep distinct-day enforcement hard for non-exempt departments.
                        model += lp.lpSum(vars_on_day) <= 1

            # For 2-meeting lectures (classic pair), force same room and same start time.
            # For 3+ meetings (e.g. 3-day split), we enforce same room but allow different start times (requested flexibility).
            if n >= 2 and bool(enforce_lecture_pair_same_room_time):
                # Chain constraint: meeting[i] must match meeting[i+1]
                for i in range(n - 1):
                    mk1 = lect_mks[i]
                    mk2 = lect_mks[i+1]

                    # Same room: for each room_id, usage must match across the two lecture meetings.
                    # Uses pre-built meeting_room_vars index (includes x, y, z vars).
                    room_ids = {int(r.room_id) for r in rooms}
                    for rid in sorted(room_ids):
                        v1 = list(meeting_room_vars.get((int(off_id), str(mk1[1])), {}).get(int(rid), []) or [])
                        v2 = list(meeting_room_vars.get((int(off_id), str(mk2[1])), {}).get(int(rid), []) or [])
                        if v1 or v2:
                            # Keep same-room pairing hard.
                            model += lp.lpSum(v1) == lp.lpSum(v2)

                    # Same start time: match start_time across both meetings.
                    # Only enforce this for 2-meeting splits (classic pairing).
                    # 3-meeting splits are allowed to have different times.
                    if n == 2:
                        # Use pre-built indices instead of scanning all x/z vars.
                        start_times: set[str] = set()
                        mk1_x = _x_vars_by_mk.get((int(off_id), str(mk1[1])), [])
                        mk2_x = _x_vars_by_mk.get((int(off_id), str(mk2[1])), [])
                        mk1_z = _z_vars_by_mk.get((int(off_id), str(mk1[1])), [])
                        mk2_z = _z_vars_by_mk.get((int(off_id), str(mk2[1])), [])
                        for ts_id, _rid, _var in mk1_x + mk2_x:
                            ts = timeslot_by_id.get(int(ts_id))
                            if ts:
                                start_times.add(str(ts.start_time))
                        for ts1_id, _rid, _ts2_id, _var in mk1_z + mk2_z:
                            ts1 = timeslot_by_id.get(int(ts1_id))
                            if ts1:
                                start_times.add(str(ts1.start_time))

                        for st in sorted(start_times):
                            v1 = [var for ts_id, _rid, var in mk1_x
                                  if timeslot_by_id.get(int(ts_id)) and str(timeslot_by_id[int(ts_id)].start_time) == st]
                            v1 += [var for ts1_id, _rid, _ts2_id, var in mk1_z
                                   if timeslot_by_id.get(int(ts1_id)) and str(timeslot_by_id[int(ts1_id)].start_time) == st]
                            v2 = [var for ts_id, _rid, var in mk2_x
                                  if timeslot_by_id.get(int(ts_id)) and str(timeslot_by_id[int(ts_id)].start_time) == st]
                            v2 += [var for ts1_id, _rid, _ts2_id, var in mk2_z
                                   if timeslot_by_id.get(int(ts1_id)) and str(timeslot_by_id[int(ts1_id)].start_time) == st]
                            
                            if v1 or v2:
                                # Keep same-start-time pairing hard.
                                model += lp.lpSum(v1) == lp.lpSum(v2)

            # For 3+ meeting split lectures, strongly prefer one shared start time
            # even though we allow drift for feasibility.
            if n >= 3 and int(lecture_distinct_start_penalty) > 0:
                start_vars_by_label: dict[str, list[lp.LpVariable]] = {}
                for mk in lect_mks:
                    off_id_mk, mtype_label = mk
                    for ts_id, _rid, var in _x_vars_by_mk.get((int(off_id_mk), str(mtype_label)), []):
                        ts = timeslot_by_id.get(int(ts_id))
                        if not ts:
                            continue
                        start_label = str(ts.start_time)
                        start_vars_by_label.setdefault(start_label, []).append(var)
                    for ts1_id, _rid, _ts2_id, var in _z_vars_by_mk.get((int(off_id_mk), str(mtype_label)), []):
                        ts1 = timeslot_by_id.get(int(ts1_id))
                        if not ts1:
                            continue
                        start_label = str(ts1.start_time)
                        start_vars_by_label.setdefault(start_label, []).append(var)

                for start_label, vars_for_start in sorted(start_vars_by_label.items()):
                    if not vars_for_start:
                        continue
                    safe_label = str(start_label).replace(":", "").replace(" ", "_")
                    use_var = lp.LpVariable(f"lectstartuse_{off_id}_{safe_label}", cat=lp.LpBinary)
                    for var in vars_for_start:
                        model += use_var >= var
                    lecture_start_compact_terms.append(int(lecture_distinct_start_penalty) * use_var)

    for room in rooms:
        rid = int(room.room_id)
        for ts in timeslots:
            tid = int(ts.timeslot_id)
            vars_for_room_ts = (x_by_room_ts.get((rid, tid), []) or []) + (y_by_room_ts.get((rid, tid), []) or []) + (z_by_room_ts.get((rid, tid), []) or [])
            if vars_for_room_ts:
                model += lp.lpSum(vars_for_room_ts) <= 1
        for t1_id, t2_id in overlap_pairs:
            vars_for_room_overlap = (x_by_room_ts.get((rid, int(t1_id)), []) or []) + (x_by_room_ts.get((rid, int(t2_id)), []) or [])
            vars_for_room_overlap += (y_by_room_ts.get((rid, int(t1_id)), []) or []) + (y_by_room_ts.get((rid, int(t2_id)), []) or [])
            vars_for_room_overlap += (z_by_room_ts.get((rid, int(t1_id)), []) or []) + (z_by_room_ts.get((rid, int(t2_id)), []) or [])
            vars_for_room_overlap = _dedupe_vars(vars_for_room_overlap)
            if vars_for_room_overlap:
                model += lp.lpSum(vars_for_room_overlap) <= 1

    prof_ids = {int(pid) for pid in meeting_professor.values() if pid is not None}
    for prof_id in prof_ids:
        for ts in timeslots:
            tid = int(ts.timeslot_id)
            vars_for_prof_ts = (x_by_prof_ts.get((prof_id, tid), []) or []) + (y_by_prof_ts.get((prof_id, tid), []) or []) + (z_by_prof_ts.get((prof_id, tid), []) or [])
            if vars_for_prof_ts:
                model += lp.lpSum(vars_for_prof_ts) <= 1
        for t1_id, t2_id in overlap_pairs:
            vars_for_prof_overlap = (x_by_prof_ts.get((prof_id, int(t1_id)), []) or []) + (x_by_prof_ts.get((prof_id, int(t2_id)), []) or [])
            vars_for_prof_overlap += (y_by_prof_ts.get((prof_id, int(t1_id)), []) or []) + (y_by_prof_ts.get((prof_id, int(t2_id)), []) or [])
            vars_for_prof_overlap += (z_by_prof_ts.get((prof_id, int(t1_id)), []) or []) + (z_by_prof_ts.get((prof_id, int(t2_id)), []) or [])
            vars_for_prof_overlap = _dedupe_vars(vars_for_prof_overlap)
            if vars_for_prof_overlap:
                model += lp.lpSum(vars_for_prof_overlap) <= 1

    sections = {str(s) for s in meeting_section.values() if str(s).strip()}
    # HC18: Prevent section overlap (students can't attend two classes at once).
    # Enforce both:
    # 1) same-timeslot: no more than one meeting in a section per timeslot
    # 2) overlapping-timeslots: also forbid overlaps for mixed-duration grids
    for section_id in sorted(sections):
        sid = str(section_id)
        for ts in timeslots:
            tid = int(ts.timeslot_id)
            vars_for_section_ts = (x_by_section_ts.get((sid, tid), []) or [])
            vars_for_section_ts += (y_by_section_ts.get((sid, tid), []) or [])
            vars_for_section_ts += (z_by_section_ts.get((sid, tid), []) or [])
            if vars_for_section_ts:
                model += lp.lpSum(vars_for_section_ts) <= 1

        for t1_id, t2_id in overlap_pairs:
            vars_for_section_overlap = (x_by_section_ts.get((sid, int(t1_id)), []) or []) + (x_by_section_ts.get((sid, int(t2_id)), []) or [])
            vars_for_section_overlap += (y_by_section_ts.get((sid, int(t1_id)), []) or []) + (y_by_section_ts.get((sid, int(t2_id)), []) or [])
            vars_for_section_overlap += (z_by_section_ts.get((sid, int(t1_id)), []) or []) + (z_by_section_ts.get((sid, int(t2_id)), []) or [])
            vars_for_section_overlap = _dedupe_vars(vars_for_section_overlap)
            if vars_for_section_overlap:
                model += lp.lpSum(vars_for_section_overlap) <= 1

    # HC7: No 3 consecutive classes for professors (paper hard)
    # Count BASE-slot occupancy (matches ASP assign/4 semantics for multi-slot meetings).
    for prof_id in prof_ids:
        for t1_id, t2_id, t3_id in triplets:
            vars_for_prof_triplet = (occ_by_prof_base.get((prof_id, int(t1_id)), []) or [])
            vars_for_prof_triplet += (occ_by_prof_base.get((prof_id, int(t2_id)), []) or [])
            vars_for_prof_triplet += (occ_by_prof_base.get((prof_id, int(t3_id)), []) or [])
            vars_for_prof_triplet = _dedupe_vars(vars_for_prof_triplet)
            if vars_for_prof_triplet:
                if relax_hard_constraints:
                    s = lp.LpVariable(f"slack_hc7_prof_{prof_id}_{int(t1_id)}_{int(t2_id)}_{int(t3_id)}", lowBound=0)
                    relax_terms.append(int(RELAX_PENALTY) * s)
                    model += lp.lpSum(vars_for_prof_triplet) <= 2 + s
                else:
                    model += lp.lpSum(vars_for_prof_triplet) <= 2

    # HC8: No 3 consecutive classes for sections (paper hard)
    # Count BASE-slot occupancy (matches ASP assign/4 semantics).
    for section_id in sections:
        sid = str(section_id)
        for t1_id, t2_id, t3_id in triplets:
            vars_for_section_triplet = (occ_by_section_base.get((sid, int(t1_id)), []) or [])
            vars_for_section_triplet += (occ_by_section_base.get((sid, int(t2_id)), []) or [])
            vars_for_section_triplet += (occ_by_section_base.get((sid, int(t3_id)), []) or [])
            vars_for_section_triplet = _dedupe_vars(vars_for_section_triplet)
            if vars_for_section_triplet:
                if relax_hard_constraints:
                    s = lp.LpVariable(f"slack_hc8_sect_{sid}_{int(t1_id)}_{int(t2_id)}_{int(t3_id)}", lowBound=0)
                    relax_terms.append(int(RELAX_PENALTY) * s)
                    model += lp.lpSum(vars_for_section_triplet) <= 2 + s
                else:
                    model += lp.lpSum(vars_for_section_triplet) <= 2

    # ------------------------------------------------------------------
    # HC7/HC8 (strict interpretation): No 3 consecutive MEETINGS by actual
    # time blocks (catches Lecture-Lab-Lecture, etc.).
    #
    # Why: base-slot occupancy can miss some mixed-duration patterns depending
    # on the timeslot grid and how meetings span base slots.
    # ------------------------------------------------------------------
    blocks_by_prof_day: dict[tuple[int, str], dict[tuple[dt_time, dt_time], list[lp.LpVariable]]] = {}
    blocks_by_section_day: dict[tuple[str, str], dict[tuple[dt_time, dt_time], list[lp.LpVariable]]] = {}
    lab_blocks_by_prof_day: dict[tuple[int, str], dict[tuple[dt_time, dt_time], list[lp.LpVariable]]] = {}
    lab_blocks_by_section_day: dict[tuple[str, str], dict[tuple[dt_time, dt_time], list[lp.LpVariable]]] = {}

    def _add_block_for_prof(prof_id: int, day: str, st: dt_time, et: dt_time, var: lp.LpVariable) -> None:
        blocks_by_prof_day.setdefault((int(prof_id), str(day)), {}).setdefault((st, et), []).append(var)

    def _add_block_for_section(section_id: str, day: str, st: dt_time, et: dt_time, var: lp.LpVariable) -> None:
        blocks_by_section_day.setdefault((str(section_id), str(day)), {}).setdefault((st, et), []).append(var)

    def _add_lab_block_for_prof(prof_id: int, day: str, st: dt_time, et: dt_time, var: lp.LpVariable) -> None:
        lab_blocks_by_prof_day.setdefault((int(prof_id), str(day)), {}).setdefault((st, et), []).append(var)

    def _add_lab_block_for_section(section_id: str, day: str, st: dt_time, et: dt_time, var: lp.LpVariable) -> None:
        lab_blocks_by_section_day.setdefault((str(section_id), str(day)), {}).setdefault((st, et), []).append(var)

    # x-vars: one block
    for (off_id, mtype, _room_id, ts_id), var in x.items():
        mk = (int(off_id), str(mtype))
        ts = timeslot_by_id.get(int(ts_id))
        if not ts:
            continue
        day = str(ts.day_of_week)
        st = ts.start_time
        et = ts.end_time
        prof_id = meeting_professor.get(mk)
        is_lab_block = _base_mtype(str(mtype)) == "lab"
        if prof_id is not None:
            _add_block_for_prof(int(prof_id), day, st, et, var)
            if is_lab_block:
                _add_lab_block_for_prof(int(prof_id), day, st, et, var)
        sid = str(meeting_section.get(mk) or "")
        if sid:
            _add_block_for_section(sid, day, st, et, var)
            if is_lab_block:
                _add_lab_block_for_section(sid, day, st, et, var)

    # y-vars: two separate blocks (same decision variable)
    for (off_id, mtype, _room_id, ts1_id, ts2_id), var in y.items():
        mk = (int(off_id), str(mtype))
        ts1 = timeslot_by_id.get(int(ts1_id))
        ts2 = timeslot_by_id.get(int(ts2_id))
        prof_id = meeting_professor.get(mk)
        sid = str(meeting_section.get(mk) or "")
        is_lab_block = _base_mtype(str(mtype)) == "lab"
        if ts1:
            day1 = str(ts1.day_of_week)
            if prof_id is not None:
                _add_block_for_prof(int(prof_id), day1, ts1.start_time, ts1.end_time, var)
                if is_lab_block:
                    _add_lab_block_for_prof(int(prof_id), day1, ts1.start_time, ts1.end_time, var)
            if sid:
                _add_block_for_section(sid, day1, ts1.start_time, ts1.end_time, var)
                if is_lab_block:
                    _add_lab_block_for_section(sid, day1, ts1.start_time, ts1.end_time, var)
        if ts2:
            day2 = str(ts2.day_of_week)
            if prof_id is not None:
                _add_block_for_prof(int(prof_id), day2, ts2.start_time, ts2.end_time, var)
                if is_lab_block:
                    _add_lab_block_for_prof(int(prof_id), day2, ts2.start_time, ts2.end_time, var)
            if sid:
                _add_block_for_section(sid, day2, ts2.start_time, ts2.end_time, var)
                if is_lab_block:
                    _add_lab_block_for_section(sid, day2, ts2.start_time, ts2.end_time, var)

    # z-vars: one merged block spanning two adjacent base slots
    for (off_id, mtype, _room_id, ts1_id, ts2_id), var in z.items():
        mk = (int(off_id), str(mtype))
        ts1 = timeslot_by_id.get(int(ts1_id))
        ts2 = timeslot_by_id.get(int(ts2_id))
        if not ts1 or not ts2:
            continue
        if str(ts1.day_of_week) != str(ts2.day_of_week):
            continue
        day = str(ts1.day_of_week)
        st = ts1.start_time
        et = ts2.end_time
        prof_id = meeting_professor.get(mk)
        is_lab_block = _base_mtype(str(mtype)) == "lab"
        if prof_id is not None:
            _add_block_for_prof(int(prof_id), day, st, et, var)
            if is_lab_block:
                _add_lab_block_for_prof(int(prof_id), day, st, et, var)
        sid = str(meeting_section.get(mk) or "")
        if sid:
            _add_block_for_section(sid, day, st, et, var)
            if is_lab_block:
                _add_lab_block_for_section(sid, day, st, et, var)

    def _tname(t: dt_time) -> str:
        return str(t).replace(":", "")

    def _block_minutes(st: dt_time, et: dt_time) -> int:
        return (int(et.hour) * 60 + int(et.minute)) - (int(st.hour) * 60 + int(st.minute))

    def _add_no3_consecutive_constraints(
        problem: lp.LpProblem,
        *,
        label: str,
        blocks_by_entity_day: dict[tuple[object, str], dict[tuple[dt_time, dt_time], list[lp.LpVariable]]],
        limit: int,
    ) -> None:
        for (entity_id, day), blocks in blocks_by_entity_day.items():
            if not blocks:
                continue

            start_index: dict[dt_time, list[tuple[dt_time, dt_time]]] = {}
            for (st, et) in blocks.keys():
                start_index.setdefault(st, []).append((st, et))

            for (st1, et1), v1 in blocks.items():
                for (st2, et2) in start_index.get(et1, []) or []:
                    v2 = blocks.get((st2, et2), []) or []
                    for (st3, et3) in start_index.get(et2, []) or []:
                        v3 = blocks.get((st3, et3), []) or []
                        vv = _dedupe_vars(list(v1) + list(v2) + list(v3))
                        if not vv:
                            continue
                        if relax_hard_constraints:
                            s = lp.LpVariable(
                                f"slack_{label}_{str(entity_id)}_{str(day)}_{_tname(st1)}{_tname(et1)}_{_tname(st2)}{_tname(et2)}_{_tname(st3)}{_tname(et3)}",
                                lowBound=0,
                            )
                            relax_terms.append(int(RELAX_PENALTY) * s)
                            problem += lp.lpSum(vv) <= int(limit) + s
                        else:
                            problem += lp.lpSum(vv) <= int(limit)

    # Apply strict no-3-meetings constraints
    _add_no3_consecutive_constraints(model, label="hc7_meet", blocks_by_entity_day=blocks_by_prof_day, limit=2)
    _add_no3_consecutive_constraints(model, label="hc8_meet", blocks_by_entity_day=blocks_by_section_day, limit=2)

    # ------------------------------------------------------------------
    # Unified Lab Multi-Meeting Pairing (day pattern + same time block)
    #
    # For any offering with 2+ lab meetings of equal duration, enforce:
    #   1. Day pattern: labs land on a valid day combination (MW/TTh/FriSat for 2, etc.)
    #   2. Distinct days: at most one lab meeting per day
    #   3. Same time block: all lab meetings share the same (start_time, end_time)
    # ------------------------------------------------------------------
    if bool(enforce_lab_pair_by_count):
        lab_meeting_block_vars: dict[tuple[int, str], list[tuple[str, dt_time, dt_time, lp.LpVariable]]] = {}

        for (off_id, mtype, _room_id, ts_id), var in x.items():
            if _base_mtype(str(mtype)) != "lab":
                continue
            ts = timeslot_by_id.get(int(ts_id))
            if not ts:
                continue
            lab_meeting_block_vars.setdefault((int(off_id), str(mtype)), []).append(
                (str(ts.day_of_week), ts.start_time, ts.end_time, var)
            )

        for (off_id, mtype, _room_id, ts1_id, ts2_id), var in z.items():
            if _base_mtype(str(mtype)) != "lab":
                continue
            ts1 = timeslot_by_id.get(int(ts1_id))
            ts2 = timeslot_by_id.get(int(ts2_id))
            if not ts1 or not ts2:
                continue
            if str(ts1.day_of_week) != str(ts2.day_of_week):
                continue
            lab_meeting_block_vars.setdefault((int(off_id), str(mtype)), []).append(
                (str(ts1.day_of_week), ts1.start_time, ts2.end_time, var)
            )

        for off in offerings:
            off_id = int(off.offering_id)
            lab_mks = sorted(
                [mk for mk in meeting_keys if int(mk[0]) == off_id and _base_mtype(mk[1]) == "lab"],
                key=lambda mkk: str(mkk[1]),
            )
            n_labs = len(lab_mks)
            if n_labs < 2:
                continue

            # Only apply to equal-duration lab meetings (unified lab_multi semantics).
            durations = [float(meeting_required_hours.get(mk, 0.0) or 0.0) for mk in lab_mks]
            if not all(abs(d - durations[0]) < 0.01 for d in durations):
                continue

            patterns = lab_day_patterns_for_count(n_labs)

            # --- Day-pattern constraints ---
            if patterns:
                pat_vars: dict[str, lp.LpVariable] = {}
                for pname in patterns.keys():
                    sym = str(pname).replace("-", "_")
                    pat_vars[pname] = lp.LpVariable(f"labpat_{off_id}_{sym}", cat=lp.LpBinary)
                model += lp.lpSum(list(pat_vars.values())) == 1

                # Enforce: each lab meeting's day must be within the selected pattern.
                for mk in lab_mks:
                    opts = lab_meeting_block_vars.get((int(mk[0]), str(mk[1])), []) or []
                    for pname, days in patterns.items():
                        bad_vars: list[lp.LpVariable] = []
                        for day, _st, _et, var in opts:
                            if day not in days:
                                bad_vars.append(var)
                        if bad_vars:
                            model += lp.lpSum(bad_vars) <= 1 - pat_vars[pname]

                # Enforce distinct days (at most one lab meeting per day).
                days_union: set[str] = set()
                for ds in patterns.values():
                    days_union.update(ds)
                for day in sorted(days_union):
                    vars_on_day: list[lp.LpVariable] = []
                    for mk in lab_mks:
                        opts = lab_meeting_block_vars.get((int(mk[0]), str(mk[1])), []) or []
                        for d, _st, _et, var in opts:
                            if d == day:
                                vars_on_day.append(var)
                    if vars_on_day:
                        model += lp.lpSum(vars_on_day) <= 1

            # --- Same time block constraints (bidirectional compatibility) ---
            for i in range(n_labs):
                for j in range(i + 1, n_labs):
                    mk_a = (int(lab_mks[i][0]), str(lab_mks[i][1]))
                    mk_b = (int(lab_mks[j][0]), str(lab_mks[j][1]))
                    opts_a = lab_meeting_block_vars.get(mk_a, []) or []
                    opts_b = lab_meeting_block_vars.get(mk_b, []) or []
                    if not opts_a or not opts_b:
                        continue

                    b_index: dict[tuple[dt_time, dt_time], list[lp.LpVariable]] = {}
                    for _d, st_b, et_b, v_b in opts_b:
                        b_index.setdefault((st_b, et_b), []).append(v_b)

                    for _d, st_a, et_a, v_a in opts_a:
                        compat = b_index.get((st_a, et_a), []) or []
                        if relax_hard_constraints:
                            s = lp.LpVariable(
                                f"slack_labpaircnt_{off_id}_{str(mk_a[1])}_{str(mk_b[1])}_{_tname(st_a)}{_tname(et_a)}",
                                lowBound=0,
                            )
                            relax_terms.append(int(RELAX_PENALTY) * s)
                            model += lp.lpSum(compat) + s >= v_a
                        else:
                            model += lp.lpSum(compat) >= v_a

                    a_index: dict[tuple[dt_time, dt_time], list[lp.LpVariable]] = {}
                    for _d, st_a, et_a, v_a in opts_a:
                        a_index.setdefault((st_a, et_a), []).append(v_a)

                    for _d, st_b, et_b, v_b in opts_b:
                        compat = a_index.get((st_b, et_b), []) or []
                        if relax_hard_constraints:
                            s = lp.LpVariable(
                                f"slack_labpaircnt_{off_id}_{str(mk_b[1])}_{str(mk_a[1])}_{_tname(st_b)}{_tname(et_b)}",
                                lowBound=0,
                            )
                            relax_terms.append(int(RELAX_PENALTY) * s)
                            model += lp.lpSum(compat) + s >= v_b
                        else:
                            model += lp.lpSum(compat) >= v_b

    # Soft preference: keep multi-lab offerings compact on as few distinct days as possible.
    # For large lab loads (9h/12h), avoid a strong one-day bias because those offerings
    # now have explicit layout preferences below.
    if int(lab_compact_days_penalty) > 0 or int(lab_9h_one_day_penalty) > 0:
        for off in offerings:
            off_id = int(off.offering_id)
            lab_mks = [mk for mk in meeting_keys if int(mk[0]) == off_id and _base_mtype(mk[1]) == "lab"]
            if len(lab_mks) < 2:
                continue

            total_lab_hours = sum(float(meeting_required_hours.get(mk, 0.0) or 0.0) for mk in lab_mks)
            per_day_penalty = int(lab_compact_days_penalty)
            if float(total_lab_hours) >= 9.0 - 1e-6 and int(lab_9h_one_day_penalty) > 0:
                per_day_penalty = int(lab_9h_one_day_penalty)
            if per_day_penalty <= 0:
                continue

            lab_vars_by_day: dict[str, list[lp.LpVariable]] = {}
            for mk in lab_mks:
                off_id_mk, mtype_label = mk
                for (o, mt, _rid, ts_id), var in x.items():
                    if int(o) != int(off_id_mk) or str(mt) != str(mtype_label):
                        continue
                    ts = timeslot_by_id.get(int(ts_id))
                    if not ts:
                        continue
                    lab_vars_by_day.setdefault(str(ts.day_of_week), []).append(var)
                for (o, mt, _rid, ts1_id, _ts2_id), var in z.items():
                    if int(o) != int(off_id_mk) or str(mt) != str(mtype_label):
                        continue
                    ts1 = timeslot_by_id.get(int(ts1_id))
                    if not ts1:
                        continue
                    lab_vars_by_day.setdefault(str(ts1.day_of_week), []).append(var)

            for day_label, vars_for_day in sorted(lab_vars_by_day.items()):
                if not vars_for_day:
                    continue
                safe_day = str(day_label).replace(" ", "_")
                use_var = lp.LpVariable(f"labdayuse_{off_id}_{safe_day}", cat=lp.LpBinary)
                for var in vars_for_day:
                    model += use_var >= var
                lab_compact_day_terms.append(int(per_day_penalty) * use_var)

    # Preferred layouts for large 3-hour lab loads:
    # - 9h: prefer M/W/F same-start; accept T/Th/Sat same-start; same-day stacking remains allowed.
    # - 12h: prefer MW or TTh mirrored pairs; allow Fri/Sat mirrored pairs.
    if any(
        int(v) > 0
        for v in (
            lab_9h_mwf_reward,
            lab_9h_tthsat_reward,
            lab_12h_weekpair_reward,
            lab_12h_frisat_reward,
        )
    ):
        day_rank = {
            "Monday": 1,
            "Tuesday": 2,
            "Wednesday": 3,
            "Thursday": 4,
            "Friday": 5,
            "Saturday": 6,
            "Sunday": 7,
        }

        def _near_hours(a: float, b: float, tol: float = 1e-6) -> bool:
            return abs(float(a) - float(b)) <= tol

        for off in offerings:
            off_id = int(off.offering_id)
            lab_mks = [mk for mk in meeting_keys if int(mk[0]) == off_id and _base_mtype(mk[1]) == "lab"]
            if len(lab_mks) < 3:
                continue

            lab_hours = [float(meeting_required_hours.get(mk, 0.0) or 0.0) for mk in lab_mks]
            total_lab_hours = sum(lab_hours)
            if not lab_hours or any(not _near_hours(h, 3.0) for h in lab_hours):
                continue

            pattern_reward_map: dict[str, int] = {}
            pattern_counts: dict[str, dict[str, int]] = {}
            if len(lab_mks) == 3 and _near_hours(total_lab_hours, 9.0):
                pattern_reward_map = {
                    "MWF": int(lab_9h_mwf_reward),
                    "TThSat": int(lab_9h_tthsat_reward),
                }
                pattern_counts = {
                    "MWF": {"Monday": 1, "Wednesday": 1, "Friday": 1},
                    "TThSat": {"Tuesday": 1, "Thursday": 1, "Saturday": 1},
                }
            elif len(lab_mks) == 4 and _near_hours(total_lab_hours, 12.0):
                pattern_reward_map = {
                    "MW": int(lab_12h_weekpair_reward),
                    "TTh": int(lab_12h_weekpair_reward),
                    "FriSat": int(lab_12h_frisat_reward),
                }
                pattern_counts = {
                    "MW": {"Monday": 2, "Wednesday": 2},
                    "TTh": {"Tuesday": 2, "Thursday": 2},
                    "FriSat": {"Friday": 2, "Saturday": 2},
                }
            else:
                continue

            vars_by_day: dict[str, list[lp.LpVariable]] = {}
            vars_by_day_start: dict[tuple[str, str], list[lp.LpVariable]] = {}
            start_labels: set[str] = set()

            for mk in lab_mks:
                off_id_mk, mtype_label = mk
                for (o, mt, _rid, ts_id), var in x.items():
                    if int(o) != int(off_id_mk) or str(mt) != str(mtype_label):
                        continue
                    ts = timeslot_by_id.get(int(ts_id))
                    if not ts:
                        continue
                    day_label = str(ts.day_of_week)
                    start_label = str(ts.start_time)
                    vars_by_day.setdefault(day_label, []).append(var)
                    vars_by_day_start.setdefault((day_label, start_label), []).append(var)
                    start_labels.add(start_label)
                for (o, mt, _rid, ts1_id, ts2_id), var in z.items():
                    if int(o) != int(off_id_mk) or str(mt) != str(mtype_label):
                        continue
                    ts1 = timeslot_by_id.get(int(ts1_id))
                    ts2 = timeslot_by_id.get(int(ts2_id))
                    if not ts1 or not ts2:
                        continue
                    if str(ts1.day_of_week) != str(ts2.day_of_week):
                        continue
                    day_label = str(ts1.day_of_week)
                    start_label = str(ts1.start_time)
                    vars_by_day.setdefault(day_label, []).append(var)
                    vars_by_day_start.setdefault((day_label, start_label), []).append(var)
                    start_labels.add(start_label)

            if not vars_by_day:
                continue

            all_days = sorted(vars_by_day.keys(), key=lambda d: day_rank.get(str(d), 99))
            big_m = max(1, len(lab_mks))
            for pattern_name, day_counts in pattern_counts.items():
                reward = int(pattern_reward_map.get(pattern_name, 0))
                if reward <= 0:
                    continue
                pat_var = lp.LpVariable(f"largelabpat_{off_id}_{pattern_name}", cat=lp.LpBinary)

                for day_label in all_days:
                    day_expr = lp.lpSum(vars_by_day.get(day_label, []) or [])
                    required_count = int(day_counts.get(day_label, 0))
                    model += day_expr >= int(required_count) * pat_var
                    model += day_expr <= int(required_count) + int(big_m) * (1 - pat_var)

                pattern_days = sorted(day_counts.keys(), key=lambda d: day_rank.get(str(d), 99))
                for start_label in sorted(start_labels):
                    if len(pattern_days) >= 2:
                        ref_expr = lp.lpSum(vars_by_day_start.get((pattern_days[0], start_label), []) or [])
                        for other_day in pattern_days[1:]:
                            other_expr = lp.lpSum(vars_by_day_start.get((other_day, start_label), []) or [])
                            model += ref_expr - other_expr <= int(big_m) * (1 - pat_var)
                            model += other_expr - ref_expr <= int(big_m) * (1 - pat_var)

                lab_layout_terms.append((-int(reward)) * pat_var)

    # HC20: For sections, two 3-hour meetings must not be back-to-back.
    # Keep this aligned with the validator/manual-upload semantics of
    # "consecutive 3-hour classes".
    for (sid, day), blocks in blocks_by_section_day.items():
        if not blocks:
            continue
        for (st1, et1), v1 in blocks.items():
            if _block_minutes(st1, et1) != 180:
                continue
            for (st2, et2), v2 in blocks.items():
                if (st1, et1) == (st2, et2):
                    continue
                if _block_minutes(st2, et2) != 180:
                    continue
                # Only check forward-in-time pair once per day.
                if (int(st2.hour) * 60 + int(st2.minute)) <= (int(st1.hour) * 60 + int(st1.minute)):
                    continue
                if st2 != et1:
                    continue
                vv = _dedupe_vars(list(v1) + list(v2))
                if not vv:
                    continue
                if relax_hard_constraints:
                    s = lp.LpVariable(
                        f"slack_hc20_sect_{sid}_{str(day)}_{_tname(st1)}{_tname(et1)}_{_tname(st2)}{_tname(et2)}",
                        lowBound=0,
                    )
                    relax_terms.append(int(RELAX_PENALTY) * s)
                    model += lp.lpSum(vv) <= 1 + s
                else:
                    model += lp.lpSum(vv) <= 1

    # HC9 (strict interpretation): No two consecutive LAB meetings by actual time blocks.
    # This mirrors validator behavior and catches mixed-duration cases that the base-slot
    # occupancy approximation can miss.
    for (prof_id, day), blocks in lab_blocks_by_prof_day.items():
        if not blocks:
            continue
        start_index: dict[dt_time, list[tuple[dt_time, dt_time]]] = {}
        for (st, et) in blocks.keys():
            start_index.setdefault(st, []).append((st, et))

        for (st1, et1), v1 in blocks.items():
            for (st2, et2) in start_index.get(et1, []) or []:
                v2 = blocks.get((st2, et2), []) or []
                vv = _dedupe_vars(list(v1) + list(v2))
                if not vv:
                    continue
                if relax_hard_constraints:
                    s = lp.LpVariable(
                        f"slack_hc9_meet_prof_{prof_id}_{str(day)}_{_tname(st1)}{_tname(et1)}_{_tname(st2)}{_tname(et2)}",
                        lowBound=0,
                    )
                    relax_terms.append(int(RELAX_PENALTY) * s)
                    model += lp.lpSum(vv) <= 1 + s
                else:
                    model += lp.lpSum(vv) <= 1

    for (sid, day), blocks in lab_blocks_by_section_day.items():
        if not blocks:
            continue
        start_index: dict[dt_time, list[tuple[dt_time, dt_time]]] = {}
        for (st, et) in blocks.keys():
            start_index.setdefault(st, []).append((st, et))

        for (st1, et1), v1 in blocks.items():
            for (st2, et2) in start_index.get(et1, []) or []:
                v2 = blocks.get((st2, et2), []) or []
                vv = _dedupe_vars(list(v1) + list(v2))
                if not vv:
                    continue
                if relax_hard_constraints:
                    s = lp.LpVariable(
                        f"slack_hc9_meet_sect_{sid}_{str(day)}_{_tname(st1)}{_tname(et1)}_{_tname(st2)}{_tname(et2)}",
                        lowBound=0,
                    )
                    relax_terms.append(int(RELAX_PENALTY) * s)
                    model += lp.lpSum(vv) <= 1 + s
                else:
                    model += lp.lpSum(vv) <= 1

    # HC9: No 2 consecutive labs for professors (paper hard)
    for prof_id in prof_ids:
        for t1_id, t2_id in adjacent_pairs:
            vars_for_lab_pair = (occ_lab_by_prof_base.get((prof_id, int(t1_id)), []) or [])
            vars_for_lab_pair += (occ_lab_by_prof_base.get((prof_id, int(t2_id)), []) or [])
            vars_for_lab_pair = _dedupe_vars(vars_for_lab_pair)
            if vars_for_lab_pair:
                if relax_hard_constraints:
                    s = lp.LpVariable(f"slack_hc9_prof_{prof_id}_{int(t1_id)}_{int(t2_id)}", lowBound=0)
                    relax_terms.append(int(RELAX_PENALTY) * s)
                    model += lp.lpSum(vars_for_lab_pair) <= 1 + s
                else:
                    model += lp.lpSum(vars_for_lab_pair) <= 1

    # HC9: No 2 consecutive labs for sections (paper hard)
    for section_id in sections:
        sid = str(section_id)
        for t1_id, t2_id in adjacent_pairs:
            vars_for_lab_pair = (occ_lab_by_section_base.get((sid, int(t1_id)), []) or [])
            vars_for_lab_pair += (occ_lab_by_section_base.get((sid, int(t2_id)), []) or [])
            vars_for_lab_pair = _dedupe_vars(vars_for_lab_pair)
            if vars_for_lab_pair:
                if relax_hard_constraints:
                    s = lp.LpVariable(f"slack_hc9_sect_{sid}_{int(t1_id)}_{int(t2_id)}", lowBound=0)
                    relax_terms.append(int(RELAX_PENALTY) * s)
                    model += lp.lpSum(vars_for_lab_pair) <= 1 + s
                else:
                    model += lp.lpSum(vars_for_lab_pair) <= 1

    # Policy: No two 3-hour meetings back-to-back for the same section.
    # Implemented on the base-slot grid: a 3h meeting spans k base slots where k = 3/base_slot_hours.
    try:
        _slots_per_3h = float(3.0) / float(base_slot_hours)
        slots_per_3h = int(round(_slots_per_3h))
        if abs(float(slots_per_3h) - float(_slots_per_3h)) > 0.05 or slots_per_3h <= 0:
            slots_per_3h = 0
    except Exception:
        slots_per_3h = 0

    if slots_per_3h > 0 and sections and base_by_day:
        start3h_by_section_base: dict[tuple[str, int], list[lp.LpVariable]] = {}

        def _base_start_id_for_ts(ts_id: int) -> int | None:
            try:
                overl = list(base_overlaps.get(int(ts_id), []) or [])
            except Exception:
                overl = []
            if not overl:
                return None
            try:
                overl_sorted = sorted(
                    overl,
                    key=lambda bid: (
                        timeslot_by_id.get(int(bid)).start_time if timeslot_by_id.get(int(bid)) else dt_time(23, 59),
                        int(bid),
                    ),
                )
                return int(overl_sorted[0]) if overl_sorted else None
            except Exception:
                try:
                    return int(overl[0])
                except Exception:
                    return None

        def _is_three_hour_meeting(mk: tuple[int, str]) -> bool:
            try:
                h = float(meeting_required_hours.get(mk, 0.0) or 0.0)
            except Exception:
                return False
            return abs(float(h) - 3.0) <= 0.01

        for (off_id, mtype, _room_id, ts_id), var in x.items():
            mk = (int(off_id), str(mtype))
            if not _is_three_hour_meeting(mk):
                continue
            sid = str(meeting_section.get(mk) or "")
            if not sid:
                continue
            bstart = _base_start_id_for_ts(int(ts_id))
            if bstart is not None:
                start3h_by_section_base.setdefault((sid, int(bstart)), []).append(var)

        for (off_id, mtype, _room_id, ts1_id, ts2_id), var in y.items():
            mk = (int(off_id), str(mtype))
            if not _is_three_hour_meeting(mk):
                continue
            sid = str(meeting_section.get(mk) or "")
            if not sid:
                continue
            b1 = _base_start_id_for_ts(int(ts1_id))
            b2 = _base_start_id_for_ts(int(ts2_id))
            if b1 is not None:
                start3h_by_section_base.setdefault((sid, int(b1)), []).append(var)
            if b2 is not None:
                start3h_by_section_base.setdefault((sid, int(b2)), []).append(var)

        for (off_id, mtype, _room_id, ts1_id, _ts2_id), var in z.items():
            mk = (int(off_id), str(mtype))
            if not _is_three_hour_meeting(mk):
                continue
            sid = str(meeting_section.get(mk) or "")
            if not sid:
                continue
            start3h_by_section_base.setdefault((sid, int(ts1_id)), []).append(var)

        # Enforce: starts at base slot i and base slot i+k (k=slots_per_3h) cannot both occur.
        for day, day_ts in base_by_day.items():
            ids = [int(t.timeslot_id) for t in (day_ts or [])]
            if len(ids) <= slots_per_3h:
                continue

            chains: list[list[int]] = []
            cur: list[int] = []
            for bid in ids:
                if not cur:
                    cur = [int(bid)]
                    continue
                prev = timeslot_by_id.get(int(cur[-1]))
                nxt = timeslot_by_id.get(int(bid))
                if prev and nxt and prev.day_of_week == nxt.day_of_week and prev.end_time == nxt.start_time:
                    cur.append(int(bid))
                else:
                    chains.append(cur)
                    cur = [int(bid)]
            if cur:
                chains.append(cur)

            for chain in chains:
                if len(chain) <= slots_per_3h:
                    continue
                for i in range(0, len(chain) - slots_per_3h):
                    t_start = int(chain[i])
                    t_next = int(chain[i + slots_per_3h])
                    for section_id in sections:
                        sid = str(section_id)
                        v1 = start3h_by_section_base.get((sid, t_start), []) or []
                        v2 = start3h_by_section_base.get((sid, t_next), []) or []
                        vv = _dedupe_vars(list(v1) + list(v2))
                        if not vv:
                            continue
                        if relax_hard_constraints:
                            s = lp.LpVariable(f"slack_no_consec_3h_sect_{sid}_{t_start}_{t_next}", lowBound=0)
                            relax_terms.append(int(RELAX_PENALTY) * s)
                            model += lp.lpSum(vv) <= 1 + s
                        else:
                            model += lp.lpSum(vv) <= 1

    # ------------------------------------------------------------------
    # First-year late-timeslot rule (SC4): by default, forbid classes starting from
    # the cutoff onward (hard). Optionally, also add a soft penalty.
    #
    # Defaults:
    # - LP_FIRST_YEAR_LATE_CUTOFF=18:00
    # - LP_FIRST_YEAR_LATE_PENALTY=70
    #
    # Set LP_FIRST_YEAR_LATE_PENALTY=0 to disable the soft penalty.
    # ------------------------------------------------------------------
    try:
        raw_cutoff = (os.getenv("LP_FIRST_YEAR_LATE_CUTOFF", "18:00") or "18:00").strip()
        hh, mm = raw_cutoff.split(":", 1)
        first_year_late_cutoff = dt_time(int(hh), int(mm))
    except Exception:
        first_year_late_cutoff = dt_time(18, 0)

    try:
        FIRST_YEAR_LATE_PENALTY = int(os.getenv("LP_FIRST_YEAR_LATE_PENALTY", "70") or 70)
    except Exception:
        FIRST_YEAR_LATE_PENALTY = 70
    if FIRST_YEAR_LATE_PENALTY < 0:
        FIRST_YEAR_LATE_PENALTY = 0

    # Severity scaling for SC4 soft penalties.
    # Example with step=60: 18:00-19:00 => x1, 18:00-20:00 => x2.
    try:
        SC4_LATE_MINUTES_STEP = int(os.getenv("LP_SC4_LATE_MINUTES_STEP", "60") or 60)
    except Exception:
        SC4_LATE_MINUTES_STEP = 60
    if int(SC4_LATE_MINUTES_STEP) <= 0:
        SC4_LATE_MINUTES_STEP = 60

    # SC4 target: aggressively push late cases (1st/2nd year) down to a small cap.
    # A slack can be used when the cap is infeasible; slack is heavily penalized.
    try:
        sc4_case_target = int((os.getenv("LP_SC4_CASE_TARGET", "6") or "6").strip())
        sc4_case_target = max(0, int(sc4_case_target))
    except Exception:
        sc4_case_target = 6
    sc4_enforce_case_target = (os.getenv("LP_SC4_ENFORCE_CASE_TARGET", "1") or "1").strip().lower() in {"1", "true", "yes"}
    sc4_allow_case_target_slack = (os.getenv("LP_SC4_ALLOW_CASE_TARGET_SLACK", "1") or "1").strip().lower() in {"1", "true", "yes"}
    try:
        sc4_case_target_penalty = int((os.getenv("LP_SC4_CASE_TARGET_PENALTY", str(RELAX_PENALTY)) or str(RELAX_PENALTY)).strip())
        sc4_case_target_penalty = max(1, int(sc4_case_target_penalty))
    except Exception:
        sc4_case_target_penalty = int(max(1, int(RELAX_PENALTY)))

    # SC7 target: aggressively reduce Saturday classes (using current SC7 semantics:
    # Saturday starts at/after LP_SATURDAY_MORNING_CUTOFF).
    try:
        sc7_case_target = int((os.getenv("LP_SC7_CASE_TARGET", "6") or "6").strip())
        sc7_case_target = max(0, int(sc7_case_target))
    except Exception:
        sc7_case_target = 6
    sc7_enforce_case_target = (os.getenv("LP_SC7_ENFORCE_CASE_TARGET", "1") or "1").strip().lower() in {"1", "true", "yes"}
    sc7_allow_case_target_slack = (os.getenv("LP_SC7_ALLOW_CASE_TARGET_SLACK", "1") or "1").strip().lower() in {"1", "true", "yes"}
    try:
        sc7_case_target_penalty = int((os.getenv("LP_SC7_CASE_TARGET_PENALTY", str(RELAX_PENALTY)) or str(RELAX_PENALTY)).strip())
        sc7_case_target_penalty = max(1, int(sc7_case_target_penalty))
    except Exception:
        sc7_case_target_penalty = int(max(1, int(RELAX_PENALTY)))

    # Default to HARD: first-year students should not have classes starting from the cutoff onward.
    # Override with LP_FIRST_YEAR_LATE_HARD=0 or configure SC4 as soft/disabled in Violation Rules.
    FIRST_YEAR_LATE_HARD = (os.getenv("LP_FIRST_YEAR_LATE_HARD", "1") or "").strip().lower() in {"1", "true", "yes"}

    # SC4 target year levels (night-class avoidance): default to 1st and 2nd year.
    # Hard enforcement scope can be narrower than soft-penalty scope.
    def _parse_year_levels(raw: str | None, default_levels: set[int]) -> set[int]:
        try:
            txt = str(raw or "").strip()
            if not txt:
                return set(int(v) for v in default_levels)
            out: set[int] = set()
            for tok in txt.split(","):
                tok = str(tok or "").strip()
                if not tok:
                    continue
                v = int(tok)
                if 1 <= v <= 8:
                    out.add(int(v))
            return out if out else set(int(v) for v in default_levels)
        except Exception:
            return set(int(v) for v in default_levels)

    sc4_target_year_levels = _parse_year_levels(os.getenv("LP_SC4_TARGET_YEAR_LEVELS", "1,2"), {1, 2})
    sc4_hard_year_levels = _parse_year_levels(
        os.getenv("LP_SC4_HARD_YEAR_LEVELS", "1,2" if FIRST_YEAR_LATE_HARD else ""),
        ({1, 2} if FIRST_YEAR_LATE_HARD else set()),
    )

    # If SC4 exists in Violation Rules, let it control enable/disable and hard/soft behavior
    # unless the deployment explicitly pins LP_FIRST_YEAR_LATE_HARD. This lets production
    # deployments keep first/second-year late-night avoidance hard even when the UI rule is soft.
    sc4_hard_env_raw = os.getenv("LP_FIRST_YEAR_LATE_HARD")
    sc4_hard_env_explicit = sc4_hard_env_raw is not None and str(sc4_hard_env_raw).strip() != ""
    sc4_db_may_override_hard = (os.getenv("LP_SC4_DB_MAY_OVERRIDE_HARD", "0") or "0").strip().lower() in {"1", "true", "yes"}
    try:
        sc4_rule = (
            db.query(models.ViolationRule)
            .filter(models.ViolationRule.rule_code == "SC4")
            .first()
        )
    except Exception:
        sc4_rule = None

    if sc4_rule is not None:
        try:
            if hasattr(sc4_rule, "enabled") and bool(getattr(sc4_rule, "enabled")) is False:
                FIRST_YEAR_LATE_PENALTY = 0
                FIRST_YEAR_LATE_HARD = False
            else:
                try:
                    sc4_type = str(getattr(sc4_rule, "constraint_type", "") or "").strip().lower()
                except Exception:
                    sc4_type = ""

                if sc4_type == "hard":
                    FIRST_YEAR_LATE_HARD = True
                elif sc4_type == "soft" and (not sc4_hard_env_explicit or bool(sc4_db_may_override_hard)):
                    FIRST_YEAR_LATE_HARD = False

                try:
                    sc4_pen = int(getattr(sc4_rule, "penalty_points", None) or 0)
                except Exception:
                    sc4_pen = 0
                if sc4_pen > 0:
                    FIRST_YEAR_LATE_PENALTY = sc4_pen
        except Exception:
            pass

    # Departments exempt from SC4 (e.g. ARCH needs evening slots for studio labs).
    sc4_exempt_depts: set[str] = set()
    try:
        # Default to no SC4 exemptions so first-year night classes are minimized consistently.
        raw_exempt = (os.getenv("SC4_EXEMPT_DEPARTMENTS", "") or "").strip()
        if raw_exempt:
            sc4_exempt_depts = {d.strip().upper() for d in raw_exempt.split(",") if d.strip()}
    except Exception:
        sc4_exempt_depts = set()

    # Stronger SC4 soft pressure for first-year and second-year offerings.
    try:
        sc4_first_year_soft_multiplier = int((os.getenv("LP_SC4_FIRST_YEAR_SOFT_MULTIPLIER", "3") or "3").strip())
        sc4_first_year_soft_multiplier = max(1, int(sc4_first_year_soft_multiplier))
    except Exception:
        sc4_first_year_soft_multiplier = 3
    try:
        sc4_second_year_soft_multiplier = int((os.getenv("LP_SC4_SECOND_YEAR_SOFT_MULTIPLIER", "3") or "3").strip())
        sc4_second_year_soft_multiplier = max(1, int(sc4_second_year_soft_multiplier))
    except Exception:
        sc4_second_year_soft_multiplier = 3
    try:
        sc4_count_base_points = int((os.getenv("LP_SC4_COUNT_BASE_POINTS", "12") or "12").strip())
        sc4_count_base_points = max(1, int(sc4_count_base_points))
    except Exception:
        sc4_count_base_points = 12

    sc4_target_off_ids: set[int] = set()
    sc4_hard_off_ids: set[int] = set()
    sc4_year_level_by_off_id: dict[int, int] = {}
    if FIRST_YEAR_LATE_PENALTY > 0 or FIRST_YEAR_LATE_HARD:
        # Prefer a DB-side join to avoid missing year_level due to unloaded relationships.
        try:
            from app import models as _m

            target_rows = (
                db.query(_m.CourseOffering.offering_id, _m.Course.year_level)
                .join(_m.Course, _m.Course.course_id == _m.CourseOffering.course_id)
                .filter(_m.CourseOffering.offering_id.in_(set(int(k) for k in offering_by_id.keys())))
                .all()
            )
            for oid, yl in target_rows:
                try:
                    ylv = int(yl or 0)
                except Exception:
                    ylv = 0
                sc4_year_level_by_off_id[int(oid)] = int(ylv)
                if ylv in sc4_target_year_levels:
                    sc4_target_off_ids.add(int(oid))
                if FIRST_YEAR_LATE_HARD and ylv in sc4_hard_year_levels:
                    sc4_hard_off_ids.add(int(oid))
        except Exception:
            sc4_target_off_ids = set()
            sc4_hard_off_ids = set()

        # Fallback: use in-memory relationship if the join fails.
        if not sc4_target_off_ids:
            for oid, off in offering_by_id.items():
                course = getattr(off, "course", None)
                try:
                    yl = int(getattr(course, "year_level", 0) or 0) if course is not None else 0
                except Exception:
                    yl = 0
                sc4_year_level_by_off_id[int(oid)] = int(yl)
                if yl in sc4_target_year_levels:
                    sc4_target_off_ids.add(int(oid))
                if FIRST_YEAR_LATE_HARD and yl in sc4_hard_year_levels:
                    sc4_hard_off_ids.add(int(oid))

        # Remove offerings from exempt departments.
        if sc4_exempt_depts and sc4_target_off_ids:
            exempt_oids = set()
            for oid in sc4_target_off_ids:
                off = offering_by_id.get(oid) or offering_by_id.get(str(oid))
                if off is not None:
                    dept = str(getattr(off, "department_id", "") or "").strip().upper()
                    if dept in sc4_exempt_depts:
                        exempt_oids.add(oid)
            sc4_target_off_ids -= exempt_oids
            sc4_hard_off_ids -= exempt_oids

    # Determine professors whose offerings belong to gap-boost departments (e.g., ARCH).
    sc_gap_boost_prof_ids: set[int] = set()
    if sc_gap_boost_departments:
        for _mk, _pid in meeting_professor.items():
            try:
                _off_id = int(_mk[0])
                _prof_id = int(_pid or 0)
            except Exception:
                continue
            if _prof_id <= 0:
                continue
            _off = offering_by_id.get(_off_id)
            if _off is None:
                continue
            _dept = str(getattr(_off, "department_id", "") or "").strip().upper()
            if _dept in sc_gap_boost_departments:
                sc_gap_boost_prof_ids.add(int(_prof_id))

    def _gap_prof_weight(prof_id: int) -> int:
        if int(sc_gap_boost_multiplier) <= 1:
            return 1
        return int(sc_gap_boost_multiplier) if int(prof_id) in sc_gap_boost_prof_ids else 1

    def _sc4_year_soft_multiplier(offering_id: int) -> int:
        yl = int(sc4_year_level_by_off_id.get(int(offering_id), 0))
        if int(yl) == 1:
            return int(sc4_first_year_soft_multiplier)
        if int(yl) == 2:
            return int(sc4_second_year_soft_multiplier)
        return 1

    def _sc4_late_minutes(ts: models.Timeslot | None) -> int:
        """Return minutes of a timeslot that lie at/after the SC4 cutoff."""
        if ts is None:
            return 0
        try:
            start_m = _tmin(ts.start_time)
            end_m = _tmin(ts.end_time)
            cutoff_m = _tmin(first_year_late_cutoff)
        except Exception:
            return 0
        if int(end_m) <= int(cutoff_m):
            return 0
        return max(1, int(end_m) - max(int(start_m), int(cutoff_m)))

    late_ts_ids: set[int] = set()
    sc4_late_scale_by_ts_id: dict[int, int] = {}
    if FIRST_YEAR_LATE_PENALTY > 0 or FIRST_YEAR_LATE_HARD:
        for tid, ts in timeslot_by_id.items():
            try:
                # Treat a timeslot as "late" when it includes any time at/after cutoff.
                # This avoids assigning first-year courses to slots like 16:30-18:30.
                mins_late = int(_sc4_late_minutes(ts))
                if mins_late > 0:
                    late_ts_ids.add(int(tid))
                    scale = max(1, (int(mins_late) + int(SC4_LATE_MINUTES_STEP) - 1) // int(SC4_LATE_MINUTES_STEP))
                    sc4_late_scale_by_ts_id[int(tid)] = int(scale)
            except Exception:
                continue

    night_ts_ids: set[int] = set()
    if int(night_class_penalty) > 0:
        for tid, ts in timeslot_by_id.items():
            try:
                st = _tmin(ts.start_time)
                et = _tmin(ts.end_time)
                if int(st) >= int(night_cutoff_minutes) or int(et) > int(night_cutoff_minutes):
                    night_ts_ids.add(int(tid))
            except Exception:
                continue

    sat_pref_prof_ids: set[int] = set()
    if bool(sc7_respect_sat_prof_pref):
        try:
            for _pid, _ts_ids in preferred_map.items():
                try:
                    pid_int = int(_pid)
                except Exception:
                    continue
                has_sat_pref = False
                for _pref_ts_id in _ts_ids or set():
                    ts_pref = timeslot_by_id.get(int(_pref_ts_id))
                    if ts_pref is not None and str(getattr(ts_pref, "day_of_week", "") or "") == "Saturday":
                        has_sat_pref = True
                        break
                if has_sat_pref:
                    sat_pref_prof_ids.add(pid_int)
        except Exception:
            sat_pref_prof_ids = set()

    def _is_sc7_sat_violation(ts: models.Timeslot | None, offering_id: int | None = None) -> bool:
        if ts is None or int(saturday_class_penalty) <= 0:
            return False
        try:
            if str(getattr(ts, "day_of_week", "") or "") != "Saturday":
                return False
            if bool(sc7_only_after_cutoff) and _tmin(ts.start_time) < int(saturday_morning_cutoff_minutes):
                return False
            if bool(sc7_respect_sat_prof_pref) and offering_id is not None:
                off = offering_by_id.get(int(offering_id))
                prof_id = getattr(off, "professor_id", None) if off is not None else None
                if prof_id is not None and int(prof_id) in sat_pref_prof_ids:
                    return False
            return True
        except Exception:
            return False

    # Optional hard constraint: forbid selected target-year meetings in late timeslots.
    # Note: If the instance is infeasible without late slots, this can make the model infeasible.
    # By default, this stays hard even when relax_hard_constraints is enabled.
    # Set LP_ALLOW_RELAX_FIRST_YEAR_LATE=1 to allow minimal late violations via slack.
    allow_relax_first_year_late = (os.getenv("LP_ALLOW_RELAX_FIRST_YEAR_LATE", "0") or "0").strip().lower() in {"1", "true", "yes"}
    if FIRST_YEAR_LATE_HARD and sc4_hard_off_ids and late_ts_ids:
        late_vars_by_mk: dict[tuple[int, str], list[lp.LpVariable]] = {}

        for (off_id, mtype, _room_id, ts_id), var in x.items():
            if int(off_id) in sc4_hard_off_ids and int(ts_id) in late_ts_ids:
                late_vars_by_mk.setdefault((int(off_id), str(mtype)), []).append(var)

        for (off_id, mtype, _room_id, ts1_id, ts2_id), var in y.items():
            if int(off_id) not in sc4_hard_off_ids:
                continue
            if int(ts1_id) in late_ts_ids or int(ts2_id) in late_ts_ids:
                late_vars_by_mk.setdefault((int(off_id), str(mtype)), []).append(var)

        for (off_id, mtype, _room_id, ts1_id, ts2_id), var in z.items():
            if int(off_id) not in sc4_hard_off_ids:
                continue
            if int(ts1_id) in late_ts_ids or int(ts2_id) in late_ts_ids:
                late_vars_by_mk.setdefault((int(off_id), str(mtype)), []).append(var)

        for (off_id, mtype), vars_late in late_vars_by_mk.items():
            if not vars_late:
                continue
            if relax_hard_constraints and allow_relax_first_year_late:
                s = lp.LpVariable(f"slack_sc4_late_{int(off_id)}_{str(mtype)}", lowBound=0)
                relax_terms.append(int(RELAX_PENALTY) * s)
                model += lp.lpSum(vars_late) <= s
            else:
                model += lp.lpSum(vars_late) == 0

    # ------------------------------------------------------------------
    # SC5: Professor time gap preference (soft)
    # Match validator semantics:
    # - build consecutive triplets from ALL non-blocked timeslots
    # - emit a violation when occupied(t1)=1, occupied(t3)=1, occupied(t2)=0,
    #   and duration(t2) > SC5_MAX_GAP_MINUTES.
    # Validator also expands occupancy for multi-slot schedules by walking forward
    # through consecutive timeslots; we emulate that for consecutive (z) decisions.
    # ------------------------------------------------------------------
    sc5_count_expr = None
    sc5_penalty_terms: list = []
    if apply_sc5 and professor_ids and timeslots:

        def _ts_minutes_span(ts: models.Timeslot | None) -> int:
            if ts is None:
                return 0
            try:
                return max(0, _tmin(ts.end_time) - _tmin(ts.start_time))
            except Exception:
                return 0

        # Build candidate triplets by day, keeping ONLY those with a "long" middle slot.
        # This keeps SC5 modeling focused and avoids a blow-up in variables.
        sc5_triplets_by_day: dict[str, list[tuple[int, int, int, int, int]]] = {}
        # day -> list of (t1_id, t2_id, t3_id, gap2_minutes, excess_minutes)
        try:
            all_triplets = list(_build_consecutive_triplets(timeslots))
        except Exception:
            all_triplets = []

        for t1_id, t2_id, t3_id in all_triplets:
            ts1 = timeslot_by_id.get(int(t1_id))
            ts2 = timeslot_by_id.get(int(t2_id))
            if not ts1 or not ts2:
                continue
            day = str(getattr(ts1, "day_of_week", "") or "")
            if not day:
                continue

            gap2 = int(_ts_minutes_span(ts2))
            if gap2 <= int(SC5_MAX_GAP_MINUTES):
                continue
            excess = int(gap2) - int(SC5_MAX_GAP_MINUTES)
            sc5_triplets_by_day.setdefault(day, []).append((int(t1_id), int(t2_id), int(t3_id), int(gap2), int(excess)))

        if sc5_triplets_by_day:
            # Build (day, start_time) -> sorted timeslots for consecutive walking.
            start_map: dict[tuple[str, dt_time], list[models.Timeslot]] = {}
            for ts in timeslots:
                try:
                    start_map.setdefault((str(ts.day_of_week), ts.start_time), []).append(ts)
                except Exception:
                    continue
            for k in list(start_map.keys()):
                start_map[k] = sorted(start_map[k], key=lambda x: (x.end_time, x.timeslot_id))

            def _covered_timeslot_ids(*, day: str, start_ts_id: int, end_time: dt_time) -> list[int]:
                ts1 = timeslot_by_id.get(int(start_ts_id))
                if not ts1:
                    return [int(start_ts_id)]
                ids: list[int] = [int(start_ts_id)]
                cur_end = ts1.end_time
                steps = 0
                while cur_end < end_time and steps < 10:
                    steps += 1
                    cands = start_map.get((str(day), cur_end)) or []
                    if not cands:
                        break

                    next_ts = next((c for c in cands if c.end_time == end_time), None)
                    if next_ts is None:
                        within = [c for c in cands if c.end_time <= end_time and c.end_time > cur_end]
                        if within:
                            next_ts = sorted(within, key=lambda x: (x.end_time, x.timeslot_id))[0]
                        else:
                            after = [c for c in cands if c.end_time > cur_end]
                            if after:
                                next_ts = sorted(after, key=lambda x: (x.end_time, x.timeslot_id))[0]

                    if next_ts is None:
                        break

                    try:
                        next_id = int(next_ts.timeslot_id)
                    except Exception:
                        break
                    ids.append(int(next_id))
                    cur_end = next_ts.end_time
                return ids

            # Build occupancy var lists by (prof, day, timeslot_id).
            # We expand z-vars across covered consecutive timeslots to mirror validator behavior.
            occ_vars: dict[tuple[int, str, int], list[lp.LpVariable]] = {}

            def _add_occ(prof_id: int, day: str, ts_id: int, var: lp.LpVariable) -> None:
                occ_vars.setdefault((int(prof_id), str(day), int(ts_id)), []).append(var)

            for (off_id, mtype, _room_id, ts_id), var in x.items():
                prof_id = int(meeting_professor.get((int(off_id), str(mtype))) or 0)
                if not prof_id:
                    continue
                ts = timeslot_by_id.get(int(ts_id))
                if not ts:
                    continue
                day = str(getattr(ts, "day_of_week", "") or "")
                if not day:
                    continue
                _add_occ(int(prof_id), day, int(ts_id), var)

            for (off_id, mtype, _room_id, ts1_id, ts2_id), var in y.items():
                prof_id = int(meeting_professor.get((int(off_id), str(mtype))) or 0)
                if not prof_id:
                    continue
                ts1 = timeslot_by_id.get(int(ts1_id))
                ts2 = timeslot_by_id.get(int(ts2_id))
                if ts1:
                    day1 = str(getattr(ts1, "day_of_week", "") or "")
                    if day1:
                        _add_occ(int(prof_id), day1, int(ts1_id), var)
                if ts2:
                    day2 = str(getattr(ts2, "day_of_week", "") or "")
                    if day2:
                        _add_occ(int(prof_id), day2, int(ts2_id), var)

            for (off_id, mtype, _room_id, ts1_id, ts2_id), var in z.items():
                prof_id = int(meeting_professor.get((int(off_id), str(mtype))) or 0)
                if not prof_id:
                    continue
                ts1 = timeslot_by_id.get(int(ts1_id))
                ts2 = timeslot_by_id.get(int(ts2_id))
                if not ts1:
                    continue
                day = str(getattr(ts1, "day_of_week", "") or "")
                if not day:
                    continue
                end_time = getattr(ts2, "end_time", None) if ts2 is not None else None
                if end_time is None:
                    end_time = ts1.end_time

                for covered_id in _covered_timeslot_ids(day=day, start_ts_id=int(ts1_id), end_time=end_time):
                    _add_occ(int(prof_id), day, int(covered_id), var)

            sc5_terms: list[lp.LpVariable] = []
            for prof_id in sorted({int(pid) for pid in professor_ids if pid is not None}):
                for day, triplets_for_day in sc5_triplets_by_day.items():
                    for t1_id, t2_id, t3_id, _gap2, excess in triplets_for_day:
                        vars1 = occ_vars.get((int(prof_id), str(day), int(t1_id)), []) or []
                        vars3 = occ_vars.get((int(prof_id), str(day), int(t3_id)), []) or []
                        if not vars1 or not vars3:
                            # If the professor cannot possibly occupy the endpoints, this SC5 pattern can never trigger.
                            continue

                        occ1 = lp.lpSum(_dedupe_vars(list(vars1)))
                        occ2 = lp.lpSum(_dedupe_vars(list(occ_vars.get((int(prof_id), str(day), int(t2_id)), []) or [])))
                        occ3 = lp.lpSum(_dedupe_vars(list(vars3)))

                        v = lp.LpVariable(
                            f"sc5_gap_{int(prof_id)}_{str(day)}_{int(t1_id)}_{int(t2_id)}_{int(t3_id)}",
                            cat=lp.LpBinary,
                        )

                        # v == 1 when occ1=1 and occ3=1 and occ2=0.
                        model += v <= occ1
                        model += v <= occ3
                        model += v <= 1 - occ2
                        model += v >= occ1 + occ3 - occ2 - 1

                        sc5_terms.append(v)

                        # Penalty in "minutes", then weighted by SC5 penalty points.
                        base = int(SC5_BASE_MINUTES) if int(SC5_BASE_MINUTES) > 0 else 0
                        _w = int(_gap_prof_weight(int(prof_id)))
                        sc5_penalty_terms.append(int(sc5_penalty_points) * int(base + int(excess)) * int(_w) * v)
                        if int(SC5_COUNT_BASE_MINUTES) > 0:
                            sc5_penalty_terms.append(int(sc5_penalty_points) * int(SC5_COUNT_BASE_MINUTES) * int(_w) * v)

            if sc5_terms:
                sc5_count_expr = lp.lpSum(sc5_terms)

    # ------------------------------------------------------------------
    # SC6: Teaching Days Gap (soft)
    # Align with validator semantics:
    # - 1 violation per day beyond SC6_MAX_DAYS distinct teaching days per professor.
    # - 1 violation per missing day inside the min..max teaching-day span.
    # ------------------------------------------------------------------
    sc6_count_expr = None
    sc6_penalty_terms: list = []
    if apply_sc6 and professor_ids:
        day_idx = {
            "Monday": 1,
            "Tuesday": 2,
            "Wednesday": 3,
            "Thursday": 4,
            "Friday": 5,
            "Saturday": 6,
            "Sunday": 7,
        }

        # Collect assignment variables per (professor, day_index). Include y/z vars in BOTH days.
        vars_by_prof_day: dict[tuple[int, int], set[lp.LpVariable]] = {}

        for (off_id, mtype, _room_id, ts_id), var in x.items():
            prof_id = int(meeting_professor.get((int(off_id), str(mtype))) or 0)
            if not prof_id:
                continue
            ts = timeslot_by_id.get(int(ts_id))
            if not ts:
                continue
            d = day_idx.get(str(getattr(ts, "day_of_week", "") or ""))
            if not d:
                continue
            vars_by_prof_day.setdefault((prof_id, int(d)), set()).add(var)

        for (off_id, mtype, _room_id, ts1_id, ts2_id), var in y.items():
            prof_id = int(meeting_professor.get((int(off_id), str(mtype))) or 0)
            if not prof_id:
                continue
            for _tid in (int(ts1_id), int(ts2_id)):
                ts = timeslot_by_id.get(int(_tid))
                if not ts:
                    continue
                d = day_idx.get(str(getattr(ts, "day_of_week", "") or ""))
                if not d:
                    continue
                vars_by_prof_day.setdefault((prof_id, int(d)), set()).add(var)

        for (off_id, mtype, _room_id, ts1_id, ts2_id), var in z.items():
            prof_id = int(meeting_professor.get((int(off_id), str(mtype))) or 0)
            if not prof_id:
                continue
            for _tid in (int(ts1_id), int(ts2_id)):
                ts = timeslot_by_id.get(int(_tid))
                if not ts:
                    continue
                d = day_idx.get(str(getattr(ts, "day_of_week", "") or ""))
                if not d:
                    continue
                vars_by_prof_day.setdefault((prof_id, int(d)), set()).add(var)

        teach: dict[tuple[int, int], lp.LpVariable] = {}
        has_before: dict[tuple[int, int], lp.LpVariable] = {}
        has_after: dict[tuple[int, int], lp.LpVariable] = {}
        gap: dict[tuple[int, int], lp.LpVariable] = {}
        excess_days: dict[int, lp.LpVariable] = {}

        days = list(range(1, 8))
        for prof_id in sorted({int(pid) for pid in professor_ids if pid is not None}):
            # Teach-day indicators
            for d in days:
                teach[(prof_id, d)] = lp.LpVariable(f"sc6_teach_{prof_id}_{d}", cat=lp.LpBinary)

            # Link teach vars to actual assignment vars so the model cannot "cheat".
            for d in days:
                vv = list(vars_by_prof_day.get((prof_id, int(d)), set()) or set())
                if not vv:
                    model += teach[(prof_id, d)] == 0
                    continue
                m = int(len(vv))
                model += lp.lpSum(vv) <= int(m) * teach[(prof_id, d)]
                model += teach[(prof_id, d)] <= lp.lpSum(vv)

            # Prefix/suffix flags for gap detection.
            for d in days:
                has_before[(prof_id, d)] = lp.LpVariable(f"sc6_before_{prof_id}_{d}", cat=lp.LpBinary)
                has_after[(prof_id, d)] = lp.LpVariable(f"sc6_after_{prof_id}_{d}", cat=lp.LpBinary)

                if d == 1:
                    model += has_before[(prof_id, d)] == 0
                else:
                    prev = [teach[(prof_id, k)] for k in range(1, int(d))]
                    model += has_before[(prof_id, d)] <= lp.lpSum(prev)
                    for tv in prev:
                        model += has_before[(prof_id, d)] >= tv

                if d == 7:
                    model += has_after[(prof_id, d)] == 0
                else:
                    nxt = [teach[(prof_id, k)] for k in range(int(d) + 1, 8)]
                    model += has_after[(prof_id, d)] <= lp.lpSum(nxt)
                    for tv in nxt:
                        model += has_after[(prof_id, d)] >= tv

            # Gap vars: 1 when day is missing INSIDE the teaching span.
            for d in days:
                gap[(prof_id, d)] = lp.LpVariable(f"sc6_gap_{prof_id}_{d}", cat=lp.LpBinary)
                model += gap[(prof_id, d)] <= has_before[(prof_id, d)]
                model += gap[(prof_id, d)] <= has_after[(prof_id, d)]
                model += gap[(prof_id, d)] <= 1 - teach[(prof_id, d)]
                model += gap[(prof_id, d)] >= has_before[(prof_id, d)] + has_after[(prof_id, d)] - 1 - teach[(prof_id, d)]

            # Excess distinct days beyond SC6_MAX_DAYS.
            excess_days[prof_id] = lp.LpVariable(f"sc6_excess_{prof_id}", lowBound=0, cat=lp.LpInteger)
            model += excess_days[prof_id] >= lp.lpSum([teach[(prof_id, d)] for d in days]) - int(SC6_MAX_DAYS)

        sc6_count_terms: list = []
        for _pid, v in excess_days.items():
            _w = int(_gap_prof_weight(int(_pid)))
            sc6_count_terms.append(v)
            sc6_penalty_terms.append(int(sc6_penalty_points) * int(SC6_COUNT_BASE_POINTS) * int(_w) * v)
        for (_pid, _d), v in gap.items():
            _w = int(_gap_prof_weight(int(_pid)))
            sc6_count_terms.append(v)
            sc6_penalty_terms.append(int(sc6_penalty_points) * int(SC6_COUNT_BASE_POINTS) * int(_w) * v)
        if sc6_count_terms:
            sc6_count_expr = lp.lpSum(sc6_count_terms)

    soft_terms: list = []
    for key, var in x.items():
        off_id, mtype, room_id, ts_id = key
        soft_terms.append(int(penalty_nonpreferred.get(key, 0)) * var)
        if int(SC1_COUNT_BASE_POINTS) > 0 and int(penalty_prof_nonpreferred.get(key, 0)) > 0:
            soft_terms.append(int(sc1_penalty_points) * int(SC1_COUNT_BASE_POINTS) * var)
        soft_terms.append(int(penalty_custodian.get(key, 0)) * var)
        if optimize_sc3 and int(SC3_COUNT_BASE_MINUTES) > 0 and int(penalty_custodian.get(key, 0)) > 0:
            soft_terms.append(int(SC3_COUNT_BASE_MINUTES) * int(sc3_penalty_points) * var)
        soft_terms.append(int(penalty_room_nonpreferred.get((off_id, mtype, room_id), 0)) * var)
        if int(night_class_penalty) > 0 and int(ts_id) in night_ts_ids and int(penalty_prof_nonpreferred.get(key, 0)) > 0:
            soft_terms.append(int(night_class_penalty) * var)
        if FIRST_YEAR_LATE_PENALTY > 0 and int(off_id) in sc4_target_off_ids and int(ts_id) in late_ts_ids:
            scale = int(sc4_late_scale_by_ts_id.get(int(ts_id), 1))
            yr_mul = int(_sc4_year_soft_multiplier(int(off_id)))
            soft_terms.append(int(FIRST_YEAR_LATE_PENALTY) * int(scale) * int(yr_mul) * var)
        if _is_sc7_sat_violation(timeslot_by_id.get(int(ts_id)), int(off_id)):
            soft_terms.append(int(saturday_class_penalty) * var)

    for (off_id, mtype, room_id, ts1_id, ts2_id), var in y.items():
        k1 = (off_id, mtype, room_id, ts1_id)
        k2 = (off_id, mtype, room_id, ts2_id)
        soft_terms.append(int(penalty_nonpreferred.get(k1, 0) + penalty_nonpreferred.get(k2, 0)) * var)
        if int(SC1_COUNT_BASE_POINTS) > 0:
            sc1_cnt = int(penalty_prof_nonpreferred.get(k1, 0) > 0) + int(penalty_prof_nonpreferred.get(k2, 0) > 0)
            if sc1_cnt > 0:
                soft_terms.append(int(sc1_penalty_points) * int(SC1_COUNT_BASE_POINTS) * int(sc1_cnt) * var)
        soft_terms.append(int(penalty_custodian.get(k1, 0) + penalty_custodian.get(k2, 0)) * var)
        if optimize_sc3 and int(SC3_COUNT_BASE_MINUTES) > 0 and (
            int(penalty_custodian.get(k1, 0)) > 0 or int(penalty_custodian.get(k2, 0)) > 0
        ):
            soft_terms.append(int(SC3_COUNT_BASE_MINUTES) * int(sc3_penalty_points) * var)
        soft_terms.append(int(penalty_room_nonpreferred.get((off_id, mtype, room_id), 0)) * var)
        if int(night_class_penalty) > 0:
            night_nonpref_cnt = 0
            if int(ts1_id) in night_ts_ids and int(penalty_prof_nonpreferred.get(k1, 0)) > 0:
                night_nonpref_cnt += 1
            if int(ts2_id) in night_ts_ids and int(penalty_prof_nonpreferred.get(k2, 0)) > 0:
                night_nonpref_cnt += 1
            if night_nonpref_cnt > 0:
                soft_terms.append(int(night_class_penalty) * int(night_nonpref_cnt) * var)
        if FIRST_YEAR_LATE_PENALTY > 0 and int(off_id) in sc4_target_off_ids:
            late_scale = 0
            if int(ts1_id) in late_ts_ids:
                late_scale += int(sc4_late_scale_by_ts_id.get(int(ts1_id), 1))
            if int(ts2_id) in late_ts_ids:
                late_scale += int(sc4_late_scale_by_ts_id.get(int(ts2_id), 1))
            if late_scale > 0:
                yr_mul = int(_sc4_year_soft_multiplier(int(off_id)))
                soft_terms.append(int(FIRST_YEAR_LATE_PENALTY) * int(late_scale) * int(yr_mul) * var)
        if int(saturday_class_penalty) > 0:
            ts1 = timeslot_by_id.get(int(ts1_id))
            ts2 = timeslot_by_id.get(int(ts2_id))
            sat_cnt = int(_is_sc7_sat_violation(ts1, int(off_id))) + int(_is_sc7_sat_violation(ts2, int(off_id)))
            if sat_cnt > 0:
                soft_terms.append(int(saturday_class_penalty) * sat_cnt * var)

    for (off_id, mtype, room_id, ts1_id, ts2_id), var in z.items():
        k1 = (off_id, mtype, room_id, ts1_id)
        k2 = (off_id, mtype, room_id, ts2_id)
        soft_terms.append(int(penalty_nonpreferred.get(k1, 0) + penalty_nonpreferred.get(k2, 0)) * var)
        if int(SC1_COUNT_BASE_POINTS) > 0:
            sc1_cnt = int(penalty_prof_nonpreferred.get(k1, 0) > 0) + int(penalty_prof_nonpreferred.get(k2, 0) > 0)
            if sc1_cnt > 0:
                soft_terms.append(int(sc1_penalty_points) * int(SC1_COUNT_BASE_POINTS) * int(sc1_cnt) * var)
        soft_terms.append(int(penalty_custodian.get(k1, 0) + penalty_custodian.get(k2, 0)) * var)
        if optimize_sc3 and int(SC3_COUNT_BASE_MINUTES) > 0 and (
            int(penalty_custodian.get(k1, 0)) > 0 or int(penalty_custodian.get(k2, 0)) > 0
        ):
            soft_terms.append(int(SC3_COUNT_BASE_MINUTES) * int(sc3_penalty_points) * var)
        soft_terms.append(int(penalty_room_nonpreferred.get((off_id, mtype, room_id), 0)) * var)
        if int(night_class_penalty) > 0:
            night_nonpref_cnt = 0
            if int(ts1_id) in night_ts_ids and int(penalty_prof_nonpreferred.get(k1, 0)) > 0:
                night_nonpref_cnt += 1
            if int(ts2_id) in night_ts_ids and int(penalty_prof_nonpreferred.get(k2, 0)) > 0:
                night_nonpref_cnt += 1
            if night_nonpref_cnt > 0:
                soft_terms.append(int(night_class_penalty) * int(night_nonpref_cnt) * var)
        if FIRST_YEAR_LATE_PENALTY > 0 and int(off_id) in sc4_target_off_ids:
            late_scale = 0
            if int(ts1_id) in late_ts_ids:
                late_scale += int(sc4_late_scale_by_ts_id.get(int(ts1_id), 1))
            if int(ts2_id) in late_ts_ids:
                late_scale += int(sc4_late_scale_by_ts_id.get(int(ts2_id), 1))
            if late_scale > 0:
                yr_mul = int(_sc4_year_soft_multiplier(int(off_id)))
                soft_terms.append(int(FIRST_YEAR_LATE_PENALTY) * int(late_scale) * int(yr_mul) * var)
        if int(saturday_class_penalty) > 0:
            ts1 = timeslot_by_id.get(int(ts1_id))
            ts2 = timeslot_by_id.get(int(ts2_id))
            sat_cnt = int(_is_sc7_sat_violation(ts1, int(off_id))) + int(_is_sc7_sat_violation(ts2, int(off_id)))
            if sat_cnt > 0:
                soft_terms.append(int(saturday_class_penalty) * sat_cnt * var)

    for mk, pcands in pair_candidates.items():
        off_id, mtype = mk
        if mtype != "lecture":
            continue
        if not pcands:
            continue
        for var in meeting_x_vars.get(mk, []) or []:
            soft_terms.append(int(pairing_standalone_penalty) * var)

    if sc5_penalty_terms:
        soft_terms.extend(sc5_penalty_terms)

    if sc6_penalty_terms:
        soft_terms.extend(sc6_penalty_terms)

    if lecture_pattern_terms:
        soft_terms.extend(lecture_pattern_terms)

    if hc17_soft_terms:
        soft_terms.extend(hc17_soft_terms)

    if lecture_start_compact_terms:
        soft_terms.extend(lecture_start_compact_terms)

    if lab_compact_day_terms:
        soft_terms.extend(lab_compact_day_terms)

    if lab_layout_terms:
        soft_terms.extend(lab_layout_terms)

    # ------------------------------------------------------------------
    # SC1 count expression: count assignments to non-preferred timeslots.
    # Used by two-phase optimization to minimize total SC1 violations.
    # ------------------------------------------------------------------
    sc1_count_expr = None
    if apply_sc1:
        sc1_count_terms: list[lp.LpAffineExpression | lp.LpVariable] = []
        for key, var in x.items():
            if int(penalty_prof_nonpreferred.get(key, 0)) > 0:
                sc1_count_terms.append(var)
        for (off_id, mtype, room_id, ts1_id, ts2_id), var in y.items():
            k1 = (off_id, mtype, room_id, ts1_id)
            k2 = (off_id, mtype, room_id, ts2_id)
            sc1_cnt = int(penalty_prof_nonpreferred.get(k1, 0) > 0) + int(penalty_prof_nonpreferred.get(k2, 0) > 0)
            if sc1_cnt > 0:
                sc1_count_terms.append(int(sc1_cnt) * var)
        for (off_id, mtype, room_id, ts1_id, ts2_id), var in z.items():
            k1 = (off_id, mtype, room_id, ts1_id)
            k2 = (off_id, mtype, room_id, ts2_id)
            sc1_cnt = int(penalty_prof_nonpreferred.get(k1, 0) > 0) + int(penalty_prof_nonpreferred.get(k2, 0) > 0)
            if sc1_cnt > 0:
                sc1_count_terms.append(int(sc1_cnt) * var)
        if sc1_count_terms:
            sc1_count_expr = lp.lpSum(sc1_count_terms)

    # ------------------------------------------------------------------
    # SC4 expressions:
    # - sc4_case_expr: count late "cases" (per late slot occurrence).
    # - sc4_count_expr: weighted severity used by count-min phase.
    # ------------------------------------------------------------------
    sc4_case_expr = None
    sc4_count_expr = None
    if (FIRST_YEAR_LATE_PENALTY > 0) and sc4_target_off_ids and late_ts_ids:
        sc4_case_terms: list[lp.LpAffineExpression | lp.LpVariable] = []
        sc4_count_terms: list[lp.LpAffineExpression | lp.LpVariable] = []
        for (off_id, mtype, _room_id, ts_id), var in x.items():
            if int(off_id) in sc4_target_off_ids and int(ts_id) in late_ts_ids:
                sc4_case_terms.append(var)
                scale = int(sc4_late_scale_by_ts_id.get(int(ts_id), 1))
                yr_mul = int(_sc4_year_soft_multiplier(int(off_id)))
                sc4_count_terms.append(int(sc4_count_base_points) * int(scale) * int(yr_mul) * var)
        for (off_id, mtype, _room_id, ts1_id, ts2_id), var in y.items():
            if int(off_id) in sc4_target_off_ids:
                late_scale = 0
                late_cnt = 0
                if int(ts1_id) in late_ts_ids:
                    late_scale += int(sc4_late_scale_by_ts_id.get(int(ts1_id), 1))
                    late_cnt += 1
                if int(ts2_id) in late_ts_ids:
                    late_scale += int(sc4_late_scale_by_ts_id.get(int(ts2_id), 1))
                    late_cnt += 1
                if late_cnt > 0:
                    sc4_case_terms.append(int(late_cnt) * var)
                if late_scale > 0:
                    yr_mul = int(_sc4_year_soft_multiplier(int(off_id)))
                    sc4_count_terms.append(int(sc4_count_base_points) * int(late_scale) * int(yr_mul) * var)
        for (off_id, mtype, _room_id, ts1_id, ts2_id), var in z.items():
            if int(off_id) in sc4_target_off_ids:
                late_scale = 0
                late_cnt = 0
                if int(ts1_id) in late_ts_ids:
                    late_scale += int(sc4_late_scale_by_ts_id.get(int(ts1_id), 1))
                    late_cnt += 1
                if int(ts2_id) in late_ts_ids:
                    late_scale += int(sc4_late_scale_by_ts_id.get(int(ts2_id), 1))
                    late_cnt += 1
                if late_cnt > 0:
                    sc4_case_terms.append(int(late_cnt) * var)
                if late_scale > 0:
                    yr_mul = int(_sc4_year_soft_multiplier(int(off_id)))
                    sc4_count_terms.append(int(sc4_count_base_points) * int(late_scale) * int(yr_mul) * var)
        if sc4_case_terms:
            sc4_case_expr = lp.lpSum(sc4_case_terms)
        if sc4_count_terms:
            sc4_count_expr = lp.lpSum(sc4_count_terms)

    # Optional explicit target cap for SC4 late cases.
    if bool(sc4_enforce_case_target) and sc4_case_expr is not None:
        if bool(sc4_allow_case_target_slack):
            sc4_target_slack = lp.LpVariable("slack_sc4_case_target", lowBound=0)
            model += sc4_case_expr <= int(sc4_case_target) + sc4_target_slack
            relax_terms.append(int(sc4_case_target_penalty) * sc4_target_slack)
        else:
            model += sc4_case_expr <= int(sc4_case_target)

    # ------------------------------------------------------------------
    # SC7 expressions:
    # - sc7_case_expr: count Saturday-avoidance cases under SC7 semantics.
    # - sc7_count_expr: weighted severity used by count-min phase.
    # ------------------------------------------------------------------
    sc7_case_expr = None
    sc7_count_expr = None
    if int(saturday_class_penalty) > 0:
        sc7_case_terms: list[lp.LpAffineExpression | lp.LpVariable] = []
        sc7_count_terms: list[lp.LpAffineExpression | lp.LpVariable] = []
        for (_off_id, _mtype, _room_id, ts_id), var in x.items():
            if _is_sc7_sat_violation(timeslot_by_id.get(int(ts_id)), int(_off_id)):
                sc7_case_terms.append(var)
                sc7_count_terms.append(int(sc7_count_base_points) * var)
        for (_off_id, _mtype, _room_id, ts1_id, ts2_id), var in y.items():
            sat_cnt = int(_is_sc7_sat_violation(timeslot_by_id.get(int(ts1_id)), int(_off_id))) + int(_is_sc7_sat_violation(timeslot_by_id.get(int(ts2_id)), int(_off_id)))
            if sat_cnt > 0:
                sc7_case_terms.append(int(sat_cnt) * var)
                sc7_count_terms.append(int(sc7_count_base_points) * int(sat_cnt) * var)
        for (_off_id, _mtype, _room_id, ts1_id, ts2_id), var in z.items():
            sat_cnt = int(_is_sc7_sat_violation(timeslot_by_id.get(int(ts1_id)), int(_off_id))) + int(_is_sc7_sat_violation(timeslot_by_id.get(int(ts2_id)), int(_off_id)))
            if sat_cnt > 0:
                sc7_case_terms.append(int(sat_cnt) * var)
                sc7_count_terms.append(int(sc7_count_base_points) * int(sat_cnt) * var)

        if sc7_case_terms:
            sc7_case_expr = lp.lpSum(sc7_case_terms)
        if sc7_count_terms:
            sc7_count_expr = lp.lpSum(sc7_count_terms)

    # Optional explicit target cap for SC7 Saturday-avoidance cases.
    if bool(sc7_enforce_case_target) and sc7_case_expr is not None:
        if bool(sc7_allow_case_target_slack):
            sc7_target_slack = lp.LpVariable("slack_sc7_case_target", lowBound=0)
            model += sc7_case_expr <= int(sc7_case_target) + sc7_target_slack
            relax_terms.append(int(sc7_case_target_penalty) * sc7_target_slack)
        else:
            model += sc7_case_expr <= int(sc7_case_target)

    # Build one combined objective to avoid accidental overwrite.
    objective_terms: list = []
    if soft_terms:
        objective_terms.extend(soft_terms)

    # Add relaxation penalties (if enabled)
    if relax_terms:
        objective_terms.extend(relax_terms)

    # Add a tiny seeded tie-break term so ties can resolve differently across runs.
    # This should not meaningfully change the primary objective because eps is tiny.
    if enable_tiebreak:
        import hashlib
        import random as _tb_random

        def _u01(tag: str) -> float:
            h = hashlib.blake2b(tag.encode("utf-8"), digest_size=8).digest()
            return int.from_bytes(h, "big") / float(2**64)

        # Sparse tiebreak: sample ~10% of variables to reduce objective term count
        # while still breaking symmetry effectively.
        _tb_rng = _tb_random.Random(int(seed_val))
        _tb_sample_ratio = 0.10
        tiebreak_terms: list = []
        base = f"{int(seed_val)}|"
        for k, v in x.items():
            if _tb_rng.random() <= _tb_sample_ratio:
                tiebreak_terms.append(float(eps_val) * _u01(base + "x|" + repr(k)) * v)
        for k, v in y.items():
            if _tb_rng.random() <= _tb_sample_ratio:
                tiebreak_terms.append(float(eps_val) * _u01(base + "y|" + repr(k)) * v)
        for k, v in z.items():
            if _tb_rng.random() <= _tb_sample_ratio:
                tiebreak_terms.append(float(eps_val) * _u01(base + "z|" + repr(k)) * v)

        if tiebreak_terms:
            objective_terms.extend(tiebreak_terms)
            print(
                f"[LP solver] Tie-break enabled (seed={int(seed_val)}, eps={float(eps_val)}; terms={len(tiebreak_terms)}, sparse=10%)",
                file=sys.stderr,
            )

    model += lp.lpSum(objective_terms) if objective_terms else 0

    _mark_stage("build_constraints_objective")

    # Log model size for diagnostics
    num_vars = len(model.variables())
    num_constraints = len(model.constraints)
    print(f"[LP model] variables={num_vars}, constraints={num_constraints}", file=sys.stderr)
    print(f"[LP model] x={len(x)}, y={len(y)}, z={len(z)}, meetings={len(meeting_keys)}", file=sys.stderr)

    try:
        if _tick("pre_solve"):
            return solver_run
        _mark_stage("pre_solve")
        now = _time.time()
        # Solve budget uses the strict deadline; the post-solve cushion is reserved for
        # persistence/validation only.
        remaining_total = max(1.0, float(deadline_solve - now))

        # Reserve some wall-clock for post-solve work (DB writes + validation).
        # Otherwise, even if HiGHS stops close to timeLimit, the API hard timeout can
        # still kill the worker while persisting results.
        try:
            post_solve_grace = int(os.getenv("LP_POST_SOLVE_GRACE_SECONDS", "60") or 60)
        except Exception:
            post_solve_grace = 60
        post_solve_grace = max(0, int(post_solve_grace))

        solve_budget = max(1.0, float(remaining_total) - float(post_solve_grace))
        print(
            f"[LP solver] Budget: remaining_total={remaining_total:.1f}s, solve_budget={solve_budget:.1f}s, post_solve_grace={post_solve_grace}s",
            file=sys.stderr,
        )

        def _env_bool_local(name: str, default: bool) -> bool:
            raw = os.getenv(name)
            if raw is None:
                return bool(default)
            return raw.strip().lower() not in {"0", "false", "no"}

        def _solve_with_timeout(problem: lp.LpProblem, *, seconds: float) -> int:
            """Solve with HiGHS solver with timeout.

            HiGHS is significantly faster than CBC for large MIP problems.
            Uses the highspy Python binding (not the CMD line binary).
            """
            # Use HiGHS via highspy Python binding (not HiGHS_CMD which needs external binary)
            # PuLP 3.x exposes HiGHS(mip/msg/gapAbs/gapRel/threads/timeLimit, **solverParams).
            def _env_bool(name: str, default: bool) -> bool:
                raw = os.getenv(name)
                if raw is None:
                    return bool(default)
                return raw.strip().lower() not in {"0", "false", "no"}

            def _env_int(name: str, default: int | None) -> int | None:
                raw = os.getenv(name)
                if raw is None or not str(raw).strip():
                    return default
                try:
                    return int(str(raw).strip())
                except Exception:
                    return default

            def _env_float(name: str, default: float | None) -> float | None:
                raw = os.getenv(name)
                if raw is None or not str(raw).strip():
                    return default
                try:
                    return float(str(raw).strip())
                except Exception:
                    return default

            msg = _env_bool("LP_HIGHS_MSG", False)

            # Threads: default to all logical cores (bounded at >=1). Allow override.
            threads = _env_int("LP_HIGHS_THREADS", None)
            if threads is None:
                try:
                    threads = int(os.cpu_count() or 1)
                except Exception:
                    threads = 1
            threads = max(1, int(threads))

            # Gap: allow early stop once we have a good solution.
            # Set to 0/empty to disable (run until optimal or time limit).
            gap_rel = _env_float("LP_HIGHS_GAP_REL", None)
            if gap_rel is not None and float(gap_rel) <= 0:
                gap_rel = None

            highs_solver = lp.HiGHS(
                msg=bool(msg),
                timeLimit=float(seconds),
                threads=int(threads),
                gapRel=gap_rel,
                presolve="on",
            )
            print(
                f"[LP solver] Using HiGHS via highspy (timeLimit={seconds:.1f}s, threads={threads}, gapRel={gap_rel})",
                file=sys.stderr,
            )
            return problem.solve(highs_solver)

        # Multi-phase soft-constraint count minimization:
        # - Early phases: minimize selected soft-violation counts (SC4/SC1/SC5/SC6/SC3)
        # - Final phase: optimize the original objective under those best-known count bounds.
        #
        # This keeps soft constraints feasible while strongly reducing violation *cases*.
        status: int

        try:
            enable_sc6_two_phase = _env_bool_local("LP_SC6_TWO_PHASE", True)
        except Exception:
            enable_sc6_two_phase = True

        try:
            enable_sc5_two_phase = _env_bool_local("LP_SC5_TWO_PHASE", True)
        except Exception:
            enable_sc5_two_phase = True

        try:
            enable_sc3_two_phase = _env_bool_local("LP_SC3_TWO_PHASE", True)
        except Exception:
            enable_sc3_two_phase = True

        try:
            enable_sc1_two_phase = _env_bool_local("LP_SC1_TWO_PHASE", True)
        except Exception:
            enable_sc1_two_phase = True

        try:
            enable_sc4_two_phase = _env_bool_local("LP_SC4_TWO_PHASE", True)
        except Exception:
            enable_sc4_two_phase = True

        try:
            enable_sc7_two_phase = _env_bool_local("LP_SC7_TWO_PHASE", True)
        except Exception:
            enable_sc7_two_phase = True

        relax_expr = lp.lpSum(relax_terms) if relax_terms else 0
        original_objective = model.objective

        def _set_objective(problem: lp.LpProblem, expr) -> None:
            try:
                problem.setObjective(expr)
            except Exception:
                problem.objective = expr

        sc3_count_expr = None
        if bool(enable_sc3_two_phase) and bool(optimize_sc3) and float(solve_budget) >= 20.0:
            sc3_count_terms: list[lp.LpAffineExpression | lp.LpVariable] = []

            for key, var in x.items():
                if int(penalty_custodian.get(key, 0)) > 0:
                    sc3_count_terms.append(var)

            for (off_id, mtype, room_id, ts1_id, ts2_id), var in y.items():
                k1 = (off_id, mtype, room_id, ts1_id)
                k2 = (off_id, mtype, room_id, ts2_id)
                if int(penalty_custodian.get(k1, 0)) > 0 or int(penalty_custodian.get(k2, 0)) > 0:
                    sc3_count_terms.append(var)

            for (off_id, mtype, room_id, ts1_id, ts2_id), var in z.items():
                k1 = (off_id, mtype, room_id, ts1_id)
                k2 = (off_id, mtype, room_id, ts2_id)
                if int(penalty_custodian.get(k1, 0)) > 0 or int(penalty_custodian.get(k2, 0)) > 0:
                    sc3_count_terms.append(var)

            if sc3_count_terms:
                sc3_count_expr = lp.lpSum(sc3_count_terms)

        phases: list[tuple[str, object]] = []
        # Prioritize requested quality terms first: SC4 (night avoidance), SC6 (teaching-day gaps), SC3 (custodian).
        if bool(enable_sc4_two_phase) and (sc4_case_expr is not None or sc4_count_expr is not None) and float(solve_budget) >= 10.0:
            phases.append(("SC4", sc4_case_expr if sc4_case_expr is not None else sc4_count_expr))
        if bool(enable_sc7_two_phase) and (sc7_case_expr is not None or sc7_count_expr is not None) and float(solve_budget) >= 10.0:
            phases.append(("SC7", sc7_case_expr if sc7_case_expr is not None else sc7_count_expr))
        if bool(enable_sc6_two_phase) and bool(apply_sc6) and sc6_count_expr is not None and float(solve_budget) >= 30.0:
            phases.append(("SC6", sc6_count_expr))
        if sc3_count_expr is not None:
            phases.append(("SC3", sc3_count_expr))
        if bool(enable_sc1_two_phase) and bool(apply_sc1) and sc1_count_expr is not None and float(solve_budget) >= 15.0:
            phases.append(("SC1", sc1_count_expr))
        if bool(enable_sc5_two_phase) and bool(apply_sc5) and sc5_count_expr is not None and float(solve_budget) >= 30.0:
            phases.append(("SC5", sc5_count_expr))

        if phases:
            # Allocate time: keep most budget for the final objective optimization.
            if len(phases) == 1:
                p1 = min(max(3.0, float(solve_budget) * 0.20), max(3.0, float(solve_budget) * 0.40))
                phase_seconds = [float(p1)]
            else:
                # Multiple count-min phases: allocate based on priority.
                # Reserve a substantial final phase budget so feasibility/objective search
                # is not starved by early count-min phases.
                weights = {
                    "SC4": 0.20,
                    "SC7": 0.18,
                    "SC6": 0.12,
                    "SC3": 0.14,
                    "SC1": 0.10,
                    "SC5": 0.08,
                }
                raw_secs = [max(3.0, float(solve_budget) * float(weights.get(name, 0.10))) for name, _expr in phases]

                try:
                    phase_budget_cap_ratio = float(os.getenv("LP_PHASE_BUDGET_CAP_RATIO", "0.40") or 0.40)
                except Exception:
                    phase_budget_cap_ratio = 0.40
                phase_budget_cap_ratio = max(0.10, min(0.80, float(phase_budget_cap_ratio)))

                cap = min(max(3.0, float(solve_budget) * phase_budget_cap_ratio), max(3.0, float(solve_budget) - 3.0))
                total = float(sum(raw_secs))
                if total > cap:
                    scale = float(cap) / float(total) if total > 0 else 1.0
                    raw_secs = [max(1.0, float(s) * float(scale)) for s in raw_secs]

                phase_seconds = [float(s) for s in raw_secs]

            remaining = float(solve_budget) - float(sum(phase_seconds))
            final_seconds = max(1.0, float(remaining))

            print(
                f"[LP solver] Multi-phase enabled: phases={','.join(n for n, _ in phases)}, seconds={','.join(f'{s:.1f}' for s in phase_seconds)}; final={final_seconds:.1f}s",
                file=sys.stderr,
            )

            # Run count-minimization phases in order, adding an upper-bound constraint each time.
            for (name, expr), seconds in zip(phases, phase_seconds):
                _set_objective(model, relax_expr + expr)
                st1 = _solve_with_timeout(model, seconds=float(seconds))
                st1_name = lp.LpStatus.get(st1, str(st1))
                best_val = lp.value(expr)

                best_int: int | None = None
                try:
                    if best_val is not None:
                        best_int = max(0, int(round(float(best_val))))
                except Exception:
                    best_int = None

                # Restore original objective before adding bound/logging.
                _set_objective(model, original_objective)

                if st1_name in ("Optimal", "Feasible") and best_int is not None:
                    model += expr <= int(best_int)
                    print(
                        f"[LP solver] {name} phase status={st1_name}, bound {name}_count<= {best_int}",
                        file=sys.stderr,
                    )
                else:
                    print(
                        f"[LP solver] {name} phase status={st1_name}; skipping bound (val={best_val})",
                        file=sys.stderr,
                    )

            # Final phase: optimize original objective under any bounds.
            _set_objective(model, original_objective)
            status = _solve_with_timeout(model, seconds=float(final_seconds))
        else:
            status = _solve_with_timeout(model, seconds=float(solve_budget))
        _mark_stage("solve")
    except Exception as e:
        solver_run.status = "failed"
        solver_run.error_message = f"LP solve failed to run: {e}"
        db.commit()
        db.refresh(solver_run)
        return solver_run

    status_name = lp.LpStatus.get(status, str(status))

    def _has_feasible_incumbent() -> bool:
        """Heuristic: detect whether the solver produced a complete meeting assignment.

        HiGHS can stop on time limit and PuLP may report "Not Solved" even when a
        feasible incumbent exists. In that case, variable values still contain a
        usable schedule. We accept it if every meeting has exactly one selection.
        """

        for mk in meeting_keys:
            chosen = 0
            for var in (meeting_x_vars.get(mk, []) or []):
                if is_selected(lp.value(var)):
                    chosen += 1
            for var in (meeting_y_vars.get(mk, []) or []):
                if is_selected(lp.value(var)):
                    chosen += 1
            for var in (meeting_z_vars.get(mk, []) or []):
                if is_selected(lp.value(var)):
                    chosen += 1
            if chosen != 1:
                return False
        return True

    ok = status_name in ("Optimal", "Feasible")
    if (not ok) and _has_feasible_incumbent():
        print(
            f"[LP solver] Non-final status={status_name}, but a complete feasible incumbent was found; continuing.",
            file=sys.stderr,
        )
        ok = True

    if not ok:
        # First retry: keep the organizational rules intact and switch to slack-based
        # relaxation instead of silently dropping pairing policies.
        if (not relax_hard_constraints) and auto_relax_on_infeasible:
            # Give the relaxation retry a meaningful budget: at least half the
            # original time limit so it can rebuild the (larger) model and solve.
            remaining2 = max(
                max(1, int(deadline_solve - _time.time())),
                min(int(time_limit_seconds * 0.5), 300),
            )
            print(
                f"[LP solver] Strict model infeasible (status={status_name}); retrying with relaxation while preserving lecture pairing/day-pattern rules (timeLimit={remaining2}s).",
                file=sys.stderr,
            )
            return run_lp_solver_from_db(
                db,
                academic_year=academic_year,
                semester=semester,
                solver_run=solver_run,
                time_limit_seconds=int(remaining2),
                relax_hard_constraints=True,
                lp_random_seed=lp_random_seed,
                lp_tiebreak_eps=lp_tiebreak_eps,
                enforce_lecture_pair_same_room_time=enforce_lecture_pair_same_room_time,
                enforce_lecture_day_patterns=enforce_lecture_day_patterns,
                enforce_6unit_lect_lab_pairing=enforce_6unit_lect_lab_pairing,
                enforce_lab_pair_by_count=enforce_lab_pair_by_count,
                _attempt_history=_attempt_history,
            )

        # Optional policy fallbacks: these are now explicit opt-ins only.
        if (
            (not relax_hard_constraints)
            and bool(enforce_lecture_pair_same_room_time)
            and allow_disable_lecture_pair_same_room_time_on_infeasible
        ):
            remaining2 = max(1, int(deadline_solve - _time.time()))
            print(
                f"[LP solver] Strict model infeasible (status={status_name}); retrying with LP_LECTURE_PAIR_SAME_ROOM_TIME=0 (timeLimit={remaining2}s).",
                file=sys.stderr,
            )
            return run_lp_solver_from_db(
                db,
                academic_year=academic_year,
                semester=semester,
                solver_run=solver_run,
                time_limit_seconds=int(remaining2),
                relax_hard_constraints=False,
                lp_random_seed=lp_random_seed,
                lp_tiebreak_eps=lp_tiebreak_eps,
                enforce_lecture_pair_same_room_time=False,
                enforce_lecture_day_patterns=enforce_lecture_day_patterns,
                enforce_6unit_lect_lab_pairing=enforce_6unit_lect_lab_pairing,
                enforce_lab_pair_by_count=enforce_lab_pair_by_count,
                _attempt_history=_attempt_history,
            )

        if (
            (not relax_hard_constraints)
            and bool(enforce_lecture_day_patterns)
            and allow_disable_lecture_day_patterns_on_infeasible
        ):
            remaining2 = max(1, int(deadline_solve - _time.time()))
            print(
                f"[LP solver] Strict model infeasible (status={status_name}); retrying with LP_ENFORCE_LECTURE_DAY_PATTERNS=0 (timeLimit={remaining2}s).",
                file=sys.stderr,
            )
            return run_lp_solver_from_db(
                db,
                academic_year=academic_year,
                semester=semester,
                solver_run=solver_run,
                time_limit_seconds=int(remaining2),
                relax_hard_constraints=False,
                lp_random_seed=lp_random_seed,
                lp_tiebreak_eps=lp_tiebreak_eps,
                enforce_lecture_pair_same_room_time=enforce_lecture_pair_same_room_time,
                enforce_lecture_day_patterns=False,
                enforce_6unit_lect_lab_pairing=enforce_6unit_lect_lab_pairing,
                enforce_lab_pair_by_count=enforce_lab_pair_by_count,
                _attempt_history=_attempt_history,
            )

        if (
            (not relax_hard_constraints)
            and bool(enforce_6unit_lect_lab_pairing)
            and allow_disable_6unit_lect_lab_pairing_on_infeasible
        ):
            remaining2 = max(1, int(deadline_solve - _time.time()))
            print(
                f"[LP solver] Strict model infeasible (status={status_name}); retrying with LP_ENFORCE_6UNIT_LECT_LAB_PAIRING=0 (timeLimit={remaining2}s).",
                file=sys.stderr,
            )
            return run_lp_solver_from_db(
                db,
                academic_year=academic_year,
                semester=semester,
                solver_run=solver_run,
                time_limit_seconds=int(remaining2),
                relax_hard_constraints=False,
                lp_random_seed=lp_random_seed,
                lp_tiebreak_eps=lp_tiebreak_eps,
                enforce_lecture_pair_same_room_time=enforce_lecture_pair_same_room_time,
                enforce_lecture_day_patterns=enforce_lecture_day_patterns,
                enforce_6unit_lect_lab_pairing=False,
                enforce_lab_pair_by_count=enforce_lab_pair_by_count,
                _attempt_history=_attempt_history,
            )

        if (
            (not relax_hard_constraints)
            and bool(enforce_lab_pair_by_count)
            and allow_disable_lab_pair_by_count_on_infeasible
        ):
            remaining2 = max(1, int(deadline_solve - _time.time()))
            print(
                f"[LP solver] Strict model infeasible (status={status_name}); retrying with LP_ENFORCE_LAB_PAIR_BY_COUNT=0 (timeLimit={remaining2}s).",
                file=sys.stderr,
            )
            return run_lp_solver_from_db(
                db,
                academic_year=academic_year,
                semester=semester,
                solver_run=solver_run,
                time_limit_seconds=int(remaining2),
                relax_hard_constraints=False,
                lp_random_seed=lp_random_seed,
                lp_tiebreak_eps=lp_tiebreak_eps,
                enforce_lecture_pair_same_room_time=enforce_lecture_pair_same_room_time,
                enforce_lecture_day_patterns=enforce_lecture_day_patterns,
                enforce_6unit_lect_lab_pairing=enforce_6unit_lect_lab_pairing,
                enforce_lab_pair_by_count=False,
                _attempt_history=_attempt_history,
            )

        attempt_lines = ""
        try:
            if _attempt_history:
                attempt_lines = "\n\nAttempt path (outer → inner):\n" + "\n".join(f"- {x}" for x in _attempt_history)
        except Exception:
            attempt_lines = ""

        solver_run.status = "failed"
        solver_run.error_message = (
            f"No feasible schedule found (status={status_name}).\n"
            "All meetings had at least one option, so infeasibility is caused by global conflicts.\n"
            "Common hard-constraint causes include: HC2 (prof overlap), HC3 (room overlap), "
            "HC7/HC8 (no 3 consecutive), HC9 (no consecutive labs), HC15 (locked room/timeslot), HC16 (course timeslot), "
            "HC4 (capacity), HC5 (lab room).\n"
            + _constrained_meetings_summary(limit=10)
            + "\n\n"
            + _diagnose_infeasibility(limit=10)
            + attempt_lines
        )
        db.commit()
        db.refresh(solver_run)
        return solver_run

    try:
        if _tick("post_solve"):
            return solver_run

        offering_by_id = {o.offering_id: o for o in offerings}
        created = []

        # NOTE: Avoid calling _tick() inside these loops once we start staging new
        # GeneratedSchedule objects, because _tick() commits and would flush partial schedules.
        def _should_abort_no_commit(stage: str) -> bool:
            try:
                db.refresh(solver_run)
            except Exception:
                pass
            if str(getattr(solver_run, "status", "")) != "running":
                return True
            # During post-solve we allow a wall-clock cushion for DB writes.
            if _time.time() > deadline_post:
                return True
            return False

        def _abort_with_timeout(stage: str) -> models.SolverRun:
            try:
                db.rollback()
            except Exception:
                pass
            solver_run.status = "failed"
            solver_run.error_message = f"Time limit exceeded during LP stage: {stage}."
            db.commit()
            db.refresh(solver_run)
            return solver_run

        if _should_abort_no_commit("persist_schedules"):
            return _abort_with_timeout("persist_schedules")

        # Build a robust selection: pick the best-scoring assignment var per meeting.
        # This avoids rare cases where the solver reports a feasible/optimal status but
        # PuLP exposes values that are slightly fractional or don't cross the 0.5 threshold.
        best_val_by_mk: dict[tuple[int, str], float] = {}
        best_kind_by_mk: dict[tuple[int, str], str] = {}
        best_key_by_mk: dict[tuple[int, str], tuple] = {}
        sum_pos_by_mk: dict[tuple[int, str], float] = {}
        any_value_by_mk: dict[tuple[int, str], bool] = {}

        def _val(v: lp.LpVariable) -> float | None:
            try:
                vv = lp.value(v)
            except Exception:
                vv = None
            if vv is None:
                return None
            try:
                return float(vv)
            except Exception:
                return None

        def _consider(mk: tuple[int, str], kind: str, key: tuple, v: lp.LpVariable) -> None:
            vv = _val(v)
            if vv is None:
                return
            any_value_by_mk[mk] = True
            if vv > 0:
                sum_pos_by_mk[mk] = float(sum_pos_by_mk.get(mk, 0.0)) + float(vv)
            cur = best_val_by_mk.get(mk)
            if cur is None or float(vv) > float(cur):
                best_val_by_mk[mk] = float(vv)
                best_kind_by_mk[mk] = str(kind)
                best_key_by_mk[mk] = key

        _persist_counter = 0
        for key, var in x.items():
            _persist_counter += 1
            if (_persist_counter % 5000) == 0 and _should_abort_no_commit("persist_schedules"):
                return _abort_with_timeout("persist_schedules")
            off_id, mtype, _room_id, _ts_id = key
            _consider((int(off_id), str(mtype)), "x", key, var)

        for key, var in y.items():
            off_id, mtype, _room_id, _ts1, _ts2 = key
            _consider((int(off_id), str(mtype)), "y", key, var)

        for key, var in z.items():
            off_id, mtype, _room_id, _ts1, _ts2 = key
            _consider((int(off_id), str(mtype)), "z", key, var)

        missing_meetings: list[tuple[int, str]] = []
        weak_meetings: list[tuple[int, str]] = []
        for mk in meeting_keys:
            if mk not in best_kind_by_mk:
                missing_meetings.append((int(mk[0]), str(mk[1])))
                continue
            mv = float(best_val_by_mk.get(mk, 0.0) or 0.0)
            sp = float(sum_pos_by_mk.get(mk, 0.0) or 0.0)
            # Normal case: binary solution.
            if mv >= 0.5:
                continue
            # Fallback: accept argmax when the meeting's values sum to ~1.
            if sp >= 0.9 and mv > 0.0:
                weak_meetings.append((int(mk[0]), str(mk[1])))
                continue
            missing_meetings.append((int(mk[0]), str(mk[1])))

        if missing_meetings:
            try:
                db.rollback()
            except Exception:
                pass
            sample = missing_meetings[:20]
            solver_run.status = "failed"
            solver_run.error_message = (
                "LP returned a feasible/optimal status but assignment variable values were incomplete/invalid.\n"
                "This can happen due to solver/PuLP integration issues under time limits.\n"
                f"status={status_name}; missing_meetings={len(missing_meetings)}; sample={sample}"
            )
            db.commit()
            db.refresh(solver_run)
            return solver_run

        for mk in meeting_keys:
            kind = best_kind_by_mk.get(mk)
            key = best_key_by_mk.get(mk)
            if not kind or not key:
                continue
            if kind == "x":
                off_id, mtype, room_id, timeslot_id = key
                ts = timeslot_by_id.get(int(timeslot_id))
                if not ts:
                    continue
                off_obj = offering_by_id.get(int(off_id))
                _ov_pid = _prof_overrides.get(int(off_id))
                snapshot = get_offering_snapshot(
                    off_obj,
                    professor_id_override=_ov_pid,
                    professor_name_override=_prof_names.get(_ov_pid) if _ov_pid else None,
                )
                base_type = _base_mtype(str(mtype))
                inst = _meeting_instance(str(mtype))
                schedule = models.GeneratedSchedule(
                    offering_id=int(off_id),
                    **snapshot,
                    room_id=int(room_id),
                    day_of_week=ts.day_of_week,
                    start_time=ts.start_time,
                    end_time=ts.end_time,
                    timeslot_id=ts.timeslot_id,
                    meeting_type=base_type,
                    meeting_pattern=(
                        getattr(off_obj, "lecture_pattern", None)
                        if (off_obj is not None and base_type == "lecture")
                        else getattr(off_obj, "lab_pattern", None)
                        if (off_obj is not None and base_type == "lab")
                        else None
                    ),
                    meeting_instance=int(inst),
                    schedule_source="automated",
                    solver_run_id=solver_run.solver_run_id,
                )
                db.add(schedule)
                created.append(schedule)
            elif kind == "y":
                off_id, mtype, room_id, ts1_id, ts2_id = key
                ts1 = timeslot_by_id.get(int(ts1_id))
                ts2 = timeslot_by_id.get(int(ts2_id))
                if not ts1 or not ts2:
                    continue
                pattern = y_pattern.get((off_id, mtype, room_id, ts1_id, ts2_id))
                off_obj = offering_by_id.get(int(off_id))
                _ov_pid = _prof_overrides.get(int(off_id))
                snapshot = get_offering_snapshot(
                    off_obj,
                    professor_id_override=_ov_pid,
                    professor_name_override=_prof_names.get(_ov_pid) if _ov_pid else None,
                )
                base_type = _base_mtype(str(mtype))
                schedule1 = models.GeneratedSchedule(
                    offering_id=int(off_id),
                    **snapshot,
                    room_id=int(room_id),
                    day_of_week=ts1.day_of_week,
                    start_time=ts1.start_time,
                    end_time=ts1.end_time,
                    timeslot_id=ts1.timeslot_id,
                    meeting_type=base_type,
                    meeting_pattern=pattern,
                    meeting_instance=1,
                    schedule_source="automated",
                    solver_run_id=solver_run.solver_run_id,
                )
                schedule2 = models.GeneratedSchedule(
                    offering_id=int(off_id),
                    **snapshot,
                    room_id=int(room_id),
                    day_of_week=ts2.day_of_week,
                    start_time=ts2.start_time,
                    end_time=ts2.end_time,
                    timeslot_id=ts2.timeslot_id,
                    meeting_type=base_type,
                    meeting_pattern=pattern,
                    meeting_instance=2,
                    schedule_source="automated",
                    solver_run_id=solver_run.solver_run_id,
                )
                db.add(schedule1)
                db.add(schedule2)
                created.append(schedule1)
                created.append(schedule2)
            elif kind == "z":
                off_id, mtype, room_id, ts1_id, ts2_id = key
                ts1 = timeslot_by_id.get(int(ts1_id))
                ts2 = timeslot_by_id.get(int(ts2_id))
                if not ts1 or not ts2:
                    continue
                off_obj = offering_by_id.get(int(off_id))
                _ov_pid = _prof_overrides.get(int(off_id))
                snapshot = get_offering_snapshot(
                    off_obj,
                    professor_id_override=_ov_pid,
                    professor_name_override=_prof_names.get(_ov_pid) if _ov_pid else None,
                )
                base_type = _base_mtype(str(mtype))
                inst = _meeting_instance(str(mtype))
                schedule = models.GeneratedSchedule(
                    offering_id=int(off_id),
                    **snapshot,
                    room_id=int(room_id),
                    day_of_week=ts1.day_of_week,
                    start_time=ts1.start_time,
                    end_time=ts2.end_time,
                    timeslot_id=ts1.timeslot_id,
                    meeting_type=base_type,
                    meeting_pattern=(
                        getattr(off_obj, "lab_pattern", None)
                        if base_type == "lab"
                        else getattr(off_obj, "lecture_pattern", None)
                    ),
                    meeting_instance=int(inst),
                    schedule_source="automated",
                    solver_run_id=solver_run.solver_run_id,
                )
                db.add(schedule)
                created.append(schedule)

        # Defensive completeness check: ensure every offering in this run has at least
        # one persisted GeneratedSchedule row. If not, abort without committing partial data.
        expected_offering_ids = {int(o.offering_id) for o in offerings}
        created_offering_ids = {int(s.offering_id) for s in created}
        missing_offering_ids = sorted(expected_offering_ids - created_offering_ids)
        if missing_offering_ids:
            try:
                db.rollback()
            except Exception:
                pass
            sample = missing_offering_ids[:25]
            labels = []
            for off_id in sample:
                off_obj = offering_by_id.get(int(off_id))
                if off_obj and off_obj.course:
                    labels.append(f"offering_id={off_id} ({off_obj.course.course_code})")
                else:
                    labels.append(f"offering_id={off_id}")
            solver_run.status = "failed"
            solver_run.error_message = (
                "LP produced a solution, but not all offerings were persisted into schedules.\n"
                "This typically happens when solver variable values are near-1.0/0.0 due to numeric tolerance.\n"
                f"Missing {len(missing_offering_ids)} offering(s): " + ", ".join(labels)
                + ("" if len(missing_offering_ids) <= len(sample) else " ...")
            )
            db.commit()
            db.refresh(solver_run)
            return solver_run

        db.commit()
        _mark_stage("persist_schedules")

        if _should_abort_no_commit("validate_schedules"):
            return _abort_with_timeout("validate_schedules")

        validator = ScheduleValidator(db)
        total_violations = 0
        total_penalty = 0

        _val_counter = 0
        for sched in created:
            _val_counter += 1
            if (_val_counter % 200) == 0 and _should_abort_no_commit("validate_schedules"):
                return _abort_with_timeout("validate_schedules")
            val = validator.validate_schedule_entry(
                sched.offering_id,
                sched.room_id,
                sched.day_of_week,
                sched.start_time,
                sched.end_time,
                sched.timeslot_id,
                sched.meeting_type,
                solver_run_id=solver_run.solver_run_id,
                exclude_schedule_id=sched.schedule_id,
                override_professor_id=_prof_overrides.get(int(sched.offering_id)),
            )
            for v in val.get("violations", []):
                rule_code = v.get("rule_code") if isinstance(v, dict) else None
                message = v.get("message") if isinstance(v, dict) else str(v)
                if not rule_code:
                    continue
                rule = db.query(models.ViolationRule).filter(models.ViolationRule.rule_code == rule_code).first()
                if not rule:
                    continue
                try:
                    if hasattr(rule, "enabled") and bool(getattr(rule, "enabled")) is False:
                        continue
                except Exception:
                    pass
                db.add(models.ScheduleViolation(schedule_id=sched.schedule_id, rule_id=rule.rule_id, violation_details=message))
                total_violations += 1
                total_penalty += int(rule.penalty_points or 0)

            for w in val.get("warnings", []):
                rule_code = w.get("rule_code") if isinstance(w, dict) else None
                message = w.get("message") if isinstance(w, dict) else str(w)
                if not rule_code:
                    continue
                rule = db.query(models.ViolationRule).filter(models.ViolationRule.rule_code == rule_code).first()
                if not rule:
                    continue
                try:
                    if hasattr(rule, "enabled") and bool(getattr(rule, "enabled")) is False:
                        continue
                except Exception:
                    pass
                db.add(models.ScheduleViolation(schedule_id=sched.schedule_id, rule_id=rule.rule_id, violation_details=message))
                total_violations += 1
                total_penalty += int(rule.penalty_points or 0)

        run_level = validator.validate_run_constraints(solver_run.solver_run_id)
        for rec in run_level:
            schedule_id = int(rec.get("schedule_id"))
            rule_code = str(rec.get("rule_code"))
            message = str(rec.get("message"))
            rule = db.query(models.ViolationRule).filter(models.ViolationRule.rule_code == rule_code).first()
            if not rule:
                continue
            try:
                if hasattr(rule, "enabled") and bool(getattr(rule, "enabled")) is False:
                    continue
            except Exception:
                pass
            db.add(models.ScheduleViolation(schedule_id=schedule_id, rule_id=rule.rule_id, violation_details=message))
            total_violations += 1
            total_penalty += int(rule.penalty_points or 0)

        db.commit()
        _mark_stage("validate_schedules")

        hard_count = (
            db.query(models.ScheduleViolation)
            .join(models.ViolationRule, models.ScheduleViolation.rule_id == models.ViolationRule.rule_id)
            .join(models.GeneratedSchedule, models.ScheduleViolation.schedule_id == models.GeneratedSchedule.schedule_id)
            .filter(
                models.GeneratedSchedule.solver_run_id == solver_run.solver_run_id,
                models.ViolationRule.constraint_type == "hard",
                models.ViolationRule.enabled == True,
            )
            .count()
        )

        duration = _time.time() - start
        solver_run.solver_time_seconds = round(duration, 2)
        # Recount from persisted violations so the stored totals match the
        # read-back in get_solver_run_violations (including SC2 multiplier).
        recounted = validator.recount_run_totals(solver_run.solver_run_id)
        solver_run.total_violations = recounted["total_violations"]
        solver_run.total_penalty_points = recounted["total_penalty_points"]

        if hard_count > 0 and not relax_hard_constraints:
            # Finalize the run status FIRST, then try to discard schedules. This prevents the
            # run from remaining stuck in 'running' if deletion/commit fails or the process
            # crashes after validation.
            hard_summary = _summarize_hard_violations_for_run(db, solver_run.solver_run_id)
            solver_run.status = "failed"
            solver_run.error_message = (
                f"Invalid schedule: {hard_count} hard constraint violation(s) detected. Schedules were discarded."
                + ("\n" + hard_summary if hard_summary else "")
            )
            db.commit()
            db.refresh(solver_run)
            try:
                db.query(models.GeneratedSchedule).filter(
                    models.GeneratedSchedule.solver_run_id == solver_run.solver_run_id
                ).delete(synchronize_session=False)
                db.commit()
            except Exception:
                try:
                    db.rollback()
                except Exception:
                    pass
            return solver_run

        if hard_count > 0 and relax_hard_constraints:
            # Keep the schedule, but surface the issue clearly. This mode is meant to be
            # "always produce something" while still implementing all constraints.
            hard_summary = _summarize_hard_violations_for_run(db, solver_run.solver_run_id)
            solver_run.error_message = (
                f"Relaxation mode: schedule contains {hard_count} hard constraint violation(s)."
                + ("\n" + hard_summary if hard_summary else "")
            )

        solver_run.status = "completed"
        db.commit()
        db.refresh(solver_run)
        return solver_run
    except Exception as e:
        try:
            db.rollback()
        except Exception:
            pass
        solver_run.status = "failed"
        solver_run.error_message = f"Failed to persist LP schedules: {e}"
        db.commit()
        db.refresh(solver_run)
        return solver_run
