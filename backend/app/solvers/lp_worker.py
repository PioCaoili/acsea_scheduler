"""LP solver worker entrypoint.

This module exists to allow the API server to execute the LP solver in a separate
process and enforce a hard wall-clock timeout.

Usage (inside the backend container / venv):
  python -m app.solvers.lp_worker <run_id> <academic_year> <semester> <time_limit_seconds>
"""

from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 4:
        print(
            "Usage: python -m app.solvers.lp_worker <run_id> <academic_year> <semester> <time_limit_seconds>",
            file=sys.stderr,
        )
        return 2

    try:
        run_id = int(argv[0])
        academic_year = int(argv[1])
        semester = int(argv[2])
        time_limit_seconds = int(argv[3])
    except Exception as e:
        print(f"Invalid args: {e}", file=sys.stderr)
        return 2

    from app.database import SessionLocal
    from app import models
    from app.solvers.lp_solver import run_lp_solver_from_db
    from app.solvers.shared import _summarize_hard_violations_for_run

    db = SessionLocal()
    try:
        run = db.query(models.SolverRun).filter(models.SolverRun.solver_run_id == run_id).first()
        if not run:
            print(f"SolverRun not found: {run_id}", file=sys.stderr)
            return 1

        # If already cancelled/failed, do nothing.
        if str(run.status) != "running":
            return 0

        import time as _time

        wall_start = _time.time()
        try:
            run_lp_solver_from_db(
                db,
                academic_year=academic_year,
                semester=semester,
                solver_run=run,
                time_limit_seconds=time_limit_seconds,
            )
        except Exception as exc:
            # Best-effort: persist failure details so the API doesn't leave the run stuck.
            try:
                db.rollback()
            except Exception:
                pass
            try:
                db.refresh(run)
                if str(getattr(run, "status", "")) == "running":
                    run.status = "failed"
                    run.error_message = f"LP worker crashed: {type(exc).__name__}: {exc}" if str(exc) else f"LP worker crashed: {type(exc).__name__}"
                    db.commit()
            except Exception:
                pass
            raise

        # Safety net: if the solver function returned without finalizing status,
        # mark the run as failed so it does not remain stuck in 'running'.
        try:
            db.refresh(run)
            if str(getattr(run, "status", "")) == "running":
                # If schedules were persisted and there are no HARD violations, treat the run as
                # completed to avoid overwriting a valid result with this generic error.
                try:
                    sched_count = (
                        db.query(models.GeneratedSchedule)
                        .filter(models.GeneratedSchedule.solver_run_id == int(run_id))
                        .count()
                    )
                except Exception:
                    sched_count = 0

                hard_count = 0
                try:
                    hard_count = (
                        db.query(models.ScheduleViolation)
                        .join(models.ViolationRule, models.ScheduleViolation.rule_id == models.ViolationRule.rule_id)
                        .join(models.GeneratedSchedule, models.ScheduleViolation.schedule_id == models.GeneratedSchedule.schedule_id)
                        .filter(
                            models.GeneratedSchedule.solver_run_id == int(run_id),
                            models.ViolationRule.constraint_type == "hard",
                        )
                        .count()
                    )
                except Exception:
                    hard_count = 0

                if int(sched_count) > 0 and int(hard_count) == 0:
                    run.status = "completed"
                    # Leave error_message as-is if already set; otherwise clear.
                    if not str(getattr(run, "error_message", "") or "").strip():
                        run.error_message = None
                    db.commit()
                else:
                    summary = ""
                    try:
                        summary = _summarize_hard_violations_for_run(db, int(run_id))
                    except Exception:
                        summary = ""
                    run.status = "failed"
                    run.error_message = (
                        "LP worker returned without finalizing run status (still 'running'). "
                        "This indicates an early-return path or a DB commit failure inside the solver."
                        + ("\n" + summary if summary else "")
                    )
                    db.commit()
        except Exception:
            pass

        wall_end = _time.time()
        print(f"LP worker finished in {wall_end - wall_start:.2f}s", file=sys.stderr)
        return 0
    finally:
        try:
            db.close()
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
