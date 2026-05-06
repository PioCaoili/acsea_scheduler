"""ASP (clingo) scheduling solver implementation.

This module is intentionally solver-only: it accepts a SQLAlchemy Session and a SolverRun
record and writes results back to the DB. It imports shared helper utilities from
`app.solvers.shared` to avoid importing FastAPI router code (and thus avoid circular imports).
"""

from __future__ import annotations

from datetime import time as dt_time

from sqlalchemy.orm import Session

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
    get_offering_snapshot,
    lab_day_patterns_for_count,
    lecture_day_patterns_for_count,
    split_lecture_hours_to_slot_durations,
)


def _normalize_asp_mode(asp_mode: str | None) -> str:
    return str(asp_mode or "").strip().lower()


def _resolve_asp_prioritize_feasibility(default_value: bool, asp_mode: str | None) -> bool:
    normalized = _normalize_asp_mode(asp_mode)
    if normalized == "quick":
        return True
    if normalized == "full":
        return False
    return bool(default_value)


def _resolve_asp_warm_start_feasible(default_value: bool, asp_mode: str | None) -> bool:
    normalized = _normalize_asp_mode(asp_mode)
    if normalized in {"quick", "full"}:
        return True
    return bool(default_value)


def run_asp_solver_from_db(
    db: Session,
    *,
    academic_year: int,
    semester: int,
    solver_run: models.SolverRun,
    time_limit_seconds: int = 60,
    asp_random_seed: int | None = None,
    asp_rand_freq: float | None = None,
    asp_mode: str | None = None,
) -> models.SolverRun:
    import time as _time
    import shutil as _shutil
    import os

    # Optimization priority for SC1–SC6.
    # Higher priority values are minimized first (lexicographic optimization).
    # This makes SC1–SC6 "nearly hard": clingo will avoid violating them unless
    # required to keep the instance feasible.
    try:
        sc_primary_priority = int(os.getenv("ASP_SC_PRIMARY_PRIORITY", "50") or 50)
    except Exception:
        sc_primary_priority = 50

    def _get_rule(code: str) -> models.ViolationRule | None:
        try:
            return db.query(models.ViolationRule).filter(models.ViolationRule.rule_code == code).first()
        except Exception:
            return None

    def _get_rule_alias(*codes: str) -> models.ViolationRule | None:
        for code in codes:
            rule = _get_rule(code)
            if rule is not None:
                return rule
        return None

    def _get_env_with_legacy_alias(primary: str, legacy: str, default: str = "") -> str:
        primary_value = str(os.getenv(primary, "") or "").strip()
        if primary_value:
            return primary_value
        legacy_value = str(os.getenv(legacy, "") or "").strip()
        if legacy_value:
            return legacy_value
        return str(default or "").strip()

    def _rule_cfg(code: str, *, default_enabled: bool, default_penalty: int) -> tuple[bool, bool, int]:
        """Return (enabled, is_hard, penalty_points)."""
        rule = _get_rule(code)
        if rule is None:
            return (bool(default_enabled), False, int(default_penalty))

        try:
            if hasattr(rule, "enabled") and bool(getattr(rule, "enabled")) is False:
                return (False, False, 0)
        except Exception:
            pass

        try:
            is_hard = str(getattr(rule, "constraint_type", "") or "").strip().lower() == "hard"
        except Exception:
            is_hard = False

        try:
            penalty = int(getattr(rule, "penalty_points", None) or 0)
        except Exception:
            penalty = 0

        if (not is_hard) and penalty <= 0:
            # Soft rule with no penalty does nothing.
            return (False, False, 0)

        if penalty <= 0:
            penalty = int(default_penalty)

        return (True, bool(is_hard), int(penalty))

    start = _time.time()
    diag_stats: str = ""

    # - block: prefer a single 3.0h timeslot when available
    # - auto: prefer split if possible, else block
    # 3-hour lecture policy for ASP.
    # Supported:
    # - prefer_block (default): use a single 3h block if the grid supports it, else split to 2×1.5h
    # - split: prefer split to 2×1.5h, else block
    # - block: prefer a single 3h block, else split
    # - auto: legacy (same as split)
    #
    # Backward compatible: if ASP_3H_POLICY is unset, fall back to LP_3H_POLICY.
    asp_3h_policy = (os.getenv("ASP_3H_POLICY", "") or "").strip().lower()
    if not asp_3h_policy:
        # Default to split so 3h lectures become 1.5 + 1.5 when supported.
        asp_3h_policy = (os.getenv("LP_3H_POLICY", "split") or "split").strip().lower()
    if asp_3h_policy not in {"split", "block", "auto", "prefer_block"}:
        asp_3h_policy = "split"

    # ------------------------------------------------------------------
    # Optional policy toggles + UNSAT diagnostics.
    # These are schedule-shaping constraints (not paper hard constraints) and some
    # datasets can become infeasible when enforced strictly.
    # ------------------------------------------------------------------
    asp_auto_relax_on_infeasible = (os.getenv("ASP_AUTO_RELAX_ON_INFEASIBLE", "1") or "1").strip().lower() not in {
        "0",
        "false",
        "no",
    }
    asp_strict_pairing = (os.getenv("ASP_STRICT_PAIRING", "0") or "0").strip().lower() in {"1", "true", "yes"}
    asp_enforce_lecture_day_patterns = (os.getenv("ASP_ENFORCE_LECTURE_DAY_PATTERNS", "1") or "1").strip().lower() not in {
        "0",
        "false",
        "no",
    }
    asp_enforce_lecture_pair_same_start = (os.getenv("ASP_LECTURE_PAIR_SAME_START", "1") or "1").strip().lower() not in {
        "0",
        "false",
        "no",
    }
    asp_enforce_single_lect_lab_pairing = (os.getenv("ASP_ENFORCE_SINGLE_LECT_LAB_PAIRING", "1") or "1").strip().lower() not in {
        "0",
        "false",
        "no",
    }
    asp_enforce_lab_pair_by_count = (os.getenv("ASP_ENFORCE_LAB_PAIR_BY_COUNT", os.getenv("LP_ENFORCE_LAB_PAIR_BY_COUNT", "1")) or "1").strip().lower() not in {
        "0",
        "false",
        "no",
    }
    asp_enforce_lab_day_pairing = (os.getenv("ASP_ENFORCE_LAB_DAY_PAIRING", "1") or "1").strip().lower() not in {
        "0",
        "false",
        "no",
    }
    asp_enforce_split_lecture_distinct_days = (os.getenv("ASP_SPLIT_LECTURE_DISTINCT_DAYS", "1") or "1").strip().lower() not in {
        "0",
        "false",
        "no",
    }
    asp_enforce_3plus_same_start = (os.getenv("ASP_3PLUS_SAME_START", "1") or "1").strip().lower() not in {
        "0",
        "false",
        "no",
    }
    asp_preserve_day_pairing_on_relax = (os.getenv("ASP_PRESERVE_DAY_PAIRING_ON_RELAX", "1") or "1").strip().lower() not in {
        "0",
        "false",
        "no",
    }
    asp_preserve_lect_lab_pairing_on_relax = (os.getenv("ASP_PRESERVE_LECT_LAB_PAIRING_ON_RELAX", "1") or "1").strip().lower() not in {
        "0",
        "false",
        "no",
    }
    asp_dump_program_on_unsat = (os.getenv("ASP_DUMP_PROGRAM_ON_UNSAT", "0") or "0").strip().lower() in {"1", "true", "yes"}

    # Strict mode: never auto-relax and always enforce pairing policies.
    if asp_strict_pairing:
        asp_auto_relax_on_infeasible = False
        asp_enforce_lecture_day_patterns = True
        asp_enforce_lecture_pair_same_start = True
        asp_enforce_single_lect_lab_pairing = True
        asp_enforce_lab_pair_by_count = True
        asp_enforce_lab_day_pairing = True
        asp_enforce_split_lecture_distinct_days = True
        asp_enforce_3plus_same_start = True
        asp_preserve_day_pairing_on_relax = True
        asp_preserve_lect_lab_pairing_on_relax = True

    # ------------------------------------------------------------------
    # SC4: discourage/forbid late classes for first-year students.
    # Mirror LP behavior: cutoff defaults to 18:00 and can be overridden via
    # LP_FIRST_YEAR_LATE_CUTOFF (HH:MM). Enable/disable + hard/soft + weight
    # are controlled by the ViolationRule row with rule_code="SC4".
    # ------------------------------------------------------------------
    sc4_enabled = False
    sc4_is_hard = False
    sc4_penalty = 0
    sc4_cutoff_minutes = 18 * 60

    try:
        raw_cutoff = (os.getenv("LP_FIRST_YEAR_LATE_CUTOFF", "18:00") or "18:00").strip()
        hh, mm = raw_cutoff.split(":", 1)
        t = dt_time(int(hh), int(mm))
        sc4_cutoff_minutes = int(t.hour) * 60 + int(t.minute)
    except Exception:
        sc4_cutoff_minutes = 18 * 60

    try:
        sc4_rule = db.query(models.ViolationRule).filter(models.ViolationRule.rule_code == "SC4").first()
    except Exception:
        sc4_rule = None

    if sc4_rule is not None:
        try:
            if hasattr(sc4_rule, "enabled") and bool(getattr(sc4_rule, "enabled")) is False:
                sc4_enabled = False
            else:
                sc4_enabled = True
                try:
                    sc4_type = str(getattr(sc4_rule, "constraint_type", "") or "").strip().lower()
                except Exception:
                    sc4_type = ""
                sc4_is_hard = sc4_type == "hard"
                try:
                    sc4_penalty = int(getattr(sc4_rule, "penalty_points", None) or 0)
                except Exception:
                    sc4_penalty = 0
        except Exception:
            sc4_enabled = False
            sc4_is_hard = False
            sc4_penalty = 0

    apply_sc4 = bool(sc4_enabled and (sc4_is_hard or sc4_penalty > 0))

    try:
        sc4_first_year_weight_multiplier = int((os.getenv("ASP_SC4_FIRST_YEAR_WEIGHT_MULTIPLIER", "3") or "3").strip())
    except Exception:
        sc4_first_year_weight_multiplier = 3
    sc4_first_year_weight_multiplier = max(1, int(sc4_first_year_weight_multiplier))
    try:
        sc4_second_year_weight_multiplier = int((os.getenv("ASP_SC4_SECOND_YEAR_WEIGHT_MULTIPLIER", "2") or "2").strip())
    except Exception:
        sc4_second_year_weight_multiplier = 2
    sc4_second_year_weight_multiplier = max(1, int(sc4_second_year_weight_multiplier))

    # ------------------------------------------------------------------
    # SC1/SC2/SC3/SC5: Prefer to avoid these violations as much as possible.
    # We treat them as the solver's primary soft constraints by assigning them
    # a much higher optimization priority than other soft preferences.
    # ------------------------------------------------------------------
    sc1_enabled, sc1_is_hard, sc1_penalty = _rule_cfg("SC1", default_enabled=True, default_penalty=10)
    sc2_enabled, sc2_is_hard, _sc2_db_penalty = _rule_cfg("SC2", default_enabled=True, default_penalty=15)
    sc2_penalty = 5  # hardcoded low weight to match LP solver
    sc3_enabled, sc3_is_hard, _sc3_db_penalty = _rule_cfg("SC3", default_enabled=True, default_penalty=10)
    sc3_penalty = 5  # hardcoded low weight to match LP solver
    sc5_enabled, sc5_is_hard, sc5_penalty = _rule_cfg("SC5", default_enabled=True, default_penalty=10)
    # SC6: Teaching Days Gap
    # Prefer each professor to teach on no more than 4 days per week, and prefer
    # those days to be consecutive (clustered into a continuous block).
    # Policy: treat as a SOFT constraint in ASP to avoid infeasibility.
    sc6_enabled, sc6_is_hard, sc6_penalty = _rule_cfg("SC6", default_enabled=True, default_penalty=10)
    # SC7: avoid Saturday classes for all year levels.
    # Keep this as SOFT by policy.
    sc7_enabled, sc7_is_hard, sc7_penalty = _rule_cfg("SC7", default_enabled=True, default_penalty=10)

    # Keep in sync with LP/validator semantics: preferred max distinct teaching days.
    try:
        sc6_max_days = int(os.getenv("LP_SC6_MAX_DAYS", "4") or 4)
    except Exception:
        sc6_max_days = 4
    if sc6_max_days < 0:
        sc6_max_days = 0

    # SC5 threshold for the middle (idle) slot in a class–free–class triplet.
    # Policy: allow 0–90 minute breaks; penalize only when the gap-slot duration exceeds this.
    try:
        sc5_max_gap_minutes = int((os.getenv("LP_SC5_MAX_GAP_MINUTES", os.getenv("SC5_MAX_GAP_MINUTES", "90")) or "90").strip())
        sc5_max_gap_minutes = max(0, sc5_max_gap_minutes)
    except Exception:
        sc5_max_gap_minutes = 90

    # SC2 is special in ASP: professor assignments are fixed by the data, so overloads
    # cannot be "optimized away" by changing times/rooms.
    #
    # Policy: treat SC2 as a *high-priority soft constraint* (never hard-fail).
    # This keeps the run feasible while strongly discouraging overload when there is
    # any flexibility elsewhere.
    try:
        sc2_cap_units = int(os.getenv("ASP_SC2_CAP", "27") or 27)
    except Exception:
        sc2_cap_units = 27
    sc2_is_hard = False

    # SC6 is also treated as always-soft in ASP (even if configured as hard in DB).
    sc6_is_hard = False
    # SC7 is modeled as a soft preference.
    sc7_is_hard = False

    apply_sc1 = bool(sc1_enabled and (sc1_is_hard or int(sc1_penalty) > 0))
    apply_sc2 = bool(sc2_enabled and int(sc2_penalty) > 0)
    apply_sc3 = bool(sc3_enabled and (sc3_is_hard or int(sc3_penalty) > 0))
    apply_sc5 = bool(sc5_enabled and (sc5_is_hard or int(sc5_penalty) > 0))
    apply_sc6 = bool(sc6_enabled and int(sc6_penalty) > 0)
    apply_sc7 = bool(sc7_enabled and int(sc7_penalty) > 0)

    # SC7 strengthening knobs (ASP only):
    # - use a slightly higher optimization priority than SC1-SC6 by default
    # - increase per-assignment penalty weight
    # - add a count-bias penalty for each meeting that uses Saturday at all
    try:
        _default_sc7_priority = int(sc_primary_priority) + 1
    except Exception:
        _default_sc7_priority = 51
    try:
        sc7_priority = int((os.getenv("ASP_SC7_PRIORITY", str(_default_sc7_priority)) or str(_default_sc7_priority)).strip())
    except Exception:
        sc7_priority = int(_default_sc7_priority)
    sc7_priority = max(int(sc_primary_priority), int(sc7_priority))

    try:
        sc7_weight_multiplier = int((os.getenv("ASP_SC7_WEIGHT_MULTIPLIER", "4") or "4").strip())
    except Exception:
        sc7_weight_multiplier = 4
    sc7_weight_multiplier = max(1, int(sc7_weight_multiplier))
    sc7_effective_penalty = int(sc7_penalty) * int(sc7_weight_multiplier)

    try:
        sc7_count_bias = int((os.getenv("ASP_SC7_COUNT_BIAS", "1") or "1").strip())
    except Exception:
        sc7_count_bias = 1
    sc7_count_bias = max(0, int(sc7_count_bias))

    # Optional objective shaping for SC3/SC5 and schedule aesthetics.
    # Keep these lower than SC primary priority so SC1-SC6 stay dominant.
    try:
        soft_time_priority = int((os.getenv("ASP_WEEKEND_NIGHT_PRIORITY", "5") or "5").strip())
    except Exception:
        soft_time_priority = 5
    try:
        max_secondary_prio = int(sc_primary_priority) - 1 if int(sc_primary_priority) > 1 else 1
    except Exception:
        max_secondary_prio = 1
    soft_time_priority = max(1, min(int(soft_time_priority), int(max_secondary_prio)))

    # Optional mode: first attempt hard-forbids Friday/Saturday classes.
    # If this causes UNSAT, later attempts can relax it automatically.
    asp_fri_sat_hard_first_attempt = (os.getenv("ASP_FRI_SAT_HARD_FIRST_ATTEMPT", "0") or "0").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    # Optional mode: first attempt hard-forbids night classes for 2nd-4th year offerings.
    # If this causes UNSAT, later attempts can relax it automatically.
    asp_night_hard_first_attempt_2to4 = (
        os.getenv("ASP_NIGHT_HARD_FIRST_ATTEMPT_2TO4", "0") or "0"
    ).strip().lower() in {
        "1",
        "true",
        "yes",
    }
    # Option 3: keep hard-first behavior in a single solve by allowing clingo to
    # relax hard bans only when needed (at a higher optimization priority).
    asp_inline_relax_hard_bans = (os.getenv("ASP_INLINE_RELAX_HARD_BANS", "1") or "1").strip().lower() not in {
        "0",
        "false",
        "no",
    }
    try:
        _default_inline_relax_priority = int(sc_primary_priority) + 5
    except Exception:
        _default_inline_relax_priority = 55
    try:
        asp_inline_relax_priority = int(
            (os.getenv("ASP_INLINE_RELAX_PRIORITY", str(_default_inline_relax_priority)) or str(_default_inline_relax_priority)).strip()
        )
    except Exception:
        asp_inline_relax_priority = int(_default_inline_relax_priority)
    asp_inline_relax_priority = max(int(sc_primary_priority) + 1, int(asp_inline_relax_priority))
    try:
        asp_inline_relax_weekend_penalty = int((os.getenv("ASP_INLINE_RELAX_WEEKEND_PENALTY", "1") or "1").strip())
    except Exception:
        asp_inline_relax_weekend_penalty = 1
    asp_inline_relax_weekend_penalty = max(1, int(asp_inline_relax_weekend_penalty))
    try:
        asp_inline_relax_night_2to4_penalty = int((os.getenv("ASP_INLINE_RELAX_NIGHT_2TO4_PENALTY", "1") or "1").strip())
    except Exception:
        asp_inline_relax_night_2to4_penalty = 1
    asp_inline_relax_night_2to4_penalty = max(1, int(asp_inline_relax_night_2to4_penalty))

    try:
        asp_friday_class_penalty = int((os.getenv("ASP_FRIDAY_CLASS_PENALTY", "2") or "2").strip())
    except Exception:
        asp_friday_class_penalty = 2
    asp_friday_class_penalty = max(0, int(asp_friday_class_penalty))

    try:
        asp_saturday_class_penalty = int(
            (os.getenv("ASP_SATURDAY_CLASS_PENALTY", os.getenv("LP_SATURDAY_CLASS_PENALTY", "5")) or "5").strip()
        )
    except Exception:
        asp_saturday_class_penalty = 5
    asp_saturday_class_penalty = max(0, int(asp_saturday_class_penalty))

    try:
        asp_night_class_penalty = int((os.getenv("ASP_NIGHT_CLASS_PENALTY", "4") or "4").strip())
    except Exception:
        asp_night_class_penalty = 4
    asp_night_class_penalty = max(0, int(asp_night_class_penalty))

    try:
        raw_night_cutoff = (os.getenv("ASP_NIGHT_CLASS_CUTOFF", os.getenv("LP_FIRST_YEAR_LATE_CUTOFF", "18:00")) or "18:00").strip()
        hh, mm = raw_night_cutoff.split(":", 1)
        asp_night_cutoff_minutes = max(0, int(hh) * 60 + int(mm))
    except Exception:
        asp_night_cutoff_minutes = 18 * 60

    # Add fixed base minutes to reduce violation counts, not just magnitudes.
    # This mirrors LP objective shaping but keeps ASP constraints soft.
    try:
        sc3_base_minutes = int((os.getenv("ASP_SC3_BASE_MINUTES", os.getenv("LP_SC3_BASE_MINUTES", "60")) or "60").strip())
    except Exception:
        sc3_base_minutes = 60
    sc3_base_minutes = max(0, int(sc3_base_minutes))

    try:
        sc5_base_minutes = int((os.getenv("ASP_SC5_BASE_MINUTES", os.getenv("LP_SC5_BASE_MINUTES", "60")) or "60").strip())
    except Exception:
        sc5_base_minutes = 60
    sc5_base_minutes = max(0, int(sc5_base_minutes))

    # Strengthen SC5 with configurable weight multiplier.
    # Default >1 makes SC5 more assertive while remaining soft.
    try:
        sc5_weight_multiplier = int((os.getenv("ASP_SC5_WEIGHT_MULTIPLIER", "2") or "2").strip())
    except Exception:
        sc5_weight_multiplier = 2
    sc5_weight_multiplier = max(1, int(sc5_weight_multiplier))
    sc5_effective_penalty = int(sc5_penalty) * int(sc5_weight_multiplier)

    # Optional extra count-bias for SC5 violations (in penalty units).
    # Set to 0 to disable; default 1 slightly prioritizes reducing violation count.
    try:
        sc5_count_bias = int((os.getenv("ASP_SC5_COUNT_BIAS", "1") or "1").strip())
    except Exception:
        sc5_count_bias = 1
    sc5_count_bias = max(0, int(sc5_count_bias))

    # Strengthen SC6 with configurable weight multiplier and base-day costs.
    # Defaults prioritize reducing both excess teaching days and non-consecutive gaps.
    try:
        sc6_weight_multiplier = int((os.getenv("ASP_SC6_WEIGHT_MULTIPLIER", "2") or "2").strip())
    except Exception:
        sc6_weight_multiplier = 2
    sc6_weight_multiplier = max(1, int(sc6_weight_multiplier))
    sc6_effective_penalty = int(sc6_penalty) * int(sc6_weight_multiplier)

    try:
        sc6_over4_base_days = int((os.getenv("ASP_SC6_OVER4_BASE_DAYS", "1") or "1").strip())
    except Exception:
        sc6_over4_base_days = 1
    sc6_over4_base_days = max(0, int(sc6_over4_base_days))

    try:
        sc6_gap_base_days = int((os.getenv("ASP_SC6_GAP_BASE_DAYS", "1") or "1").strip())
    except Exception:
        sc6_gap_base_days = 1
    sc6_gap_base_days = max(0, int(sc6_gap_base_days))

    # ------------------------------------------------------------------
    # HC7/HC8: No three consecutive classes for professors/sections.
    # By default these are SOFT constraints to avoid infeasibility with dense schedules.
    # Set ASP_HC7_HARD=1 and/or ASP_HC8_HARD=1 to enforce as hard constraints.
    # Set ASP_HC7_SOFT_PENALTY / ASP_HC8_SOFT_PENALTY to adjust penalties.
    # ------------------------------------------------------------------
    try:
        _default_hc7_soft_penalty = int(os.getenv("LP_RELAX_PENALTY", "1000") or 1000)
    except Exception:
        _default_hc7_soft_penalty = 1000

    # Prefer DB-configured rule settings when present (mirrors UI/admin config),
    # while allowing explicit env overrides.
    try:
        hc7_rule = db.query(models.ViolationRule).filter(models.ViolationRule.rule_code == "HC7").first()
    except Exception:
        hc7_rule = None
    try:
        hc8_rule = db.query(models.ViolationRule).filter(models.ViolationRule.rule_code == "HC8").first()
    except Exception:
        hc8_rule = None

    def _rule_enabled(rule: models.ViolationRule | None) -> bool | None:
        if rule is None:
            return None
        try:
            return bool(getattr(rule, "enabled"))
        except Exception:
            return True

    def _rule_is_hard(rule: models.ViolationRule | None) -> bool | None:
        if rule is None:
            return None
        try:
            return str(getattr(rule, "constraint_type", "") or "").strip().lower() == "hard"
        except Exception:
            return None

    def _rule_penalty(rule: models.ViolationRule | None) -> int | None:
        if rule is None:
            return None
        try:
            return int(getattr(rule, "penalty_points", None) or 0)
        except Exception:
            return None

    _hc7_env_hard = (os.getenv("ASP_HC7_HARD", "") or "").strip().lower()
    _hc8_env_hard = (os.getenv("ASP_HC8_HARD", "") or "").strip().lower()

    hc7_enabled = _rule_enabled(hc7_rule) is not False
    hc8_enabled = _rule_enabled(hc8_rule) is not False

    if _hc7_env_hard:
        hc7_is_hard = _hc7_env_hard in {"1", "true", "yes"}
    else:
        hc7_is_hard = bool(_rule_is_hard(hc7_rule) is True)

    # Backward compatibility: if ASP_HC8_HARD is unset, reuse ASP_HC7_HARD when present.
    if _hc8_env_hard:
        hc8_is_hard = _hc8_env_hard in {"1", "true", "yes"}
    elif _hc7_env_hard:
        hc8_is_hard = _hc7_env_hard in {"1", "true", "yes"}
    else:
        hc8_is_hard = bool(_rule_is_hard(hc8_rule) is True)

    try:
        _hc7_env_pen = (os.getenv("ASP_HC7_SOFT_PENALTY", "") or "").strip()
        if _hc7_env_pen:
            hc7_soft_penalty = int(_hc7_env_pen)
        else:
            db_pen = _rule_penalty(hc7_rule)
            hc7_soft_penalty = int(db_pen) if isinstance(db_pen, int) and db_pen > 0 else int(_default_hc7_soft_penalty)
    except Exception:
        hc7_soft_penalty = int(_default_hc7_soft_penalty)

    try:
        _hc8_env_pen = (os.getenv("ASP_HC8_SOFT_PENALTY", "") or "").strip()
        if _hc8_env_pen:
            hc8_soft_penalty = int(_hc8_env_pen)
        else:
            db_pen = _rule_penalty(hc8_rule)
            hc8_soft_penalty = int(db_pen) if isinstance(db_pen, int) and db_pen > 0 else int(hc7_soft_penalty)
    except Exception:
        hc8_soft_penalty = int(hc7_soft_penalty)

    apply_hc7 = bool(hc7_enabled and (hc7_is_hard or int(hc7_soft_penalty) > 0))
    apply_hc8 = bool(hc8_enabled and (hc8_is_hard or int(hc8_soft_penalty) > 0))

    # ------------------------------------------------------------------
    # HC9: No two consecutive laboratory classes.
    # By default this is a SOFT constraint (like the LP solver) because
    # with many labs per professor/section, strict enforcement can cause
    # global infeasibility. The penalty discourages violations.
    # Set ASP_HC9_HARD=1 to enforce as a hard constraint.
    # Set ASP_HC9_SOFT_PENALTY to adjust the penalty (default 500).
    # ------------------------------------------------------------------
    # Env vars can override DB-config.
    _hc9_env = os.getenv("ASP_HC9_HARD", "").strip().lower()
    if _hc9_env:
        hc9_is_hard = _hc9_env in {"1", "true", "yes"}
    else:
        # Prefer DB-configured rule settings when present.
        try:
            hc9_rule = db.query(models.ViolationRule).filter(models.ViolationRule.rule_code == "HC9").first()
        except Exception:
            hc9_rule = None
        hc9_is_hard = bool(_rule_is_hard(hc9_rule) is True)

    try:
        _hc9_env_pen = os.getenv("ASP_HC9_SOFT_PENALTY", "").strip()
        if _hc9_env_pen:
            hc9_soft_penalty = int(_hc9_env_pen)
        else:
            try:
                hc9_rule = locals().get("hc9_rule")  # may already exist above
            except Exception:
                hc9_rule = None
            db_pen = _rule_penalty(hc9_rule)
            hc9_soft_penalty = int(db_pen) if isinstance(db_pen, int) and db_pen > 0 else int(os.getenv("LP_HC9_SOFT_PENALTY", "500") or 500)
    except Exception:
        hc9_soft_penalty = 500

    # ------------------------------------------------------------------
    # HC18: No section overlap (students in the same section cannot have
    # two different classes at the same time).
    # By default this is a HARD constraint to prevent student conflicts.
    # Set ASP_HC18_HARD=0 to make it a soft constraint (penalized but allowed).
    # Set ASP_HC18_SOFT_PENALTY to adjust the penalty when soft (default 800).
    # Set ASP_HC18_ENABLED=0 to disable entirely.
    # ------------------------------------------------------------------
    hc18_enabled = os.getenv("ASP_HC18_ENABLED", "1").strip().lower() not in {"0", "false", "no"}
    hc18_is_hard = os.getenv("ASP_HC18_HARD", "1").strip().lower() not in {"0", "false", "no"}
    try:
        hc18_soft_penalty = int(os.getenv("ASP_HC18_SOFT_PENALTY", "") or os.getenv("LP_HC18_SOFT_PENALTY", "800") or 800)
    except Exception:
        hc18_soft_penalty = 800

    # ------------------------------------------------------------------
    # HC20: No Two Consecutive 3-Hour Classes.
    # Legacy HC19 env vars / rule rows are still accepted as compatibility aliases.
    # This targets student schedules: forbid/penalize two consecutive sessions
    # for the same section that each span 180 minutes, regardless of meeting
    # type (lecture/lab).
    #
    # Default behavior: SOFT (penalize) to avoid infeasibility.
    # - Set ASP_HC20_ENABLED=0 to disable.
    # - Set ASP_HC20_HARD=1 to enforce as a hard constraint.
    # - Set ASP_HC20_SOFT_PENALTY to adjust the penalty (default 600).
    # If a ViolationRule row exists with rule_code="HC20", its enabled/type/penalty
    # are used unless overridden by env vars. Legacy HC19 rule rows are accepted
    # as a fallback for backward compatibility.
    # ------------------------------------------------------------------
    hc20_enabled = _get_env_with_legacy_alias("ASP_HC20_ENABLED", "ASP_HC19_ENABLED", "1").strip().lower() not in {"0", "false", "no"}
    _hc20_env_hard = _get_env_with_legacy_alias("ASP_HC20_HARD", "ASP_HC19_HARD", "").strip().lower()
    if _hc20_env_hard:
        hc20_is_hard = _hc20_env_hard in {"1", "true", "yes"}
        hc20_rule = None
    else:
        hc20_rule = _get_rule_alias("HC20", "HC19")
        hc20_is_hard = bool(_rule_is_hard(hc20_rule) is True)

    if hc20_rule is not None:
        try:
            if hasattr(hc20_rule, "enabled") and bool(getattr(hc20_rule, "enabled")) is False:
                hc20_enabled = False
        except Exception:
            pass

    try:
        _hc20_env_pen = _get_env_with_legacy_alias("ASP_HC20_SOFT_PENALTY", "ASP_HC19_SOFT_PENALTY", "").strip()
        if _hc20_env_pen:
            hc20_soft_penalty = int(_hc20_env_pen)
        else:
            db_pen = _rule_penalty(hc20_rule)
            hc20_soft_penalty = int(db_pen) if isinstance(db_pen, int) and db_pen > 0 else int(_get_env_with_legacy_alias("LP_HC20_SOFT_PENALTY", "LP_HC19_SOFT_PENALTY", "600") or 600)
    except Exception:
        hc20_soft_penalty = 600

    # Wall-clock cap for the entire run (including preprocessing before invoking clingo).
    # This prevents "time limit exceeded" cases where clingo respects --time-limit but
    # the Python-side model construction takes longer than expected.
    deadline = start + float(max(1, int(time_limit_seconds)))

    def _seconds_left() -> float:
        return deadline - _time.time()

    def _fail_timeout(phase: str) -> models.SolverRun:
        solver_run.status = "failed"
        solver_run.error_message = (
            f"ASP solver exceeded time limit of {int(time_limit_seconds)} seconds ({phase}).\n"
            f"Input stats: {diag_stats}"
        )
        db.commit()
        db.refresh(solver_run)
        return solver_run

    def _abort_if_cancelled() -> bool:
        """Return True if this run should stop (cancelled/failed/completed).

        IMPORTANT: Use a *fresh* DB session for the status check.
        The main solver session can be inside a long-lived transaction; under MySQL's
        default REPEATABLE READ isolation, it may not observe the user's cancellation
        update until the transaction ends.
        """
        try:
            from app.database import SessionLocal as _SessionLocal

            s = _SessionLocal()
            try:
                fresh = (
                    s.query(models.SolverRun.status)
                    .filter(models.SolverRun.solver_run_id == solver_run.solver_run_id)
                    .first()
                )
                if not fresh:
                    return False
                return str(fresh[0]) != "running"
            finally:
                try:
                    s.close()
                except Exception:
                    pass
        except Exception:
            # If we can't check status, do not spuriously abort.
            return False

    # Prefer the clingo CLI. Do not require Python bindings.
    # (In some environments the clingo binary exists without the `clingo` Python module.)
    clingo_exe = _shutil.which("clingo")

    def _near(a: float, b: float, tol: float = 1e-6) -> bool:
        return abs(float(a) - float(b)) <= tol

    def _base_mtype(mtype: str) -> str:
        mt = str(mtype or "")
        if mt.startswith("lecture_"):
            return "lecture"
        if mt.startswith("lab_"):
            return "lab"
        return mt

    def _meeting_instance(mtype: str) -> int:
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
            if pay_units > 0:
                return float(pay_units)
            return 0.0

        # Lecture-only: use pay_units as the basis.
        if lab_hours <= 0:
            return float(pay_units)
        return float(lecture_hours)

    def _slots_needed(required_hours: float, slot_hours: float) -> int:
        try:
            if float(required_hours) <= 0:
                return 0
            if float(slot_hours) <= 0:
                return 1
            q = float(required_hours) / float(slot_hours)
            i = int(q)
            return i if abs(q - float(i)) < 1e-9 else (i + 1)
        except Exception:
            return 1

    if _abort_if_cancelled():
        return solver_run

    if _seconds_left() <= 0:
        return _fail_timeout("before start")

    department_id = getattr(solver_run, "department_id", None)
    department_ids = getattr(solver_run, "department_ids", None)
    offerings = _query_offerings_for_term(
        db,
        academic_year=academic_year,
        semester=semester,
        department_id=department_id,
        department_ids=department_ids,
    )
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

    # HC10/HC14 pre-check (robust): use the same validator logic that would
    # discard generated schedules.
    #
    # Optional escape hatch:
    # - ASP_AUTO_UNLOCK_MASTERY_MISMATCH=1 will automatically set professor_id=NULL
    #   and is_professor_locked=0 for offerings that fail HC10, allowing scheduling.
    #   (This does NOT reassign professors; it simply unlocks the offering.)
    auto_unlock_mastery = (os.getenv("ASP_AUTO_UNLOCK_MASTERY_MISMATCH", "0") or "0").strip().lower() in {"1", "true", "yes"}
    validator = ScheduleValidator(db)
    mastery_failures: list[str] = []
    unlocked_count = 0

    # If HC10 is configured as soft/disabled (or explicitly allowed via env),
    # do not block solver feasibility on department mismatches.
    hc10_preference = (os.getenv("ALLOW_CROSS_DEPARTMENT_TEACHING", "0") or "0").strip().lower() in {"1", "true", "yes"} or (
        os.getenv("HC10_AS_PREFERENCE", "0") or "0"
    ).strip().lower() in {"1", "true", "yes"}
    try:
        hc10_rule = db.query(models.ViolationRule).filter(models.ViolationRule.rule_code == "HC10").first()
    except Exception:
        hc10_rule = None
    if hc10_rule is not None:
        try:
            if hasattr(hc10_rule, "enabled") and bool(getattr(hc10_rule, "enabled")) is False:
                hc10_preference = True
            elif str(getattr(hc10_rule, "constraint_type", "") or "").strip().lower() == "soft":
                hc10_preference = True
        except Exception:
            pass

    for off in offerings:
        if not off:
            continue
        try:
            ok, msg, code = validator.check_professor_mastery(int(off.offering_id))
        except Exception as e:
            ok, msg, code = False, f"Exception during mastery check: {e}", "HC10"

        if ok:
            continue

        # If mastery is only a preference, do not fail feasibility on HC10.
        if hc10_preference and str(code) == "HC10":
            continue

        # Auto-unlock only for HC10 mastery mismatch.
        if auto_unlock_mastery and str(code) == "HC10":
            try:
                off.professor_id = None
                if hasattr(off, "is_professor_locked"):
                    setattr(off, "is_professor_locked", False)
                unlocked_count += 1
                continue
            except Exception:
                # Fall through to failure reporting.
                pass

        # Add context to make it easy to fix data in the UI/DB.
        try:
            course_code = getattr(getattr(off, "course", None), "course_code", None) or f"course_id={int(getattr(off, 'course_id', 0) or 0)}"
        except Exception:
            course_code = f"course_id={int(getattr(off, 'course_id', 0) or 0)}"
        try:
            course_name = getattr(getattr(off, "course", None), "course_name", None) or ""
        except Exception:
            course_name = ""
        try:
            section = str(getattr(off, "section_id", "") or "").strip()
        except Exception:
            section = ""
        try:
            prof_obj = getattr(off, "professor", None)
        except Exception:
            prof_obj = None
        try:
            prof_name = (getattr(prof_obj, "name", None) or getattr(prof_obj, "full_name", None) or "") if prof_obj is not None else ""
        except Exception:
            prof_name = ""
        if not prof_name:
            try:
                prof_id = getattr(off, "professor_id", None)
                prof_name = f"professor_id={int(prof_id)}" if prof_id is not None else "(no professor)"
            except Exception:
                prof_name = "(no professor)"

        section_part = f" section={section}" if section else ""
        name_part = f" – {course_name}" if course_name else ""
        mastery_failures.append(
            f"offering_id={int(off.offering_id)}: {course_code}{name_part}{section_part} – {prof_name}: {msg} ({code})"
        )

    if unlocked_count > 0:
        try:
            db.commit()
        except Exception:
            db.rollback()
            mastery_failures.append("Failed to commit auto-unlock changes for mastery mismatches")

    if mastery_failures:
        solver_run.status = "failed"
        preview = "\n".join(f"- {e}" for e in mastery_failures[:25])
        extra = "\n..." if len(mastery_failures) > 25 else ""
        auto_note = (
            "\n\nTip: set ASP_AUTO_UNLOCK_MASTERY_MISMATCH=1 to auto-unlock HC10 mismatches (professor_id=NULL, is_professor_locked=0)."
            if not auto_unlock_mastery
            else ""
        )
        solver_run.error_message = (
            f"Pre-check failed: {len(mastery_failures)} offering(s) violate HC10/HC14 (Professor Mastery / Professor Lock).\n"
            f"These must be fixed or unlocked before ASP can produce a valid schedule.{auto_note}\n\n"
            f"Examples:\n{preview}{extra}"
        )
        db.commit()
        db.refresh(solver_run)
        return solver_run

    if _abort_if_cancelled():
        return solver_run

    if _seconds_left() <= 0:
        return _fail_timeout("during preprocessing (offerings)")

    rooms = db.query(models.Room).all()
    timeslots = db.query(models.Timeslot).filter(models.Timeslot.is_blocked == False).all()  # noqa: E712
    if not rooms or not timeslots:
        solver_run.status = "failed"
        solver_run.error_message = "Missing rooms or available timeslots to schedule."
        db.commit()
        db.refresh(solver_run)
        return solver_run

    if _abort_if_cancelled():
        return solver_run

    if _seconds_left() <= 0:
        return _fail_timeout("during preprocessing (rooms/timeslots)")

    overlap_pairs = _build_overlapping_timeslot_pairs(timeslots)
    adjacent_pairs = _build_adjacent_timeslot_pairs(timeslots)
    triplets = _build_consecutive_triplets(timeslots)

    def _compute_base_slot_hours() -> float:
        durations: list[float] = []
        ts_by_id: dict[int, models.Timeslot] = {int(ts.timeslot_id): ts for ts in timeslots}
        for ts in timeslots:
            try:
                d = getattr(ts, "duration_hours", None)
                if d is None:
                    continue
                d = float(d)
                if d > 0:
                    durations.append(d)
            except Exception:
                continue
        if not durations:
            return 1.5

        # Prefer a chainable base duration.
        #
        # Important: the ASP encoding represents "double-slot" blocks (labs and some lectures)
        # as *two consecutive base slots*. In our canonical grid, this is intended to model
        # 3.0 hours as 2 × 1.5 hours. If we accidentally infer base_slot_hours=1.0 just because
        # a couple of 1.0h slots are chainable, then 3.0h meetings can be mis-modeled as 2.0h
        # blocks, which can make paired-day policies infeasible (UNSAT) or produce invalid schedules.
        chainable: set[float] = set()
        for a_id, b_id in adjacent_pairs:
            ts_a = ts_by_id.get(int(a_id))
            ts_b = ts_by_id.get(int(b_id))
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
            # Prefer 1.5h when available + chainable (canonical base slot).
            for preferred in (1.5,):
                if any(_near(float(x), float(preferred)) for x in chainable):
                    return float(preferred)

            return float(min(chainable))
        return float(min(durations))

    course_ids = {o.course_id for o in offerings}
    professor_ids = {o.professor_id for o in offerings if o.professor_id is not None}

    # In-memory professor overrides — maps offering_id -> professor_id.
    # For offerings with professor_id=NULL, pick an eligible professor without
    # modifying the database so that the ASP model can apply realistic professor
    # constraints (forbidden / preferred / fixed timeslots).
    _prof_overrides: dict[int, int] = {}
    _prof_names: dict[int, str] = {}  # professor_id -> display name

    _unassigned_offerings = [o for o in offerings if o.professor_id is None and not bool(getattr(o, "is_professor_locked", True))]
    if _unassigned_offerings:
        _all_profs_for_assign = db.query(models.Professor).all()
        _prof_overrides, _prof_names = build_professor_override_map(offerings, _all_profs_for_assign, db)
        for prof_id in _prof_overrides.values():
            professor_ids.add(int(prof_id))

    professors_by_id: dict[int, models.Professor] = {}
    if apply_sc2 and professor_ids:
        try:
            profs = db.query(models.Professor).filter(models.Professor.professor_id.in_(professor_ids)).all()
            professors_by_id = {int(p.professor_id): p for p in profs}
        except Exception:
            professors_by_id = {}

    course_timeslots = db.query(models.CourseTimeslot).filter(models.CourseTimeslot.course_id.in_(course_ids)).all()
    course_ts_map: dict[tuple[int, str], list[models.CourseTimeslot]] = {}
    for row in course_timeslots:
        course_ts_map.setdefault((row.course_id, str(row.meeting_type)), []).append(row)

    # Course-room assignments (allowed + preferred). If a course has any rows for a given
    # meeting type (or 'any'), we restrict rooms to those rows and treat is_preferred as soft.
    course_rooms = db.query(models.CourseRoom).filter(models.CourseRoom.course_id.in_(course_ids)).all()
    course_room_map: dict[tuple[int, str], set[int]] = {}
    course_room_preferred: dict[tuple[int, str], set[int]] = {}
    for cr in course_rooms:
        key = (int(cr.course_id), str(cr.meeting_type))
        course_room_map.setdefault(key, set()).add(int(cr.room_id))
        if bool(getattr(cr, "is_preferred", False)):
            course_room_preferred.setdefault(key, set()).add(int(cr.room_id))

    # Exception list: allow selected lab courses to use non-lab rooms for lab (and linked lecture)
    # when dataset capacity/availability makes lab-only filtering infeasible.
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

    def _use_lab_hours_as_lecture_for_course(offering: models.CourseOffering | None) -> bool:
        """Use lab_hours as lecture-hours basis for specific exception courses.

        CENG324 is encoded as lab-hours-only in some datasets but should be schedulable
        in lecture rooms. For ASP, map its lab hours to lecture meeting generation.
        """
        if offering is None or offering.course is None:
            return False
        code = str(getattr(offering.course, "course_code", "") or "").strip().upper()
        if code != "CENG324":
            return False
        if not _allow_nonlab_for_course(offering):
            return False
        try:
            lecture_hours = int(getattr(offering.course, "lecture_hours", 0) or 0)
        except Exception:
            lecture_hours = 0
        try:
            lab_hours = int(getattr(offering.course, "lab_hours", 0) or 0)
        except Exception:
            lab_hours = 0
        return lecture_hours <= 0 and lab_hours > 0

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

    section_to_key: dict[str, int] = {}
    next_section_key = 1

    facts: list[str] = []
    meeting_keys: list[tuple[int, str]] = []
    lecture_type_labels: set[str] = {"lecture"}

    meeting_required_hours: dict[tuple[int, str], float] = {}

    base_slot_hours = _compute_base_slot_hours()

    emitted_sc2_prof_caps: set[int] = set()
    emitted_sc2_offs: set[int] = set()

    # Compute available durations from DB (for grid-aware splitting).
    available_durations: set[float] = set()
    for ts in timeslots:
        try:
            d = float(getattr(ts, "duration_hours", 0) or 0)
            if d > 0:
                available_durations.add(round(d, 6))
        except Exception:
            continue

    def _supports_duration(required: float) -> bool:
        try:
            r = float(required)
        except Exception:
            return False
        if r <= 0:
            return False
        if any(_near(float(d), r) for d in available_durations):
            return True
        return bool(can_use_consecutive_double and _near(r, 2.0 * float(base_slot_hours)))

    can_use_consecutive_double = False
    try:
        ts_by_id_for_dur = {int(t.timeslot_id): t for t in timeslots}
        for a_id, b_id in adjacent_pairs:
            ts_a = ts_by_id_for_dur.get(int(a_id))
            ts_b = ts_by_id_for_dur.get(int(b_id))
            if not ts_a or not ts_b:
                continue
            da = float(getattr(ts_a, "duration_hours", 0) or 0)
            dur_b = float(getattr(ts_b, "duration_hours", 0) or 0)
            if _near(da, float(base_slot_hours)) and _near(dur_b, float(base_slot_hours)):
                can_use_consecutive_double = True
                break
    except Exception:
        can_use_consecutive_double = False

    def _meeting_needs_double(required_hours: float) -> bool:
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

        best: dict[int, tuple[int, tuple[int, ...], tuple[int, ...]]] = {0: (0, tuple(), tuple())}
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
        try:
            h = float(total_hours)
        except Exception:
            return []
        if h <= 0:
            return []

        if _near(h, 3.0):
            can_split = bool(_supports_duration(1.5) and _supports_duration(1.5))
            can_block = bool(_supports_duration(3.0))
            if asp_3h_policy in {"prefer_block", "block"}:
                if can_block:
                    return [3.0]
                if can_split:
                    return [1.5, 1.5]
            elif asp_3h_policy == "auto":
                if can_split:
                    return [1.5, 1.5]
                if can_block:
                    return [3.0]
            else:  # split
                if can_split:
                    return [1.5, 1.5]
                if can_block:
                    return [3.0]

        if _near(h, 2.0):
            can_split = bool(_supports_duration(1.0) and _supports_duration(1.0))
            can_block = bool(_supports_duration(2.0))
            if can_split:
                return [1.0, 1.0]
            if can_block:
                return [2.0]

        parts = split_lecture_hours_to_slot_durations(h)
        if parts and all(_supports_duration(p) for p in parts):
            return parts

        if any(_near(float(d), 1.0) for d in available_durations) and _near(h, round(h)):
            return [1.0] * int(round(h))

        if _supports_duration(h):
            return [h]

        try:
            bs = float(base_slot_hours) if float(base_slot_hours) > 0 else 1.5
        except Exception:
            bs = 1.5
        n = int((h / bs) + 0.999999)
        return [bs] * max(1, n)

    def _split_lab_hours_for_grid(total_hours: float) -> list[float]:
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

        # Prefer modeling exact multiples of the canonical double-slot block as
        # block meetings (e.g., 3.0 -> one 2-slot lab) before splitting into
        # smaller exact parts. This keeps lecture-lab pairing feasible for 6-unit
        # 3+3 offerings like QCPE110.
        try:
            if can_use_consecutive_double and block > 0 and h >= block:
                k = int(round(h / block))
                if k >= 1 and _near(float(k) * block, h):
                    return [block] * k
        except Exception:
            pass

        exact_pack = _pack_with_exact_timeslots(h)
        if exact_pack:
            return exact_pack

        try:
            bs = float(base_slot_hours) if float(base_slot_hours) > 0 else 1.5
        except Exception:
            bs = 1.5
        n = int((h / bs) + 0.999999)
        return [bs] * max(1, n)

    for idx_off, off in enumerate(offerings):
        if (idx_off % 50) == 0 and _seconds_left() <= 0:
            return _fail_timeout("during preprocessing (facts)")
        if not off.course:
            continue

        # SC2 (Teaching load cap): provide per-offering units and per-professor caps.
        # This lets clingo avoid overloads where possible.
        _eff_prof_id = _prof_overrides.get(int(off.offering_id), off.professor_id)
        if apply_sc2 and _eff_prof_id is not None:
            try:
                pid = int(_eff_prof_id)
            except Exception:
                pid = None

            if pid is not None:
                try:
                    # Keep ASP aligned with LP semantics: use pay_units only.
                    pay_units = getattr(off.course, "pay_units", 0)
                    units = int(pay_units or 0)
                except Exception:
                    units = 0

                off_id_int = int(off.offering_id)
                if off_id_int not in emitted_sc2_offs:
                    facts.append(f"off_units({off_id_int},{int(units)}).")
                    facts.append(f"teaches({int(pid)},{off_id_int},{int(units)}).")
                    emitted_sc2_offs.add(off_id_int)

                if int(pid) not in emitted_sc2_prof_caps:
                    facts.append(f"prof_cap({int(pid)},{int(sc2_cap_units)}).")
                    emitted_sc2_prof_caps.add(int(pid))

        prof_key = int(_eff_prof_id) if _eff_prof_id is not None else (1_000_000 + int(off.offering_id))

        students = int(getattr(off, "expected_student_count", 0) or 0)
        # Align with LP solver behavior: if section_id is missing/blank, do NOT
        # enforce section-based overlap/consecutive constraints.
        section_id = str(getattr(off, "section_id", "") or "").strip().upper()
        if not section_id:
            section_key = 0
        else:
            if section_id not in section_to_key:
                section_to_key[section_id] = next_section_key
                next_section_key += 1
            section_key = section_to_key[section_id]

        try:
            lab_hours = float(getattr(off.course, "lab_hours", 0) or 0)
        except Exception:
            lab_hours = 0.0
        use_lab_hours_as_lecture = _use_lab_hours_as_lecture_for_course(off)

        try:
            course_year_level = int(getattr(off.course, "year_level", 0) or 0)
        except Exception:
            course_year_level = 0
        if 2 <= int(course_year_level) <= 4:
            facts.append(f"upper_year_2to4({int(off.offering_id)}).")

        if apply_sc4:
            yl = int(course_year_level)
            if yl == 1:
                facts.append(f"first_year({int(off.offering_id)}).")
            elif yl == 2:
                facts.append(f"second_year({int(off.offering_id)}).")

        # Mark 5-unit offerings (lecture-only) so we can enforce the requested
        # 1.5 + 1.5 + 2 day-pairing behavior in ASP.
        # Policy (pay-units based): use pay_units as the weekly contact-hour basis.
        is_five_unit = False
        try:
            pay_units = int(getattr(off.course, "pay_units", 0) or 0)
            if pay_units == 5 and int(getattr(off.course, "lab_hours", 0) or 0) == 0:
                is_five_unit = True
        except Exception:
            is_five_unit = False
        if is_five_unit:
            facts.append(f"five_unit({int(off.offering_id)}).")

        # Policy (pay-units based): pay_units=6 courses commonly meet 6 contact-hours/week
        # as 3h lecture + 3h lab with day pairing (e.g., lecture MW, lab TTh, same time).
        try:
            pay_units = int(getattr(off.course, "pay_units", 0) or 0)
        except Exception:
            pay_units = 0
        if pay_units == 6 and int(getattr(off.course, "lecture_hours", 0) or 0) == 3 and int(getattr(off.course, "lab_hours", 0) or 0) == 3:
            lecture_parts = [float(getattr(off.course, "lecture_hours", 3) or 3)]
            facts.append(f"six_unit({int(off.offering_id)}).")
        else:
            if use_lab_hours_as_lecture:
                lecture_hours = float(lab_hours)
            else:
                lecture_hours = _effective_lecture_hours(off.course)
            lecture_parts = _split_lecture_hours_for_grid(float(lecture_hours))
        if lecture_parts:
            for i, dur_h in enumerate(lecture_parts, start=1):
                mtype = f"lecture_{i}" if len(lecture_parts) > 1 else "lecture"
                lecture_type_labels.add(mtype)
                meeting_keys.append((off.offering_id, mtype))
                meeting_required_hours[(int(off.offering_id), str(mtype))] = float(dur_h)
                facts.append(f"meeting({off.offering_id},{mtype},{prof_key},{students},{section_key},0).")

                # Provide required duration in minutes for the ASP rules (Clingo integers only).
                try:
                    req_min = int(round(float(dur_h) * 60.0))
                except Exception:
                    req_min = int(round(float(base_slot_hours) * 60.0))
                facts.append(f"lect_req({int(off.offering_id)},{mtype},{int(req_min)}).")

                # Mark lecture block meetings (>= 2 base slots) so the ASP program can select
                # a consecutive double-slot assignment (like labs).
                try:
                    if _meeting_needs_double(float(dur_h)):
                        facts.append(f"lect_slots({int(off.offering_id)},{mtype},2).")
                except Exception:
                    pass

                if getattr(off, "locked_lecture_room_id", None):
                    facts.append(f"locked_room({off.offering_id},{mtype},{int(off.locked_lecture_room_id)}).")
                if getattr(off, "locked_lecture_timeslot_id", None):
                    facts.append(f"locked_ts({off.offering_id},{mtype},{int(off.locked_lecture_timeslot_id)}).")

        if float(lab_hours) > 0 and not use_lab_hours_as_lecture:
            # If an offering has both lecture and lab components, they must share the same
            # laboratory room. If both are explicitly locked to different rooms, fail early.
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

            # Mark offerings that have both lecture and lab components.
            if lecture_parts:
                facts.append(f"lab_course({int(off.offering_id)}).")

            lab_parts = _split_lab_hours_for_grid(float(lab_hours))
            for i, dur_h in enumerate(lab_parts, start=1):
                mtype = f"lab_{i}" if len(lab_parts) > 1 else "lab"
                meeting_keys.append((off.offering_id, mtype))
                meeting_required_hours[(int(off.offering_id), str(mtype))] = float(dur_h)
                facts.append(f"meeting({off.offering_id},{mtype},{prof_key},{students},{section_key},0).")

                lab_slots = 2 if _meeting_needs_double(float(dur_h)) else 1
                facts.append(f"lab_slots({off.offering_id},{mtype},{int(lab_slots)}).")

                if getattr(off, "locked_lab_room_id", None):
                    facts.append(f"locked_room({off.offering_id},{mtype},{int(off.locked_lab_room_id)}).")
                if getattr(off, "locked_lab_timeslot_id", None):
                    facts.append(f"locked_ts({off.offering_id},{mtype},{int(off.locked_lab_timeslot_id)}).")

        if not lecture_parts and lab_hours == 0:
            # Fallback: treat pay_units as lecture-hours.
            fallback_pay = float(getattr(off.course, "pay_units", 0) or 0)
            fallback_parts = split_lecture_hours_to_slot_durations(float(fallback_pay)) or []
            for i, dur_h in enumerate(fallback_parts, start=1):
                mtype = f"lecture_{i}" if len(fallback_parts) > 1 else "lecture"
                lecture_type_labels.add(mtype)
                meeting_keys.append((off.offering_id, mtype))
                meeting_required_hours[(int(off.offering_id), str(mtype))] = float(dur_h)
                facts.append(f"meeting({off.offering_id},{mtype},{prof_key},{students},{section_key},0).")

                if getattr(off, "locked_lecture_room_id", None):
                    facts.append(f"locked_room({off.offering_id},{mtype},{int(off.locked_lecture_room_id)}).")
                if getattr(off, "locked_lecture_timeslot_id", None):
                    facts.append(f"locked_ts({off.offering_id},{mtype},{int(off.locked_lecture_timeslot_id)}).")

        # Apply CourseTimeslot restrictions to all generated meeting instances.
        lecture_labels_for_off = [m for (oid, m) in meeting_keys if int(oid) == int(off.offering_id) and _base_mtype(m) == "lecture"]
        lab_labels_for_off = [m for (oid, m) in meeting_keys if int(oid) == int(off.offering_id) and _base_mtype(m) == "lab"]
        for mtype in (*lab_labels_for_off, *lecture_labels_for_off):
            base_m = _base_mtype(mtype)
            ts_rows = course_ts_map.get((off.course_id, base_m), [])
            if not ts_rows:
                continue
            required_ids = {r.timeslot_id for r in ts_rows if r.is_required}
            allowed_ids = required_ids if required_ids else {r.timeslot_id for r in ts_rows}
            for ts_id in allowed_ids:
                facts.append(f"allowed_ts({off.offering_id},{mtype},{ts_id}).")

        # Apply CourseRoom restrictions to all generated meeting instances.
        for mtype in (*lab_labels_for_off, *lecture_labels_for_off):
            base_m = _base_mtype(mtype)
            cr_key = (int(off.course_id), str(base_m))
            cr_key_any = (int(off.course_id), "any")
            allowed_rooms = None
            preferred_rooms: set[int] = set()
            if cr_key in course_room_map:
                allowed_rooms = course_room_map[cr_key]
                preferred_rooms = course_room_preferred.get(cr_key, set())
            elif cr_key_any in course_room_map:
                allowed_rooms = course_room_map[cr_key_any]
                preferred_rooms = course_room_preferred.get(cr_key_any, set())

            if allowed_rooms:
                for rid in sorted(allowed_rooms):
                    facts.append(f"allowed_room({int(off.offering_id)},{mtype},{int(rid)}).")
            if preferred_rooms:
                for rid in sorted(preferred_rooms):
                    facts.append(f"room_pref({int(off.offering_id)},{mtype},{int(rid)}).")

            # Course exception: allow non-lab rooms as valid choices for selected
            # lab courses (and their linked lecture meetings).
            if _allow_nonlab_for_course(off) and base_m in {"lecture", "lab"}:
                for r in rooms:
                    if bool(r.is_lab):
                        continue
                    facts.append(f"allowed_room({int(off.offering_id)},{mtype},{int(r.room_id)}).")

    for room in rooms:
        has_cust = 1 if room.custodian_id else 0
        cust_st = 0
        cust_et = 24 * 60
        if room.custodian_id and room.custodian:
            cust_st = int(room.custodian.work_start_time.hour) * 60 + int(room.custodian.work_start_time.minute)
            cust_et = int(room.custodian.work_end_time.hour) * 60 + int(room.custodian.work_end_time.minute)
        facts.append(f"room({room.room_id},{int(room.capacity or 0)},{1 if bool(room.is_lab) else 0},{has_cust},{cust_st},{cust_et}).")

    # SC4: late timeslots for first-year offerings.
    # A timeslot is considered "late" if it starts at/after the cutoff OR ends after the cutoff.
    # (We don't allow a slot that spills past 18:00, e.g., 16:30–18:30.)
    sc4_late_ts_ids: set[int] = set()

    for ts in timeslots:
        st = int(ts.start_time.hour) * 60 + int(ts.start_time.minute)
        et = int(ts.end_time.hour) * 60 + int(ts.end_time.minute)
        dur = int(round(float(ts.duration_hours) * 60))
        day = str(ts.day_of_week)
        facts.append(f'ts({ts.timeslot_id},"{day}",{st},{et},{dur}).')

        if (asp_fri_sat_hard_first_attempt or int(asp_friday_class_penalty) > 0) and day == "Friday":
            facts.append(f"friday_ts({int(ts.timeslot_id)}).")
        if (asp_fri_sat_hard_first_attempt or int(asp_saturday_class_penalty) > 0) and day == "Saturday":
            facts.append(f"saturday_ts({int(ts.timeslot_id)}).")
        if (asp_night_hard_first_attempt_2to4 or int(asp_night_class_penalty) > 0) and (
            st >= int(asp_night_cutoff_minutes) or et > int(asp_night_cutoff_minutes)
        ):
            facts.append(f"night_ts({int(ts.timeslot_id)}).")

        if apply_sc4 and (st >= int(sc4_cutoff_minutes) or et > int(sc4_cutoff_minutes)):
            sc4_late_ts_ids.add(int(ts.timeslot_id))
            facts.append(f"late_ts({int(ts.timeslot_id)}).")

    # For Python-side candidate filtering (duration-aware), keep a quick lookup.
    ts_duration_by_id: dict[int, float] = {}
    for ts in timeslots:
        try:
            dur_h = getattr(ts, "duration_hours", None)
            ts_duration_by_id[int(ts.timeslot_id)] = float(dur_h) if dur_h is not None else float(base_slot_hours)
        except Exception:
            ts_duration_by_id[int(ts.timeslot_id)] = float(base_slot_hours)

    for t1_id, t2_id in overlap_pairs:
        facts.append(f"overlap({t1_id},{t2_id}).")
        facts.append(f"overlap({t2_id},{t1_id}).")

    for t1_id, t2_id in adjacent_pairs:
        facts.append(f"adj({t1_id},{t2_id}).")

    for t1_id, t2_id, t3_id in triplets:
        facts.append(f"triple({t1_id},{t2_id},{t3_id}).")

    for prof_id, ts_id in forbidden_set:
        facts.append(f"forbidden({prof_id},{ts_id}).")

    for prof_id, fixed_ids in fixed_map.items():
        for ts_id in fixed_ids:
            facts.append(f"fixed({prof_id},{ts_id}).")

    for prof_id, prefs in preferred_map.items():
        for ts_id in prefs:
            facts.append(f"pref({prof_id},{ts_id}).")

    # Many timeslots share the same start_time (mixed durations), so a given t1 can have
    # multiple valid adjacent successors. Keep all of them and filter by duration as needed.
    adjacent_nexts: dict[int, list[int]] = {}
    for a, b in adjacent_pairs:
        adjacent_nexts.setdefault(int(a), []).append(int(b))
    for a in list(adjacent_nexts.keys()):
        adjacent_nexts[a] = sorted(set(adjacent_nexts[a]))

    # Precompute 4-long consecutive chains (quadruples) for HC20 (6-hour consecutive runs).
    # This is more robust than the session-based check because long runs can be formed
    # by multiple shorter meetings back-to-back.
    quads: list[tuple[int, int, int, int]] = []
    for t1, t2, t3 in triplets:
        for t4 in adjacent_nexts.get(int(t3), []):
            quads.append((int(t1), int(t2), int(t3), int(t4)))
    quads = sorted(set(quads))
    for t1, t2, t3, t4 in quads:
        facts.append(f"quad({int(t1)},{int(t2)},{int(t3)},{int(t4)}).")
    lect2_starts_by_off: dict[int, set[int]] = {}
    lab2_starts_by_off: dict[int, set[int]] = {}

    if _abort_if_cancelled():
        return solver_run

    all_ts_ids = {ts.timeslot_id for ts in timeslots}
    offering_by_id_pre: dict[int, models.CourseOffering] = {o.offering_id: o for o in offerings}
    zero_option_meetings: list[str] = []

    for idx_m, (off_id, mtype) in enumerate(meeting_keys):
        if (idx_m % 50) == 0 and _seconds_left() <= 0:
            return _fail_timeout("during preprocessing (candidate generation)")
        off = offering_by_id_pre.get(off_id)
        if not off or not off.course:
            continue

        students = int(getattr(off, "expected_student_count", 0) or 0)
        prof_id = _prof_overrides.get(int(off.offering_id), off.professor_id)

        is_first_year = False
        if apply_sc4:
            try:
                is_first_year = int(getattr(off.course, "year_level", 0) or 0) in (1, 2)
            except Exception:
                is_first_year = False

        # CourseTimeslot semantics:
        # - is_required=1 -> hard restriction
        # - is_required=0 -> soft preference only (do not restrict feasibility)
        base_m = _base_mtype(mtype)
        ts_rows = course_ts_map.get((off.course_id, base_m), [])
        if not ts_rows:
            allowed_ts_ids = set(all_ts_ids)
        else:
            required_ids = {int(r.timeslot_id) for r in ts_rows if bool(r.is_required)}
            allowed_ts_ids = set(required_ids) if required_ids else set(all_ts_ids)

            # Defensive: if required lecture timeslots exist but none match the lecture duration,
            # treat them as preferences instead of hard restrictions.
            if required_ids and base_m == "lecture":
                req_h = float(meeting_required_hours.get((int(off_id), str(mtype)), float(base_slot_hours)))
                any_match = False
                for _ts_id in required_ids:
                    try:
                        if abs(float(ts_duration_by_id.get(int(_ts_id), float(base_slot_hours))) - float(req_h)) <= 0.01:
                            any_match = True
                            break
                    except Exception:
                        continue
                if not any_match:
                    allowed_ts_ids = set(all_ts_ids)

        fixed_allowed = fixed_map.get(prof_id) if prof_id is not None else None
        if fixed_allowed:
            allowed_ts_ids = allowed_ts_ids.intersection(fixed_allowed)

        locked_ts = None
        if base_m == "lecture":
            locked_ts = getattr(off, "locked_lecture_timeslot_id", None)
        elif base_m == "lab":
            locked_ts = getattr(off, "locked_lab_timeslot_id", None)
        if locked_ts:
            allowed_ts_ids = allowed_ts_ids.intersection({int(locked_ts)})

        locked_room = None
        if base_m == "lecture":
            locked_room = getattr(off, "locked_lecture_room_id", None)
        elif base_m == "lab":
            locked_room = getattr(off, "locked_lab_room_id", None)

        # Course-room restrictions (meeting-type specific with 'any' fallback)
        base_m = _base_mtype(mtype)
        cr_key = (int(off.course_id), str(base_m))
        cr_key_any = (int(off.course_id), "any")
        allowed_rooms = None
        if cr_key in course_room_map:
            allowed_rooms = course_room_map[cr_key]
        elif cr_key_any in course_room_map:
            allowed_rooms = course_room_map[cr_key_any]

        candidate_rooms = []
        has_lab_component = int(getattr(off.course, "lab_hours", 0) or 0) > 0
        allow_nonlab_for_off = _allow_nonlab_for_course(off)
        for r in rooms:
            if locked_room and r.room_id != int(locked_room):
                continue
            # If an offering has a lab component, lectures must also be held in a lab room,
            # unless the lecture room is explicitly locked.
            if base_m == "lecture" and has_lab_component and not bool(r.is_lab) and not locked_room and not allow_nonlab_for_off:
                continue
            # Lab meetings normally require lab-capable rooms (HC5). However, if the
            # offering explicitly locks the lab to a specific room, allow that room
            # even if it is not marked as a lab room in the DB.
            if base_m == "lab" and not bool(r.is_lab) and not locked_room and not allow_nonlab_for_off:
                continue
            if students and int(r.capacity or 0) < students:
                continue
            if allowed_rooms is not None and int(r.room_id) not in allowed_rooms:
                if not (allow_nonlab_for_off and not bool(r.is_lab)):
                    continue
            candidate_rooms.append(r)

        feasible_ts_ids = []
        for ts_id in allowed_ts_ids:
            if is_first_year and int(ts_id) in sc4_late_ts_ids:
                continue
            if prof_id is not None and (prof_id, int(ts_id)) in forbidden_set:
                continue
            if base_m == "lecture":
                req_h = float(meeting_required_hours.get((int(off_id), str(mtype)), float(base_slot_hours)))
                try:
                    ts_dur = float(ts_duration_by_id.get(int(ts_id), float(base_slot_hours)))
                    needs_double_lecture = _meeting_needs_double(float(req_h))
                    if needs_double_lecture:
                        # Double-slot lecture blocks are represented as two adjacent base slots.
                        if abs(ts_dur - float(base_slot_hours)) > 0.01:
                            continue
                        # Require at least one adjacent successor that is also a base-slot.
                        ok_next = False
                        for t2 in adjacent_nexts.get(int(ts_id), []):
                            if int(t2) not in allowed_ts_ids:
                                continue
                            if is_first_year and int(t2) in sc4_late_ts_ids:
                                continue
                            if prof_id is not None and (int(prof_id), int(t2)) in forbidden_set:
                                continue
                            try:
                                t2_dur = float(ts_duration_by_id.get(int(t2), float(base_slot_hours)))
                            except Exception:
                                t2_dur = float(base_slot_hours)
                            if abs(t2_dur - float(base_slot_hours)) <= 0.01:
                                ok_next = True
                                break
                        if not ok_next:
                            continue
                    else:
                        if abs(ts_dur - float(req_h)) > 0.01:
                            continue
                except Exception:
                    continue
            elif base_m == "lab":
                # Labs use the same consecutive-double representation as lecture blocks.
                # IMPORTANT: The DB timeslot grid contains mixed durations (1.0/1.5/2.0/3.0...).
                # If we don't enforce base-slot durations here, a 3-hour lab (needs_double) can
                # incorrectly select a 3.0-hour slot + an adjacent 1.5-hour slot, yielding a
                # 4.5-hour block (e.g., 13:30–18:00) even though lab_hours=3.
                try:
                    req_h = float(meeting_required_hours.get((int(off_id), str(mtype)), float(getattr(off.course, "lab_hours", 0) or 0)))
                except Exception:
                    req_h = 0.0

                if req_h > 0:
                    try:
                        ts_dur = float(ts_duration_by_id.get(int(ts_id), float(base_slot_hours)))
                        needs_double_lab = _meeting_needs_double(float(req_h))
                        if needs_double_lab:
                            if abs(ts_dur - float(base_slot_hours)) > 0.01:
                                continue
                            ok_next = False
                            for t2 in adjacent_nexts.get(int(ts_id), []):
                                if int(t2) not in allowed_ts_ids:
                                    continue
                                if is_first_year and int(t2) in sc4_late_ts_ids:
                                    continue
                                if prof_id is not None and (int(prof_id), int(t2)) in forbidden_set:
                                    continue
                                try:
                                    t2_dur = float(ts_duration_by_id.get(int(t2), float(base_slot_hours)))
                                except Exception:
                                    t2_dur = float(base_slot_hours)
                                if abs(t2_dur - float(base_slot_hours)) <= 0.01:
                                    ok_next = True
                                    break
                            if not ok_next:
                                continue
                        else:
                            if abs(ts_dur - float(req_h)) > 0.01:
                                continue
                    except Exception:
                        continue
            feasible_ts_ids.append(int(ts_id))

        if not candidate_rooms or not feasible_ts_ids:
            course_code = getattr(off.course, "course_code", None) or f"course_id={off.course_id}"
            section = getattr(off, "section_id", "") or ""
            room_reason = "no valid rooms" if not candidate_rooms else ""
            ts_reason = "no valid timeslots" if not feasible_ts_ids else ""
            reason = " and ".join(filter(None, [room_reason, ts_reason]))
            zero_option_meetings.append(f"- {course_code} [{mtype}] section={section}: {reason}")

    if zero_option_meetings:
        solver_run.status = "failed"
        solver_run.error_message = (
            f"Pre-check failed: {len(zero_option_meetings)} meeting(s) have no feasible options.\n"
            + "\n".join(zero_option_meetings[:20])
            + ("\n..." if len(zero_option_meetings) > 20 else "")
            + "\n\nCheck room capacities, lab room availability, professor availability, and course-timeslot restrictions."
        )
        db.commit()
        db.refresh(solver_run)
        return solver_run

    # Precompute day-pair mappings for lecture pairing to avoid quadratic grounding.
    # Monday<->Wednesday, Tuesday<->Thursday, Friday<->Saturday (directional from the first day).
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
    timeslot_key_to_id: dict[tuple[str, dt_time, dt_time], int] = {
        (str(t.day_of_week), t.start_time, t.end_time): int(t.timeslot_id) for t in timeslots
    }
    # O(1) timeslot lookup by id (avoids linear scans in cand_lect_pair generation).
    _ts_by_id: dict[int, object] = {int(t.timeslot_id): t for t in timeslots}

    all_ts_ids = {int(ts.timeslot_id) for ts in timeslots}
    for (off_id, mtype) in meeting_keys:
        off = offering_by_id_pre.get(off_id)
        if not off or not off.course:
            continue

        students = int(getattr(off, "expected_student_count", 0) or 0)
        prof_id = _prof_overrides.get(int(off.offering_id), off.professor_id)

        is_first_year = False
        if apply_sc4:
            try:
                is_first_year = int(getattr(off.course, "year_level", 0) or 0) in (1, 2)
            except Exception:
                is_first_year = False

        base_m = _base_mtype(mtype)
        ts_rows = course_ts_map.get((off.course_id, base_m), [])
        if not ts_rows:
            allowed_ts_ids = set(all_ts_ids)
        else:
            required_ids = {int(r.timeslot_id) for r in ts_rows if bool(r.is_required)}
            # CourseTimeslot semantics:
            # - is_required=1 -> hard restriction
            # - is_required=0 -> soft preference only (do not restrict feasibility)
            allowed_ts_ids = set(required_ids) if required_ids else set(all_ts_ids)

            if required_ids and base_m == "lecture":
                req_h = float(meeting_required_hours.get((int(off_id), str(mtype)), float(base_slot_hours)))
                any_match = False
                for _ts_id in required_ids:
                    try:
                        if abs(float(ts_duration_by_id.get(int(_ts_id), float(base_slot_hours))) - float(req_h)) <= 0.01:
                            any_match = True
                            break
                    except Exception:
                        continue
                if not any_match:
                    allowed_ts_ids = set(all_ts_ids)

        fixed_allowed = fixed_map.get(prof_id) if prof_id is not None else None
        if fixed_allowed:
            allowed_ts_ids = allowed_ts_ids.intersection(fixed_allowed)

        locked_ts = None
        if base_m == "lecture":
            locked_ts = getattr(off, "locked_lecture_timeslot_id", None)
        elif base_m == "lab":
            locked_ts = getattr(off, "locked_lab_timeslot_id", None)
        if locked_ts:
            allowed_ts_ids = allowed_ts_ids.intersection({int(locked_ts)})

        feasible_ts_ids: list[int] = []
        needs_double_lecture = False
        lab2_start_candidates: set[int] = set()
        allowed_ts_set = {int(t) for t in allowed_ts_ids}
        for ts_id in allowed_ts_ids:
            if is_first_year and int(ts_id) in sc4_late_ts_ids:
                continue
            if prof_id is not None and (int(prof_id), int(ts_id)) in forbidden_set:
                continue
            if base_m == "lecture":
                req_h = float(meeting_required_hours.get((int(off_id), str(mtype)), float(base_slot_hours)))
                needs_double_lecture = _meeting_needs_double(float(req_h))
                try:
                    ts_dur = float(ts_duration_by_id.get(int(ts_id), float(base_slot_hours)))
                    if needs_double_lecture:
                        # Double-slot lecture blocks (e.g., 3h) are represented as two adjacent base slots.
                        if abs(ts_dur - float(base_slot_hours)) > 0.01:
                            continue
                        # Require at least one adjacent successor that is also a base-slot.
                        has_base_successor = False
                        for t2 in adjacent_nexts.get(int(ts_id), []):
                            if is_first_year and int(t2) in sc4_late_ts_ids:
                                continue
                            try:
                                t2_dur = float(ts_duration_by_id.get(int(t2), float(base_slot_hours)))
                            except Exception:
                                t2_dur = float(base_slot_hours)
                            if abs(t2_dur - float(base_slot_hours)) <= 0.01:
                                has_base_successor = True
                                break
                        if not has_base_successor:
                            continue
                    else:
                        if abs(ts_dur - float(req_h)) > 0.01:
                            continue
                except Exception:
                    continue
            elif base_m == "lab":
                # Labs are either:
                # - a single block whose duration matches lab_hours (fallback), OR
                # - a 2-slot consecutive block of base-slot durations (typical 3h lab = 2x1.5h).
                try:
                    req_h = float(meeting_required_hours.get((int(off_id), str(mtype)), float(getattr(off.course, "lab_hours", 0) or 0)))
                except Exception:
                    req_h = 0.0
                needs_two = _meeting_needs_double(float(req_h))
                try:
                    ts_dur = float(ts_duration_by_id.get(int(ts_id), float(base_slot_hours)))
                except Exception:
                    ts_dur = float(base_slot_hours)

                # cand_time(O,lab,T) is only used when the model chooses a single-slot lab.
                # Keep it strictly duration-matching so labs can't be assigned to 1.5h/2h slots.
                if abs(ts_dur - float(req_h)) <= 0.01:
                    feasible_ts_ids.append(int(ts_id))

                # For double-slot labs, separately collect valid base-slot starts for cand_lab2_time.
                if needs_two and abs(ts_dur - float(base_slot_hours)) <= 0.01:
                    for t2 in adjacent_nexts.get(int(ts_id), []):
                        if int(t2) not in allowed_ts_set:
                            continue
                        if is_first_year and int(t2) in sc4_late_ts_ids:
                            continue
                        if prof_id is not None and (int(prof_id), int(t2)) in forbidden_set:
                            continue
                        try:
                            t2_dur = float(ts_duration_by_id.get(int(t2), float(base_slot_hours)))
                        except Exception:
                            t2_dur = float(base_slot_hours)
                        if abs(t2_dur - float(base_slot_hours)) <= 0.01:
                            lab2_start_candidates.add(int(ts_id))
                            break
                continue
            feasible_ts_ids.append(int(ts_id))
        feasible_ts_set = set(feasible_ts_ids)
        for ts_id in feasible_ts_ids:
            facts.append(f"cand_time({off_id},{mtype},{int(ts_id)}).")

        # Precompute lecture pairing candidates (directional) to avoid grounding cand_time x cand_time.
        # Keep classic MW/TTh/FriSat pairing ONLY for the legacy single-slot lecture meeting.
        if mtype == "lecture" and not needs_double_lecture:
            for ts_id in feasible_ts_ids:
                ts = _ts_by_id.get(int(ts_id))
                if not ts:
                    continue
                start_day = str(ts.day_of_week)
                other_day = pair_start_to_other_day.get(start_day)
                if not other_day:
                    continue
                partner_id = timeslot_key_to_id.get((other_day, ts.start_time, ts.end_time))
                if not partner_id:
                    continue
                if int(partner_id) not in feasible_ts_set:
                    continue
                patt = pair_pattern_by_start_day[start_day]
                # cand_lect_pair/5 matches the ASP rules below.
                facts.append(f'cand_lect_pair({off_id},{mtype},{int(ts_id)},{int(partner_id)},"{patt}").')

        # Precompute consecutive-double lecture candidates for lecture blocks (e.g., 3h = 2x base-slot).
        if mtype == "lecture" and needs_double_lecture:
            for t1 in feasible_ts_ids:
                for t2 in adjacent_nexts.get(int(t1), []):
                    if int(t2) not in feasible_ts_set:
                        continue
                    if prof_id is not None and (int(prof_id), int(t2)) in forbidden_set:
                        continue
                    try:
                        t2_dur = float(ts_duration_by_id.get(int(t2), float(base_slot_hours)))
                    except Exception:
                        t2_dur = float(base_slot_hours)
                    if abs(t2_dur - float(base_slot_hours)) > 0.01:
                        continue
                    facts.append(f"cand_lect2_time({off_id},{mtype},{int(t1)},{int(t2)}).")
                    lect2_starts_by_off.setdefault(int(off_id), set()).add(int(t1))

        locked_room = None
        if base_m == "lecture":
            locked_room = getattr(off, "locked_lecture_room_id", None)
        elif base_m == "lab":
            locked_room = getattr(off, "locked_lab_room_id", None)

        base_m = _base_mtype(mtype)
        cr_key = (int(off.course_id), str(base_m))
        cr_key_any = (int(off.course_id), "any")
        allowed_rooms = None
        if cr_key in course_room_map:
            allowed_rooms = course_room_map[cr_key]
        elif cr_key_any in course_room_map:
            allowed_rooms = course_room_map[cr_key_any]

        allow_nonlab_for_off = _allow_nonlab_for_course(off)
        for r in rooms:
            if locked_room and int(r.room_id) != int(locked_room):
                continue
            # Policy alignment with LP solver:
            # If an offering has both lecture and lab components, all its meetings must be
            # scheduled in a laboratory room unless explicitly locked otherwise.
            if base_m == "lecture" and bool(getattr(getattr(off, "course", None), "lab_hours", 0) or 0) > 0 and not bool(r.is_lab) and not locked_room and not allow_nonlab_for_off:
                continue
            if base_m == "lab" and not bool(r.is_lab) and not locked_room and not allow_nonlab_for_off:
                continue
            if students and int(r.capacity or 0) < students:
                continue
            if allowed_rooms is not None and int(r.room_id) not in allowed_rooms:
                if not (allow_nonlab_for_off and not bool(r.is_lab)):
                    continue
            facts.append(f"cand_room({off_id},{mtype},{int(r.room_id)}).")

        # Precompute 2-slot lab candidates to avoid quadratic grounding.
        if base_m == "lab":
            try:
                lab_hours = float(meeting_required_hours.get((int(off_id), str(mtype)), float(getattr(off.course, "lab_hours", 0) or 0)))
            except Exception:
                lab_hours = 0.0
            needs_two = _meeting_needs_double(float(lab_hours))
            if needs_two:
                # Only allow true base-slot + base-slot consecutive blocks.
                for t1 in sorted(lab2_start_candidates):
                    for t2 in adjacent_nexts.get(int(t1), []):
                        if int(t2) not in allowed_ts_set:
                            continue
                        if prof_id is not None and (int(prof_id), int(t2)) in forbidden_set:
                            continue
                        try:
                            t2_dur = float(ts_duration_by_id.get(int(t2), float(base_slot_hours)))
                        except Exception:
                            t2_dur = float(base_slot_hours)
                        if abs(t2_dur - float(base_slot_hours)) > 0.01:
                            continue
                        facts.append(f"cand_lab2_time({off_id},{mtype},{int(t1)},{int(t2)}).")
                        lab2_starts_by_off.setdefault(int(off_id), set()).add(int(t1))

    # Basic program size stats for diagnostics (especially timeouts).
    cand_time_count = sum(1 for f in facts if f.startswith("cand_time("))
    cand_room_count = sum(1 for f in facts if f.startswith("cand_room("))
    cand_pair_count = sum(1 for f in facts if f.startswith("cand_lect_pair("))
    cand_lab2_count = sum(1 for f in facts if f.startswith("cand_lab2_time("))
    diag_stats = (
        f"meetings={len(meeting_keys)}, rooms={len(rooms)}, timeslots={len(timeslots)}, "
        f"base_slot_hours={float(base_slot_hours):g}, "
        f"cand_time={cand_time_count}, cand_room={cand_room_count}, cand_lect_pair={cand_pair_count}, "
        f"cand_lab2_time={cand_lab2_count}, overlap_pairs={len(overlap_pairs)}, triplets={len(triplets)}"
    )

    # Lecture day-pattern constraints (applies to offerings with multiple lecture meetings).
    # - For 2 lecture meetings: enforce MW/TTh/FriSat and keep same (start,end) + room to match classic pairing.
    # - For 3 lecture meetings: allow MTW (and a couple common alternatives), but do not require same time block.
    lecture_count_by_off: dict[int, int] = {}
    lab_count_by_off: dict[int, int] = {}
    lab_type_labels: set[str] = set()

    for oid, mt in meeting_keys:
        base = _base_mtype(mt)
        if base == "lecture":
            lecture_count_by_off[int(oid)] = lecture_count_by_off.get(int(oid), 0) + 1
        elif base == "lab":
            lab_count_by_off[int(oid)] = lab_count_by_off.get(int(oid), 0) + 1
            lab_type_labels.add(mt)

    # Offerings eligible for strict lecture-lab day/time pairing.
    # Keep this hard policy to the LP-aligned shape: exactly 1 lecture meeting and
    # exactly 1 lab meeting with matching required duration.
    lect_lab_course_facts: list[str] = []
    for oid in set(list(lecture_count_by_off.keys()) + list(lab_count_by_off.keys())):
        lc = lecture_count_by_off.get(oid, 0)
        bc = lab_count_by_off.get(oid, 0)
        if lc != 1 or bc != 1:
            continue

        lect_labels = [mt for (off_id, mt) in meeting_keys if int(off_id) == int(oid) and _base_mtype(mt) == "lecture"]
        lab_labels = [mt for (off_id, mt) in meeting_keys if int(off_id) == int(oid) and _base_mtype(mt) == "lab"]
        if not lect_labels or not lab_labels:
            continue

        try:
            lect_req_h = float(meeting_required_hours.get((int(oid), str(lect_labels[0])), 0.0) or 0.0)
            lab_req_h = float(meeting_required_hours.get((int(oid), str(lab_labels[0])), 0.0) or 0.0)
        except Exception:
            continue

        if lect_req_h > 0 and lab_req_h > 0 and _near(lect_req_h, lab_req_h, 1e-3):
            lect_lab_course_facts.append(f"lect_lab_course({oid}).")

    # Lab-only 6-hour offerings split into two equal lab meetings must follow
    # paired days (MW/TTh/FriSat) and the same time block.
    lab_pair_course_facts: list[str] = []
    for oid in set(list(lecture_count_by_off.keys()) + list(lab_count_by_off.keys())):
        lc = lecture_count_by_off.get(oid, 0)
        bc = lab_count_by_off.get(oid, 0)
        if lc != 0 or bc != 2:
            continue

        lab_labels = sorted(
            [mt for (off_id, mt) in meeting_keys if int(off_id) == int(oid) and _base_mtype(mt) == "lab"],
            key=lambda s: str(s),
        )
        if len(lab_labels) != 2:
            continue

        try:
            req1 = float(meeting_required_hours.get((int(oid), str(lab_labels[0])), 0.0) or 0.0)
            req2 = float(meeting_required_hours.get((int(oid), str(lab_labels[1])), 0.0) or 0.0)
        except Exception:
            continue

        if req1 <= 0 or req2 <= 0:
            continue
        if not _near(req1, req2, 1e-3):
            continue
        if not _near(req1 + req2, 6.0, 1e-3):
            continue

        lab_pair_course_facts.append(f"lab_pair_course({int(oid)}).")

    lab_pair_count_course_facts: list[str] = []
    for oid in sorted(set(lab_count_by_off.keys())):
        bc = int(lab_count_by_off.get(oid, 0) or 0)
        if bc < 2 or bc > 3:
            continue

        lab_labels = [mt for (off_id, mt) in meeting_keys if int(off_id) == int(oid) and _base_mtype(mt) == "lab"]
        if not lab_labels:
            continue

        try:
            total_lab_hours = sum(float(meeting_required_hours.get((int(oid), str(mt)), 0.0) or 0.0) for mt in lab_labels)
        except Exception:
            continue

        if float(total_lab_hours) >= 9.0 - 1e-6:
            continue

        lab_pair_count_course_facts.append(f"lab_pair_count_course({int(oid)}).")

    # ----------------------------------------------------------------
    # Unified lab multi-meeting pairing: any offering with 2+ lab meetings
    # of equal duration gets day-pattern + time-alignment enforcement.
    # ----------------------------------------------------------------
    lab_multi_course_facts: list[str] = []
    lab_multi_pattern_facts: list[str] = []
    _lab_pat_emitted: set[tuple[str, int]] = set()
    for oid in sorted(set(lab_count_by_off.keys())):
        bc = int(lab_count_by_off.get(oid, 0) or 0)
        if bc < 2:
            continue

        lab_labels = sorted(
            [mt for (off_id, mt) in meeting_keys if int(off_id) == int(oid) and _base_mtype(mt) == "lab"],
            key=lambda s: str(s),
        )
        if len(lab_labels) != bc:
            continue

        # All lab meetings must have the same duration for pairing to make sense.
        try:
            durations = [float(meeting_required_hours.get((int(oid), str(mt)), 0.0) or 0.0) for mt in lab_labels]
        except Exception:
            continue
        if any(d <= 0 for d in durations):
            continue
        if not all(_near(d, durations[0], 1e-3) for d in durations):
            continue

        lab_multi_course_facts.append(f"lab_multi({int(oid)},{bc}).")

        # Emit day-pattern facts for this count if not already done.
        lab_pats = lab_day_patterns_for_count(bc)
        for pname, days in lab_pats.items():
            key = (str(pname).lower(), int(bc))
            if key not in _lab_pat_emitted:
                _lab_pat_emitted.add(key)
                lab_multi_pattern_facts.append(f"lab_pattern({str(pname).lower()},{int(bc)}).")
                for d in sorted(days):
                    lab_multi_pattern_facts.append(f'lab_pat_day({str(pname).lower()},"{d}").')

    pattern_facts: list[str] = []
    for n in (2, 3):
        patterns = lecture_day_patterns_for_count(n)
        for pname, days in patterns.items():
            p_sym = str(pname).lower()
            pattern_facts.append(f"pattern({p_sym},{int(n)}).")
            for d in sorted(days):
                pattern_facts.append(f'pat_day({p_sym},"{d}").')

    lect_count_facts: list[str] = []
    for oid, cnt in sorted(lecture_count_by_off.items()):
        if cnt in (2, 3):
            lect_count_facts.append(f"lect_count({int(oid)},{int(cnt)}).")

    def _build_program(
        *,
        enforce_lecture_day_patterns: bool,
        enforce_lecture_pair_same_start: bool,
        enforce_single_lect_lab_pairing: bool,
        enforce_lab_pair_by_count: bool,
        enforce_lab_day_pairing: bool,
        enforce_split_lecture_distinct_days: bool,
        enforce_no_fri_sat_hard: bool = False,
        enforce_no_night_2to4_hard: bool = False,
        inline_relax_hard_bans: bool = False,
        inline_relax_priority: int = 55,
        inline_relax_weekend_penalty: int = 1,
        inline_relax_night_2to4_penalty: int = 1,
        enforce_3plus_same_start: bool = True,
    ) -> str:
        rules: list[str] = [
            # ------------------------------------------------------------
            # 5-unit policy: 1.5 + 1.5 + 2 logic REMOVED to align with generic N-meeting logic.
            # We now rely on generic lect_count(O,N) rules to enforce patterns and "same room".
            # The strictly alternating patterns (MWF/TThSat) are no longer enforced or available.
            # ------------------------------------------------------------
            # "is90(O,M) :- five_unit(O), lecture_type(M), meeting(O,M,_,_,_,_), lect_req(O,M,90).",
            # "is120(O,M) :- five_unit(O), lecture_type(M), meeting(O,M,_,_,_,_), lect_req(O,M,120).",
            # ":- five_unit(O), 2 != #count { M : is90(O,M) }.",
            # ":- five_unit(O), 1 != #count { M : is120(O,M) }.",
            #
            # ":- five_unit(O), use_pat(O,P), P != mwf, P != tthsat, P != wfs.",
            # ... (rest of specific 5-unit logic commented out to allow generic behavior)
 
            # ------------------------------------------------------------
            # Five-unit lecture timing: force the two 90-minute meetings to have
            # the SAME start/end time (timeslot) across their different days.
            # This keeps the 1.5h + 1.5h pair aligned without prescribing a
            # specific 3-day pattern.
            # ------------------------------------------------------------
            *(
                [
                    ":- five_unit(O), lecture_type(M1), lecture_type(M2), M1 < M2, lect_req(O,M1,90), lect_req(O,M2,90), lect_blk_st(O,M1,ST1), lect_blk_st(O,M2,ST2), ST1 != ST2.",
                    ":- five_unit(O), lecture_type(M1), lecture_type(M2), M1 < M2, lect_req(O,M1,90), lect_req(O,M2,90), lect_blk_et(O,M1,ET1), lect_blk_et(O,M2,ET2), ET1 != ET2.",
                ]
                if enforce_lecture_pair_same_start
                else []
            ),

            "pair_possible(O,M) :- cand_lect_pair(O,M,_,_,_).",
            "1 { choose_room(O,M,R) : cand_room(O,M,R) } 1 :- meeting(O,M,_,_,_,_).",
            'valid_pair("Monday", "Wednesday").',
            'valid_pair("Wednesday", "Monday").',
            'valid_pair("Tuesday", "Thursday").',
            'valid_pair("Thursday", "Tuesday").',
            'valid_pair("Friday", "Saturday").',
            'valid_pair("Saturday", "Friday").',
            # If an offering has both lecture and lab components, force all lecture meetings
            # to use the same room as the lab meeting.
            ":- lab_course(O), lecture_type(M), lab_type(L), choose_room(O,M,R1), choose_room(O,L,R2), R1 != R2.",
            "has_allowed_room(O,M) :- allowed_room(O,M,_).",
            ":- choose_room(O,M,R), has_allowed_room(O,M), not allowed_room(O,M,R).",
            "has_room_pref(O,M) :- room_pref(O,M,_).",
            "has_lect2_time(O,M) :- cand_lect2_time(O,M,_,_).",
            "1 { choose_lect2_time(O,M,T1,T2) : cand_lect2_time(O,M,T1,T2) } 1 :- meeting(O,M,_,_,_,_), lecture_type(M), lect_slots(O,M,2), has_lect2_time(O,M).",
            "1 { choose_lect_single(O,M,T) : cand_time(O,M,T); choose_lect_pair(O,M,T1,T2,P) : cand_lect_pair(O,M,T1,T2,P) } 1 :- meeting(O,M,_,_,_,_), lecture_type(M), not lect_slots(O,M,2).",
            "lab_slots(O,M,1) :- meeting(O,M,_,_,_,_), lab_type(M), not lab_slots(O,M,_).",
            "has_lab2_time(O,M) :- cand_lab2_time(O,M,_,_).",
            "1 { choose_lab2_time(O,M,T1,T2) : cand_lab2_time(O,M,T1,T2) } 1 :- meeting(O,M,_,_,_,_), lab_type(M), lab_slots(O,M,2), has_lab2_time(O,M).",
            "1 { choose_lab_single(O,M,T) : cand_time(O,M,T) } 1 :- meeting(O,M,_,_,_,_), lab_type(M), lab_slots(O,M,2), not has_lab2_time(O,M).",
            "1 { choose_lab_single(O,M,T) : cand_time(O,M,T) } 1 :- meeting(O,M,_,_,_,_), lab_type(M), lab_slots(O,M,1).",
            "assign(O,M,T,R) :- lecture_type(M), choose_room(O,M,R), choose_lect_single(O,M,T).",
            "assign(O,M,T1,R) :- lecture_type(M), choose_room(O,M,R), choose_lect_pair(O,M,T1,T2,_).",
            "assign(O,M,T2,R) :- lecture_type(M), choose_room(O,M,R), choose_lect_pair(O,M,T1,T2,_).",
            "assign(O,M,T1,R) :- lecture_type(M), choose_room(O,M,R), choose_lect2_time(O,M,T1,T2).",
            "assign(O,M,T2,R) :- lecture_type(M), choose_room(O,M,R), choose_lect2_time(O,M,T1,T2).",
            "assign(O,M,T,R) :- lab_type(M), choose_room(O,M,R), choose_lab_single(O,M,T).",
            "assign(O,M,T1,R) :- lab_type(M), choose_room(O,M,R), choose_lab2_time(O,M,T1,T2).",
            "assign(O,M,T2,R) :- lab_type(M), choose_room(O,M,R), choose_lab2_time(O,M,T1,T2).",
            ":- assign(O,M,T,_), meeting(O,M,P,_,_,_), forbidden(P,T).",
            # Aggregate each lecture meeting to a single time-block [start, end].
            # Split into two paths to avoid expensive #min/#max aggregates for
            # the common case (single-slot and paired-day lectures).
            # Non-block lectures: direct derivation (paired-day slots share start/end by construction).
            "lect_blk_st(O,M,S) :- meeting(O,M,_,_,_,_), lecture_type(M), not lect_slots(O,M,2), assign(O,M,T,_), ts(T,_,S,_,_).",
            "lect_blk_et(O,M,E) :- meeting(O,M,_,_,_,_), lecture_type(M), not lect_slots(O,M,2), assign(O,M,T,_), ts(T,_,_,E,_).",
            # Block lectures (2 consecutive slots): aggregate needed for true min/max.
            "lect_blk_st(O,M,ST) :- meeting(O,M,_,_,_,_), lecture_type(M), lect_slots(O,M,2), ST = #min { S,T : assign(O,M,T,_), ts(T,_,S,_,_) }.",
            "lect_blk_et(O,M,ET) :- meeting(O,M,_,_,_,_), lecture_type(M), lect_slots(O,M,2), ET = #max { E,T : assign(O,M,T,_), ts(T,_,_,E,_) }.",

            # ------------------------------------------------------------
            # Generalized Lecture-Lab Pairing for Linked Courses
            # (eligible single-lecture + single-lab offerings) -> paired days + same time-block
            # This is a domain policy and can make some datasets infeasible.
            # Toggle via ASP_ENFORCE_SINGLE_LECT_LAB_PAIRING (or auto-relax on UNSAT).
            # ------------------------------------------------------------
            *(
                [
                    # IMPORTANT: lecture/lab meetings can be 1-slot or 2-slot (block).
                    # We enforce pairing using each meeting's block start/end, then require
                    # each lab meeting to match at least one lecture meeting on valid paired days.
                    "lab_day(O,L,D) :- lab_type(L), assign(O,L,T,_), ts(T,D,_,_,_).",
                    # Single-slot labs: aggregate-free derivation.
                    "lab_blk_st(O,L,S) :- meeting(O,L,_,_,_,_), lab_type(L), lab_slots(O,L,1), assign(O,L,T,_), ts(T,_,S,_,_).",
                    "lab_blk_et(O,L,E) :- meeting(O,L,_,_,_,_), lab_type(L), lab_slots(O,L,1), assign(O,L,T,_), ts(T,_,_,E,_).",
                    # Double-slot labs: aggregate for true min/max.
                    "lab_blk_st(O,L,ST) :- meeting(O,L,_,_,_,_), lab_type(L), lab_slots(O,L,2), ST = #min { S,T : assign(O,L,T,_), ts(T,_,S,_,_) }.",
                    "lab_blk_et(O,L,ET) :- meeting(O,L,_,_,_,_), lab_type(L), lab_slots(O,L,2), ET = #max { E,T : assign(O,L,T,_), ts(T,_,_,E,_) }.",
                    "lect_lab_match(O,L,M) :- lect_lab_course(O), meeting(O,L,_,_,_,_), meeting(O,M,_,_,_,_), lab_type(L), lecture_type(M), lab_day(O,L,DB), lect_day(O,M,DL), valid_pair(DL,DB), lab_blk_st(O,L,ST), lect_blk_st(O,M,ST), lab_blk_et(O,L,ET), lect_blk_et(O,M,ET).",
                    "has_lect_lab_match(O,L) :- lect_lab_match(O,L,_).",
                    ":- lect_lab_course(O), meeting(O,L,_,_,_,_), lab_type(L), not has_lect_lab_match(O,L).",
                ]
                if enforce_single_lect_lab_pairing
                else []
            ),

            # ------------------------------------------------------------
            # Lab-only 6-hour pairing policy (e.g., QCPP330)
            # - exactly two lab meetings
            # - must be on paired days (MW/TTh/FriSat)
            # - must use the same time block (start + end)
            # ------------------------------------------------------------
            *(
                [
                    "lab6_day(O,M,D) :- lab_pair_course(O), lab_type(M), assign(O,M,T,_), ts(T,D,_,_,_).",
                    "lab6_blk_st(O,M,ST) :- lab_pair_course(O), meeting(O,M,_,_,_,_), lab_type(M), ST = #min { S,T : assign(O,M,T,_), ts(T,_,S,_,_) }.",
                    "lab6_blk_et(O,M,ET) :- lab_pair_course(O), meeting(O,M,_,_,_,_), lab_type(M), ET = #max { E,T : assign(O,M,T,_), ts(T,_,_,E,_) }.",
                    ":- lab_pair_course(O), lab_type(M1), lab_type(M2), M1 < M2, lab6_day(O,M1,D1), lab6_day(O,M2,D2), not valid_pair(D1,D2).",
                    ":- lab_pair_course(O), lab_type(M1), lab_type(M2), M1 < M2, lab6_blk_st(O,M1,ST1), lab6_blk_st(O,M2,ST2), ST1 != ST2.",
                    ":- lab_pair_course(O), lab_type(M1), lab_type(M2), M1 < M2, lab6_blk_et(O,M1,ET1), lab6_blk_et(O,M2,ET2), ET1 != ET2.",
                ]
                if enforce_lab_day_pairing
                else []
            ),

            # ------------------------------------------------------------
            # Unified lab multi-meeting pairing
            # Covers 6h (2 labs), 9h (3 labs), 12h (4 labs), etc.
            # Enforces: day pattern + same start/end time for all lab meetings.
            # Uses lab_multi(O,N) facts + lab_pattern/lab_pat_day facts.
            # ------------------------------------------------------------
            *(
                [
                    # Derive each lab meeting's day.
                    "labm_day(O,M,D) :- lab_multi(O,_), lab_type(M), assign(O,M,T,_), ts(T,D,_,_,_).",
                    # Block start/end — single-slot (aggregate-free).
                    "labm_blk_st(O,M,S) :- lab_multi(O,_), meeting(O,M,_,_,_,_), lab_type(M), lab_slots(O,M,1), assign(O,M,T,_), ts(T,_,S,_,_).",
                    "labm_blk_et(O,M,E) :- lab_multi(O,_), meeting(O,M,_,_,_,_), lab_type(M), lab_slots(O,M,1), assign(O,M,T,_), ts(T,_,_,E,_).",
                    # Block start/end — double-slot (aggregate needed).
                    "labm_blk_st(O,M,ST) :- lab_multi(O,_), meeting(O,M,_,_,_,_), lab_type(M), lab_slots(O,M,2), ST = #min { S,T : assign(O,M,T,_), ts(T,_,S,_,_) }.",
                    "labm_blk_et(O,M,ET) :- lab_multi(O,_), meeting(O,M,_,_,_,_), lab_type(M), lab_slots(O,M,2), ET = #max { E,T : assign(O,M,T,_), ts(T,_,_,E,_) }.",
                    # Day pattern selection: exactly one pattern per offering.
                    "1 { use_lab_pat(O,P) : lab_pattern(P,N) } 1 :- lab_multi(O,N).",
                    # Lab days must be in the chosen pattern.
                    ":- use_lab_pat(O,P), labm_day(O,M,D), not lab_pat_day(P,D).",
                    # Distinct days: no two lab meetings on the same day.
                    ":- lab_multi(O,_), lab_type(M1), lab_type(M2), M1 < M2, labm_day(O,M1,D), labm_day(O,M2,D).",
                    # Same start time across all lab meetings.
                    ":- lab_multi(O,_), lab_type(M1), lab_type(M2), M1 < M2, labm_blk_st(O,M1,ST1), labm_blk_st(O,M2,ST2), ST1 != ST2.",
                    # Same end time across all lab meetings.
                    ":- lab_multi(O,_), lab_type(M1), lab_type(M2), M1 < M2, labm_blk_et(O,M1,ET1), labm_blk_et(O,M2,ET2), ET1 != ET2.",
                ]
                if enforce_lab_day_pairing
                else []
            ),

            # ------------------------------------------------------------
            # LP parity: lab-pair-by-count policy
            # Offerings with 2-3 lab meetings and total lab load <9h should keep
            # all lab meetings on the same block time (same start and end).
            # ------------------------------------------------------------
            *(
                [
                    "labcnt_blk_st(O,M,ST) :- lab_pair_count_course(O), meeting(O,M,_,_,_,_), lab_type(M), ST = #min { S,T : assign(O,M,T,_), ts(T,_,S,_,_) }.",
                    "labcnt_blk_et(O,M,ET) :- lab_pair_count_course(O), meeting(O,M,_,_,_,_), lab_type(M), ET = #max { E,T : assign(O,M,T,_), ts(T,_,_,E,_) }.",
                    ":- lab_pair_count_course(O), lab_type(M1), lab_type(M2), M1 < M2, labcnt_blk_st(O,M1,ST1), labcnt_blk_st(O,M2,ST2), ST1 != ST2.",
                    ":- lab_pair_count_course(O), lab_type(M1), lab_type(M2), M1 < M2, labcnt_blk_et(O,M1,ET1), labcnt_blk_et(O,M2,ET2), ET1 != ET2.",
                ]
                if enforce_lab_pair_by_count
                else []
            ),

            # ------------------------------------------------------------
            # Lecture day patterns for split lectures
            # ------------------------------------------------------------
            "lect_day(O,M,D) :- lecture_type(M), assign(O,M,T,_), ts(T,D,_,_,_).",
            *(
                [
                    # Split lecture meetings must be on distinct days.
                    ":- lect_count(O,N), N >= 2, lect_day(O,M1,D), lect_day(O,M2,D), lecture_type(M1), lecture_type(M2), M1 < M2.",
                ]
                if enforce_split_lecture_distinct_days
                else []
            ),
            *(
                [
                    "1 { use_pat(O,P) : pattern(P,N) } 1 :- lect_count(O,N).",
                    # Only allow lecture days that are in the chosen pattern.
                    ":- use_pat(O,P), lect_day(O,M,D), not pat_day(P,D).",
                    # For exactly two lecture meetings, require a valid paired-day combo.
                    ":- lect_count(O,2), lecture_type(M1), lecture_type(M2), M1 < M2, lect_day(O,M1,D1), lect_day(O,M2,D2), not valid_pair(D1,D2).",
                ]
                if enforce_lecture_day_patterns
                else []
            ),

            # ------------------------------------------------------------
            # Split Lecture Consistency Rules
            # ------------------------------------------------------------
            
            # 1. SAME ROOM for ALL splits (N >= 2).
            # All meetings of a split lecture must use the same room.
            ":- lect_count(O,N), N >= 2, assign(O,M1,_,R1), assign(O,M2,_,R2), lecture_type(M1), lecture_type(M2), M1 < M2, R1 != R2.",

            # 2. SAME START TIME for 2-meeting splits (Classic MW/TTh/FriSat).
            # This ensures standard pairings are aligned.
            *(
                [
                    # Strict same time-block across the paired lecture days.
                    ":- lect_count(O,2), lecture_type(M1), lecture_type(M2), M1 < M2, lect_blk_st(O,M1,ST1), lect_blk_st(O,M2,ST2), ST1 != ST2.",
                    ":- lect_count(O,2), lecture_type(M1), lecture_type(M2), M1 < M2, lect_blk_et(O,M1,ET1), lect_blk_et(O,M2,ET2), ET1 != ET2.",
                ]
                if enforce_lecture_pair_same_start
                else []
            ),
            
            # 3. For 3+ meetings with SAME duration: optionally align start times.
            # Gated by lect_req(O,M1,D) = lect_req(O,M2,D) so mixed-duration splits
            # (e.g., five-unit 90+90+120) are unaffected.
            *(
                [
                    ":- lect_count(O,N), N >= 3, lecture_type(M1), lecture_type(M2), M1 < M2, "
                    "lect_req(O,M1,D), lect_req(O,M2,D), "
                    "lect_blk_st(O,M1,ST1), lect_blk_st(O,M2,ST2), ST1 != ST2.",
                    ":- lect_count(O,N), N >= 3, lecture_type(M1), lecture_type(M2), M1 < M2, "
                    "lect_req(O,M1,D), lect_req(O,M2,D), "
                    "lect_blk_et(O,M1,ET1), lect_blk_et(O,M2,ET2), ET1 != ET2.",
                ]
                if enforce_3plus_same_start
                else []
            ),


            # Conflicts: room/professor/section overlap constraints
            # ------------------------------------------------------------
            # Overhaul: Unified Time Conflict Predicates
            # ------------------------------------------------------------
            "conflict(T, T) :- ts(T,_,_,_,_).",
            "conflict(T1, T2) :- overlap(T1, T2).",

            # 1. Self-Consistency: An offering's meetings cannot overlap
            ":- assign(O, M1, T1, _), assign(O, M2, T2, _), M1 < M2, conflict(T1, T2).",

            # 2. Room Conflict: No two offerings in the same room at conflicting times
            ":- assign(O1, M1, T1, R), assign(O2, M2, T2, R), O1 < O2, conflict(T1, T2).",

            # 3. Professor Conflict: No two offerings with same professor at conflicting times
            # Note: Single offering self-conflict is covered by rule #1, so we check O1 < O2 here.
            ":- meeting(O1, M1, P, _, _, _), meeting(O2, M2, P, _, _, _), assign(O1, M1, T1, _), assign(O2, M2, T2, _), O1 < O2, conflict(T1, T2).",

            # ------------------------------------------------------------
            # HC18: Section/Student group overlap constraint.
            # Students in the same section cannot have two classes at the same time.
            # The constraint uses the section key (S > 0 means a valid section).
            # different offerings (O1 != O2) with the same section must not overlap.
            # We explicitly check start/end times from ts() to ensure accuracy.
            # ------------------------------------------------------------
            *(
                # Hard constraint version
                [
                    ":- meeting(O1,M1,_,_,S,_), meeting(O2,M2,_,_,S,_), S > 0, O1 < O2, "
                    "assign(O1,M1,T1,_), assign(O2,M2,T2,_), conflict(T1,T2)."
                ]
                if hc18_enabled and hc18_is_hard
                else (
                    # Soft constraint version
                    [
                        f":~ meeting(O1,M1,_,_,S,_), meeting(O2,M2,_,_,S,_), S > 0, O1 < O2, "
                        f"assign(O1,M1,T1,_), assign(O2,M2,T2,_), conflict(T1,T2). "
                        f"[{int(hc18_soft_penalty)}@1,O1,M1,O2,M2]"
                    ]
                    if hc18_enabled and (not hc18_is_hard) and int(hc18_soft_penalty) > 0
                    else []
                )
            ),

            # ------------------------------------------------------------
            # Consecutive-class constraints (MEETING-based, not timeslot-occupancy-based)
            #
            # Requirements:
            # - Back-to-back lecture/lab is allowed.
            # - Disallow: 3 consecutive classes (any lecture/lab combination).
            # - Disallow: 2 labs back-to-back.
            #
            # Implementation notes:
            # - Build per-meeting sessions with a (start_ts, end_ts) interval.
            # - For 2-slot blocks (labs/lecture blocks), end_ts is the 2nd slot.
            # - "Consecutive" means adj(end_ts_of_A, start_ts_of_B).
            # ------------------------------------------------------------
            "sess(O,M,T,T,lecture) :- lecture_type(M), choose_lect_single(O,M,T).",
            "sess(O,M,T1,T1,lecture) :- lecture_type(M), choose_lect_pair(O,M,T1,_,_).",
            "sess(O,M,T2,T2,lecture) :- lecture_type(M), choose_lect_pair(O,M,_,T2,_).",
            "sess(O,M,T1,T2,lecture) :- lecture_type(M), choose_lect2_time(O,M,T1,T2).",
            "sess(O,M,T,T,lab) :- lab_type(M), choose_lab_single(O,M,T).",
            "sess(O,M,T1,T2,lab) :- lab_type(M), choose_lab2_time(O,M,T1,T2).",

            "p_sess(P,D,TS,TE,K) :- meeting(O,M,P,_,_,_), sess(O,M,TS,TE,K), ts(TS,D,_,_,_).",
            "s_sess(S,D,TS,TE,K) :- meeting(O,M,_,_,S,_), S > 0, sess(O,M,TS,TE,K), ts(TS,D,_,_,_).",

            # ------------------------------------------------------------
            # SC6: Teaching Days Gap
            #
            # Prefer each professor to teach on no more than four (4) days per week,
            # and these teaching days should ideally be consecutive.
            #
            # Penalties (each unit costs SC6 penalty points; default 10):
            # - Each day beyond 4 teaching days for a professor.
            # - Each missing day inside the professor's [min..max] teaching-day span
            #   (i.e., non-consecutive teaching days).
            #
            # Example: teaches Mon,Tue,Thu,Fri => days=4, span=5 => gaps=1 (Wed).
            # ------------------------------------------------------------
            *(
                [
                    'day_idx("Monday",1).',
                    'day_idx("Tuesday",2).',
                    'day_idx("Wednesday",3).',
                    'day_idx("Thursday",4).',
                    'day_idx("Friday",5).',
                    'day_idx("Saturday",6).',
                    'day_idx("Sunday",7).',

                    "prof(P) :- meeting(_,_,P,_,_,_).",
                    "prof_teach_day(P,D) :- p_sess(P,D,_,_,_).",
                    "prof_teach_didx(P,I) :- prof_teach_day(P,D), day_idx(D,I).",

                    # Distinct teaching days count.
                    "sc6_days(P,N) :- prof(P), N = #count { I : prof_teach_didx(P,I) }.",

                    # Days beyond 4.
                    f"sc6_over4(P,EX) :- sc6_days(P,N), N > {int(sc6_max_days)}, EX = N - {int(sc6_max_days)}.",

                    # Gaps (non-consecutive) within min..max teaching-day span.
                    "sc6_min_day(P,MIN) :- prof(P), MIN = #min { I : prof_teach_didx(P,I) }.",
                    "sc6_max_day(P,MAX) :- prof(P), MAX = #max { I : prof_teach_didx(P,I) }.",
                    "sc6_span(P,SPAN) :- sc6_min_day(P,MIN), sc6_max_day(P,MAX), SPAN = MAX - MIN + 1.",
                    "sc6_gaps(P,G) :- sc6_span(P,SPAN), sc6_days(P,N), SPAN > N, G = SPAN - N.",
                ]
                if apply_sc6
                else []
            ),

            # ------------------------------------------------------------
            # SC5: Professor Gap Preference (triple-based, duration-aware)
            #
            # Desired behavior: allow a break slot (class–free–class), but avoid long idle gaps.
            # We detect the pattern:
            #   occupied at t1
            #   NOT occupied at t2
            #   occupied at t3
            # across consecutive timeslots on the same day.
            #
            # No penalty if duration(t2) <= SC5_MAX_GAP_MINUTES (default 90).
            # Otherwise penalize the *excess* minutes.
            # ------------------------------------------------------------
            # Professor occupancy is defined on timeslot IDs. For multi-slot sessions,
            # we mark occupancy on both endpoints (start + end timeslot IDs).
            "prof_occ(P,D,T) :- meeting(O,M,P,_,_,_), sess(O,M,T,T,_), ts(T,D,_,_,_).",
            "prof_occ(P,D,TS) :- meeting(O,M,P,_,_,_), sess(O,M,TS,TE,_), TS != TE, ts(TS,D,_,_,_).",
            "prof_occ(P,D,TE) :- meeting(O,M,P,_,_,_), sess(O,M,TS,TE,_), TS != TE, ts(TE,D,_,_,_).",
            f"sc5_violation(P,D,T1,T2,T3,EX) :- triple(T1,T2,T3), ts(T1,D,_,_,_), ts(T2,D,_,_,DUR2), ts(T3,D,_,_,_), prof_occ(P,D,T1), not prof_occ(P,D,T2), prof_occ(P,D,T3), DUR2 > {int(sc5_max_gap_minutes)}, EX = DUR2 - {int(sc5_max_gap_minutes)}.",

            # Session duration in minutes (single-slot or 2-slot consecutive block).
            "sess_dur(O,M,D) :- sess(O,M,T,T,_), ts(T,_,_,_,D).",
            "sess_dur(O,M,D1+D2) :- sess(O,M,T1,T2,_), T1 != T2, ts(T1,_,_,_,D1), ts(T2,_,_,_,D2).",

            # ------------------------------------------------------------
            # HC9: No two consecutive laboratory classes (professor + section)
            # Default behavior: SOFT (penalize) to avoid global infeasibility.
            # Toggle with ASP_HC9_HARD=1.
            # ------------------------------------------------------------
            "hc9_prof_violation(P,D,TE1,TS2) :- p_sess(P,D,_,TE1,lab), p_sess(P,D,TS2,_,lab), adj(TE1,TS2).",
            "hc9_sect_violation(S,D,TE1,TS2) :- s_sess(S,D,_,TE1,lab), s_sess(S,D,TS2,_,lab), adj(TE1,TS2).",
            *(
                [
                    ":- hc9_prof_violation(P,D,TE1,TS2).",
                    ":- hc9_sect_violation(S,D,TE1,TS2).",
                ]
                if hc9_is_hard
                else (
                    [
                        f":~ hc9_prof_violation(P,D,TE1,TS2). [{int(hc9_soft_penalty)}@1,P,D,TE1,TS2]",
                        f":~ hc9_sect_violation(S,D,TE1,TS2). [{int(hc9_soft_penalty)}@1,S,D,TE1,TS2]",
                    ]
                    if int(hc9_soft_penalty) > 0
                    else []
                )
            ),

            # ------------------------------------------------------------
            # HC20: No two consecutive 3-hour classes for sections.
            # Detect two consecutive sessions for the same section where each session
            # spans exactly 180 minutes.
            # ------------------------------------------------------------
            "hc20_sect_violation(S,D,TE1,TS2) :- meeting(O1,M1,_,_,S,_), meeting(O2,M2,_,_,S,_), S > 0, sess(O1,M1,_,TE1,_), sess(O2,M2,TS2,_,_), ts(TS2,D,_,_,_), ts(TE1,D,_,_,_), adj(TE1,TS2), sess_dur(O1,M1,180), sess_dur(O2,M2,180).",

            # Robust variant: any 4 consecutive occupied timeslots for a section whose
            # total duration is at least 360 minutes (6 hours).
            "sect_occ(S,D,T) :- meeting(O,M,_,_,S,_), S > 0, assign(O,M,T,_), ts(T,D,_,_,_).",
            "hc20_sect_violation4(S,D,T1,T4) :- quad(T1,T2,T3,T4), sect_occ(S,D,T1), sect_occ(S,D,T2), sect_occ(S,D,T3), sect_occ(S,D,T4), ts(T1,D,_,_,D1), ts(T2,D,_,_,D2), ts(T3,D,_,_,D3), ts(T4,D,_,_,D4), SUM = D1 + D2 + D3 + D4, SUM >= 360.",
            *(
                [
                    ":- hc20_sect_violation(S,D,TE1,TS2).",
                    ":- hc20_sect_violation4(S,D,T1,T4).",
                ]
                if hc20_enabled and hc20_is_hard
                else (
                    [
                        f":~ hc20_sect_violation(S,D,TE1,TS2). [{int(hc20_soft_penalty)}@1,S,D,TE1,TS2]",
                        f":~ hc20_sect_violation4(S,D,T1,T4). [{int(hc20_soft_penalty)}@1,S,D,T1,T4]",
                    ]
                    if hc20_enabled and (not hc20_is_hard) and int(hc20_soft_penalty) > 0
                    else []
                )
            ),

            # ------------------------------------------------------------
            # HC7/HC8: No 3 consecutive classes (any meeting types)
            # Default behavior: SOFT (penalize) to avoid infeasibility.
            # Toggle with ASP_HC7_HARD=1.
            # ------------------------------------------------------------
            # HC7/HC8 apply to *meeting-based* consecutive patterns.
            # Policy (aligned with strict LP and upload validator semantics):
            # - Disallow any 3 consecutive sessions (e.g., Lec-Lec-Lec,
            #   Lec-Lab-Lec, Lab-Lec-Lab, Lec-Lec-Lab, etc.).
            "hc7_prof_3any(P,D,TE1,TS2,TE2,TS3) :- p_sess(P,D,_,TE1,_), p_sess(P,D,TS2,TE2,_), p_sess(P,D,TS3,_,_), adj(TE1,TS2), adj(TE2,TS3).",
            "hc7_sect_3any(S,D,TE1,TS2,TE2,TS3) :- s_sess(S,D,_,TE1,_), s_sess(S,D,TS2,TE2,_), s_sess(S,D,TS3,_,_), adj(TE1,TS2), adj(TE2,TS3).",
            *([":- hc7_prof_3any(P,D,TE1,TS2,TE2,TS3)."] if apply_hc7 and hc7_is_hard else []),
            *([":- hc7_sect_3any(S,D,TE1,TS2,TE2,TS3)."] if apply_hc8 and hc8_is_hard else []),
            *(
                [f":~ hc7_prof_3any(P,D,TE1,TS2,TE2,TS3). [{int(hc7_soft_penalty)}@1,P,D,TE1,TS2,TE2,TS3,1]"]
                if apply_hc7 and (not hc7_is_hard) and int(hc7_soft_penalty) > 0
                else []
            ),
            *(
                [f":~ hc7_sect_3any(S,D,TE1,TS2,TE2,TS3). [{int(hc8_soft_penalty)}@1,S,D,TE1,TS2,TE2,TS3,2]"]
                if apply_hc8 and (not hc8_is_hard) and int(hc8_soft_penalty) > 0
                else []
            ),

            # Soft constraints

            # SC1: Professor preferred timeslots
            *(
                [":- assign(O,M,T,_), meeting(O,M,P,_,_,_), pref(P,_), not pref(P,T)."]
                if apply_sc1 and sc1_is_hard
                else (
                    [
                        f":~ assign(O,M,T,_), meeting(O,M,P,_,_,_), pref(P,_), not pref(P,T). "
                        f"[{int(sc1_penalty)}@{int(sc_primary_priority)},O,M,T,P]"
                    ]
                    if apply_sc1 and (not sc1_is_hard) and int(sc1_penalty) > 0
                    else []
                )
            ),

            # CR2 / room preference stays as a lower-priority preference.
            ":~ choose_room(O,M,R), has_room_pref(O,M), not room_pref(O,M,R). [5@1,O,M,R]",

            # SC3: Custodian availability (room has custodian work hours CS..CE).
            # Penalize by *minutes* outside work hours, so early starts (e.g., 7:30 vs 8:00)
            # are meaningfully discouraged.
            *(
                [
                    ":- assign(_,_,T,R), room(R,_,_,1,CS,_), ts(T,_,ST,_,_), ST < CS.",
                    ":- assign(_,_,T,R), room(R,_,_,1,_,CE), ts(T,_,_,ET,_), ET > CE.",
                ]
                if apply_sc3 and sc3_is_hard
                else (
                    [
                        f":~ assign(_,_,T,R), room(R,_,_,1,CS,_), ts(T,_,ST,_,_), ST < CS, W = ({int(sc3_base_minutes)} + (CS - ST)) * {int(sc3_penalty)}. [W@{int(soft_time_priority)},R,T]",
                        f":~ assign(_,_,T,R), room(R,_,_,1,_,CE), ts(T,_,_,ET,_), ET > CE, W = ({int(sc3_base_minutes)} + (ET - CE)) * {int(sc3_penalty)}. [W@{int(soft_time_priority)},R,T]",
                    ]
                    if apply_sc3 and (not sc3_is_hard) and int(sc3_penalty) > 0
                    else []
                )
            ),

            ":~ choose_lect_single(O,M,_), pair_possible(O,M). [2@1,O,M]",

            # SC2: Teaching load cap (sum of pay_units per professor)
            *(
                [
                    "prof_total(P,Total) :- prof_cap(P,_), Total = #sum {U,O : teaches(P,O,U)}.",
                    "sc2_over(P,Excess) :- prof_cap(P,Cap), prof_total(P,Total), Total > Cap, Excess = Total - Cap.",
                    f":~ sc2_over(P,Excess), W = Excess * {int(sc2_penalty)}. [W@{int(soft_time_priority)},P,Excess]",
                ]
                if apply_sc2 and int(sc2_penalty) > 0
                else []
            ),

            # SC4: first-/second-year late cutoff (>= cutoff time)
            # Hard: forbid late timeslots for first-/second-year offerings.
            # Soft: penalize first-year late slots more strongly than second-year slots.
            *(
                [
                    ":- first_year(O), assign(O,_,T,_), late_ts(T).",
                    ":- second_year(O), assign(O,_,T,_), late_ts(T).",
                ]
                if apply_sc4 and sc4_is_hard
                else (
                    [
                        f":~ first_year(O), assign(O,_,T,_), late_ts(T). [{int(sc4_penalty) * int(sc4_first_year_weight_multiplier)}@{int(sc_primary_priority)},O,T,year1]",
                        f":~ second_year(O), assign(O,_,T,_), late_ts(T). [{int(sc4_penalty) * int(sc4_second_year_weight_multiplier)}@{int(sc_primary_priority)},O,T,year2]",
                    ]
                    if apply_sc4 and (not sc4_is_hard) and int(sc4_penalty) > 0
                    else []
                )
            ),

            # SC7: discourage Saturday classes for all year levels.
            "sat_pref(P) :- pref(P,T), saturday_ts(T).",
            "sc7_sat_used(O,M,P) :- meeting(O,M,P,_,_,_), assign(O,M,T,_), saturday_ts(T), not sat_pref(P).",
            *(
                [f":~ assign(O,M,T,_), meeting(O,M,P,_,_,_), saturday_ts(T), not sat_pref(P). [{int(sc7_effective_penalty)}@{int(sc7_priority)},O,M,T,P]"]
                if apply_sc7 and int(sc7_effective_penalty) > 0
                else []
            ),
            *(
                [f":~ sc7_sat_used(O,M,P). [{int(sc7_count_bias) * int(sc7_effective_penalty)}@{int(sc7_priority)},O,M,P,count]"]
                if apply_sc7 and int(sc7_effective_penalty) > 0 and int(sc7_count_bias) > 0
                else []
            ),

            # Optional hard mode (per-attempt): disallow Friday/Saturday assignments.
            *(
                [
                    "{relax_wknd_hard}.",
                    ":- assign(_,_,T,_), friday_ts(T), not relax_wknd_hard.",
                    ":- assign(_,_,T,_), saturday_ts(T), not relax_wknd_hard.",
                    f":~ relax_wknd_hard. [{int(inline_relax_weekend_penalty)}@{int(inline_relax_priority)},relax_wknd_hard]",
                ]
                if enforce_no_fri_sat_hard and inline_relax_hard_bans
                else (
                    [
                        ":- assign(_,_,T,_), friday_ts(T).",
                        ":- assign(_,_,T,_), saturday_ts(T).",
                    ]
                    if enforce_no_fri_sat_hard
                    else []
                )
            ),
            *(
                [
                    "{relax_night_hard_2to4}.",
                    ":- upper_year_2to4(O), assign(O,_,T,_), night_ts(T), not relax_night_hard_2to4.",
                    f":~ relax_night_hard_2to4. [{int(inline_relax_night_2to4_penalty)}@{int(inline_relax_priority)},relax_night_hard_2to4]",
                ]
                if enforce_no_night_2to4_hard and inline_relax_hard_bans
                else (
                    [":- upper_year_2to4(O), assign(O,_,T,_), night_ts(T)."]
                    if enforce_no_night_2to4_hard
                    else []
                )
            ),

            # Schedule aesthetics (soft): minimize Friday/Saturday classes and night classes.
            # If a timeslot is explicitly preferred by the professor, do not penalize it
            # here; SC1 preference should remain authoritative.
            # Priority stays below SC1-SC6 to preserve the primary soft-constraint intent.
            *(
                [f":~ assign(O,M,T,_), meeting(O,M,P,_,_,_), friday_ts(T), not pref(P,T). [{int(asp_friday_class_penalty)}@{int(soft_time_priority)},O,M,T]"]
                if int(asp_friday_class_penalty) > 0
                else []
            ),
            *(
                [f":~ assign(O,M,T,_), meeting(O,M,P,_,_,_), saturday_ts(T), not pref(P,T). [{int(asp_saturday_class_penalty)}@{int(soft_time_priority)},O,M,T]"]
                if (int(asp_saturday_class_penalty) > 0) and (not apply_sc7)
                else []
            ),
            *(
                [f":~ assign(O,M,T,_), meeting(O,M,P,_,_,_), night_ts(T), not pref(P,T). [{int(asp_night_class_penalty)}@{int(soft_time_priority)},O,M,T]"]
                if int(asp_night_class_penalty) > 0
                else []
            ),

            # SC5: professor gap (penalize long break slots in class–free–class triplets)
            *(
                [":- sc5_violation(P,D,_,_,_,_)."]
                if apply_sc5 and sc5_is_hard
                else (
                    [
                        f":~ sc5_violation(P,D,T1,T2,T3,EX), W = ({int(sc5_base_minutes)} + EX) * {int(sc5_effective_penalty)}. [W@{int(sc_primary_priority)},P,D,T1,T2,T3]",
                        *(
                            [
                                f":~ sc5_violation(P,D,T1,T2,T3,_). [{int(sc5_count_bias) * int(sc5_effective_penalty)}@{int(sc_primary_priority)},P,D,T1,T2,T3,count]"
                            ]
                            if int(sc5_count_bias) > 0
                            else []
                        ),
                    ]
                    if apply_sc5 and (not sc5_is_hard) and int(sc5_effective_penalty) > 0
                    else []
                )
            ),

            # SC6: teaching days gap
            *(
                [
                    f":~ sc6_over4(P,EX), W = ({int(sc6_over4_base_days)} + EX) * {int(sc6_effective_penalty)}. [W@{int(sc_primary_priority)},P,EX,over4]",
                    f":~ sc6_gaps(P,G),   W = ({int(sc6_gap_base_days)} + G) * {int(sc6_effective_penalty)}. [W@{int(sc_primary_priority)},P,G,gaps]",
                ]
                if apply_sc6 and int(sc6_effective_penalty) > 0
                else []
            ),
            "#show assign/4.",
        ]

        return "\n".join(
            facts
            + [f"lecture_type({mt})." for mt in sorted(lecture_type_labels)]
            + [f"lab_type({mt})." for mt in sorted(lab_type_labels)]
            + pattern_facts
            + lect_count_facts
            + lect_lab_course_facts
            + lab_pair_course_facts
            + lab_pair_count_course_facts
            + lab_multi_course_facts
            + lab_multi_pattern_facts
            + rules
        )

    def _attempt_label(
        *,
        lp: bool,
        sp: bool,
        ms: bool,
        lbc: bool,
        lb: bool,
        dd: bool,
        wknd_hard: bool = False,
        night_hard_2to4: bool = False,
        inline_relax: bool = False,
    ) -> str:
        return (
            f"daypat={int(lp)}, pairstart={int(sp)}, singlepair={int(ms)}, "
            f"labpaircnt={int(lbc)}, labpair={int(lb)}, distinctdays={int(dd)}, "
            f"wkndhard={int(wknd_hard)}, nighthard24={int(night_hard_2to4)}, inlinerelax={int(inline_relax)}"
        )

    attempt_specs: list[tuple[str, str]] = []
    baseline_wknd_hard = bool(asp_fri_sat_hard_first_attempt)
    baseline_night_hard_2to4 = bool(asp_night_hard_first_attempt_2to4)
    baseline_inline_relax = bool(
        asp_inline_relax_hard_bans and (baseline_wknd_hard or baseline_night_hard_2to4)
    )
    # Baseline attempt
    attempt_specs.append(
        (
            _attempt_label(
                lp=asp_enforce_lecture_day_patterns,
                sp=asp_enforce_lecture_pair_same_start,
                ms=asp_enforce_single_lect_lab_pairing,
                lbc=asp_enforce_lab_pair_by_count,
                lb=asp_enforce_lab_day_pairing,
                dd=asp_enforce_split_lecture_distinct_days,
                wknd_hard=baseline_wknd_hard,
                night_hard_2to4=baseline_night_hard_2to4,
                inline_relax=baseline_inline_relax,
            ),
            _build_program(
                enforce_lecture_day_patterns=asp_enforce_lecture_day_patterns,
                enforce_lecture_pair_same_start=asp_enforce_lecture_pair_same_start,
                enforce_single_lect_lab_pairing=asp_enforce_single_lect_lab_pairing,
                enforce_lab_pair_by_count=asp_enforce_lab_pair_by_count,
                enforce_lab_day_pairing=asp_enforce_lab_day_pairing,
                enforce_split_lecture_distinct_days=asp_enforce_split_lecture_distinct_days,
                enforce_no_fri_sat_hard=baseline_wknd_hard,
                enforce_no_night_2to4_hard=baseline_night_hard_2to4,
                inline_relax_hard_bans=baseline_inline_relax,
                inline_relax_priority=asp_inline_relax_priority,
                inline_relax_weekend_penalty=asp_inline_relax_weekend_penalty,
                inline_relax_night_2to4_penalty=asp_inline_relax_night_2to4_penalty,
                enforce_3plus_same_start=asp_enforce_3plus_same_start,
            ),
        )
    )

    # If hard modes are on for baseline, immediately queue a fallback attempt
    # with the same policies but without hard bans.
    # This fallback is only reached when an earlier attempt is UNSAT.
    if (baseline_wknd_hard or baseline_night_hard_2to4) and (not baseline_inline_relax):
        attempt_specs.append(
            (
                _attempt_label(
                    lp=asp_enforce_lecture_day_patterns,
                    sp=asp_enforce_lecture_pair_same_start,
                    ms=asp_enforce_single_lect_lab_pairing,
                    lbc=asp_enforce_lab_pair_by_count,
                    lb=asp_enforce_lab_day_pairing,
                    dd=asp_enforce_split_lecture_distinct_days,
                    wknd_hard=False,
                    night_hard_2to4=False,
                    inline_relax=False,
                ),
                _build_program(
                    enforce_lecture_day_patterns=asp_enforce_lecture_day_patterns,
                    enforce_lecture_pair_same_start=asp_enforce_lecture_pair_same_start,
                    enforce_single_lect_lab_pairing=asp_enforce_single_lect_lab_pairing,
                    enforce_lab_pair_by_count=asp_enforce_lab_pair_by_count,
                    enforce_lab_day_pairing=asp_enforce_lab_day_pairing,
                    enforce_split_lecture_distinct_days=asp_enforce_split_lecture_distinct_days,
                    enforce_no_fri_sat_hard=False,
                    enforce_no_night_2to4_hard=False,
                    inline_relax_hard_bans=False,
                    enforce_3plus_same_start=asp_enforce_3plus_same_start,
                ),
            )
        )

    if asp_auto_relax_on_infeasible:
        # Relax schedule-shaping policies progressively to recover feasibility.
        if asp_preserve_day_pairing_on_relax:
            if asp_preserve_lect_lab_pairing_on_relax:
                relax_variants: list[tuple[bool, bool, bool, bool, bool, bool]] = [
                    # Keep lecture day-pattern, same-timeslot pairing, and lecture-lab pairing strict.
                    # Last resort: only relax split-lecture distinct-days.
                    (
                        asp_enforce_lecture_day_patterns,
                        asp_enforce_lecture_pair_same_start,
                        asp_enforce_single_lect_lab_pairing,
                        asp_enforce_lab_pair_by_count,
                        asp_enforce_lab_day_pairing,
                        False,
                    ),
                    # LP parity fallback: if strict lab-pair-by-count causes infeasibility,
                    # retry while keeping other pairing policies.
                    (
                        asp_enforce_lecture_day_patterns,
                        asp_enforce_lecture_pair_same_start,
                        asp_enforce_single_lect_lab_pairing,
                        False,
                        asp_enforce_lab_day_pairing,
                        False,
                    ),
                ]
            else:
                relax_variants = [
                    # Keep lecture day-pattern + same-timeslot pairing strict; relax lecture+lab pairing first.
                    (
                        asp_enforce_lecture_day_patterns,
                        asp_enforce_lecture_pair_same_start,
                        False,
                        asp_enforce_lab_pair_by_count,
                        asp_enforce_lab_day_pairing,
                        asp_enforce_split_lecture_distinct_days,
                    ),
                    # Last resort: only relax split-lecture distinct-days.
                    (
                        asp_enforce_lecture_day_patterns,
                        asp_enforce_lecture_pair_same_start,
                        False,
                        asp_enforce_lab_pair_by_count,
                        asp_enforce_lab_day_pairing,
                        False,
                    ),
                    # LP parity fallback: disable lab-pair-by-count if still infeasible.
                    (
                        asp_enforce_lecture_day_patterns,
                        asp_enforce_lecture_pair_same_start,
                        False,
                        False,
                        asp_enforce_lab_day_pairing,
                        False,
                    ),
                ]
        else:
            relax_variants = [
                # Relax day patterns first.
                (
                    False,
                    asp_enforce_lecture_pair_same_start,
                    asp_enforce_single_lect_lab_pairing,
                    asp_enforce_lab_pair_by_count,
                    asp_enforce_lab_day_pairing,
                    asp_enforce_split_lecture_distinct_days,
                ),
                # Then relax same-start for 2-meeting lectures.
                (
                    False,
                    False,
                    asp_enforce_single_lect_lab_pairing,
                    asp_enforce_lab_pair_by_count,
                    asp_enforce_lab_day_pairing,
                    asp_enforce_split_lecture_distinct_days,
                ),
                # Then relax lecture+lab pairing.
                (
                    False,
                    False,
                    False,
                    asp_enforce_lab_pair_by_count,
                    asp_enforce_lab_day_pairing,
                    asp_enforce_split_lecture_distinct_days,
                ),
                # Finally, relax split-lecture distinct-days if the dataset can't support it.
                (False, False, False, asp_enforce_lab_pair_by_count, asp_enforce_lab_day_pairing, False),
                # LP parity fallback: disable lab-pair-by-count if needed.
                (False, False, False, False, asp_enforce_lab_day_pairing, False),
            ]
        seen: set[tuple[bool, bool, bool, bool, bool, bool]] = set()
        for lp_flag, sp_flag, ms_flag, lbc_flag, lb_flag, dd_flag in relax_variants:
            key = (bool(lp_flag), bool(sp_flag), bool(ms_flag), bool(lbc_flag), bool(lb_flag), bool(dd_flag))
            if key in seen:
                continue
            seen.add(key)
            if key == (
                bool(asp_enforce_lecture_day_patterns),
                bool(asp_enforce_lecture_pair_same_start),
                bool(asp_enforce_single_lect_lab_pairing),
                bool(asp_enforce_lab_pair_by_count),
                bool(asp_enforce_lab_day_pairing),
                bool(asp_enforce_split_lecture_distinct_days),
            ):
                continue
            attempt_specs.append(
                (
                    _attempt_label(
                        lp=lp_flag,
                        sp=sp_flag,
                        ms=ms_flag,
                        lbc=lbc_flag,
                        lb=lb_flag,
                        dd=dd_flag,
                        wknd_hard=False,
                        night_hard_2to4=False,
                        inline_relax=False,
                    ),
                    _build_program(
                        enforce_lecture_day_patterns=lp_flag,
                        enforce_lecture_pair_same_start=sp_flag,
                        enforce_single_lect_lab_pairing=ms_flag,
                        enforce_lab_pair_by_count=lbc_flag,
                        enforce_lab_day_pairing=lb_flag,
                        enforce_split_lecture_distinct_days=dd_flag,
                        enforce_no_fri_sat_hard=False,
                        enforce_no_night_2to4_hard=False,
                        inline_relax_hard_bans=False,
                        enforce_3plus_same_start=asp_enforce_3plus_same_start and sp_flag,
                    ),
                )
            )

    import json as _json
    import re as _re
    import subprocess as _subprocess
    import sys as _sys

    if _abort_if_cancelled():
        return solver_run

    if _seconds_left() <= 0:
        return _fail_timeout("before invoking clingo")

    model_atoms: list[tuple[int, str, int, int]] = []
    clingo_stats_summary: str = ""
    clingo_result: str = ""
    attempt_used: str = attempt_specs[0][0] if attempt_specs else "(unknown)"
    timeout_marker = "__ASP_RUNNER_TIMEOUT__"
    asp_feasible_fallback_on_timeout = (os.getenv("ASP_FEASIBLE_FALLBACK_ON_TIMEOUT", "1") or "1").strip().lower() not in {
        "0",
        "false",
        "no",
    }
    try:
        asp_timeout_reserve_seconds = int((os.getenv("ASP_TIMEOUT_RESERVE_SECONDS", "45") or "45").strip())
    except Exception:
        asp_timeout_reserve_seconds = 45
    asp_timeout_reserve_seconds = max(0, min(int(time_limit_seconds), int(asp_timeout_reserve_seconds)))
    asp_use_ignore_after_unknown = (os.getenv("ASP_USE_IGNORE_AFTER_UNKNOWN", "1") or "1").strip().lower() not in {
        "0",
        "false",
        "no",
    }
    asp_prioritize_feasibility = (os.getenv("ASP_PRIORITIZE_FEASIBILITY", "1") or "1").strip().lower() not in {
        "0",
        "false",
        "no",
    }
    asp_prioritize_feasibility = _resolve_asp_prioritize_feasibility(
        asp_prioritize_feasibility,
        asp_mode,
    )
    asp_warm_start_feasible_default = (os.getenv("ASP_WARM_START_FEASIBLE", "1") or "1").strip().lower() not in {
        "0",
        "false",
        "no",
    }
    asp_warm_start_feasible = _resolve_asp_warm_start_feasible(
        asp_warm_start_feasible_default,
        asp_mode,
    )
    try:
        asp_ignore_min_seconds_per_attempt = int(
            (os.getenv("ASP_IGNORE_MIN_SECONDS_PER_ATTEMPT", "90") or "90").strip()
        )
    except Exception:
        asp_ignore_min_seconds_per_attempt = 90
    asp_ignore_min_seconds_per_attempt = max(1, int(asp_ignore_min_seconds_per_attempt))

    class _AspUserCancelled(Exception):
        pass

    def _run_clingo(
        program_str: str,
        *,
        opt_mode: str = "opt",
        reserve_seconds: int = 0,
    ) -> _subprocess.CompletedProcess:
        remaining = _seconds_left() - float(max(0, int(reserve_seconds)))
        if remaining <= 0:
            raise _subprocess.TimeoutExpired(cmd="clingo", timeout=float(time_limit_seconds))

        # Give clingo the remaining wall-clock budget (rounded down) and keep a small grace
        # in the subprocess timeout for JSON flushing.
        clingo_limit = max(1, int(remaining))

        rand_args: list[str] = []
        # Seed
        try:
            seed_val: int | None = None
            if asp_random_seed is not None:
                seed_val = int(asp_random_seed)
            else:
                raw_seed = (os.getenv("ASP_RANDOM_SEED", "") or "").strip().lower()
                if raw_seed in {"", "0", "false", "none"}:
                    seed_val = None
                elif raw_seed in {"time", "auto"}:
                    seed_val = int(_time.time_ns() % 2147483647)
                else:
                    seed_val = int(raw_seed)
            if seed_val is not None:
                rand_args.append(f"--seed={int(seed_val)}")
        except Exception:
            rand_args = []

        # Rand freq
        try:
            freq_val: float | None = None
            if asp_rand_freq is not None:
                freq_val = float(asp_rand_freq)
            else:
                raw_freq = (os.getenv("ASP_RAND_FREQ", "") or "").strip()
                if raw_freq:
                    freq_val = float(raw_freq)
            if freq_val is not None and float(freq_val) > 0:
                if float(freq_val) > 1:
                    freq_val = 1.0
                rand_args.append(f"--rand-freq={float(freq_val)}")
        except Exception:
            pass

        base_args = [
            "--warn=none",
            "--outf=2",
            f"--opt-mode={str(opt_mode)}",
            "--stats=2",
            f"--time-limit={clingo_limit}",
            *rand_args,
            "-",
        ]
        if str(opt_mode) == "ignore":
            base_args.insert(-1, "--models=1")
        cmd = ([clingo_exe] + base_args) if clingo_exe else ([_sys.executable, "-m", "clingo"] + base_args)

        # Run clingo in a cancellable way.
        # We cannot rely on subprocess.run() here because it blocks until completion
        # and prevents us from reacting to user cancellation.
        import tempfile as _tempfile

        poll_s = 0.5
        try:
            raw_poll = (os.getenv("ASP_CANCEL_POLL_INTERVAL_SECONDS", "") or "").strip()
            if raw_poll:
                poll_s = max(0.1, float(raw_poll))
        except Exception:
            poll_s = 0.5

        def _terminate_process(proc: _subprocess.Popen) -> None:
            try:
                proc.terminate()
            except Exception:
                pass
            try:
                proc.wait(timeout=3.0)
                return
            except Exception:
                pass
            try:
                proc.kill()
            except Exception:
                pass
            try:
                proc.wait(timeout=3.0)
            except Exception:
                pass

        with _tempfile.TemporaryDirectory(prefix="asp_clingo_") as tmpdir:
            out_path = os.path.join(tmpdir, "stdout.json")
            err_path = os.path.join(tmpdir, "stderr.txt")
            runner_timeout = False

            with open(out_path, "w", encoding="utf-8") as out_f, open(
                err_path, "w", encoding="utf-8"
            ) as err_f:
                proc = _subprocess.Popen(
                    cmd,
                    stdin=_subprocess.PIPE,
                    stdout=out_f,
                    stderr=err_f,
                    text=True,
                )
                try:
                    if proc.stdin is not None:
                        proc.stdin.write(program_str)
                        proc.stdin.close()

                    while True:
                        # User cancellation takes precedence.
                        if _abort_if_cancelled():
                            _terminate_process(proc)
                            raise _AspUserCancelled()

                        remaining_now = _seconds_left()
                        if remaining_now <= 0:
                            _terminate_process(proc)
                            runner_timeout = True
                            break

                        try:
                            proc.wait(timeout=min(float(poll_s), float(max(0.1, remaining_now))))
                            break
                        except _subprocess.TimeoutExpired:
                            continue
                finally:
                    # Ensure the process isn't left running if we error mid-loop.
                    if proc.poll() is None:
                        _terminate_process(proc)

            try:
                stdout_text = ""
                stderr_text = ""
                try:
                    with open(out_path, "r", encoding="utf-8", errors="replace") as f:
                        stdout_text = f.read()
                except Exception:
                    stdout_text = ""
                try:
                    with open(err_path, "r", encoding="utf-8", errors="replace") as f:
                        stderr_text = f.read()
                except Exception:
                    stderr_text = ""

                if runner_timeout:
                    stderr_text = (stderr_text + "\n" if stderr_text else "") + timeout_marker

                returncode = proc.returncode
                # Treat signal-interrupted clingo (exit code 11 / -11) as a timeout.
                # clingo sends SIGINT to itself when reaching a time limit, producing
                # exit code 11 and "INTERRUPTED by signal" on stderr.
                signal_interrupted = "INTERRUPTED BY SIGNAL" in (stderr_text or "").upper()
                if (runner_timeout or signal_interrupted) and returncode in (None, 0, 11, -11):
                    returncode = 124

                return _subprocess.CompletedProcess(
                    args=cmd,
                    returncode=returncode,
                    stdout=stdout_text,
                    stderr=stderr_text,
                )
            except Exception:
                return _subprocess.CompletedProcess(args=cmd, returncode=proc.returncode, stdout="", stderr="")

    def _extract_attempt_probe(
        completed_proc: _subprocess.CompletedProcess,
    ) -> tuple[bool, str, str, str, dict[str, object], bool]:
        raw_stderr = completed_proc.stderr or ""
        run_timed_out = timeout_marker in raw_stderr
        if (not run_timed_out) and completed_proc.returncode in (124, 11, -11):
            run_timed_out = "INTERRUPTED" in raw_stderr.upper()
        clean_stderr = raw_stderr.replace(timeout_marker, "")
        out_text = (completed_proc.stdout or "").strip()
        result_text = ""
        data_probe: dict[str, object] = {}
        has_witness = False
        try:
            data_probe = _json.loads(completed_proc.stdout or "{}")
            if isinstance(data_probe, dict):
                result_text = str(data_probe.get("Result") or "").strip()
                has_witness = bool(_extract_witnesses(data_probe)) or bool(
                    _extract_assign_atoms_from_text(completed_proc.stdout or "")
                )
        except Exception:
            data_probe = {}
            result_text = ""
            has_witness = bool(_extract_assign_atoms_from_text(completed_proc.stdout or ""))

        return (
            bool(run_timed_out),
            clean_stderr.strip(),
            out_text,
            result_text,
            data_probe,
            bool(has_witness),
        )

    completed = None
    last_stdout = ""
    last_stderr = ""
    last_returncode = None
    last_clingo_result = ""
    attempt_results: list[str] = []
    last_attempt_program: str = attempt_specs[0][1] if attempt_specs else ""
    completed_has_witness = False
    cached_feasible_result: _subprocess.CompletedProcess | None = None
    cached_feasible_attempt_used = ""
    cached_feasible_program = ""
    fallback_budget_target = int(asp_timeout_reserve_seconds)
    if (asp_feasible_fallback_on_timeout or asp_use_ignore_after_unknown) and attempt_specs:
        fallback_budget_target = max(
            int(fallback_budget_target),
            int(asp_ignore_min_seconds_per_attempt) * min(2, len(attempt_specs)),
        )
    reserve_for_fallback = 0
    if asp_feasible_fallback_on_timeout or asp_use_ignore_after_unknown:
        reserve_for_fallback = min(
            max(0, int(time_limit_seconds) - 1),
            max(1, int(float(time_limit_seconds) * 0.5)),
            int(fallback_budget_target),
        )

    def _fallback_slice_seconds(start_index: int, *, cap_to_min_seconds: bool = True) -> int:
        remaining_attempts = max(1, len(attempt_specs) - int(start_index))
        remaining_now = max(1, int(_seconds_left()))
        fair_share = max(1, remaining_now // remaining_attempts)
        if cap_to_min_seconds:
            # Keep the first feasible-fallback attempts bounded so one strict retry
            # does not consume the whole reserve before relaxed variants are tried.
            fair_share = min(int(asp_ignore_min_seconds_per_attempt), int(fair_share))
        return max(1, int(fair_share))

    def _extract_witnesses(data_obj: object) -> list[dict[str, object]]:
        witnesses_out: list[dict[str, object]] = []
        if not isinstance(data_obj, dict):
            return witnesses_out
        calls = data_obj.get("Call")
        if not isinstance(calls, list):
            return witnesses_out
        for call in calls:
            if not isinstance(call, dict):
                continue
            witnesses = call.get("Witnesses") or []
            if not isinstance(witnesses, list):
                continue
            for witness in witnesses:
                if isinstance(witness, dict):
                    witnesses_out.append(witness)
        return witnesses_out

    def _extract_assign_atoms_from_text(text: str) -> list[str]:
        if not text:
            return []
        return _re.findall(r"assign\(\d+,[A-Za-z0-9_]+,\d+,\d+\)", str(text))

    def _completed_process_has_witness(proc: _subprocess.CompletedProcess | None) -> bool:
        if proc is None:
            return False
        try:
            data_probe = _json.loads(proc.stdout or "{}")
            return bool(_extract_witnesses(data_probe)) or bool(_extract_assign_atoms_from_text(proc.stdout or ""))
        except Exception:
            return bool(_extract_assign_atoms_from_text(proc.stdout or ""))

    def _prefer_cached_feasible_result(*, force: bool = False) -> bool:
        nonlocal completed
        nonlocal attempt_used
        nonlocal last_attempt_program
        nonlocal completed_has_witness

        if cached_feasible_result is None:
            return False
        if (not force) and _completed_process_has_witness(completed):
            return False
        completed = cached_feasible_result
        attempt_used = cached_feasible_attempt_used or attempt_used
        last_attempt_program = cached_feasible_program or last_attempt_program
        completed_has_witness = True
        return True

    def _run_feasible_fallback_chain(
        start_index: int,
        *,
        reason: str,
        cap_to_min_seconds: bool = True,
    ) -> bool:
        nonlocal completed
        nonlocal last_stdout
        nonlocal last_stderr
        nonlocal last_returncode
        nonlocal last_clingo_result
        nonlocal attempt_used
        nonlocal last_attempt_program
        nonlocal completed_has_witness
        nonlocal cached_feasible_result
        nonlocal cached_feasible_attempt_used
        nonlocal cached_feasible_program

        for fb_index in range(max(0, int(start_index)), len(attempt_specs)):
            if _seconds_left() <= 1.0:
                break

            fb_label, fb_prog = attempt_specs[fb_index]
            attempt_used = f"{fb_label}+feasible_fallback"
            last_attempt_program = fb_prog

            slice_seconds = _fallback_slice_seconds(
                fb_index,
                cap_to_min_seconds=cap_to_min_seconds,
            )
            reserve_seconds = max(0, int(_seconds_left()) - int(slice_seconds))

            completed = _run_clingo(
                fb_prog,
                opt_mode="ignore",
                reserve_seconds=reserve_seconds,
            )
            last_returncode = completed.returncode
            run_timed_out_fb, parsed_stderr_fb, parsed_stdout_fb, last_clingo_result, data_probe_fb, has_witness_fb = (
                _extract_attempt_probe(completed)
            )
            last_stdout = parsed_stdout_fb
            last_stderr = parsed_stderr_fb
            completed_has_witness = bool(has_witness_fb)

            fb_status = last_clingo_result or "unknown"
            if run_timed_out_fb:
                fb_status = f"{fb_status}(timeout)"
            attempt_results.append(f"feasible_fallback[{reason}]:{fb_label}:{fb_status}")

            if has_witness_fb or (last_clingo_result or "").upper() in {"SATISFIABLE", "OPTIMUM FOUND"}:
                cached_feasible_result = _subprocess.CompletedProcess(
                    args=completed.args,
                    returncode=completed.returncode,
                    stdout=completed.stdout,
                    stderr=completed.stderr,
                )
                cached_feasible_attempt_used = attempt_used
                cached_feasible_program = last_attempt_program
                return True

            if (last_clingo_result or "").upper() == "UNSATISFIABLE":
                continue

            if run_timed_out_fb and _seconds_left() <= 1.0:
                break

        return False

    try:
        initial_feasible_found = False
        if asp_warm_start_feasible and attempt_specs and _seconds_left() > 1.0:
            initial_feasible_found = _run_feasible_fallback_chain(
                0,
                reason="initial",
                cap_to_min_seconds=not asp_prioritize_feasibility,
            )

        if not (asp_prioritize_feasibility and initial_feasible_found):
            for attempt_index, (label, prog) in enumerate(attempt_specs):
                if cached_feasible_result is not None and _seconds_left() <= 1.0:
                    break
                attempt_used = label
                last_attempt_program = prog
                opt_reserve_seconds = 0 if cached_feasible_result is not None else reserve_for_fallback
                completed = _run_clingo(
                    prog,
                    opt_mode="opt",
                    reserve_seconds=opt_reserve_seconds,
                )
                last_returncode = completed.returncode
                run_timed_out, parsed_stderr, parsed_stdout, last_clingo_result, data_probe, has_witness = _extract_attempt_probe(completed)
                last_stdout = parsed_stdout
                last_stderr = parsed_stderr
                completed_has_witness = bool(has_witness)

                attempt_status = last_clingo_result or "unknown"
                if run_timed_out:
                    attempt_status = f"{attempt_status}(timeout)"
                attempt_results.append(f"{label}:{attempt_status}")

                # If a model exists, keep this result and proceed with parsing below.
                if has_witness:
                    cached_feasible_result = _subprocess.CompletedProcess(
                        args=completed.args,
                        returncode=completed.returncode,
                        stdout=completed.stdout,
                        stderr=completed.stderr,
                    )
                    cached_feasible_attempt_used = attempt_used
                    cached_feasible_program = last_attempt_program
                    break

                # Timeout without any witness is still a hard failure.
                if run_timed_out:
                    # Fallback: spend remaining budget on a feasible-first run (ignoring optimization)
                    # so large instances can still return a valid schedule before the outer timeout.
                    # Try the current attempt first, then proceed through the relaxed variants.
                    if asp_feasible_fallback_on_timeout and _seconds_left() > 1.0:
                        if _run_feasible_fallback_chain(attempt_index, reason="timeout"):
                            break
                        # No witness was found in any feasible-first fallback attempt.
                        # Keep the last result for normal UNSAT/UNKNOWN reporting below.
                        if _prefer_cached_feasible_result():
                            break
                        break
                    if cached_feasible_result is not None:
                        _prefer_cached_feasible_result()
                        break

                    raise _subprocess.TimeoutExpired(cmd="clingo", timeout=float(time_limit_seconds))

                if (not has_witness) and asp_use_ignore_after_unknown and (last_clingo_result or "").upper() not in {"", "UNSATISFIABLE"}:
                    if _seconds_left() > 1.0:
                        if _run_feasible_fallback_chain(attempt_index, reason="unknown"):
                            break
                        # Preserve the final fallback result for downstream parsing/error reporting.
                        break

                # If UNSAT, try next relaxation (if any). Otherwise stop here.
                if (last_clingo_result or "").upper() != "UNSATISFIABLE":
                    break
    except _AspUserCancelled:
        # User cancelled the run; do not overwrite their status/message.
        try:
            db.rollback()
        except Exception:
            pass
        try:
            db.refresh(solver_run)
        except Exception:
            pass
        return solver_run
    except _subprocess.TimeoutExpired:
        solver_run.status = "failed"
        attempt_note = f"\nASP attempts: {' | '.join(attempt_results)}" if attempt_results else ""
        solver_run.error_message = (
            f"ASP solver exceeded time limit of {int(time_limit_seconds)} seconds (killed by runner).\n"
            f"Input stats: {diag_stats}"
            f"{attempt_note}"
        )
        db.commit()
        db.refresh(solver_run)
        return solver_run
    except Exception as e:
        solver_run.status = "failed"
        solver_run.error_message = f"ASP solver execution failed: {e}\nInput stats: {diag_stats}"
        db.commit()
        db.refresh(solver_run)
        return solver_run

    if (not completed_has_witness) and cached_feasible_result is not None:
        _prefer_cached_feasible_result()

    assert completed is not None

    stdout_preview = (completed.stdout or "").strip()
    stderr_preview = ((completed.stderr or "").replace(timeout_marker, "")).strip()
    if len(stdout_preview) > 800:
        stdout_preview = stdout_preview[:800] + "..."
    if len(stderr_preview) > 800:
        stderr_preview = stderr_preview[:800] + "..."

    data_to_parse = None
    nonzero_note = ""

    if completed.returncode not in (0, 10, 20, 30, None):
        # Best-effort: clingo sometimes emits JSON even with a non-zero code (notably when
        # interrupted by its own time-limit). If at least one model is present, we can still
        # parse and validate it.
        try:
            data_nonzero = _json.loads(completed.stdout or "{}")

            def _has_witness(d: object) -> bool:
                return bool(_extract_witnesses(d))

            def _fmt_num(v: object) -> str:
                try:
                    if isinstance(v, (int, float)):
                        return f"{float(v):.3f}".rstrip("0").rstrip(".")
                except Exception:
                    pass
                return str(v)

            def _find_problem_stats(stats: object) -> dict:
                if not isinstance(stats, dict):
                    return {}

                direct = stats.get("Problem")
                if isinstance(direct, dict):
                    return direct

                for v in stats.values():
                    if isinstance(v, dict) and any(
                        k in v for k in ("Atoms", "Rules", "Bodies", "Variables", "Constraints")
                    ):
                        return v

                return {}

            if isinstance(data_nonzero, dict):
                clingo_result = str(data_nonzero.get("Result") or "").strip()
                time_obj = data_nonzero.get("Time") if isinstance(data_nonzero.get("Time"), dict) else {}
                total = time_obj.get("Total")
                solve = time_obj.get("Solve")
                models_obj = data_nonzero.get("Models")
                if isinstance(models_obj, dict):
                    models_num = models_obj.get("Number")

                prob = _find_problem_stats(data_nonzero.get("Stats"))
                rules = prob.get("Rules") if isinstance(prob, dict) else None
                atoms = prob.get("Atoms") if isinstance(prob, dict) else None
                bodies = prob.get("Bodies") if isinstance(prob, dict) else None

                parts: list[str] = []
                if clingo_result:
                    parts.append(f"Result={clingo_result}")
                if total is not None:
                    parts.append(f"Time.Total={_fmt_num(total)}")
                if solve is not None:
                    parts.append(f"Time.Solve={_fmt_num(solve)}")
                if cpu is not None:
                    parts.append(f"Time.CPU={_fmt_num(cpu)}")
                if models_num is not None:
                    parts.append(f"Models={_fmt_num(models_num)}")
                if any(v is not None for v in (rules, atoms, bodies)):
                    parts.append(
                        "Problem:" + ",".join(
                            [
                                f"Rules={_fmt_num(rules)}" if rules is not None else "",
                                f"Atoms={_fmt_num(atoms)}" if atoms is not None else "",
                                f"Bodies={_fmt_num(bodies)}" if bodies is not None else "",
                            ]
                        ).strip(",")
                    )

                if parts:
                    clingo_stats_summary = "clingo stats: " + "; ".join(parts)

            if _has_witness(data_nonzero):
                data_to_parse = data_nonzero
                if stderr_preview and "INTERRUPTED" in stderr_preview.upper():
                    nonzero_note = "clingo was interrupted (likely time-limit); using best model found"
        except Exception:
            pass

        if data_to_parse is None:
            # clingo may be signal-interrupted (code 11) with no model found.
            # Report as a clear timeout failure rather than the cryptic "exited with code 11".
            _stderr_upper = (stderr_preview or "").upper()
            if "INTERRUPTED" in _stderr_upper or completed.returncode in (11, -11):
                if _prefer_cached_feasible_result(force=True):
                    stdout_preview = (completed.stdout or "").strip()
                    stderr_preview = ((completed.stderr or "").replace(timeout_marker, "")).strip()
                    data_to_parse = None
                else:
                    attempt_note = f"\nASP attempts: {' | '.join(attempt_results)}" if attempt_results else ""
                    solver_run.status = "failed"
                    solver_run.error_message = (
                        "ASP solver (clingo) was interrupted (likely time-limit) with no model found. "
                        "Try increasing the time limit."
                        + (f"\n{clingo_stats_summary}" if clingo_stats_summary else "")
                        + attempt_note
                    )
                    db.commit()
                    db.refresh(solver_run)
                    return solver_run

            if data_to_parse is None and _completed_process_has_witness(completed):
                try:
                    data_to_parse = _json.loads(completed.stdout or "{}")
                except Exception:
                    data_to_parse = None

            if data_to_parse is None and ("INTERRUPTED" in _stderr_upper or completed.returncode in (11, -11)):
                attempt_note = f"\nASP attempts: {' | '.join(attempt_results)}" if attempt_results else ""
                solver_run.status = "failed"
                solver_run.error_message = (
                    "ASP solver (clingo) was interrupted (likely time-limit) with no model found. "
                    "Try increasing the time limit."
                    + (f"\n{clingo_stats_summary}" if clingo_stats_summary else "")
                    + attempt_note
                )
                db.commit()
                db.refresh(solver_run)
                return solver_run
            solver_run.status = "failed"
            solver_run.error_message = (
                f"ASP solver (clingo) exited with code {int(completed.returncode)}."
                + (f"\nclingo stderr: {stderr_preview}" if stderr_preview else "")
                + (f"\nclingo stdout: {stdout_preview}" if (stdout_preview and not stderr_preview) else "")
                + (f"\n{clingo_stats_summary}" if clingo_stats_summary else "")
            )
            db.commit()
            db.refresh(solver_run)
            return solver_run

    if not stdout_preview:
        solver_run.status = "failed"
        solver_run.error_message = (
            "ASP solver (clingo) produced no stdout output."
            + (f"\nclingo returncode: {int(completed.returncode)}" if completed.returncode is not None else "")
            + (f"\nclingo stderr: {stderr_preview}" if stderr_preview else "")
        )
        db.commit()
        db.refresh(solver_run)
        return solver_run

    try:
        data = data_to_parse if data_to_parse is not None else _json.loads(completed.stdout or "{}")

        def _fmt_num(v: object) -> str:
            try:
                if isinstance(v, (int, float)):
                    return f"{float(v):.3f}".rstrip("0").rstrip(".")
            except Exception:
                pass
            return str(v)

        def _find_problem_stats(stats: object) -> dict:
            if not isinstance(stats, dict):
                return {}
            direct = stats.get("Problem")
            if isinstance(direct, dict):
                return direct
            for v in stats.values():
                if isinstance(v, dict) and any(k in v for k in ("Atoms", "Rules", "Bodies", "Variables", "Constraints")):
                    return v
            return {}

        if isinstance(data, dict):
            clingo_result = str(data.get("Result") or "").strip()
            time_obj = data.get("Time") if isinstance(data.get("Time"), dict) else {}
            total = time_obj.get("Total")
            solve = time_obj.get("Solve")
            cpu = time_obj.get("CPU")
            models_num = None
            models_obj = data.get("Models")
            if isinstance(models_obj, dict):
                models_num = models_obj.get("Number")

            prob = _find_problem_stats(data.get("Stats"))
            rules = prob.get("Rules") if isinstance(prob, dict) else None
            atoms = prob.get("Atoms") if isinstance(prob, dict) else None
            bodies = prob.get("Bodies") if isinstance(prob, dict) else None

            parts: list[str] = []
            if clingo_result:
                parts.append(f"Result={clingo_result}")
            if total is not None:
                parts.append(f"Time.Total={_fmt_num(total)}")
            if solve is not None:
                parts.append(f"Time.Solve={_fmt_num(solve)}")
            if cpu is not None:
                parts.append(f"Time.CPU={_fmt_num(cpu)}")
            if models_num is not None:
                parts.append(f"Models={_fmt_num(models_num)}")
            if any(v is not None for v in (rules, atoms, bodies)):
                parts.append(
                    "Problem:" + ",".join(
                        [
                            f"Rules={_fmt_num(rules)}" if rules is not None else "",
                            f"Atoms={_fmt_num(atoms)}" if atoms is not None else "",
                            f"Bodies={_fmt_num(bodies)}" if bodies is not None else "",
                        ]
                    ).strip(",")
                )

            if parts:
                clingo_stats_summary = "clingo stats: " + "; ".join(parts)

        witnesses = _extract_witnesses(data)
        if witnesses and isinstance(witnesses[-1], dict):
            atoms = witnesses[-1].get("Value") or []
            # Parse all `assign/4` atoms, including split lecture meetings like `lecture_1`.
            pat = _re.compile(r"^assign\((\d+),([A-Za-z0-9_]+),(\d+),(\d+)\)$")
            for a in atoms:
                m = pat.match(str(a))
                if not m:
                    continue
                mtype = str(m.group(2))
                if _base_mtype(mtype) not in ("lecture", "lab"):
                    continue
                model_atoms.append((int(m.group(1)), mtype, int(m.group(3)), int(m.group(4))))

        if not model_atoms:
            pat = _re.compile(r"assign\((\d+),([A-Za-z0-9_]+),(\d+),(\d+)\)")
            for m in pat.finditer(completed.stdout or ""):
                mtype = str(m.group(2))
                if _base_mtype(mtype) not in ("lecture", "lab"):
                    continue
                model_atoms.append((int(m.group(1)), mtype, int(m.group(3)), int(m.group(4))))
    except Exception as e:
        stderr_preview = (completed.stderr or "").strip()
        if len(stderr_preview) > 500:
            stderr_preview = stderr_preview[:500] + "..."
        solver_run.status = "failed"
        solver_run.error_message = f"ASP solver produced unparseable output: {e}" + (f"\nclingo stderr: {stderr_preview}" if stderr_preview else "")
        db.commit()
        db.refresh(solver_run)
        return solver_run

    if not model_atoms:
        solver_run.status = "failed"

        # Optional: dump the ASP program for offline diagnosis.
        if (clingo_result or "").upper() == "UNSATISFIABLE" and asp_dump_program_on_unsat:
            try:
                dump_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "temp"))
                os.makedirs(dump_dir, exist_ok=True)
                sid = int(getattr(solver_run, "solver_run_id", 0) or 0)
                ts = int(_time.time())
                dump_path = os.path.join(dump_dir, f"asp_unsat_run_{sid}_{ts}.lp")
                meta_path = os.path.join(dump_dir, f"asp_unsat_run_{sid}_{ts}.txt")
                # Dump the last attempted program (closest to feasible).
                with open(dump_path, "w", encoding="utf-8") as f:
                    f.write(last_attempt_program or "")
                with open(meta_path, "w", encoding="utf-8") as f:
                    f.write(f"run_id={sid}\n")
                    f.write(f"diag_stats={diag_stats}\n")
                    f.write(f"attempts={' | '.join(attempt_results)}\n")
                    f.write(f"attempt_used={attempt_used}\n")
            except Exception:
                pass

        offering_by_id: dict[int, models.CourseOffering] = {o.offering_id: o for o in offerings}
        meeting_candidates: dict[tuple[int, str], int] = {}

        for (off_id, mtype) in meeting_keys:
            off = offering_by_id.get(off_id)
            if not off or not off.course:
                continue

            students = int(getattr(off, "expected_student_count", 0) or 0)
            prof_id = _prof_overrides.get(int(off.offering_id), off.professor_id)
            base_m = _base_mtype(mtype)

            ts_rows = course_ts_map.get((off.course_id, base_m), [])
            if not ts_rows:
                allowed_ts_ids = {t.timeslot_id for t in timeslots}
            else:
                required_ids = {int(r.timeslot_id) for r in ts_rows if bool(r.is_required)}
                allowed_ids = {int(r.timeslot_id) for r in ts_rows}
                allowed_ts_ids = required_ids if required_ids else allowed_ids

                if required_ids and base_m == "lecture":
                    req_h = float(meeting_required_hours.get((int(off_id), str(mtype)), float(base_slot_hours)))
                    any_match = False
                    for _ts_id in required_ids:
                        try:
                            if abs(float(ts_duration_by_id.get(int(_ts_id), float(base_slot_hours))) - float(req_h)) <= 0.01:
                                any_match = True
                                break
                        except Exception:
                            continue
                    if not any_match:
                        allowed_ts_ids = {t.timeslot_id for t in timeslots}

            fixed_allowed = fixed_map.get(prof_id) if prof_id is not None else None
            if fixed_allowed:
                allowed_ts_ids = allowed_ts_ids.intersection(fixed_allowed)

            locked_ts = None
            if base_m == "lecture":
                locked_ts = getattr(off, "locked_lecture_timeslot_id", None)
            elif base_m == "lab":
                locked_ts = getattr(off, "locked_lab_timeslot_id", None)
            if locked_ts:
                allowed_ts_ids = allowed_ts_ids.intersection({int(locked_ts)})

            locked_room = None
            if base_m == "lecture":
                locked_room = getattr(off, "locked_lecture_room_id", None)
            elif base_m == "lab":
                locked_room = getattr(off, "locked_lab_room_id", None)

            candidate_rooms = []
            allow_nonlab_for_off = _allow_nonlab_for_course(off)
            for r in rooms:
                if locked_room and r.room_id != int(locked_room):
                    continue
                if base_m == "lab" and not bool(r.is_lab) and not locked_room and not allow_nonlab_for_off:
                    continue
                if students and int(r.capacity or 0) < students:
                    continue
                candidate_rooms.append(r)

            feasible_ts_ids = []
            for ts_id in allowed_ts_ids:
                if prof_id is not None and (prof_id, int(ts_id)) in forbidden_set:
                    continue
                feasible_ts_ids.append(int(ts_id))

            meeting_candidates[(off_id, mtype)] = len(candidate_rooms) * len(feasible_ts_ids)

        constrained = sorted(meeting_candidates.items(), key=lambda kv: kv[1])[:10]
        details = ""
        if constrained:
            lines = ["Most constrained meetings (fewest options):"]
            for (off_id, mtype), n in constrained:
                off = offering_by_id.get(off_id)
                lines.append(f"- {_fmt_meeting_name(off, mtype)}: {int(n)} option(s)")
            details = "\n" + "\n".join(lines)

        def _day_chains(day_ts: list[models.Timeslot]) -> list[int]:
            if not day_ts:
                return []
            
            # Build an adjacency graph based on time continuity (end==start)
            # Use string representation of times to avoid object identity issues
            start_map: dict[str, list[models.Timeslot]] = {}
            ts_by_id = {t.timeslot_id: t for t in day_ts}
            for t in day_ts:
                start_map.setdefault(str(t.start_time), []).append(t)

            adj: dict[int, list[int]] = {t.timeslot_id: [] for t in day_ts}
            for t1 in day_ts:
                successors = start_map.get(str(t1.end_time), [])
                for t2 in successors:
                    adj[t1.timeslot_id].append(t2.timeslot_id)

            # Decompose into chains greedily
            visited: set[int] = set()
            chains: list[int] = []
            
            # Sort to start processes from earliest slots
            ordered_ids = sorted(ts_by_id.keys(), key=lambda tid: (ts_by_id[tid].start_time, ts_by_id[tid].end_time))

            for root in ordered_ids:
                if root in visited:
                    continue
                
                # Check if this node has unvisited incoming edges? (Ideally we start at roots of graph)
                # But greedy interaction is fine for a heuristic.
                
                curr = root
                length = 0
                while curr is not None:
                    if curr in visited:
                        break
                    visited.add(curr)
                    length += 1
                    
                    next_node = None
                    # Prioritize neighbors that continue this specific duration if possible? 
                    # For now just take first unvisited.
                    possible_nexts = adj[curr]
                    # Sort nexts by start time (should be same) then end time
                    # possible_nexts.sort(...)
                    
                    for n in possible_nexts:
                        if n not in visited:
                            next_node = n
                            break
                    curr = next_node
                
                if length > 0:
                    chains.append(length)

            return chains

        def _max_no_three_consecutive(n: int) -> int:
            return int(n - (n // 3)) if n > 0 else 0

        def _max_no_two_consecutive(n: int) -> int:
            return int((n + 1) // 2) if n > 0 else 0

        by_day: dict[str, list[models.Timeslot]] = {}
        for ts in timeslots:
            by_day.setdefault(str(ts.day_of_week), []).append(ts)

        hc7_capacity_week = 0
        hc9_lab_capacity_week = 0
        chains_debug: list[str] = []
        for day, day_ts in sorted(by_day.items(), key=lambda kv: kv[0]):
            chains = _day_chains(day_ts)
            if not chains:
                continue
            hc7_day = sum(_max_no_three_consecutive(n) for n in chains)
            hc9_day = sum(_max_no_two_consecutive(n) for n in chains)
            hc7_capacity_week += hc7_day
            hc9_lab_capacity_week += hc9_day
            chains_debug.append(f"- {day}: timeslots={len(day_ts)}, chains={chains}, HC7max={hc7_day}, HC9labmax={hc9_day}")

        prof_meeting_counts: dict[int, int] = {}
        prof_lab_counts: dict[int, int] = {}
        prof_lecture_counts: dict[int, int] = {}
        section_meeting_counts: dict[str, int] = {}
        section_lab_counts: dict[str, int] = {}
        section_lecture_counts: dict[str, int] = {}
        for off_id, mtype in meeting_keys:
            off = offering_by_id.get(off_id)
            if not off:
                continue
            prof_id = getattr(off, "professor_id", None)
            section_id = (str(getattr(off, "section_id", "")) or "").strip()
            base_m = _base_mtype(str(mtype))
            if prof_id is not None:
                pid = int(prof_id)
                prof_meeting_counts[pid] = prof_meeting_counts.get(pid, 0) + 1
                if base_m == "lab":
                    prof_lab_counts[pid] = prof_lab_counts.get(pid, 0) + 1
                elif base_m == "lecture":
                    prof_lecture_counts[pid] = prof_lecture_counts.get(pid, 0) + 1
            if section_id:
                section_meeting_counts[section_id] = section_meeting_counts.get(section_id, 0) + 1
                if base_m == "lab":
                    section_lab_counts[section_id] = section_lab_counts.get(section_id, 0) + 1
                elif base_m == "lecture":
                    section_lecture_counts[section_id] = section_lecture_counts.get(section_id, 0) + 1

        prof_required_slots_if_lab_double: dict[int, int] = {
            pid: int(prof_lecture_counts.get(pid, 0) + 2 * prof_lab_counts.get(pid, 0)) for pid in prof_meeting_counts.keys()
        }
        section_required_slots_if_lab_double: dict[str, int] = {
            sid: int(section_lecture_counts.get(sid, 0) + 2 * section_lab_counts.get(sid, 0)) for sid in section_meeting_counts.keys()
        }

        def _top_over_capacity(items: list[tuple[str, int, int]], header: str, limit: int = 10) -> list[str]:
            over = [it for it in items if it[1] > it[2]]
            if not over:
                return []
            over.sort(key=lambda x: (x[1] - x[2]), reverse=True)
            out = [header]
            for label, cnt, cap in over[:limit]:
                out.append(f"- {label}: meetings={cnt} > capacity={cap}")
            return out

        capacity_lines = [
            "Consecutive-constraint capacity diagnostics (necessary conditions):",
            f"- HC7/HC8 theoretical weekly capacity (no 3 consecutive)={hc7_capacity_week}",
            f"- HC9 theoretical weekly lab capacity (no consecutive labs)={hc9_lab_capacity_week}",
        ]
        if chains_debug:
            capacity_lines.append("Timeslot chains by day:")
            capacity_lines += chains_debug

        capacity_lines += _top_over_capacity(
            [(f"professor_id={pid}", cnt, hc7_capacity_week) for pid, cnt in prof_meeting_counts.items()],
            "Necessary infeasibility: professor meetings exceed HC7/HC8 capacity",
        )
        capacity_lines += _top_over_capacity(
            [(f"section_id={sid}", cnt, hc7_capacity_week) for sid, cnt in section_meeting_counts.items()],
            "Necessary infeasibility: section meetings exceed HC7/HC8 capacity",
        )
        capacity_lines += _top_over_capacity(
            [(f"professor_id={pid}", cnt, hc7_capacity_week) for pid, cnt in prof_required_slots_if_lab_double.items()],
            "Necessary infeasibility (if labs are double-slot): professor minimum required occupied slots (lecture=1, lab=2) exceed HC7/HC8 capacity",
        )
        capacity_lines += _top_over_capacity(
            [(f"section_id={sid}", cnt, hc7_capacity_week) for sid, cnt in section_required_slots_if_lab_double.items()],
            "Necessary infeasibility (if labs are double-slot): section minimum required occupied slots (lecture=1, lab=2) exceed HC7/HC8 capacity",
        )
        capacity_lines += _top_over_capacity(
            [(f"professor_id={pid}", cnt, hc9_lab_capacity_week) for pid, cnt in prof_lab_counts.items()],
            "Necessary infeasibility: professor lab meetings exceed HC9 capacity",
        )
        capacity_lines += _top_over_capacity(
            [(f"section_id={sid}", cnt, hc9_lab_capacity_week) for sid, cnt in section_lab_counts.items()],
            "Necessary infeasibility: section lab meetings exceed HC9 capacity",
        )

        details += "\n" + "\n".join(capacity_lines)

        if clingo_result:
            extra = ""
            try:
                models_info = data.get("Models") if isinstance(data, dict) else None
                solve_info = data.get("Solve") if isinstance(data, dict) else None
                if models_info is not None:
                    extra += f"\nclingo Models: {models_info}"
                if solve_info is not None:
                    extra += f"\nclingo Solve: {solve_info}"
            except Exception:
                pass

            if clingo_stats_summary:
                extra += f"\n{clingo_stats_summary}"

            if stderr_preview:
                extra += f"\nclingo stderr preview: {stderr_preview[:500]}" if len(stderr_preview) > 500 else f"\nclingo stderr preview: {stderr_preview}"
            if stdout_preview:
                sp = stdout_preview[:500] + "..." if len(stdout_preview) > 500 else stdout_preview
                extra += f"\nclingo stdout preview: {sp}"

            attempt_note = "\nASP attempts: " + (" | ".join(attempt_results) if attempt_results else f"{attempt_used}:{clingo_result or 'unknown'}")
            solver_run.error_message = f"ASP solver returned {clingo_result} for the given inputs." + extra + attempt_note + details
        else:
            if len(stdout_preview) > 500:
                stdout_preview = stdout_preview[:500] + "..."
            stderr_preview_local = stderr_preview
            if len(stderr_preview_local) > 500:
                stderr_preview_local = stderr_preview_local[:500] + "..."
            try:
                keys = sorted([str(k) for k in data.keys()]) if isinstance(data, dict) else []
            except Exception:
                keys = []

            extra = ""
            if keys:
                extra += f"\nclingo JSON keys: {', '.join(keys)}"
            if stdout_preview:
                extra += f"\nclingo stdout preview: {stdout_preview}"
            if stderr_preview_local:
                extra += f"\nclingo stderr preview: {stderr_preview_local}"

            solver_run.error_message = "ASP solver produced no satisfiable schedule for the given inputs." + extra + details
        db.commit()
        db.refresh(solver_run)
        return solver_run

    validator = ScheduleValidator(db)
    total_violations = 0
    total_penalty = 0
    soft_total_violations = 0
    soft_total_penalty = 0

    timeslot_by_id = {ts.timeslot_id: ts for ts in timeslots}
    room_by_id = {r.room_id: r for r in rooms}
    offering_by_id = {o.offering_id: o for o in offerings}

    created: list[models.GeneratedSchedule] = []

    day_order = {
        "Monday": 1,
        "Tuesday": 2,
        "Wednesday": 3,
        "Thursday": 4,
        "Friday": 5,
        "Saturday": 6,
        "Sunday": 7,
    }
    pair_pattern_by_days = {
        frozenset(["Monday", "Wednesday"]): "MW",
        frozenset(["Tuesday", "Thursday"]): "TTh",
        frozenset(["Friday", "Saturday"]): "FriSat",
    }

    base_slot_hours = _compute_base_slot_hours()
    lab2_by_offering_mtype: dict[tuple[int, str], bool] = {}
    for (oid, mt), dur_h in meeting_required_hours.items():
        try:
            if _base_mtype(str(mt)) != "lab":
                continue
            if _meeting_needs_double(float(dur_h)):
                lab2_by_offering_mtype[(int(oid), str(mt))] = True
        except Exception:
            continue

    lect2_by_offering_mtype: dict[tuple[int, str], bool] = {}
    for (oid, mt), dur_h in meeting_required_hours.items():
        try:
            if _base_mtype(str(mt)) != "lecture":
                continue
            if _meeting_needs_double(float(dur_h)):
                lect2_by_offering_mtype[(int(oid), str(mt))] = True
        except Exception:
            continue

    grouped: dict[tuple[int, str, int, dt_time, dt_time], list[tuple[int, models.Timeslot]]] = {}
    grouped_lab2: dict[tuple[int, str, int, str], list[tuple[int, models.Timeslot]]] = {}
    grouped_lect2: dict[tuple[int, str, int, str], list[tuple[int, models.Timeslot]]] = {}
    for off_id, mtype, ts_id, room_id in model_atoms:
        ts = timeslot_by_id.get(ts_id)
        room = room_by_id.get(room_id)
        if not ts or not room:
            continue
        if _base_mtype(str(mtype)) == "lab" and lab2_by_offering_mtype.get((int(off_id), str(mtype)), False):
            key2 = (int(off_id), str(mtype), int(room_id), str(ts.day_of_week))
            grouped_lab2.setdefault(key2, []).append((int(ts_id), ts))
        elif _base_mtype(str(mtype)) == "lecture" and lect2_by_offering_mtype.get((int(off_id), str(mtype)), False):
            key3 = (int(off_id), str(mtype), int(room_id), str(ts.day_of_week))
            grouped_lect2.setdefault(key3, []).append((int(ts_id), ts))
        else:
            key = (int(off_id), str(mtype), int(room_id), ts.start_time, ts.end_time)
            grouped.setdefault(key, []).append((int(ts_id), ts))

    for (off_id, mtype, room_id, st, et), entries in grouped.items():
        entries_sorted = sorted(entries, key=lambda it: day_order.get(str(it[1].day_of_week), 999))
        days = [str(ts.day_of_week) for _, ts in entries_sorted]
        pattern = None
        mtype_str = str(mtype)
        base_type = _base_mtype(mtype_str)
        inst = _meeting_instance(mtype_str)
        if base_type == "lecture" and mtype_str == "lecture" and len(entries_sorted) == 2:
            pattern = pair_pattern_by_days.get(frozenset(days))

        off_obj = offering_by_id.get(off_id)
        _ov_pid = _prof_overrides.get(int(off_id))
        snapshot = get_offering_snapshot(
            off_obj,
            professor_id_override=_ov_pid,
            professor_name_override=_prof_names.get(_ov_pid) if _ov_pid else None,
        )

        for idx, (ts_id, ts) in enumerate(entries_sorted, start=1):
            sched = models.GeneratedSchedule(
                offering_id=off_id,
                **snapshot,
                room_id=room_id,
                day_of_week=ts.day_of_week,
                start_time=st,
                end_time=et,
                timeslot_id=ts_id,
                meeting_type=base_type,
                meeting_pattern=pattern,
                meeting_instance=(idx if (pattern and mtype_str == "lecture" and len(entries_sorted) > 1) else int(inst)),
                schedule_source="automated",
                solver_run_id=solver_run.solver_run_id,
            )
            db.add(sched)
            created.append(sched)

    for (off_id, mtype, room_id, day), entries in grouped_lab2.items():
        entries_sorted = sorted(entries, key=lambda it: (it[1].start_time, it[1].end_time, it[0]))
        off_obj = offering_by_id.get(off_id)
        _ov_pid = _prof_overrides.get(int(off_id))
        snapshot = get_offering_snapshot(
            off_obj,
            professor_id_override=_ov_pid,
            professor_name_override=_prof_names.get(_ov_pid) if _ov_pid else None,
        )
        lab_inst = _meeting_instance(str(mtype))
        
        if len(entries_sorted) < 2:
            for ts_id, ts in entries_sorted:
                sched = models.GeneratedSchedule(
                    offering_id=off_id,
                    **snapshot,
                    room_id=room_id,
                    day_of_week=ts.day_of_week,
                    start_time=ts.start_time,
                    end_time=ts.end_time,
                    timeslot_id=ts_id,
                    meeting_type="lab",
                    meeting_pattern=None,
                    meeting_instance=int(lab_inst),
                    schedule_source="automated",
                    solver_run_id=solver_run.solver_run_id,
                )
                db.add(sched)
                created.append(sched)
            continue

        # Prefer an actual consecutive pair (end == start). Avoid spanning gaps.
        pair: tuple[tuple[int, models.Timeslot], tuple[int, models.Timeslot]] | None = None
        for i in range(len(entries_sorted) - 1):
            a_id, a_ts = entries_sorted[i]
            for j in range(i + 1, len(entries_sorted)):
                b_id, b_ts = entries_sorted[j]
                if str(a_ts.day_of_week) != str(b_ts.day_of_week):
                    continue
                if a_ts.end_time == b_ts.start_time:
                    pair = ((a_id, a_ts), (b_id, b_ts))
                    break
            if pair is not None:
                break

        if pair is None:
            ts1_id, ts1 = entries_sorted[0]
            ts2_id, ts2 = entries_sorted[1]
        else:
            (ts1_id, ts1), (ts2_id, ts2) = pair
        sched = models.GeneratedSchedule(
            offering_id=off_id,
            **snapshot,
            room_id=room_id,
            day_of_week=ts1.day_of_week,
            start_time=ts1.start_time,
            end_time=ts2.end_time,
            timeslot_id=int(ts1_id),
            meeting_type="lab",
            meeting_pattern=None,
            meeting_instance=int(lab_inst),
            schedule_source="automated",
            solver_run_id=solver_run.solver_run_id,
        )
        db.add(sched)
        created.append(sched)

    for (off_id, mtype, room_id, day), entries in grouped_lect2.items():
        entries_sorted = sorted(entries, key=lambda it: (it[1].start_time, it[1].end_time, it[0]))
        off_obj = offering_by_id.get(off_id)
        _ov_pid = _prof_overrides.get(int(off_id))
        snapshot = get_offering_snapshot(
            off_obj,
            professor_id_override=_ov_pid,
            professor_name_override=_prof_names.get(_ov_pid) if _ov_pid else None,
        )

        if len(entries_sorted) < 2:
            # Should not happen for a real double-slot lecture, but keep a safe fallback.
            for ts_id, ts in entries_sorted:
                sched = models.GeneratedSchedule(
                    offering_id=off_id,
                    **snapshot,
                    room_id=room_id,
                    day_of_week=ts.day_of_week,
                    start_time=ts.start_time,
                    end_time=ts.end_time,
                    timeslot_id=ts_id,
                    meeting_type="lecture",
                    meeting_pattern=None,
                    meeting_instance=int(_meeting_instance(str(mtype))),
                    schedule_source="automated",
                    solver_run_id=solver_run.solver_run_id,
                )
                db.add(sched)
                created.append(sched)
            continue

        pair: tuple[tuple[int, models.Timeslot], tuple[int, models.Timeslot]] | None = None
        for i in range(len(entries_sorted) - 1):
            a_id, a_ts = entries_sorted[i]
            for j in range(i + 1, len(entries_sorted)):
                b_id, b_ts = entries_sorted[j]
                if str(a_ts.day_of_week) != str(b_ts.day_of_week):
                    continue
                if a_ts.end_time == b_ts.start_time:
                    pair = ((a_id, a_ts), (b_id, b_ts))
                    break
            if pair is not None:
                break

        if pair is None:
            ts1_id, ts1 = entries_sorted[0]
            ts2_id, ts2 = entries_sorted[1]
        else:
            (ts1_id, ts1), (ts2_id, ts2) = pair
        sched = models.GeneratedSchedule(
            offering_id=off_id,
            **snapshot,
            room_id=room_id,
            day_of_week=ts1.day_of_week,
            start_time=ts1.start_time,
            end_time=ts2.end_time,
            timeslot_id=int(ts1_id),
            meeting_type="lecture",
            meeting_pattern=None,
            meeting_instance=int(_meeting_instance(str(mtype))),
            schedule_source="automated",
            solver_run_id=solver_run.solver_run_id,
        )
        db.add(sched)
        created.append(sched)

    db.commit()
    for sched in created:
        db.refresh(sched)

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
            penalty_points = int(rule.penalty_points or 0)
            total_penalty += penalty_points
            if str(getattr(rule, "constraint_type", "") or "").strip().lower() == "soft":
                soft_total_violations += 1
                soft_total_penalty += penalty_points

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
            penalty_points = int(rule.penalty_points or 0)
            total_penalty += penalty_points
            if str(getattr(rule, "constraint_type", "") or "").strip().lower() == "soft":
                soft_total_violations += 1
                soft_total_penalty += penalty_points

        db.commit()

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
        is_soft = str(getattr(rule, "constraint_type", "") or "").strip().lower() == "soft"
        if str(rule_code).strip().upper() == "SC2":
            try:
                mult = int(rec.get("sc2_overflow_count") or 1)
            except Exception:
                mult = 1
            if mult <= 0:
                mult = 1
            penalty_points = int(rule.penalty_points or 0) * int(mult)
            total_penalty += penalty_points
            if is_soft:
                soft_total_violations += 1
                soft_total_penalty += penalty_points
        else:
            penalty_points = int(rule.penalty_points or 0)
            total_penalty += penalty_points
            if is_soft:
                soft_total_violations += 1
                soft_total_penalty += penalty_points

    db.commit()

    hard_count = (
        db.query(models.ScheduleViolation)
        .join(models.ViolationRule, models.ScheduleViolation.rule_id == models.ViolationRule.rule_id)
        .join(models.GeneratedSchedule, models.ScheduleViolation.schedule_id == models.GeneratedSchedule.schedule_id)
        .filter(
            models.GeneratedSchedule.solver_run_id == solver_run.solver_run_id,
            models.ViolationRule.constraint_type == "hard",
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

    if hard_count > 0:
        hard_summary = _summarize_hard_violations_for_run(db, solver_run.solver_run_id)
        db.query(models.GeneratedSchedule).filter(models.GeneratedSchedule.solver_run_id == solver_run.solver_run_id).delete(synchronize_session=False)
        solver_run.status = "failed"
        solver_run.error_message = (
            f"Invalid schedule: {hard_count} hard constraint violation(s) detected. Schedules were discarded."
            + ("\n" + hard_summary if hard_summary else "")
        )
        # Failed runs should not display stale/partial soft totals on the list page.
        solver_run.total_violations = 0
        solver_run.total_penalty_points = 0
        db.commit()
        db.refresh(solver_run)
        return solver_run

    # Do not overwrite a user-cancelled run as completed.
    if _abort_if_cancelled():
        try:
            db.rollback()
        except Exception:
            pass
        try:
            db.refresh(solver_run)
        except Exception:
            pass
        return solver_run

    solver_run.status = "completed"
    db.commit()
    db.refresh(solver_run)
    return solver_run
