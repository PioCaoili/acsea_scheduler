"""
Manual Schedule Upload and Validation API endpoints
"""
import io

from fastapi import APIRouter, Depends, HTTPException, status, UploadFile, File, Query, Form
from sqlalchemy.orm import Session, joinedload
from sqlalchemy import func
from typing import List, Optional
try:
    import pandas as pd
except ImportError:
    pd = None
from pathlib import Path
import os
import re
from datetime import time

from app.database import get_db
from app import models, schemas
from app.validators import ScheduleValidator
from app.solvers.shared import _build_consecutive_triplets, get_offering_snapshot, lecture_day_patterns_for_count, build_professor_override_map
from app.utils.scoring import compute_constraint_satisfaction_rate, sum_thesis_rule_penalty_points
from ensure_violation_rules import REQUIRED_RULES


def _normalize_rule_code(value: object) -> str:
    return str(value or '').strip().upper()


def _normalize_constraint_type(value: object, fallback: str = 'hard') -> str:
    normalized = str(value or '').strip().lower()
    if normalized in {'hard', 'soft'}:
        return normalized
    return str(fallback or 'hard').strip().lower() or 'hard'


def _build_rule_meta(
    *,
    rule_code: object,
    rule_name: object = None,
    constraint_type: object = None,
    penalty_points: object = None,
    enabled: object = True,
) -> dict[str, object] | None:
    code = _normalize_rule_code(rule_code)
    if not code:
        return None
    fallback_type = 'soft' if code.startswith('SC') else 'hard'
    if code == 'CR2':
        fallback_type = 'soft'
    return {
        'rule_code': code,
        'rule_name': str(rule_name or code).strip() or code,
        'constraint_type': _normalize_constraint_type(constraint_type, fallback=fallback_type),
        'penalty_points': int(penalty_points or 0),
        'enabled': bool(True if enabled is None else enabled),
    }


_CANONICAL_RULE_META_BY_CODE: dict[str, dict[str, object]] = {}
for _required_rule in REQUIRED_RULES:
    _meta = _build_rule_meta(
        rule_code=_required_rule.get('rule_code'),
        rule_name=_required_rule.get('rule_name'),
        constraint_type=_required_rule.get('constraint_type'),
        penalty_points=_required_rule.get('penalty_points'),
        enabled=_required_rule.get('enabled', True),
    )
    if _meta is not None:
        _CANONICAL_RULE_META_BY_CODE[str(_meta['rule_code'])] = _meta

_CANONICAL_DEFAULT_META_BY_TYPE: dict[str, dict[str, object]] = {}
for _constraint_type in ('hard', 'soft'):
    _CANONICAL_DEFAULT_META_BY_TYPE[_constraint_type] = next(
        (
            dict(meta)
            for meta in _CANONICAL_RULE_META_BY_CODE.values()
            if str(meta.get('constraint_type') or '') == _constraint_type
        ),
        {
            'rule_code': '',
            'rule_name': _constraint_type,
            'constraint_type': _constraint_type,
            'penalty_points': 0,
            'enabled': True,
        },
    )

_UPLOAD_LOCAL_REPORT_CACHE: dict[int, dict] = {}


def _infer_constraint_type(rule_code: object, fallback: str = 'hard') -> str:
    code = _normalize_rule_code(rule_code)
    canonical = _CANONICAL_RULE_META_BY_CODE.get(code)
    if canonical is not None:
        return str(canonical.get('constraint_type') or fallback)
    if code.startswith('HC') or code == 'CR1':
        return 'hard'
    if code.startswith('SC') or code == 'CR2':
        return 'soft'
    return _normalize_constraint_type(fallback, fallback='hard')


def _rule_meta_from_model(rule: models.ViolationRule, *, fallback_code: object = None) -> dict[str, object] | None:
    return _build_rule_meta(
        rule_code=getattr(rule, 'rule_code', None) or fallback_code,
        rule_name=getattr(rule, 'rule_name', None) or fallback_code,
        constraint_type=getattr(rule, 'constraint_type', None),
        penalty_points=getattr(rule, 'penalty_points', 0),
        enabled=getattr(rule, 'enabled', True),
    )


def _get_default_rule_meta(
    session,
    constraint_type: str,
    *,
    default_cache: dict[str, dict[str, object]] | None = None,
) -> dict[str, object]:
    normalized_type = _normalize_constraint_type(constraint_type, fallback='hard')
    if default_cache is not None and normalized_type in default_cache:
        return dict(default_cache[normalized_type])

    rule = (
        session.query(models.ViolationRule)
        .filter(models.ViolationRule.constraint_type == normalized_type)
        .order_by(models.ViolationRule.rule_id.asc())
        .first()
    )
    if rule is not None:
        meta = _rule_meta_from_model(rule)
        if meta is not None:
            if default_cache is not None:
                default_cache[normalized_type] = dict(meta)
            return dict(meta)

    meta = dict(_CANONICAL_DEFAULT_META_BY_TYPE.get(normalized_type) or {
        'rule_code': '',
        'rule_name': normalized_type,
        'constraint_type': normalized_type,
        'penalty_points': 0,
        'enabled': True,
    })
    if default_cache is not None:
        default_cache[normalized_type] = dict(meta)
    return meta


def _resolve_violation_rule_meta(
    session,
    rule_code: object,
    *,
    constraint_type_hint: str | None = None,
    default_cache: dict[str, dict[str, object]] | None = None,
) -> dict[str, object]:
    code = _normalize_rule_code(rule_code)
    if code:
        rule = session.query(models.ViolationRule).filter(models.ViolationRule.rule_code == code).first()
        if rule is not None:
            meta = _rule_meta_from_model(rule, fallback_code=code)
            if meta is not None:
                return meta

        canonical = _CANONICAL_RULE_META_BY_CODE.get(code)
        if canonical is not None:
            return dict(canonical)

    resolved_type = _infer_constraint_type(code, fallback=constraint_type_hint or 'hard')
    meta = _get_default_rule_meta(session, resolved_type, default_cache=default_cache)
    if code:
        meta['rule_code'] = code
        meta['rule_name'] = code
        meta['constraint_type'] = resolved_type
    return meta


def _build_course_id_to_code(db: Session) -> dict[int, str]:
    # Courses are small in this project; a single query keeps the violation humanizer simple.
    mapping: dict[int, str] = {}
    try:
        courses = db.query(models.Course).all()
        for c in courses:
            try:
                cid = int(getattr(c, 'course_id'))
                code = str(getattr(c, 'course_code', '') or '').strip()
                if cid and code:
                    mapping[cid] = code
            except Exception:
                continue
    except Exception:
        return mapping
    return mapping


def _build_room_id_to_display(db: Session) -> dict[int, str]:
    mapping: dict[int, str] = {}
    try:
        rooms = db.query(models.Room).all()
        for r in rooms:
            try:
                rid = int(getattr(r, 'room_id'))
                code = str(getattr(r, 'room_code', '') or '').strip()
                name = str(getattr(r, 'room_name', '') or '').strip()
                if not rid:
                    continue
                if code and name:
                    mapping[rid] = f"{code} ({name})"
                elif code:
                    mapping[rid] = code
                elif name:
                    mapping[rid] = name
            except Exception:
                continue
    except Exception:
        return mapping
    return mapping


def _build_offering_id_to_display(schedules: list[models.GeneratedSchedule]) -> dict[int, str]:
    mapping: dict[int, str] = {}
    for s in schedules:
        try:
            oid = int(getattr(s, 'offering_id'))
        except Exception:
            continue
        if not oid:
            continue

        course_code = str(getattr(s, 'course_code_snapshot', '') or '').strip()
        section_id = str(getattr(s, 'section_id_snapshot', '') or '').strip()
        course_name = str(getattr(s, 'course_name_snapshot', '') or '').strip()

        display = ''
        if course_code and section_id:
            display = f"{course_code} {section_id}"
        elif course_code:
            display = course_code
        elif course_name:
            display = course_name

        if display:
            mapping.setdefault(oid, display)
    return mapping


def _humanize_violation_details(
    raw: object,
    offering_id_to_display: dict[int, str],
    room_id_to_display: dict[int, str],
    course_id_to_code: dict[int, str],
) -> str:
    text = str(raw or '')
    if not text:
        return ''

    # Replace Offering IDs -> offering display.
    def repl_offering(match: re.Match) -> str:
        oid = int(match.group(1))
        display = offering_id_to_display.get(oid)
        return f"Offering {display}" if display else match.group(0)

    text = re.sub(r"\bOffering\s+(\d+)\b", repl_offering, text)

    # Replace Course IDs -> course code.
    def repl_course(match: re.Match) -> str:
        cid = int(match.group(1))
        code = course_id_to_code.get(cid)
        return f"Course {code}" if code else match.group(0)

    text = re.sub(r"\bCourse\s+(\d+)\b", repl_course, text)

    # Replace room_id=123 / room 123 patterns.
    def repl_room_num(match: re.Match) -> str:
        rid = int(match.group(1))
        display = room_id_to_display.get(rid)
        # Keep the original prefix casing (room/Room/room_id=)
        prefix = match.group(0).split(match.group(1))[0]
        return f"{prefix}{display}" if display else match.group(0)

    text = re.sub(r"\broom_id\s*=?\s*(\d+)\b", repl_room_num, text, flags=re.IGNORECASE)
    text = re.sub(r"\broom\s+(\d+)\b", repl_room_num, text, flags=re.IGNORECASE)

    # Replace bracketed room-id lists: [141, 145]
    def repl_room_list(match: re.Match) -> str:
        body = match.group(1)
        try:
            ids = [int(x.strip()) for x in body.split(',') if x.strip().isdigit()]
        except Exception:
            return match.group(0)
        if not ids:
            return match.group(0)
        mapped = [room_id_to_display.get(rid, str(rid)) for rid in ids]
        return f"[{', '.join(mapped)}]"

    text = re.sub(r"\[\s*(\d+(?:\s*,\s*\d+)*)\s*\]", repl_room_list, text)
    return text


def _parse_upload_diff_counts(error_summary: object) -> tuple[int | None, int | None]:
    text = str(error_summary or '')
    match = re.search(r"Data difference rows:\s*(\d+)\s*/\s*(\d+)", text, re.IGNORECASE)
    if not match:
        return None, None
    try:
        return int(match.group(1)), int(match.group(2))
    except Exception:
        return None, None


def _resolve_upload_evaluation_fields(
    upload: models.ManualScheduleUpload,
    raw_rows: Optional[list[models.ManualScheduleRawRow]] = None,
) -> tuple[str, float, int]:
    total_raw_rows = int(getattr(upload, 'total_raw_rows', 0) or 0)
    completeness_score = float(getattr(upload, 'completeness_score', 0.0) or 0.0)
    evaluation_mode = str(getattr(upload, 'evaluation_mode', '') or '').strip().lower()

    if raw_rows:
        total_raw_rows = len(raw_rows)
    else:
        diff_rows, total_rows = _parse_upload_diff_counts(getattr(upload, 'error_summary', None))
        if total_rows is not None and total_raw_rows <= 0:
            total_raw_rows = int(total_rows)
        if total_rows and (getattr(upload, 'completeness_score', None) in (None, 0, 0.0)):
            completeness_score = max(0.0, (1.0 - (float(diff_rows or 0) / float(total_rows))) * 100.0)

    if total_raw_rows > 0 and completeness_score >= 100.0:
        evaluation_mode = 'full'
    elif evaluation_mode not in {'partial', 'full'}:
        evaluation_mode = 'partial'

    return evaluation_mode, float(completeness_score), int(total_raw_rows)


def _resolve_upload_similarity_score(upload: models.ManualScheduleUpload) -> float | None:
    diff_rows, total_rows = _parse_upload_diff_counts(getattr(upload, 'error_summary', None))
    if total_rows is None or total_rows <= 0:
        return None
    try:
        return max(0.0, min(100.0, (1.0 - (float(diff_rows or 0) / float(total_rows))) * 100.0))
    except Exception:
        return None


def _resolve_upload_hard_affected_entry_count(
    *,
    hard_count: int,
    report: dict | None = None,
    raw_rows: Optional[list[models.ManualScheduleRawRow]] = None,
) -> int:
    if report is None:
        return max(0, int(hard_count or 0))
    try:
        return max(0, int(_count_hard_affected_rows_from_report(report, raw_rows)))
    except Exception:
        return max(0, int(hard_count or 0))


def _serialize_upload_with_metrics(
    upload: models.ManualScheduleUpload,
    hard_count: int,
    soft_count: int,
    raw_rows: Optional[list[models.ManualScheduleRawRow]] = None,
    local_report: dict | None = None,
    total_violations_override: int | None = None,
    total_penalty_points_override: int | None = None,
) -> dict:
    evaluation_mode, completeness_score, total_raw_rows = _resolve_upload_evaluation_fields(upload, raw_rows=raw_rows)
    similarity_score = _resolve_upload_similarity_score(upload)
    hard_affected_entry_count = _resolve_upload_hard_affected_entry_count(
        hard_count=hard_count,
        report=local_report,
        raw_rows=raw_rows,
    )
    total_violations = int(
        total_violations_override
        if total_violations_override is not None
        else (getattr(upload, 'total_violations', 0) or 0)
    )
    total_penalty_points = int(
        total_penalty_points_override
        if total_penalty_points_override is not None
        else (getattr(upload, 'total_penalty_points', 0) or 0)
    )
    return {
        'upload_id': upload.upload_id,
        'filename': upload.filename,
        'uploaded_by': upload.uploaded_by,
        'upload_timestamp': upload.upload_timestamp,
        'academic_year': upload.academic_year,
        'semester': upload.semester,
        'evaluation_mode': evaluation_mode,
        'completeness_score': completeness_score,
        'similarity_score': similarity_score,
        'total_raw_rows': total_raw_rows,
        'total_entries': upload.total_entries,
        'total_violations': total_violations,
        'total_penalty_points': total_penalty_points,
        'hard_violation_count': int(hard_count),
        'hard_affected_entry_count': int(hard_affected_entry_count),
        'soft_violation_count': int(soft_count),
        'validation_status': upload.validation_status,
        'error_summary': upload.error_summary,
        'skipped_constraints': _get_manual_upload_skipped_constraints(),
        'created_at': upload.created_at,
    }


def _get_cached_upload_violation_counts(
    upload: models.ManualScheduleUpload,
) -> tuple[int | None, int | None]:
    """Parse hard/soft violation counts from upload.error_summary."""
    text = str(getattr(upload, 'error_summary', '') or '')
    hard_match = re.search(r'Hard violations:\s*(\d+)', text, re.IGNORECASE)
    soft_match = re.search(r'Soft violations:\s*(\d+)', text, re.IGNORECASE)
    if hard_match is None or soft_match is None:
        return (None, None)
    return (int(hard_match.group(1)), int(soft_match.group(1)))


def _get_upload_summary_expectations(
    upload: models.ManualScheduleUpload,
) -> tuple[tuple[int | None, int | None], int, int, int, int]:
    cached_counts = _get_cached_upload_violation_counts(upload)
    cached_total = int(sum(cached_counts)) if cached_counts != (None, None) else 0
    stored_total = int(getattr(upload, 'total_violations', 0) or 0)
    expected_total = stored_total or cached_total
    stored_penalty = int(getattr(upload, 'total_penalty_points', 0) or 0)
    return (cached_counts, cached_total, stored_total, expected_total, stored_penalty)


def _extract_solver_run_id_from_filename(filename: object) -> int | None:
    text = str(filename or '').strip()
    if not text:
        return None
    match = re.search(r'run(?:\s*[-_]?\s*)([0-9]+)', text, re.IGNORECASE)
    if match is None:
        return None
    try:
        return int(match.group(1))
    except Exception:
        return None


def _schedule_solver_match_professor_key(schedule: models.GeneratedSchedule) -> str:
    teacher_name = _normalize_text(getattr(schedule, 'professor_name_snapshot', None))
    if teacher_name:
        return f"NAME:{teacher_name}"

    prof_id = getattr(schedule, 'professor_id_snapshot', None)
    try:
        prof_id_int = int(prof_id or 0)
    except Exception:
        prof_id_int = 0
    if prof_id_int > 0:
        return f"ID:{prof_id_int}"
    return ''


def _schedule_solver_match_identity(schedule: models.GeneratedSchedule) -> tuple[object, ...]:
    room_id = getattr(schedule, 'room_id', None)
    return (
        str(getattr(schedule, 'course_code_snapshot', '') or '').strip(),
        str(getattr(schedule, 'section_id_snapshot', '') or '').strip(),
        int(room_id or 0) if room_id is not None else 0,
        str(getattr(schedule, 'day_of_week', '') or '').strip(),
        _normalized_time_label(getattr(schedule, 'start_time', None)),
        _normalized_time_label(getattr(schedule, 'end_time', None)),
        _schedule_solver_match_professor_key(schedule),
    )


def _schedule_identity_counter(
    schedules: list[models.GeneratedSchedule],
):
    from collections import Counter

    return Counter(_schedule_solver_match_identity(schedule) for schedule in schedules)


def _candidate_solver_run_ids_for_upload(
    upload: models.ManualScheduleUpload,
    upload_schedule_count: int,
    session,
) -> list[int]:
    candidate_ids: list[int] = []
    seen_run_ids: set[int] = set()

    def _append_candidate(run_id: object) -> None:
        try:
            candidate_id = int(run_id or 0)
        except Exception:
            return
        if candidate_id <= 0 or candidate_id in seen_run_ids:
            return
        seen_run_ids.add(candidate_id)
        candidate_ids.append(candidate_id)

    _append_candidate(_extract_solver_run_id_from_filename(getattr(upload, 'filename', None)))

    try:
        entry_count = int(upload_schedule_count or 0)
    except Exception:
        return candidate_ids
    if entry_count <= 0:
        return candidate_ids

    candidate_query = (
        session.query(models.SolverRun.solver_run_id)
        .join(
            models.GeneratedSchedule,
            models.GeneratedSchedule.solver_run_id == models.SolverRun.solver_run_id,
        )
        .filter(models.SolverRun.status == 'completed')
        .filter(models.GeneratedSchedule.schedule_source == 'automated')
        .group_by(models.SolverRun.solver_run_id, models.SolverRun.run_timestamp)
        .having(func.count(models.GeneratedSchedule.schedule_id) == entry_count)
        .order_by(models.SolverRun.run_timestamp.desc(), models.SolverRun.solver_run_id.desc())
    )

    try:
        academic_year = int(getattr(upload, 'academic_year', 0) or 0)
    except Exception:
        academic_year = 0
    if academic_year > 0:
        candidate_query = candidate_query.filter(models.SolverRun.academic_year == academic_year)

    try:
        semester = int(getattr(upload, 'semester', 0) or 0)
    except Exception:
        semester = 0
    if semester > 0:
        candidate_query = candidate_query.filter(models.SolverRun.semester == semester)

    for (solver_run_id,) in candidate_query.all():
        _append_candidate(solver_run_id)

    return candidate_ids


def _find_matching_solver_run_for_upload(
    upload: models.ManualScheduleUpload,
    session,
) -> int | None:
    upload_schedules = (
        session.query(models.GeneratedSchedule)
        .filter(models.GeneratedSchedule.upload_id == int(getattr(upload, 'upload_id', 0) or 0))
        .all()
    )
    if not upload_schedules:
        return None

    upload_counter = _schedule_identity_counter(upload_schedules)
    candidate_run_ids = _candidate_solver_run_ids_for_upload(upload, len(upload_schedules), session)
    if not candidate_run_ids:
        return None

    run_schedules = (
        session.query(models.GeneratedSchedule)
        .filter(models.GeneratedSchedule.solver_run_id.in_(candidate_run_ids))
        .all()
    )
    schedules_by_run_id: dict[int, list[models.GeneratedSchedule]] = {}
    for schedule in run_schedules:
        try:
            solver_run_id = int(getattr(schedule, 'solver_run_id', 0) or 0)
        except Exception:
            continue
        if solver_run_id <= 0:
            continue
        schedules_by_run_id.setdefault(solver_run_id, []).append(schedule)

    for solver_run_id in candidate_run_ids:
        candidate_schedules = schedules_by_run_id.get(int(solver_run_id), [])
        if len(candidate_schedules) != len(upload_schedules):
            continue
        if _schedule_identity_counter(candidate_schedules) == upload_counter:
            return int(solver_run_id)
    return None


def _build_solver_run_report(
    solver_run_id: int,
    session,
) -> dict | None:
    try:
        from app.routers.scheduler import get_solver_run_violations

        payload = get_solver_run_violations(int(solver_run_id), db=session)
    except Exception:
        return None

    schedules = (
        session.query(models.GeneratedSchedule)
        .options(joinedload(models.GeneratedSchedule.room))
        .filter(models.GeneratedSchedule.solver_run_id == int(solver_run_id))
        .all()
    )
    if not schedules:
        return None

    schedule_by_id = {
        int(schedule.schedule_id): schedule
        for schedule in schedules
        if getattr(schedule, 'schedule_id', None) is not None
    }

    violations: list[dict[str, object]] = []
    hard_count = 0
    soft_count = 0

    for violation in list(payload.get('violations', []) or []):
        constraint_type = _normalize_constraint_type(violation.get('constraint_type'), fallback='hard')
        if constraint_type == 'hard':
            hard_count += 1
        else:
            soft_count += 1

        schedule_id = int(violation.get('schedule_id', 0) or 0)
        schedule = schedule_by_id.get(schedule_id)
        room = getattr(schedule, 'room', None) if schedule is not None else None
        violations.append({
            'schedule_id': schedule_id or None,
            'rule_code': _normalize_rule_code(violation.get('rule_code')),
            'violation_details': str(violation.get('violation_details') or ''),
            'constraint_type': constraint_type,
            'row_index': None,
            'penalty_points_override': int(violation.get('penalty_points', 0) or 0),
            'course_code': str(violation.get('course_code') or '').strip() or None,
            'section_id': str(getattr(schedule, 'section_id_snapshot', '') or '').strip() or None,
            'room_code': str(getattr(room, 'room_code', '') or '').strip() or None,
            'teacher_name': str(getattr(schedule, 'professor_name_snapshot', '') or '').strip() or None,
            'day_of_week': str(violation.get('day_of_week') or '').strip() or None,
            'start_time': _normalized_time_label(violation.get('start_time')),
            'end_time': _normalized_time_label(violation.get('end_time')),
            'meeting_type': str(getattr(schedule, 'meeting_type', '') or '').strip().lower() or None,
        })

    return {
        'violations': violations,
        'hard_count': int(hard_count),
        'soft_count': int(soft_count),
        'total_penalty_points': int(payload.get('overall_total_penalty_points', 0) or 0),
        'entries_evaluated': int(len(schedules)),
    }


def _get_sufficient_persisted_upload_report(
    upload: models.ManualScheduleUpload,
    session,
) -> dict | None:
    try:
        upload_id = int(getattr(upload, 'upload_id', 0) or 0)
    except Exception:
        return None
    if upload_id <= 0:
        return None

    matched_solver_run_id = _find_matching_solver_run_for_upload(upload, session)
    if matched_solver_run_id is not None:
        solver_run_report = _build_solver_run_report(matched_solver_run_id, session)
        if solver_run_report is not None:
            return solver_run_report

    # For non-solver-matched uploads, always fall through to the local
    # report (``_compute_upload_local_report``).  The persisted
    # GeneratedSchedule rows only cover CSV rows whose room AND offering
    # resolved in the current DB snapshot; rows that failed resolution are
    # silently excluded, causing SC/HC violations for those rows to be
    # missed.  The local report processes ALL raw rows and handles missing
    # rooms/offerings gracefully, so it catches every applicable violation.
    return None


def _get_cached_upload_local_report(upload_id: int | None) -> dict | None:
    try:
        key = int(upload_id or 0)
    except Exception:
        return None
    if key <= 0:
        return None
    cached = _UPLOAD_LOCAL_REPORT_CACHE.get(key)
    return cached if isinstance(cached, dict) else None


def _store_upload_local_report(upload_id: int | None, report: dict | None) -> None:
    try:
        key = int(upload_id or 0)
    except Exception:
        return
    if key <= 0 or not isinstance(report, dict):
        return
    _UPLOAD_LOCAL_REPORT_CACHE[key] = report


def _invalidate_upload_local_report_cache(upload_id: int | None) -> None:
    try:
        key = int(upload_id or 0)
    except Exception:
        return
    if key <= 0:
        return
    _UPLOAD_LOCAL_REPORT_CACHE.pop(key, None)


def _get_or_build_upload_local_report(
    upload: models.ManualScheduleUpload,
    session,
    raw_rows: Optional[list[models.ManualScheduleRawRow]] = None,
    *,
    refresh: bool = False,
) -> dict:
    if not refresh:
        cached = _get_cached_upload_local_report(getattr(upload, 'upload_id', None))
        if cached is not None:
            return cached

    rows = raw_rows
    if rows is None:
        rows = (
            session.query(models.ManualScheduleRawRow)
            .filter(models.ManualScheduleRawRow.upload_id == upload.upload_id)
            .order_by(models.ManualScheduleRawRow.row_index)
            .all()
        )

    report = _compute_upload_local_report(upload, rows, session)
    _store_upload_local_report(getattr(upload, 'upload_id', None), report)
    return report


def _check_name_based_professor_overlaps(
    session,
    upload_id: int,
) -> list[dict]:
    """Detect HC2-like professor time overlaps for unresolved CSV teachers.

    Queries GeneratedSchedule rows where professor_id_snapshot IS NULL but
    professor_name_snapshot is populated, groups by (name, day), and checks
    pairwise time overlaps.

    Returns a list of ``{schedule_id, rule_code, message}`` dicts compatible
    with run-level violation records.
    """
    from sqlalchemy import and_

    unresolved = (
        session.query(models.GeneratedSchedule)
        .filter(
            models.GeneratedSchedule.upload_id == upload_id,
            models.GeneratedSchedule.professor_id_snapshot.is_(None),
            models.GeneratedSchedule.professor_name_snapshot.isnot(None),
            models.GeneratedSchedule.professor_name_snapshot != '',
        )
        .all()
    )
    if not unresolved:
        return []

    from collections import defaultdict
    by_name_day: dict[tuple[str, str], list[models.GeneratedSchedule]] = defaultdict(list)
    for s in unresolved:
        by_name_day[(s.professor_name_snapshot, s.day_of_week)].append(s)

    results: list[dict] = []
    seen: set[tuple[int, int]] = set()
    for (prof_name, day), scheds in by_name_day.items():
        scheds_sorted = sorted(scheds, key=lambda x: (x.start_time, x.end_time, x.schedule_id))
        for i in range(len(scheds_sorted)):
            for j in range(i + 1, len(scheds_sorted)):
                a, b = scheds_sorted[i], scheds_sorted[j]
                if b.start_time >= a.end_time:
                    break  # no overlap with later entries either
                pair = (min(a.schedule_id, b.schedule_id), max(a.schedule_id, b.schedule_id))
                if pair in seen:
                    continue
                seen.add(pair)
                msg = (
                    f"CSV teacher '{prof_name}' (not in DB) has overlapping classes on {day}: "
                    f"{a.start_time}-{a.end_time} vs {b.start_time}-{b.end_time}"
                )
                results.append({'schedule_id': int(a.schedule_id), 'rule_code': 'HC2', 'message': msg})
                results.append({'schedule_id': int(b.schedule_id), 'rule_code': 'HC2', 'message': msg})
    return results


def _check_name_based_professor_run_level(
    session,
    upload_id: int,
) -> list[dict]:
    """Run-level professor checks for unresolved CSV teachers, by name.

    Covers HC7 (3 consecutive) and SC6 (teaching days gap).
    SC5 (gap between triplets) is skipped — it requires timeslot catalog triplets
    and occupancy maps; partial coverage would be misleading.

    Returns ``[{schedule_id, rule_code, message}, ...]``.
    """
    from collections import defaultdict

    unresolved = (
        session.query(models.GeneratedSchedule)
        .filter(
            models.GeneratedSchedule.upload_id == upload_id,
            models.GeneratedSchedule.professor_id_snapshot.is_(None),
            models.GeneratedSchedule.professor_name_snapshot.isnot(None),
            models.GeneratedSchedule.professor_name_snapshot != '',
        )
        .all()
    )
    if not unresolved:
        return []

    by_name_day: dict[tuple[str, str], list[models.GeneratedSchedule]] = defaultdict(list)
    by_name: dict[str, set[str]] = defaultdict(set)
    name_day_first_sched: dict[tuple[str, str], int] = {}

    for s in unresolved:
        name = s.professor_name_snapshot
        day = str(s.day_of_week)
        by_name_day[(name, day)].append(s)
        by_name[name].add(day)
        if (name, day) not in name_day_first_sched:
            name_day_first_sched[(name, day)] = int(s.schedule_id)

    def _meeting_type(s: models.GeneratedSchedule) -> str:
        mt = str(getattr(s, 'meeting_type', '') or '').strip().lower()
        return 'lab' if mt == 'lab' else 'lecture'

    results: list[dict] = []

    for (prof_name, day), scheds in by_name_day.items():
        scheds_sorted = sorted(scheds, key=lambda x: (x.start_time, x.end_time, x.schedule_id))

        # HC7: 3 consecutive classes
        for i in range(len(scheds_sorted) - 2):
            a, b, c = scheds_sorted[i], scheds_sorted[i + 1], scheds_sorted[i + 2]
            if a.end_time == b.start_time and b.end_time == c.start_time:
                msg = f"CSV teacher '{prof_name}' (not in DB) has 3 consecutive classes on {day}"
                for s in (a, b, c):
                    results.append({'schedule_id': int(s.schedule_id), 'rule_code': 'HC7', 'message': msg})

    # SC6: teaching days gap
    day_idx = {
        'Monday': 1, 'Tuesday': 2, 'Wednesday': 3, 'Thursday': 4,
        'Friday': 5, 'Saturday': 6, 'Sunday': 7,
    }
    idx_day = {v: k for k, v in day_idx.items()}

    for prof_name, days in by_name.items():
        day_indices = sorted({day_idx[d] for d in days if d in day_idx})
        if not day_indices:
            continue

        sched_id = None
        for d in days:
            sched_id = name_day_first_sched.get((prof_name, d))
            if sched_id is not None:
                break
        if sched_id is None:
            continue

        distinct_days = len(day_indices)
        if distinct_days > 4:
            excess = distinct_days - 4
            results.append({
                'schedule_id': sched_id,
                'rule_code': 'SC6',
                'message': (
                    f"CSV teacher '{prof_name}' (not in DB) teaches on {distinct_days} distinct days "
                    f"({', '.join(idx_day.get(i, str(i)) for i in day_indices)}); "
                    f"prefer no more than 4 teaching days (excess: {excess})."
                ),
            })

        min_i, max_i = day_indices[0], day_indices[-1]
        present = set(day_indices)
        for miss_i in range(min_i, max_i + 1):
            if miss_i not in present:
                miss_day = idx_day.get(miss_i, str(miss_i))
                results.append({
                    'schedule_id': sched_id,
                    'rule_code': 'SC6',
                    'message': (
                        f"CSV teacher '{prof_name}' (not in DB) teaching days are non-consecutive "
                        f"({', '.join(idx_day.get(i, str(i)) for i in day_indices)}); "
                        f"missing day inside span: {miss_day}."
                    ),
                })

    return results


def _compute_upload_local_report(
    upload: models.ManualScheduleUpload,
    raw_rows: list[models.ManualScheduleRawRow],
    session,
) -> dict:
    """Compute a local validation report for a set of raw upload rows.

    Creates temporary GeneratedSchedule entries so that run-level validations
    (HC7/HC8/SC6/etc.) can query them.  Returns::

        {
          "violations": [{"rule_code": str, "violation_details": str, "constraint_type": str}, ...],
          "hard_count": int,
          "soft_count": int,
        }
    """
    validator = ScheduleValidator(session)
    academic_year = int(getattr(upload, 'academic_year', 0) or 0)
    semester = int(getattr(upload, 'semester', 0) or 0)
    all_violations: list[dict] = []
    rule_details_cache: dict[str, dict[str, object]] = {}
    rule_cache: dict[str, tuple[str, int]] = {}
    default_rule_cache: dict[str, dict[str, object]] = {}
    local_entries: list[dict[str, object]] = []
    room_cache: dict[str, Optional[models.Room]] = {}
    professor_cache: dict[tuple[str, tuple[str, ...]], Optional[models.Professor]] = {}
    professor_by_id_cache: dict[int, Optional[models.Professor]] = {}
    professor_preference_cache: dict[int, bool] = {}
    offering_cache: dict[tuple[str, str, int, int, str], tuple[list[models.CourseOffering], bool, Optional[models.Department], Optional[str]]] = {}
    timeslot_cache: dict[tuple[str, time, time], Optional[models.Timeslot]] = {}
    sc2_buckets: dict[str, dict[str, object]] = {}

    def _parse_optional_int(raw: object) -> Optional[int]:
        text = _cell_text(raw)
        if not text:
            return None
        try:
            return int(round(float(text)))
        except Exception:
            return None

    def _rule_details(rule_code: str, *, constraint_type_hint: Optional[str] = None) -> dict[str, object]:
        key = str(rule_code or '').strip().upper()
        if key in rule_details_cache:
            return dict(rule_details_cache[key])
        resolved = _resolve_violation_rule_meta(
            session,
            key,
            constraint_type_hint=constraint_type_hint,
            default_cache=default_rule_cache,
        )
        rule_details_cache[key] = dict(resolved)
        return dict(resolved)

    def _rule_meta(rule_code: str) -> tuple[str, int]:
        key = str(rule_code or '').strip().upper()
        if key in rule_cache:
            return rule_cache[key]
        resolved = _rule_details(key)
        meta = (
            str(resolved.get('constraint_type') or 'hard').strip().lower() or 'hard',
            int(resolved.get('penalty_points', 0) or 0),
        )
        rule_cache[key] = meta
        return meta

    def _resolve_room_cached(room_code: str) -> Optional[models.Room]:
        key = str(room_code or '').strip()
        if key not in room_cache:
            room_cache[key] = _resolve_room(session, key)
        return room_cache.get(key)

    def _resolve_professor_cached(
        teacher_name: str,
        *,
        preferred_department_ids: Optional[set[str]] = None,
        offering_candidates: Optional[list[models.CourseOffering]] = None,
    ) -> Optional[models.Professor]:
        key = str(teacher_name or '').strip()
        department_key = tuple(sorted({str(value or '').strip() for value in (preferred_department_ids or set()) if str(value or '').strip()}))
        offering_professor_key = tuple(sorted({
            int(getattr(offering, 'professor_id', 0) or 0)
            for offering in (offering_candidates or [])
            if int(getattr(offering, 'professor_id', 0) or 0) > 0
        }))
        cache_key = (key, department_key, offering_professor_key)
        if cache_key not in professor_cache:
            professor_cache[cache_key] = (
                _resolve_professor_with_offering_context(
                    session,
                    key,
                    offering_candidates=offering_candidates,
                    preferred_department_ids=set(department_key),
                )
                if key else None
            )
        return professor_cache.get(cache_key)

    def _get_professor_by_id_cached(professor_id: Optional[int]) -> Optional[models.Professor]:
        if professor_id is None:
            return None
        key = int(professor_id)
        if key not in professor_by_id_cache:
            professor_by_id_cache[key] = session.query(models.Professor).filter(models.Professor.professor_id == key).first()
        return professor_by_id_cache.get(key)

    def _has_professor_preference_profile(professor_id: Optional[int]) -> bool:
        if professor_id is None:
            return False
        key = int(professor_id)
        if key not in professor_preference_cache:
            professor_preference_cache[key] = validator.has_professor_preference_profile(key)
        return bool(professor_preference_cache.get(key))

    def _query_offerings_cached(course_code: str, section_id: str, program_value: str) -> tuple[list[models.CourseOffering], bool, Optional[models.Department], Optional[str]]:
        key = (
            str(course_code or '').strip(),
            str(section_id or '').strip(),
            int(academic_year),
            int(semester),
            str(program_value or '').strip(),
        )
        if key not in offering_cache:
            offering_cache[key] = _query_upload_row_offerings(
                session,
                key[0],
                key[1],
                academic_year,
                semester,
                program_value,
                allow_fallback=False,
            )
        return offering_cache[key]

    def _resolve_timeslot_cached(day_value: str, start_time: time, end_time: time) -> Optional[models.Timeslot]:
        key = (str(day_value), start_time, end_time)
        if key not in timeslot_cache:
            timeslot_cache[key] = session.query(models.Timeslot).filter(
                models.Timeslot.day_of_week == day_value,
                models.Timeslot.start_time == start_time,
                models.Timeslot.end_time == end_time,
            ).first()
        return timeslot_cache.get(key)

    def _append_violation(
        rule_code: str,
        message: str,
        *,
        row_index: Optional[int] = None,
        constraint_type: Optional[str] = None,
        penalty_multiplier: Optional[int] = None,
        penalty_points_override: Optional[int] = None,
        extra_fields: Optional[dict[str, object]] = None,
    ) -> None:
        rule_key = str(rule_code or '').strip().upper()
        resolved_type, _ = _rule_meta(rule_key)
        payload = {
            'rule_code': rule_key,
            'violation_details': str(message or ''),
            'constraint_type': (constraint_type or resolved_type),
            'row_index': row_index,
        }
        if penalty_multiplier is not None:
            payload['penalty_multiplier'] = int(penalty_multiplier)
        if penalty_points_override is not None:
            payload['penalty_points_override'] = int(penalty_points_override)
        if extra_fields:
            payload.update(extra_fields)
        all_violations.append(payload)

    def _append_validation_result(result: tuple[bool, str, str | None], *, row_index: Optional[int] = None, as_warning: bool = False) -> None:
        valid, msg, code = result
        if valid or not code:
            return
        _append_violation(str(code), str(msg), row_index=row_index, constraint_type='soft' if as_warning else None)

    def _record_sc2_candidate(
        *,
        teacher_name: str,
        row_index: int,
        row_pay_units: Optional[int],
        offering: Optional[models.CourseOffering],
        active_prof_id: Optional[int],
        section_group: str,
        course_code: str,
        meeting_type: str,
    ) -> None:
        if row_pay_units is None or not teacher_name:
            return

        group_key = f"NAME:{_normalize_text(teacher_name)}"
        display_name = str(teacher_name or '').strip() or 'Unknown'
        max_units = 27
        if active_prof_id is not None:
            group_key = f"PROF:{int(active_prof_id)}"
            prof = _get_professor_by_id_cached(int(active_prof_id))
            if prof is not None:
                lname = str(getattr(prof, 'last_name', '') or '').strip()
                fname = str(getattr(prof, 'first_name', '') or '').strip()
                display_name = f"{lname}, {fname}".strip(', ').strip() or display_name
                try:
                    max_units = int(getattr(prof, 'max_teaching_units', 27) or 27)
                except Exception:
                    max_units = 27

        unit_key = (
            f"OFF:{int(offering.offering_id)}"
            if offering is not None and getattr(offering, 'offering_id', None) is not None
            else f"CSV:{group_key}:{section_group}:{str(course_code or '').strip()}:{str(meeting_type or '').strip()}"
        )

        bucket = sc2_buckets.get(group_key)
        if bucket is None:
            bucket = {
                'display_name': display_name,
                'max_units': int(max_units),
                'row_index': int(row_index or 0),
                'units_by_key': {},
            }
            sc2_buckets[group_key] = bucket
        else:
            bucket['display_name'] = str(bucket.get('display_name') or display_name).strip() or display_name
            try:
                bucket['max_units'] = int(bucket.get('max_units', max_units) or max_units)
            except Exception:
                bucket['max_units'] = int(max_units)
            if int(row_index or 0) > 0 and (int(bucket.get('row_index', 0) or 0) <= 0 or int(row_index) < int(bucket.get('row_index', 0) or 0)):
                bucket['row_index'] = int(row_index)

        units_by_key = bucket.setdefault('units_by_key', {})
        units_by_key[unit_key] = max(int(units_by_key.get(unit_key, 0) or 0), int(row_pay_units))

    def _late_cutoff() -> time:
        cutoff_str = (os.getenv('LP_FIRST_YEAR_LATE_CUTOFF', '18:00') or '18:00').strip()
        try:
            hh, mm = map(int, cutoff_str.split(':'))
            return time(hh, mm)
        except Exception:
            return time(18, 0)

    late_cutoff = _late_cutoff()

    def _append_sc4_if_needed(
        *,
        offering: Optional[models.CourseOffering],
        year_level: Optional[int],
        course_code: str,
        start_time: time,
        end_time: time,
        row_index: int,
    ) -> None:
        sc4_rule = _rule_details('SC4', constraint_type_hint='soft')
        if bool(sc4_rule.get('enabled', True)) is False:
            return

        if offering is not None and getattr(offering, 'offering_id', None) is not None:
            valid, msg, code = validator.check_first_year_late_rule(int(offering.offering_id), start_time, end_time)
            if not valid and code:
                _append_violation(
                    str(code),
                    str(msg),
                    row_index=row_index,
                    constraint_type=str(sc4_rule.get('constraint_type') or 'soft').strip().lower() or 'soft',
                )
            return

        if year_level not in (1, 2):
            return
        if start_time < late_cutoff and end_time <= late_cutoff:
            return

        year_label = 'First-year' if int(year_level) == 1 else 'Second-year'
        _append_violation(
            'SC4',
            f"{year_label} course {course_code or 'Unknown'} is scheduled {start_time}–{end_time} (cutoff {late_cutoff})",
            row_index=row_index,
            constraint_type=str(sc4_rule.get('constraint_type') or 'soft').strip().lower() or 'soft',
        )

    # Pre-compute the set of professor IDs who prefer Saturday timeslots.
    # The solver excludes these professors from SC7 violations, so the manual
    # checker must do the same to stay aligned.
    _sc7_sat_pref_professor_ids: set[int] = set()
    try:
        _sat_pref_rows = (
            session.query(models.ProfessorTimeslot.professor_id)
            .join(models.Timeslot, models.Timeslot.timeslot_id == models.ProfessorTimeslot.timeslot_id)
            .filter(
                models.ProfessorTimeslot.constraint_type == 'preferred',
                models.Timeslot.day_of_week == 'Saturday',
            )
            .all()
        )
        _sc7_sat_pref_professor_ids = {int(r[0]) for r in _sat_pref_rows if r and r[0] is not None}
    except Exception:
        _sc7_sat_pref_professor_ids = set()

    for raw_row in raw_rows:
        try:
            course_code = str(getattr(raw_row, 'subject_code', '') or '').strip()
            section_id = _normalize_section_value(getattr(raw_row, 'section', '')) or 'A'
            program_value = _cell_text(getattr(raw_row, 'program', None))
            room_code = str(getattr(raw_row, 'room', '') or '').strip()
            teacher_name = _normalize_teacher_name(getattr(raw_row, 'teacher', ''))
            row_index = int(getattr(raw_row, 'row_index', 0) or 0)
            days = _expand_day_value(getattr(raw_row, 'day', ''))
            start_time = _parse_time_value(getattr(raw_row, 'time_from', None))
            end_time = _parse_time_value(getattr(raw_row, 'time_to', None))
            mtype = _infer_meeting_type(
                getattr(raw_row, 'lec_units', None),
                getattr(raw_row, 'lab_units', None),
                start_time,
                end_time,
            )
        except Exception:
            continue

        if not days or start_time is None or end_time is None:
            continue
        if mtype not in ('lecture', 'lab'):
            continue

        room = _resolve_room_cached(room_code)

        row_pay_units = _parse_pay_units_value(getattr(raw_row, 'pay_units', None))
        if row_pay_units is None:
            row_pay_units = _derive_pay_units_from_lec_lab(getattr(raw_row, 'lec_units', None), getattr(raw_row, 'lab_units', None))

        offerings, _, resolved_department, _ = _query_offerings_cached(course_code, section_id, program_value)
        preferred_department_ids = {
            str(getattr(offering_item, 'department_id', '') or '').strip()
            for offering_item in offerings
            if str(getattr(offering_item, 'department_id', '') or '').strip()
        }
        resolved_department_id = str(getattr(resolved_department, 'department_id', '') or '').strip() if resolved_department is not None else ''
        if resolved_department_id:
            preferred_department_ids.add(resolved_department_id)

        uploaded_teacher_professor: Optional[models.Professor] = None
        teacher_is_unresolved = False
        if teacher_name:
            uploaded_teacher_professor = _resolve_professor_cached(
                teacher_name,
                preferred_department_ids=preferred_department_ids,
                offering_candidates=offerings,
            )
            if uploaded_teacher_professor and offerings:
                teacher_matches = [
                    o for o in offerings
                    if int(getattr(o, 'professor_id', 0) or 0) == int(uploaded_teacher_professor.professor_id)
                ]
                if teacher_matches:
                    offerings = teacher_matches
            elif uploaded_teacher_professor is None:
                teacher_is_unresolved = True

        offering = offerings[0] if offerings else None
        override_professor_id = int(uploaded_teacher_professor.professor_id) if uploaded_teacher_professor is not None else None
        active_prof_id = None
        if override_professor_id is not None:
            active_prof_id = int(override_professor_id)
        elif offering is not None and getattr(offering, 'professor_id', None) is not None:
            active_prof_id = int(getattr(offering, 'professor_id'))
        year_level = _parse_optional_int(getattr(raw_row, 'year_level', None))
        if year_level is None and offering is not None and getattr(offering, 'course', None) is not None:
            try:
                year_level = int(getattr(offering.course, 'year_level', 0) or 0)
            except Exception:
                year_level = None
        no_of_enlisted = _parse_optional_int(getattr(raw_row, 'no_of_enlisted', None))

        section_group = f"{_normalize_text(program_value) or 'NOPROGRAM'}::{section_id}"
        section_display = f"{program_value} {section_id}".strip() if program_value else section_id
        _record_sc2_candidate(
            teacher_name=teacher_name,
            row_index=row_index,
            row_pay_units=row_pay_units,
            offering=offering,
            active_prof_id=override_professor_id,
            section_group=section_group,
            course_code=course_code,
            meeting_type=mtype,
        )

        for day_value in days:
            entry_violation_start = len(all_violations)
            timeslot = _resolve_timeslot_cached(day_value, start_time, end_time)
            timeslot_id = int(timeslot.timeslot_id) if timeslot is not None else None
            covered_ids: list[int] = []
            if timeslot_id is not None:
                covered_ids = validator._covered_timeslot_ids(int(timeslot_id), str(day_value), start_time, end_time)
            else:
                covered_ids = validator._find_covering_timeslot_ids_for_interval(str(day_value), start_time, end_time, include_blocked=True)

            entry = {
                'entry_id': len(local_entries) + 1,
                'row_index': row_index,
                'course_code': course_code,
                'program_value': program_value,
                'section_id': section_id,
                'section_group': section_group,
                'section_display': section_display,
                'room': room,
                'room_id': int(room.room_id) if room is not None and getattr(room, 'room_id', None) is not None else None,
                'teacher_name': teacher_name,
                'teacher_key': _normalize_text(teacher_name) if teacher_name else '',
                'teacher_gap_key': (
                    f"PROF:{int(override_professor_id)}"
                    if override_professor_id is not None
                    else (
                        _normalize_text(teacher_name)
                        if teacher_name
                        else (f"PROF:{int(active_prof_id)}" if active_prof_id is not None else '')
                    )
                ),
                'day_of_week': str(day_value),
                'start_time': start_time,
                'end_time': end_time,
                'meeting_type': mtype,
                'timeslot_id': timeslot_id,
                'covered_ids': covered_ids,
                'offering': offering,
                'override_professor_id': override_professor_id,
                'teacher_is_unresolved': teacher_is_unresolved,
            }
            local_entries.append(entry)

            if room is not None:
                if no_of_enlisted is not None and int(no_of_enlisted) > int(getattr(room, 'capacity', 0) or 0):
                    room_name = str(getattr(room, 'room_name', '') or getattr(room, 'room_code', '') or room_code)
                    _append_violation('HC4', f"Expected {int(no_of_enlisted)} students for course {course_code or 'Unknown'}, room {room_name} capacity is {int(getattr(room, 'capacity', 0) or 0)}", row_index=row_index)

                room_type_ok = validator.check_room_type(int(room.room_id), mtype, offering_id=int(offering.offering_id) if offering is not None else None)
                if not room_type_ok[0] and offering is None and mtype == 'lab':
                    if str(course_code or '').strip().upper() in validator._lab_room_exception_course_codes():
                        room_type_ok = (True, 'OK', None)
                _append_validation_result(room_type_ok, row_index=row_index)

            if timeslot_id is not None:
                for tid in covered_ids:
                    _append_validation_result(validator.check_activity_period(int(tid)), row_index=row_index)
                _append_validation_result(validator.check_timeslot_duration(int(timeslot_id), start_time, end_time), row_index=row_index)
            else:
                _append_validation_result(validator.check_activity_period_manual(str(day_value), start_time, end_time), row_index=row_index)

            if room is not None and getattr(room, 'room_id', None) is not None:
                _append_validation_result(validator.check_custodian_availability(int(room.room_id), start_time, end_time), row_index=row_index, as_warning=True)

            _append_sc4_if_needed(
                offering=offering,
                year_level=year_level,
                course_code=course_code,
                start_time=start_time,
                end_time=end_time,
                row_index=row_index,
            )

            if str(day_value) == 'Saturday':
                # Skip SC7 for professors who prefer Saturday (aligns with solver logic)
                _skip_sc7 = False
                if override_professor_id is not None and int(override_professor_id) in _sc7_sat_pref_professor_ids:
                    _skip_sc7 = True
                if not _skip_sc7:
                    _append_violation('SC7', f"Course {course_code or 'Unknown'} is scheduled on Saturday", row_index=row_index, constraint_type='soft')

            if override_professor_id is not None:
                if timeslot_id is not None:
                    for tid in covered_ids:
                        _append_validation_result(validator.check_professor_timeslot_constraints(int(override_professor_id), int(tid)), row_index=row_index)
                    for tid in covered_ids:
                        _append_validation_result(validator.check_professor_preference(int(override_professor_id), int(tid)), row_index=row_index, as_warning=True)
                else:
                    _append_validation_result(
                        validator.check_professor_timeslot_constraints_manual(
                            int(override_professor_id),
                            str(day_value),
                            start_time,
                            end_time,
                            covered_ids=covered_ids,
                        ),
                        row_index=row_index,
                    )
                    if covered_ids:
                        for tid in covered_ids:
                            _append_validation_result(
                                validator.check_professor_preference(int(override_professor_id), int(tid)),
                                row_index=row_index,
                                as_warning=True,
                            )
                    else:
                        _append_validation_result(
                            validator.check_professor_preference_manual(
                                int(override_professor_id),
                                str(day_value),
                                start_time,
                                end_time,
                                covered_ids=covered_ids,
                            ),
                            row_index=row_index,
                            as_warning=True,
                        )

            if offering is None:
                continue

            if room is None or getattr(room, 'room_id', None) is None:
                continue

            if timeslot_id is not None:
                lock_checks = validator.check_offering_room_timeslot_locks(
                    int(offering.offering_id),
                    meeting_type=mtype,
                    room_id=int(room.room_id),
                    timeslot_id=int(timeslot_id),
                )
            else:
                lock_checks = validator.check_offering_room_timeslot_locks_manual(
                    int(offering.offering_id),
                    meeting_type=mtype,
                    room_id=int(room.room_id),
                    day_of_week=str(day_value),
                    start_time=start_time,
                    end_time=end_time,
                )
            for check in lock_checks:
                _append_validation_result(check, row_index=row_index)

            if mtype:
                allowed_rooms, preferred_rooms = validator._get_course_room_policy(int(offering.course_id), mtype)
                course_room_code = str(getattr(getattr(offering, 'course', None), 'course_code', '') or course_code or offering.course_id)
                room_label = str(getattr(room, 'room_code', '') or getattr(room, 'room_name', '') or room_code)
                if allowed_rooms is not None and int(room.room_id) not in allowed_rooms:
                    course_code_up = str(course_room_code or '').strip().upper()
                    lab_nonlab_exception = (
                        mtype == 'lab'
                        and not bool(getattr(room, 'is_lab', False))
                        and course_code_up in validator._lab_room_exception_course_codes()
                    )
                    type_compatible = True
                    if (not lab_nonlab_exception) and mtype == 'lab' and not bool(getattr(room, 'is_lab', False)):
                        type_compatible = False
                    if type_compatible:
                        if not lab_nonlab_exception:
                            _append_violation('CR2', f"Course {course_room_code} has preferred rooms configured; room {room_label} is not in the preferred list for {mtype}.", row_index=row_index, constraint_type='soft')
                    else:
                        _append_violation('CR1', f"Course {course_room_code} has allowed rooms configured; room {room_label} is not allowed for {mtype} (room type incompatible).", row_index=row_index)
                elif preferred_rooms and int(room.room_id) not in preferred_rooms:
                    _append_violation('CR2', f"Course {course_room_code} has preferred rooms configured; room {room_label} is not preferred for {mtype}.", row_index=row_index, constraint_type='soft')

                _append_validation_result(
                    validator.check_meeting_pattern(
                        int(offering.offering_id),
                        meeting_type=mtype,
                        day_of_week=day_value,
                    ),
                    row_index=row_index,
                )

                if timeslot_id is not None:
                    rows = session.query(models.CourseTimeslot).filter(
                        models.CourseTimeslot.course_id == offering.course_id,
                        models.CourseTimeslot.meeting_type == mtype,
                    ).all()
                    if rows:
                        required_ids = {int(r.timeslot_id) for r in rows if bool(r.is_required)}
                        if required_ids:
                            allowed_ids = {int(r.timeslot_id) for r in rows}
                            if any(int(tid) not in allowed_ids for tid in covered_ids):
                                _append_violation('HC16', f"Course {course_code or offering.course_id} not allowed at one or more timeslots for {mtype}", row_index=row_index)
                            elif not any(int(tid) in required_ids for tid in covered_ids):
                                _append_violation('HC16', f"Course {course_code or offering.course_id} must be scheduled in a required timeslot for {mtype}", row_index=row_index)
                else:
                    _append_validation_result(
                        validator.check_course_timeslot_requirement_manual(
                            int(offering.course_id),
                            str(day_value),
                            start_time,
                            end_time,
                            mtype,
                            covered_ids=covered_ids,
                        ),
                        row_index=row_index,
                    )

            entry_violations = all_violations[entry_violation_start:]
            if (
                override_professor_id is not None
                and any(str(item.get('constraint_type') or 'hard').strip().lower() == 'hard' for item in entry_violations)
                and not any(str(item.get('rule_code') or '').strip().upper() == 'SC1' for item in entry_violations)
                and not _has_professor_preference_profile(int(override_professor_id))
            ):
                _, msg, code = validator.build_manual_upload_sc1_fallback_warning(int(override_professor_id))
                if code:
                    _append_violation(str(code), str(msg), row_index=row_index, constraint_type='soft')

    from collections import defaultdict

    def _append_for_entries(rule_code: str, message: str, entries: list[dict[str, object]], *, constraint_type: Optional[str] = None) -> None:
        for entry in entries:
            _append_violation(rule_code, message, row_index=int(entry.get('row_index', 0) or 0), constraint_type=constraint_type)

    by_room_day: dict[tuple[int, str], list[dict[str, object]]] = defaultdict(list)
    by_teacher_day: dict[tuple[str, str], list[dict[str, object]]] = defaultdict(list)
    by_teacher: dict[str, set[str]] = defaultdict(set)
    by_teacher_gap_day: dict[tuple[str, str], list[dict[str, object]]] = defaultdict(list)
    by_section_day: dict[tuple[str, str], list[dict[str, object]]] = defaultdict(list)
    by_local_hc17_group: dict[tuple[str, str, str, str], list[dict[str, object]]] = defaultdict(list)

    for entry in local_entries:
        room_id = entry.get('room_id')
        if room_id is not None:
            by_room_day[(int(room_id), str(entry['day_of_week']))].append(entry)
        teacher_key = str(entry.get('teacher_key', '') or '')
        teacher_gap_key = str(entry.get('teacher_gap_key', '') or '')
        teacher_run_key = teacher_gap_key or teacher_key
        if teacher_run_key:
            by_teacher_day[(teacher_run_key, str(entry['day_of_week']))].append(entry)
            by_teacher[teacher_run_key].add(str(entry['day_of_week']))
        if teacher_gap_key:
            by_teacher_gap_day[(teacher_gap_key, str(entry['day_of_week']))].append(entry)
        by_section_day[(str(entry['section_group']), str(entry['day_of_week']))].append(entry)
        if entry.get('meeting_type') == 'lecture' and entry.get('offering') is None:
            by_local_hc17_group[(
                str(entry.get('course_code') or ''),
                str(entry.get('program_value') or ''),
                str(entry.get('section_id') or ''),
                teacher_key,
            )].append(entry)

    seen_room_pairs: set[tuple[int, int]] = set()
    for (_room_id, day_value), entries in by_room_day.items():
        ordered = sorted(entries, key=lambda x: (x['start_time'], x['end_time'], x['entry_id']))
        for i in range(len(ordered)):
            for j in range(i + 1, len(ordered)):
                a = ordered[i]
                b = ordered[j]
                if b['start_time'] >= a['end_time']:
                    break
                if not validator._times_overlap(a['start_time'], a['end_time'], b['start_time'], b['end_time']):
                    continue
                pair = (min(int(a['entry_id']), int(b['entry_id'])), max(int(a['entry_id']), int(b['entry_id'])))
                if pair in seen_room_pairs:
                    continue
                seen_room_pairs.add(pair)
                room_name = str(getattr(a['room'], 'room_name', '') or getattr(a['room'], 'room_code', '') or a['room_id'])
                msg = f"Room {room_name} conflict on {day_value}: {a['start_time']}-{a['end_time']} vs {b['start_time']}-{b['end_time']}"
                _append_for_entries('HC3', msg, [a, b])

    seen_teacher_pairs: set[tuple[int, int]] = set()
    for (teacher_run_key, day_value), entries in by_teacher_day.items():
        ordered = sorted(entries, key=lambda x: (x['start_time'], x['end_time'], x['entry_id']))
        teacher_label = str(ordered[0].get('teacher_name') or teacher_run_key)
        for i in range(len(ordered)):
            for j in range(i + 1, len(ordered)):
                a = ordered[i]
                b = ordered[j]
                if b['start_time'] >= a['end_time']:
                    break
                if not validator._times_overlap(a['start_time'], a['end_time'], b['start_time'], b['end_time']):
                    continue
                pair = (min(int(a['entry_id']), int(b['entry_id'])), max(int(a['entry_id']), int(b['entry_id'])))
                if pair in seen_teacher_pairs:
                    continue
                seen_teacher_pairs.add(pair)
                msg = f"Teacher {teacher_label} conflict on {day_value}: {a['start_time']}-{a['end_time']} vs {b['start_time']}-{b['end_time']}"
                _append_for_entries('HC2', msg, [a, b])

        for i in range(len(ordered) - 2):
            a, b, c = ordered[i], ordered[i + 1], ordered[i + 2]
            if a['end_time'] == b['start_time'] and b['end_time'] == c['start_time']:
                msg = f"Teacher {teacher_label} has 3 consecutive classes on {day_value}"
                _append_for_entries('HC7', msg, [a, b, c])

    day_idx = {
        'Monday': 1,
        'Tuesday': 2,
        'Wednesday': 3,
        'Thursday': 4,
        'Friday': 5,
        'Saturday': 6,
        'Sunday': 7,
    }
    day_code_map = {
        'Monday': 'M',
        'Tuesday': 'T',
        'Wednesday': 'W',
        'Thursday': 'Th',
        'Friday': 'F',
        'Saturday': 'S',
        'Sunday': 'Su',
    }
    idx_day = {v: k for k, v in day_idx.items()}

    def _pattern_to_day_codes(pattern: str) -> tuple[str, ...]:
        return tuple(re.findall(r'Th|Su|M|T|W|F|S', str(pattern or '')))

    for (_course_code, _program_value, _section_id, _teacher_key), entries in by_local_hc17_group.items():
        if len(entries) not in (2, 3):
            continue
        ordered = sorted(entries, key=lambda x: (day_idx.get(str(x['day_of_week']), 99), x['start_time'], x['entry_id']))
        actual_day_codes = tuple(day_code_map.get(str(entry['day_of_week']), str(entry['day_of_week'])) for entry in ordered)
        distinct_day_codes = tuple(dict.fromkeys(actual_day_codes))
        allowed_day_sets = {
            day_codes
            for pattern in lecture_day_patterns_for_count(len(entries))
            for day_codes in [_pattern_to_day_codes(pattern)]
            if len(day_codes) == len(entries)
        }
        if len(distinct_day_codes) == len(entries) and distinct_day_codes in allowed_day_sets:
            continue

        course_label = str(ordered[0].get('course_code') or 'Unknown')
        section_label = str(ordered[0].get('section_display') or ordered[0].get('section_id') or 'Unknown')
        actual_label = ', '.join(actual_day_codes)
        allowed_label = ', '.join(''.join(pattern) for pattern in sorted(allowed_day_sets)) or 'none'
        msg = (
            f"Lecture meetings for {course_label} {section_label} use invalid day pattern "
            f"({actual_label}); allowed solver patterns for {len(entries)} meetings: {allowed_label}."
        )
        _append_for_entries('HC17', msg, ordered)

    for teacher_run_key, day_values in by_teacher.items():
        teacher_entries = [
            entry
            for entry in local_entries
            if str(entry.get('teacher_gap_key', '') or entry.get('teacher_key', '') or '') == teacher_run_key
        ]
        if not teacher_entries:
            continue
        teacher_label = str(teacher_entries[0].get('teacher_name') or teacher_run_key)
        day_indices = sorted({day_idx[d] for d in day_values if d in day_idx})
        if len(day_indices) > 4:
            excess = len(day_indices) - 4
            msg = (
                f"Teacher {teacher_label} teaches on {len(day_indices)} distinct days "
                f"({', '.join(idx_day.get(i, str(i)) for i in day_indices)}); prefer no more than 4 teaching days (excess: {excess})."
            )
            entries_by_day_index: dict[int, list[dict[str, object]]] = defaultdict(list)
            for entry in teacher_entries:
                try:
                    entry_day_index = int(day_idx.get(str(entry.get('day_of_week') or ''), 0) or 0)
                except Exception:
                    entry_day_index = 0
                if entry_day_index > 0:
                    entries_by_day_index[entry_day_index].append(entry)

            for offset in range(excess):
                target_day_index = int(day_indices[-1 - offset])
                target_entries = entries_by_day_index.get(target_day_index) or teacher_entries
                target_entry = sorted(
                    target_entries,
                    key=lambda item: (
                        int(item.get('row_index', 0) or 0),
                        str(item.get('day_of_week') or ''),
                        str(item.get('start_time') or ''),
                        int(item.get('entry_id', 0) or 0),
                    ),
                )[0]
                _append_violation(
                    'SC6',
                    msg,
                    row_index=int(target_entry.get('row_index', 0) or 0),
                    constraint_type='soft',
                )

        if day_indices:
            present = set(day_indices)
            for missing_idx in range(day_indices[0], day_indices[-1] + 1):
                if missing_idx not in present:
                    msg = (
                        f"Teacher {teacher_label} teaching days are non-consecutive "
                        f"({', '.join(idx_day.get(i, str(i)) for i in day_indices)}); missing day inside span: {idx_day.get(missing_idx, str(missing_idx))}."
                    )
                    _append_violation('SC6', msg, row_index=int(teacher_entries[0].get('row_index', 0) or 0), constraint_type='soft')

    sc5_rule = session.query(models.ViolationRule).filter(models.ViolationRule.rule_code == 'SC5').first()
    sc5_enabled = True
    try:
        if sc5_rule is not None and hasattr(sc5_rule, 'enabled') and bool(getattr(sc5_rule, 'enabled')) is False:
            sc5_enabled = False
    except Exception:
        sc5_enabled = True

    try:
        sc5_max_gap_min = int((os.getenv('SC5_MAX_GAP_MINUTES', '90') or '90').strip())
        sc5_max_gap_min = max(0, sc5_max_gap_min)
    except Exception:
        sc5_max_gap_min = 90

    if sc5_enabled:
        non_blocked_timeslots = session.query(models.Timeslot).filter(models.Timeslot.is_blocked == False).all()  # noqa: E712
        ts_by_id = {
            int(ts.timeslot_id): ts
            for ts in non_blocked_timeslots
            if ts is not None and getattr(ts, 'timeslot_id', None) is not None
        }
        triplets_by_day: dict[str, list[tuple[int, int, int]]] = defaultdict(list)
        for t1, t2, t3 in _build_consecutive_triplets(non_blocked_timeslots):
            ts1 = ts_by_id.get(int(t1))
            if ts1 is None:
                continue
            triplets_by_day[str(ts1.day_of_week)].append((int(t1), int(t2), int(t3)))

        def _fmt_gap_time(value: object) -> str:
            try:
                return value.strftime('%H:%M')
            except Exception:
                return str(value)

        seen_gap_signatures: set[tuple[str, str, int, int, int]] = set()
        for (teacher_gap_key, day_value), entries in by_teacher_gap_day.items():
            occupancy: set[int] = set()
            occupancy_entries: dict[int, list[dict[str, object]]] = defaultdict(list)
            ordered_entries = sorted(entries, key=lambda x: (x['start_time'], x['end_time'], x['entry_id']))
            for entry in ordered_entries:
                covered_ids = [
                    int(tid)
                    for tid in list(entry.get('covered_ids') or [])
                    if int(tid) in ts_by_id
                ]
                if not covered_ids:
                    covered_ids = [
                        int(tid)
                        for tid in validator._find_covering_timeslot_ids_for_interval(
                            str(day_value),
                            entry['start_time'],
                            entry['end_time'],
                            include_blocked=False,
                        )
                        if int(tid) in ts_by_id
                    ]
                for tid in covered_ids:
                    occupancy.add(int(tid))
                    occupancy_entries[int(tid)].append(entry)

            if not occupancy:
                continue

            teacher_label = str(ordered_entries[0].get('teacher_name') or teacher_gap_key)
            for t1, t2, t3 in triplets_by_day.get(str(day_value), []):
                if int(t1) not in occupancy or int(t3) not in occupancy or int(t2) in occupancy:
                    continue

                ts1 = ts_by_id.get(int(t1))
                ts2 = ts_by_id.get(int(t2))
                ts3 = ts_by_id.get(int(t3))
                if ts1 is None or ts2 is None or ts3 is None:
                    continue

                gap_minutes = max(
                    0,
                    (int(ts2.end_time.hour) * 60 + int(ts2.end_time.minute))
                    - (int(ts2.start_time.hour) * 60 + int(ts2.start_time.minute)),
                )
                if gap_minutes <= int(sc5_max_gap_min):
                    continue

                left_entries = occupancy_entries.get(int(t1), [])
                right_entries = occupancy_entries.get(int(t3), [])
                if not left_entries or not right_entries:
                    continue

                signature = (str(teacher_gap_key), str(day_value), int(t1), int(t2), int(t3))
                if signature in seen_gap_signatures:
                    continue
                seen_gap_signatures.add(signature)

                excess = int(gap_minutes) - int(sc5_max_gap_min)
                message = (
                    f"Professor {teacher_label} has a long gap on {day_value} between consecutive classes: "
                    f"occupied {_fmt_gap_time(ts1.start_time)}-{_fmt_gap_time(ts1.end_time)}, "
                    f"idle {_fmt_gap_time(ts2.start_time)}-{_fmt_gap_time(ts2.end_time)} ({int(gap_minutes)} min; max {int(sc5_max_gap_min)} min, excess {int(excess)} min), "
                    f"occupied {_fmt_gap_time(ts3.start_time)}-{_fmt_gap_time(ts3.end_time)}"
                )
                _append_violation('SC5', message, row_index=int(left_entries[0].get('row_index', 0) or 0), constraint_type='soft')

    for (_section_group, day_value), entries in by_section_day.items():
        ordered = sorted(entries, key=lambda x: (x['start_time'], x['end_time'], x['entry_id']))
        section_label = str(ordered[0].get('section_display') or ordered[0].get('section_id') or 'Unknown')
        for i in range(len(ordered) - 2):
            a, b, c = ordered[i], ordered[i + 1], ordered[i + 2]
            if a['end_time'] == b['start_time'] and b['end_time'] == c['start_time']:
                msg = f"Section {section_label} has 3 consecutive classes on {day_value}"
                _append_for_entries('HC8', msg, [a, b, c])

        for i in range(len(ordered) - 1):
            a, b = ordered[i], ordered[i + 1]
            if a['end_time'] == b['start_time'] and a['meeting_type'] == 'lab' and b['meeting_type'] == 'lab':
                msg = f"Two consecutive lab classes for Section {section_label} on {day_value}"
                _append_for_entries('HC9', msg, [a, b])

            a_minutes = (a['end_time'].hour * 60 + a['end_time'].minute) - (a['start_time'].hour * 60 + a['start_time'].minute)
            b_minutes = (b['end_time'].hour * 60 + b['end_time'].minute) - (b['start_time'].hour * 60 + b['start_time'].minute)
            if a['end_time'] == b['start_time'] and a_minutes == 180 and b_minutes == 180:
                msg = f"Section {section_label} has two consecutive 3-hour classes on {day_value}"
                _append_for_entries('HC20', msg, [a, b])

    for payload in sc2_buckets.values():
        units_by_key = {
            str(key): int(value or 0)
            for key, value in dict(payload.get('units_by_key') or {}).items()
        }
        total_units = sum(units_by_key.values())
        max_units = int(payload.get('max_units', 27) or 27)
        if total_units <= max_units:
            continue

        overflow_count = 0
        running_units = 0
        for unit_key in sorted(units_by_key.keys()):
            running_units += int(units_by_key.get(unit_key, 0) or 0)
            if running_units > int(max_units):
                overflow_count += 1
        if overflow_count <= 0:
            overflow_count = 1

        display_name = str(payload.get('display_name') or 'Unknown').strip() or 'Unknown'
        _append_violation(
            'SC2',
            f"{display_name} total teaching pay units {total_units} exceeds {max_units}",
            row_index=int(payload.get('row_index', 0) or 0) or None,
            constraint_type='soft',
            extra_fields={
                'sc2_overflow_count': int(overflow_count),
                'sc2_total_units': int(total_units),
                'sc2_cap_units': int(max_units),
            },
        )

    hard_count = sum(1 for v in all_violations if str(v.get('constraint_type', 'hard')).strip().lower() == 'hard')
    soft_count = sum(1 for v in all_violations if str(v.get('constraint_type', 'hard')).strip().lower() == 'soft')
    total_penalty_points = 0
    for violation in all_violations:
        _, penalty = _rule_meta(str(violation.get('rule_code', '') or ''))
        penalty_override = violation.get('penalty_points_override', None)
        if penalty_override is not None:
            total_penalty_points += int(penalty_override or 0)
            continue
        multiplier = int(violation.get('penalty_multiplier', 1) or 1)
        total_penalty_points += int(penalty) * max(1, multiplier)

    return {
        'violations': all_violations,
        'hard_count': hard_count,
        'soft_count': soft_count,
        'total_penalty_points': int(total_penalty_points),
        'entries_evaluated': len(local_entries),
    }


def _get_upload_counts_with_local_fallback(
    upload: models.ManualScheduleUpload,
    session,
    force_local_report: bool = False,
) -> tuple[int, int, dict | None]:
    """Get violation counts, optionally forcing a fresh local computation.

    Returns ``(hard_count, soft_count, local_report_or_none)``.
    """
    if not force_local_report:
        cached_local_report = _get_cached_upload_local_report(getattr(upload, 'upload_id', None))
        if cached_local_report is not None:
            return (
                int(cached_local_report.get('hard_count', 0) or 0),
                int(cached_local_report.get('soft_count', 0) or 0),
                cached_local_report,
            )

        persisted_report = _get_sufficient_persisted_upload_report(upload, session)
        if persisted_report is not None:
            return (
                int(persisted_report.get('hard_count', 0) or 0),
                int(persisted_report.get('soft_count', 0) or 0),
                persisted_report,
            )

        cached_counts, cached_total, stored_total, _, stored_penalty = _get_upload_summary_expectations(upload)
        if cached_counts != (None, None):
            # Keep the fast cached path when totals are already complete, but
            # rebuild if counts exist without usable total/penalty fields.
            if cached_total <= 0 or (stored_total > 0 and stored_penalty > 0):
                return (cached_counts[0], cached_counts[1], None)

    report = _get_or_build_upload_local_report(upload, session, refresh=force_local_report)
    return (report['hard_count'], report['soft_count'], report)


def _get_manual_upload_skipped_constraints() -> list[dict[str, str]]:
    return [
        {
            'rule_code': 'HC10',
            'label': 'Professor mastery',
            'applies_when': 'Always skipped in manual upload',
            'reason': 'CSV-first manual evaluation does not penalize historical uploads using current offering mastery metadata.',
        },
        {
            'rule_code': 'HC14',
            'label': 'Professor lock enforcement',
            'applies_when': 'Always skipped in manual upload',
            'reason': 'Manual uploads are not penalized by current offering professor-lock metadata.',
        },
        {
            'rule_code': 'HC2',
            'label': 'Professor overlap',
            'applies_when': 'Skipped only for rows whose uploaded teacher cannot be resolved to a DB professor',
            'reason': 'Those cases fall back to name-based overlap checks instead of professor-id matching.',
        },
        {
            'rule_code': 'HC13',
            'label': 'Professor availability',
            'applies_when': 'Skipped only for rows whose uploaded teacher cannot be resolved to a DB professor',
            'reason': 'Manual uploads should not apply the offering-assigned professor availability rules to a different unresolved uploaded teacher.',
        },
        {
            'rule_code': 'SC1',
            'label': 'Professor preferred timeslot',
            'applies_when': 'Skipped only for rows whose uploaded teacher cannot be resolved to a DB professor',
            'reason': 'Manual uploads should not apply the offering-assigned professor preference profile to a different unresolved uploaded teacher.',
        },
        {
            'rule_code': 'HC15',
            'label': 'Offering room/timeslot locks',
            'applies_when': 'Skipped for rows with no exact offering match in the current DB snapshot',
            'reason': 'Offering-level lock checks require an exact matched offering.',
        },
        {
            'rule_code': 'HC16',
            'label': 'Course timeslot requirement',
            'applies_when': 'Skipped for rows with no exact offering match in the current DB snapshot',
            'reason': 'Course timeslot requirements are validated only when an exact offering and course context is available.',
        },
        {
            'rule_code': 'CR1',
            'label': 'Allowed room policy',
            'applies_when': 'Skipped for rows with no exact offering match in the current DB snapshot',
            'reason': 'Allowed-room policy checks depend on the matched offering and course context.',
        },
        {
            'rule_code': 'CR2',
            'label': 'Preferred room policy',
            'applies_when': 'Skipped for rows with no exact offering match in the current DB snapshot',
            'reason': 'Preferred-room policy checks depend on the matched offering and course context.',
        },
    ]


def _get_manual_upload_metric_rule_penalty_sum(session) -> int:
    rules = session.query(models.ViolationRule).all()
    return sum_thesis_rule_penalty_points(rules)


def _count_hard_affected_entries(report: dict) -> int:
    affected_entries: set[tuple[str, int]] = set()
    anonymous_hard_violations = 0

    for violation in list(report.get('violations', []) or []):
        if str(violation.get('constraint_type') or 'hard').strip().lower() != 'hard':
            continue

        identity: tuple[str, int] | None = None
        for field_name in ('row_index', 'schedule_id', 'generated_schedule_id', 'entry_id'):
            try:
                field_value = int(violation.get(field_name, 0) or 0)
            except Exception:
                field_value = 0
            if field_value > 0:
                identity = (field_name, field_value)
                break

        if identity is None:
            anonymous_hard_violations += 1
            continue

        affected_entries.add(identity)

    return len(affected_entries) + anonymous_hard_violations


def _count_processable_upload_raw_rows(
    raw_rows: Optional[list[models.ManualScheduleRawRow]],
) -> int:
    if not raw_rows:
        return 0

    processable = 0
    for raw_row in raw_rows:
        status = str(getattr(raw_row, 'validation_status', '') or '').strip().lower()
        if status in {'pass', 'reconstructed'}:
            processable += 1
            continue
        if not status and bool(getattr(raw_row, 'is_valid', False)):
            processable += 1
    return int(processable)


def _normalized_time_label(value: object) -> str:
    parsed = None
    if isinstance(value, time):
        parsed = value
    else:
        try:
            parsed = _parse_time_value(value)
        except Exception:
            parsed = None
    if parsed is not None:
        return parsed.strftime('%H:%M')
    return _normalize_text(value)


def _build_upload_row_match_keys(
    *,
    course_code: object,
    section_id: object,
    day_of_week: object,
    start_time: object,
    end_time: object,
    meeting_type: object,
    room_code: object = None,
    teacher_name: object = None,
) -> list[tuple[str, ...]]:
    course_key = _normalize_text(course_code)
    section_key = _normalize_text(_normalize_section_value(section_id) or section_id)
    day_key = _normalize_text(day_of_week)
    start_key = _normalized_time_label(start_time)
    end_key = _normalized_time_label(end_time)
    meeting_key = _normalize_text(meeting_type)
    room_key = _normalize_text(room_code)
    teacher_key = _normalize_text(_normalize_teacher_name(teacher_name))

    base = (course_key, section_key, day_key, start_key, end_key, meeting_key)
    return [
        base + (room_key, teacher_key),
        base + (room_key,),
        base + (teacher_key,),
        base,
    ]


def _build_upload_schedule_row_index_lookup(
    raw_rows: Optional[list[models.ManualScheduleRawRow]],
) -> tuple[dict[int, int], dict[tuple[str, ...], int]]:
    if not raw_rows:
        return ({}, {})

    by_generated_schedule_id: dict[int, int] = {}
    composite_candidates: dict[tuple[str, ...], set[int]] = {}

    for raw_row in raw_rows:
        try:
            row_index = int(getattr(raw_row, 'row_index', 0) or 0)
        except Exception:
            row_index = 0
        if row_index <= 0:
            continue

        try:
            generated_schedule_id = int(getattr(raw_row, 'generated_schedule_id', 0) or 0)
        except Exception:
            generated_schedule_id = 0
        if generated_schedule_id > 0 and generated_schedule_id not in by_generated_schedule_id:
            by_generated_schedule_id[generated_schedule_id] = row_index

        try:
            days = _expand_day_value(getattr(raw_row, 'day', ''))
            start_time = _parse_time_value(getattr(raw_row, 'time_from', None))
            end_time = _parse_time_value(getattr(raw_row, 'time_to', None))
            meeting_type = _infer_meeting_type(
                getattr(raw_row, 'lec_units', None),
                getattr(raw_row, 'lab_units', None),
                start_time,
                end_time,
            )
        except Exception:
            continue
        if not days or start_time is None or end_time is None or meeting_type not in {'lecture', 'lab'}:
            continue

        for day_value in days:
            for key in _build_upload_row_match_keys(
                course_code=getattr(raw_row, 'subject_code', None),
                section_id=getattr(raw_row, 'section', None),
                day_of_week=day_value,
                start_time=start_time,
                end_time=end_time,
                meeting_type=meeting_type,
                room_code=getattr(raw_row, 'room', None),
                teacher_name=getattr(raw_row, 'teacher', None),
            ):
                composite_candidates.setdefault(key, set()).add(row_index)

    resolved_composite = {
        key: next(iter(row_indexes))
        for key, row_indexes in composite_candidates.items()
        if len(row_indexes) == 1
    }
    return (by_generated_schedule_id, resolved_composite)


def _count_hard_affected_rows_from_report(
    report: dict,
    raw_rows: Optional[list[models.ManualScheduleRawRow]],
) -> int:
    if not raw_rows:
        return _count_hard_affected_entries(report)

    schedule_row_lookup, composite_lookup = _build_upload_schedule_row_index_lookup(raw_rows)
    affected_row_indexes: set[int] = set()
    anonymous_hard_violations = 0

    for violation in list(report.get('violations', []) or []):
        if str(violation.get('constraint_type') or 'hard').strip().lower() != 'hard':
            continue

        try:
            explicit_row_index = int(violation.get('row_index', 0) or 0)
        except Exception:
            explicit_row_index = 0
        if explicit_row_index > 0:
            affected_row_indexes.add(explicit_row_index)
            continue

        try:
            schedule_id = int(violation.get('schedule_id', 0) or 0)
        except Exception:
            schedule_id = 0
        mapped_row_index = schedule_row_lookup.get(schedule_id)
        if mapped_row_index is None:
            for key in _build_upload_row_match_keys(
                course_code=violation.get('course_code', None),
                section_id=violation.get('section_id', None),
                day_of_week=violation.get('day_of_week', None),
                start_time=violation.get('start_time', None),
                end_time=violation.get('end_time', None),
                meeting_type=violation.get('meeting_type', None),
                room_code=violation.get('room_code', None),
                teacher_name=(
                    violation.get('teacher_name', None)
                    or violation.get('professor_name', None)
                ),
            ):
                mapped_row_index = composite_lookup.get(key)
                if mapped_row_index is not None:
                    break

        if mapped_row_index is not None:
            affected_row_indexes.add(int(mapped_row_index))
        else:
            anonymous_hard_violations += 1

    return len(affected_row_indexes) + anonymous_hard_violations


def _build_manual_upload_metrics(
    upload: models.ManualScheduleUpload,
    report: dict,
    session,
    raw_rows: Optional[list[models.ManualScheduleRawRow]] = None,
) -> dict:
    evaluation_mode, completeness_score, _ = _resolve_upload_evaluation_fields(upload)
    similarity_score = _resolve_upload_similarity_score(upload)
    schedule_count = int(report.get('entries_evaluated', 0) or 0)
    raw_row_count = _count_processable_upload_raw_rows(raw_rows)
    evaluated_count = int(schedule_count or raw_row_count)
    hard_count = int(report.get('hard_count', 0) or 0)
    soft_count = int(report.get('soft_count', 0) or 0)
    hard_affected_entries = min(
        evaluated_count,
        max(0, _count_hard_affected_rows_from_report(report, raw_rows)),
    )
    total_penalty_points = int(report.get('total_penalty_points', 0) or 0)
    max_penalty_points = int(evaluated_count * _get_manual_upload_metric_rule_penalty_sum(session))
    csr = compute_constraint_satisfaction_rate(
        evaluated_count=evaluated_count,
        hard_violation_count=hard_count,
        total_penalty_points=total_penalty_points,
        max_penalty_points=max_penalty_points,
    )

    return {
        'schedule_count': evaluated_count,
        'total_penalty_points': total_penalty_points,
        'max_penalty_points': max_penalty_points,
        'points': max(0, int(max_penalty_points - total_penalty_points)),
        'csr': float(csr),
        'hard_violation_count': hard_count,
        'hard_affected_entry_count': int(hard_affected_entries),
        'soft_violation_count': soft_count,
        'completeness_score': float(completeness_score),
        'similarity_score': similarity_score,
        'evaluation_mode': evaluation_mode,
        'has_hard_violations': hard_count > 0,
    }


def _build_persisted_upload_violation_report(upload_id: int, session) -> dict:
    schedules = (
        session.query(models.GeneratedSchedule)
        .filter(models.GeneratedSchedule.upload_id == upload_id)
        .all()
    )
    if not schedules:
        return {
            'violations': [],
            'hard_count': 0,
            'soft_count': 0,
            'total_penalty_points': 0,
            'entries_evaluated': 0,
        }

    schedule_ids = [
        int(getattr(schedule, 'schedule_id', 0) or 0)
        for schedule in schedules
        if int(getattr(schedule, 'schedule_id', 0) or 0) > 0
    ]
    if not schedule_ids:
        return {
            'violations': [],
            'hard_count': 0,
            'soft_count': 0,
            'total_penalty_points': 0,
            'entries_evaluated': len(schedules),
        }

    persisted_rows = (
        session.query(models.ScheduleViolation, models.ViolationRule, models.GeneratedSchedule)
        .join(models.ViolationRule, models.ScheduleViolation.rule_id == models.ViolationRule.rule_id)
        .join(models.GeneratedSchedule, models.ScheduleViolation.schedule_id == models.GeneratedSchedule.schedule_id)
        .filter(models.ScheduleViolation.schedule_id.in_(schedule_ids))
        .order_by(models.ScheduleViolation.violation_id.asc())
        .all()
    )
    if not persisted_rows:
        return {
            'violations': [],
            'hard_count': 0,
            'soft_count': 0,
            'total_penalty_points': 0,
            'entries_evaluated': len(schedules),
        }

    sc2_by_prof_off_ids: dict[int, set[int]] = {}
    for schedule in schedules:
        offering = getattr(schedule, 'offering', None)
        if offering is None or getattr(offering, 'offering_id', None) is None:
            continue
        prof_id = getattr(schedule, 'professor_id_snapshot', None)
        if prof_id is None:
            prof_id = getattr(offering, 'professor_id', None)
        if prof_id is None:
            continue
        sc2_by_prof_off_ids.setdefault(int(prof_id), set()).add(int(offering.offering_id))

    sc2_prof_totals: dict[int, int] = {}
    sc2_prof_caps: dict[int, int] = {}
    sc2_prof_names: dict[int, str] = {}
    sc2_prof_overflow_counts: dict[int, int] = {}
    sc2_units_by_off_id: dict[int, int] = {}

    if sc2_by_prof_off_ids:
        offering_ids = sorted({off_id for off_ids in sc2_by_prof_off_ids.values() for off_id in off_ids})
        offerings = (
            session.query(models.CourseOffering)
            .filter(models.CourseOffering.offering_id.in_(offering_ids))
            .all()
        )
        offerings_by_id = {int(off.offering_id): off for off in offerings if getattr(off, 'offering_id', None) is not None}

        prof_ids = sorted(sc2_by_prof_off_ids.keys())
        professors = (
            session.query(models.Professor)
            .filter(models.Professor.professor_id.in_(prof_ids))
            .all()
        )
        professors_by_id = {int(prof.professor_id): prof for prof in professors if getattr(prof, 'professor_id', None) is not None}

        for prof_id, off_ids in sc2_by_prof_off_ids.items():
            total_units = 0
            for off_id in off_ids:
                offering = offerings_by_id.get(int(off_id))
                course = getattr(offering, 'course', None) if offering is not None else None
                pay_units = getattr(course, 'pay_units', None) if course is not None else None
                if pay_units is None:
                    pay_units = getattr(course, 'units', 0) if course is not None else 0
                units = int(pay_units or 0)
                total_units += units
                sc2_units_by_off_id[int(off_id)] = units

            prof = professors_by_id.get(int(prof_id))
            lname = str(getattr(prof, 'last_name', '') or '').strip() if prof is not None else ''
            fname = str(getattr(prof, 'first_name', '') or '').strip() if prof is not None else ''
            name = f"{lname}, {fname}".strip(', ').strip() or lname or fname or 'Unknown'
            try:
                cap = int(getattr(prof, 'max_teaching_units', 27) or 27) if prof is not None else 27
            except Exception:
                cap = 27

            sc2_prof_totals[int(prof_id)] = int(total_units)
            sc2_prof_caps[int(prof_id)] = int(cap)
            sc2_prof_names[int(prof_id)] = name

        for prof_id, off_ids in sc2_by_prof_off_ids.items():
            cap = int(sc2_prof_caps.get(int(prof_id), 27) or 27)
            running_units = 0
            overflow_count = 0
            for off_id in sorted({int(value) for value in (off_ids or set())}):
                running_units += int(sc2_units_by_off_id.get(int(off_id), 0) or 0)
                if running_units > cap:
                    overflow_count += 1
            if int(sc2_prof_totals.get(int(prof_id), 0) or 0) > cap and overflow_count <= 0:
                overflow_count = 1
            sc2_prof_overflow_counts[int(prof_id)] = int(overflow_count)

    violations: list[dict[str, object]] = []
    hard_count = 0
    soft_count = 0
    total_penalty_points = 0

    for schedule_violation, rule, schedule in persisted_rows:
        rule_code = str(getattr(rule, 'rule_code', '') or '').strip().upper()
        constraint_type = str(getattr(rule, 'constraint_type', 'hard') or 'hard').strip().lower() or 'hard'
        violation_details = str(getattr(schedule_violation, 'violation_details', '') or '')
        penalty_points = int(getattr(rule, 'penalty_points', 0) or 0)
        extra_fields: dict[str, object] = {}
        offering = getattr(schedule, 'offering', None)
        room = getattr(schedule, 'room', None)

        course_code = str(
            getattr(schedule, 'course_code_snapshot', None)
            or (getattr(getattr(offering, 'course', None), 'course_code', None) if offering is not None else None)
            or ''
        ).strip() or None
        section_id = str(
            getattr(schedule, 'section_id_snapshot', None)
            or (getattr(offering, 'section_id', None) if offering is not None else None)
            or ''
        ).strip() or None
        room_code = str(getattr(room, 'room_code', '') or '').strip() or None
        teacher_name = str(getattr(schedule, 'professor_name_snapshot', '') or '').strip() or None
        day_of_week = str(getattr(schedule, 'day_of_week', '') or '').strip() or None
        start_label = (
            schedule.start_time.strftime('%H:%M')
            if getattr(schedule, 'start_time', None) is not None
            else None
        )
        end_label = (
            schedule.end_time.strftime('%H:%M')
            if getattr(schedule, 'end_time', None) is not None
            else None
        )
        meeting_type = str(getattr(schedule, 'meeting_type', '') or '').strip().lower() or None

        if rule_code == 'SC2':
            prof_id = getattr(schedule, 'professor_id_snapshot', None)
            if prof_id is None and offering is not None:
                prof_id = getattr(offering, 'professor_id', None)
            if prof_id is not None:
                prof_key = int(prof_id)
                total_units = int(sc2_prof_totals.get(prof_key, 0) or 0)
                cap_units = int(sc2_prof_caps.get(prof_key, 27) or 27)
                overflow_count = int(sc2_prof_overflow_counts.get(prof_key, 1) or 1)
                name = str(sc2_prof_names.get(prof_key) or 'Unknown')
                violation_details = f"{name} total teaching pay units {total_units} exceeds {cap_units}"
                # Do NOT multiply penalty_points by overflow_count here.
                # get_solver_run_violations uses base penalty per SC2 violation,
                # so we stay consistent to avoid total mismatches.
                extra_fields.update({
                    'sc2_overflow_count': int(overflow_count),
                    'sc2_total_units': int(total_units),
                    'sc2_cap_units': int(cap_units),
                })

        if constraint_type == 'hard':
            hard_count += 1
        else:
            soft_count += 1
        total_penalty_points += int(penalty_points)

        violations.append({
            'schedule_id': int(getattr(schedule, 'schedule_id', 0) or 0) or None,
            'rule_code': rule_code,
            'violation_details': violation_details,
            'constraint_type': constraint_type,
            'row_index': None,
            'penalty_points_override': int(penalty_points),
            'course_code': course_code,
            'section_id': section_id,
            'room_code': room_code,
            'teacher_name': teacher_name,
            'day_of_week': day_of_week,
            'start_time': start_label,
            'end_time': end_label,
            'meeting_type': meeting_type,
            **extra_fields,
        })

    return {
        'violations': violations,
        'hard_count': int(hard_count),
        'soft_count': int(soft_count),
        'total_penalty_points': int(total_penalty_points),
        'entries_evaluated': len(schedules),
    }


router = APIRouter()

UPLOAD_DIRECTORY = os.getenv("UPLOAD_DIRECTORY", "./uploads")
Path(UPLOAD_DIRECTORY).mkdir(exist_ok=True)

LEGACY_REQUIRED_COLUMNS = [
    'course_code', 'professor_id', 'room_code', 'day_of_week',
    'start_time', 'end_time', 'meeting_type'
]

MANUAL_CHECKER_REQUIRED_HEADERS = [
    'Program', 'Year Level', 'SUBJ_CODE', 'SECTION', 'SUBJECT_TITLE',
    'PAY_UNITS', 'LEC', 'LAB', 'DAY', 'TIMEFROM', 'TIMETO',
    'ROOM', 'TEACHER', 'NO_OF_ENLISTED'
]

MANUAL_CHECKER_HEADER_ALIASES = {
    'PROGRAM': 'Program',
    'YEARLEVEL': 'Year Level',
    'SUBJCODE': 'SUBJ_CODE',
    'SECTION': 'SECTION',
    'SUBJECTTITLE': 'SUBJECT_TITLE',
    'PAYUNIT': 'PAY_UNITS',
    'PAYUNITS': 'PAY_UNITS',
    'LEC': 'LEC',
    'LAB': 'LAB',
    'DAY': 'DAY',
    'TIMEFROM': 'TIMEFROM',
    'TIMETO': 'TIMETO',
    'ROOM': 'ROOM',
    'TEACHER': 'TEACHER',
    'NOOFENLISTED': 'NO_OF_ENLISTED',
}


def _normalize_header_name(value: object) -> str:
    return ''.join(ch for ch in str(value or '').upper() if ch.isalnum())


def _canonicalize_manual_checker_headers(df):
    rename_map = {}
    existing = set(df.columns)
    for col in df.columns:
        normalized = _normalize_header_name(col)
        canonical = MANUAL_CHECKER_HEADER_ALIASES.get(normalized)
        if canonical and canonical not in existing:
            rename_map[col] = canonical
            existing.add(canonical)

    if rename_map:
        df = df.rename(columns=rename_map)
    return df


def _build_invalid_header_detail(original_headers: list[object], normalized_headers: list[object]) -> str:
    manual_missing = [col for col in MANUAL_CHECKER_REQUIRED_HEADERS if col not in normalized_headers]
    legacy_missing = [col for col in LEGACY_REQUIRED_COLUMNS if col not in normalized_headers]

    manual_match_count = len(MANUAL_CHECKER_REQUIRED_HEADERS) - len(manual_missing)
    legacy_match_count = len(LEGACY_REQUIRED_COLUMNS) - len(legacy_missing)

    preferred_label = 'manual-checker' if manual_match_count >= legacy_match_count else 'legacy'
    preferred_missing = manual_missing if preferred_label == 'manual-checker' else legacy_missing

    if preferred_label == 'manual-checker':
        allowed_headers = {_normalize_header_name(col) for col in MANUAL_CHECKER_REQUIRED_HEADERS}
        allowed_headers.update(MANUAL_CHECKER_HEADER_ALIASES.keys())
    else:
        allowed_headers = {_normalize_header_name(col) for col in LEGACY_REQUIRED_COLUMNS}

    unexpected_headers: list[str] = []
    for col in normalized_headers:
        text = str(col or '').strip()
        if text and _normalize_header_name(text) not in allowed_headers:
            unexpected_headers.append(text)

    received_headers = [str(col).strip() for col in original_headers if str(col or '').strip()]

    details = [f'Invalid file headers. This file does not match the {preferred_label} upload format.']
    if preferred_missing:
        details.append(f"Missing {preferred_label} headers: {', '.join(preferred_missing)}.")
    if unexpected_headers:
        details.append(f"Unexpected headers: {', '.join(unexpected_headers)}.")
    details.append(f"Received headers: {', '.join(received_headers) if received_headers else '(none)'}.")
    return ' '.join(details)


def _normalize_text(value: object) -> str:
    return ''.join(ch for ch in str(value or '').upper() if ch.isalnum())


def _is_blank_cell(value: object) -> bool:
    if value is None:
        return True
    try:
        if pd is not None and bool(pd.isna(value)):
            return True
    except Exception:
        pass
    text = str(value).strip()
    return text == '' or text.lower() == 'nan'


def _cell_text(value: object) -> str:
    if _is_blank_cell(value):
        return ''
    text = str(value).strip()
    return re.sub(r'^\*+\s*', '', text).strip()


def _resolve_department_by_program(
    db: Session,
    value: object,
    *,
    departments: Optional[list[models.Department]] = None,
) -> Optional[models.Department]:
    text = _cell_text(value)
    if not text:
        return None

    normalized = _normalize_text(text)
    lookup_keys = {normalized}
    if normalized.startswith('BS') and len(normalized) > 2:
        lookup_keys.add(normalized[2:])

    department_rows = departments if departments is not None else db.query(models.Department).all()
    for department in department_rows:
        candidate_keys = {
            _normalize_text(getattr(department, 'department_id', '') or ''),
            _normalize_text(getattr(department, 'department_code', '') or ''),
            _normalize_text(getattr(department, 'department_name', '') or ''),
        }
        if lookup_keys.intersection(candidate_keys):
            return department
    return None


def _query_upload_row_offerings(
    db: Session,
    course_code: str,
    section_id: str,
    academic_year: int,
    semester: int,
    program_value: object,
    *,
    allow_fallback: bool = True,
    departments: Optional[list[models.Department]] = None,
) -> tuple[list[models.CourseOffering], bool, Optional[models.Department], Optional[str]]:
    program_text = _cell_text(program_value)
    department = _resolve_department_by_program(db, program_text, departments=departments) if program_text else None
    if program_text and department is None:
        return [], False, None, f"Program '{program_text}' not found in departments"

    course_code_text = str(course_code or '').strip()
    candidate_course_codes: list[str] = []
    if course_code_text:
        candidate_course_codes.append(course_code_text)
    if department is not None and course_code_text:
        department_code = str(getattr(department, 'department_code', '') or '').strip().upper()
        if department_code:
            suffixed_code = f"{course_code_text}-{department_code}"
            if suffixed_code not in candidate_course_codes:
                candidate_course_codes.append(suffixed_code)

    base_query = db.query(models.CourseOffering).join(
        models.Course,
        models.CourseOffering.course_id == models.Course.course_id,
    ).filter(
        models.Course.course_code.in_(candidate_course_codes),
        models.CourseOffering.section_id == section_id,
    )
    if department is not None:
        base_query = base_query.filter(models.CourseOffering.department_id == department.department_id)

    offerings = base_query.filter(
        models.CourseOffering.academic_year == academic_year,
        models.CourseOffering.semester == semester,
    ).all()
    used_fallback_offering = False
    if not offerings and allow_fallback:
        used_fallback_offering = True
        offerings = base_query.order_by(
            models.CourseOffering.academic_year.desc(),
            models.CourseOffering.semester.desc(),
            models.CourseOffering.offering_id.desc(),
        ).all()

    return offerings, used_fallback_offering, department, None


def _normalize_teacher_name(value: object) -> str:
    text = _cell_text(value)
    if not text:
        return ''
    return re.sub(r'^\*+\s*', '', text).strip()


def _parse_time_value(raw: object):
    from datetime import time as time_type

    text = _cell_text(raw).upper().replace(' ', '')
    if not text:
        raise ValueError('Empty time value')

    text = text.replace('NN', 'PM').replace('MN', 'AM')
    if text.endswith('AM') or text.endswith('PM'):
        suffix = text[-2:]
        core = text[:-2]
        hhmm = core.split(':')
        if len(hhmm) < 2:
            raise ValueError(f'Invalid time format: {raw}')
        hour = int(hhmm[0])
        minute = int(hhmm[1])
        if suffix == 'AM':
            if hour == 12:
                hour = 0
        else:
            if hour != 12:
                hour += 12
        return time_type(hour, minute)

    simple_match = re.fullmatch(r'(\d{1,2}):(\d{1,2})(?::(\d{1,2}))?', text)
    if simple_match:
        hour = int(simple_match.group(1))
        minute = int(simple_match.group(2))
        second = int(simple_match.group(3) or 0)
        return time_type(hour, minute, second)

    # 24-hour fallback (HH:MM or HH:MM:SS)
    return time_type.fromisoformat(text)


def _expand_day_value(raw: object) -> List[str]:
    text = _cell_text(raw).upper().replace(' ', '')
    if not text:
        return []

    exact = {
        'MONDAY': ['Monday'],
        'TUESDAY': ['Tuesday'],
        'WEDNESDAY': ['Wednesday'],
        'THURSDAY': ['Thursday'],
        'FRIDAY': ['Friday'],
        'SATURDAY': ['Saturday'],
        'SUNDAY': ['Sunday'],
        'MON': ['Monday'],
        'TUE': ['Tuesday'],
        'WED': ['Wednesday'],
        'THU': ['Thursday'],
        'FRI': ['Friday'],
        'SAT': ['Saturday'],
        'SUN': ['Sunday'],
        'M': ['Monday'],
        'T': ['Tuesday'],
        'W': ['Wednesday'],
        'TH': ['Thursday'],
        'F': ['Friday'],
        'S': ['Saturday'],
        'MW': ['Monday', 'Wednesday'],
        'M/W': ['Monday', 'Wednesday'],
        'M-W': ['Monday', 'Wednesday'],
        'TTH': ['Tuesday', 'Thursday'],
        'T/TH': ['Tuesday', 'Thursday'],
        'T-TH': ['Tuesday', 'Thursday'],
        'TUE/THU': ['Tuesday', 'Thursday'],
        'TUE-THU': ['Tuesday', 'Thursday'],
        'THS': ['Thursday', 'Saturday'],
        'TH/S': ['Thursday', 'Saturday'],
        'TH-S': ['Thursday', 'Saturday'],
        'THU/SAT': ['Thursday', 'Saturday'],
        'THU-SAT': ['Thursday', 'Saturday'],
        'FSA': ['Friday', 'Saturday'],
        'F/S': ['Friday', 'Saturday'],
        'F-S': ['Friday', 'Saturday'],
        'FRI/SAT': ['Friday', 'Saturday'],
        'FRI-SAT': ['Friday', 'Saturday'],
    }
    if text in exact:
        return exact[text]

    if re.search(r'[^A-Z]', text):
        token_map = {
            'MONDAY': 'Monday',
            'MON': 'Monday',
            'M': 'Monday',
            'TUESDAY': 'Tuesday',
            'TUES': 'Tuesday',
            'TUE': 'Tuesday',
            'TU': 'Tuesday',
            'T': 'Tuesday',
            'WEDNESDAY': 'Wednesday',
            'WED': 'Wednesday',
            'W': 'Wednesday',
            'THURSDAY': 'Thursday',
            'THURS': 'Thursday',
            'THU': 'Thursday',
            'TH': 'Thursday',
            'FRIDAY': 'Friday',
            'FRI': 'Friday',
            'F': 'Friday',
            'SATURDAY': 'Saturday',
            'SAT': 'Saturday',
            'SA': 'Saturday',
            'S': 'Saturday',
            'SUNDAY': 'Sunday',
            'SUN': 'Sunday',
            'SU': 'Sunday',
        }
        parts = [part for part in re.split(r'[^A-Z]+', text) if part]
        if parts:
            days = [token_map[part] for part in parts if part in token_map]
            if len(days) == len(parts):
                return list(dict.fromkeys(days))

    # Generic token scan fallback (supports variants like MWF, TTH, etc.)
    tokens = []
    i = 0
    while i < len(text):
        if text.startswith('TH', i):
            tokens.append('TH')
            i += 2
            continue
        ch = text[i]
        if ch in {'M', 'T', 'W', 'F', 'S'}:
            tokens.append(ch)
        i += 1

    token_map = {
        'M': 'Monday',
        'T': 'Tuesday',
        'W': 'Wednesday',
        'TH': 'Thursday',
        'F': 'Friday',
        'S': 'Saturday',
    }
    days = [token_map[t] for t in tokens if t in token_map]
    return list(dict.fromkeys(days))


def _infer_meeting_type(lec_value: object, lab_value: object, start_time, end_time) -> str:
    def _to_num(v: object) -> float:
        try:
            return float(v)
        except Exception:
            return 0.0

    lec = _to_num(lec_value)
    lab = _to_num(lab_value)

    if lab > 0 and lec <= 0:
        return 'lab'
    if lec > 0 and lab <= 0:
        return 'lecture'

    # If both are present, infer from scheduled duration.
    start_minutes = start_time.hour * 60 + start_time.minute
    end_minutes = end_time.hour * 60 + end_time.minute
    duration = end_minutes - start_minutes
    return 'lab' if duration >= 150 else 'lecture'


def _parse_pay_units_value(raw: object) -> Optional[int]:
    text = _cell_text(raw)
    if not text:
        return None
    try:
        value = float(text)
    except Exception:
        return None
    if value <= 0:
        return None
    return int(round(value))


def _derive_pay_units_from_lec_lab(lec_value: object, lab_value: object) -> Optional[int]:
    def _to_num(v: object) -> float:
        text = _cell_text(v)
        if not text:
            return 0.0
        try:
            return float(text)
        except Exception:
            return 0.0

    lec = _to_num(lec_value)
    lab = _to_num(lab_value)
    total = lec + lab
    if total <= 0:
        return None
    return int(round(total))


def _resolve_professor_by_teacher_name(
    db: Session,
    teacher_name: str,
    *,
    candidates: Optional[list[models.Professor]] = None,
    preferred_department_ids: Optional[set[str]] = None,
) -> Optional[models.Professor]:
    teacher_name = _normalize_teacher_name(teacher_name)
    normalized = _normalize_text(teacher_name)
    if not normalized:
        return None

    preferred_departments = {
        str(value or '').strip()
        for value in (preferred_department_ids or set())
        if str(value or '').strip()
    }

    raw = str(teacher_name or '').strip()
    last_token = ''
    first_token = ''
    try:
        if ',' in raw:
            last_part, first_part = raw.split(',', 1)
            last_token = _normalize_text(last_part)
            first_token = _normalize_text((first_part or '').strip().split(' ')[0])
        else:
            parts = [p for p in raw.split(' ') if p]
            if parts:
                first_token = _normalize_text(parts[0])
                last_token = _normalize_text(parts[-1])
    except Exception:
        last_token = ''
        first_token = ''

    professor_rows = candidates if candidates is not None else db.query(models.Professor).all()
    exact_matches: list[models.Professor] = []
    prefixed_full_matches: list[models.Professor] = []
    token_prefix_matches: list[models.Professor] = []

    for prof in professor_rows:
        lname = str(getattr(prof, 'last_name', '') or '').strip()
        fname = str(getattr(prof, 'first_name', '') or '').strip()
        full1 = _normalize_text(f"{lname},{fname}")
        full2 = _normalize_text(f"{lname} {fname}")
        full3 = _normalize_text(f"{fname} {lname}")
        lname_norm = _normalize_text(lname)
        fname_norm = _normalize_text(fname)

        if normalized in {full1, full2, full3}:
            exact_matches.append(prof)
            continue
        if normalized.startswith(full1) or normalized.startswith(full2):
            prefixed_full_matches.append(prof)
            continue
        if last_token and first_token and lname_norm == last_token and fname_norm.startswith(first_token):
            token_prefix_matches.append(prof)

    def _unique_match(matches: list[models.Professor]) -> Optional[models.Professor]:
        if preferred_departments:
            department_matches = [
                prof for prof in matches
                if str(getattr(prof, 'department_id', '') or '').strip() in preferred_departments
            ]
            if department_matches:
                matches = department_matches

        deduped: dict[int, models.Professor] = {}
        for prof in matches:
            try:
                deduped[int(prof.professor_id)] = prof
            except Exception:
                continue
        if len(deduped) == 1:
            return next(iter(deduped.values()))
        return None

    return (
        _unique_match(exact_matches)
        or _unique_match(prefixed_full_matches)
        or _unique_match(token_prefix_matches)
    )


def _resolve_professor_with_offering_context(
    db: Session,
    teacher_name: str,
    *,
    offering_candidates: Optional[list[models.CourseOffering]] = None,
    candidates: Optional[list[models.Professor]] = None,
    preferred_department_ids: Optional[set[str]] = None,
) -> Optional[models.Professor]:
    resolved = _resolve_professor_by_teacher_name(
        db,
        teacher_name,
        candidates=candidates,
        preferred_department_ids=preferred_department_ids,
    )
    if resolved is not None:
        return resolved

    offering_professor_ids: list[int] = []
    seen_professor_ids: set[int] = set()
    for offering in offering_candidates or []:
        try:
            professor_id = int(getattr(offering, 'professor_id', 0) or 0)
        except Exception:
            professor_id = 0
        if professor_id <= 0 or professor_id in seen_professor_ids:
            continue
        seen_professor_ids.add(professor_id)
        offering_professor_ids.append(professor_id)

    if not offering_professor_ids:
        return None

    if candidates is not None:
        candidate_professors = []
        for professor in candidates:
            try:
                professor_id = int(getattr(professor, 'professor_id', 0) or 0)
            except Exception:
                professor_id = 0
            if professor_id in seen_professor_ids:
                candidate_professors.append(professor)
    else:
        candidate_professors = db.query(models.Professor).filter(
            models.Professor.professor_id.in_(offering_professor_ids)
        ).all()

    if not candidate_professors:
        return None

    return _resolve_professor_by_teacher_name(
        db,
        teacher_name,
        candidates=candidate_professors,
        preferred_department_ids=preferred_department_ids,
    )
    


def _teacher_last_name_key(teacher_name: str) -> str:
    raw = _normalize_teacher_name(teacher_name)
    if not raw:
        return ''
    if ',' in raw:
        last_part, _first_part = raw.split(',', 1)
        return _normalize_text(last_part)
    parts = [p for p in raw.split(' ') if p]
    if not parts:
        return ''
    return _normalize_text(parts[-1])


def _resolve_room(
    db: Session,
    room_value: object,
    *,
    room_code_lookup: Optional[dict[str, models.Room]] = None,
    room_name_lookup: Optional[dict[str, models.Room]] = None,
) -> Optional[models.Room]:
    text = str(room_value or '').strip()
    if not text:
        return None

    if room_code_lookup is not None:
        room = room_code_lookup.get(text)
        if room:
            return room
    else:
        room = db.query(models.Room).filter(models.Room.room_code == text).first()
        if room:
            return room

    if room_name_lookup is not None:
        room = room_name_lookup.get(text)
        if room:
            return room
    else:
        room = db.query(models.Room).filter(models.Room.room_name == text).first()
        if room:
            return room

    if '/' in text:
        primary = text.split('/')[0].strip()
        if primary:
            if room_code_lookup is not None:
                room = room_code_lookup.get(primary)
                if room:
                    return room
            else:
                room = db.query(models.Room).filter(models.Room.room_code == primary).first()
                if room:
                    return room

    return None


def _normalize_section_value(section_value: object) -> str:
    text = _cell_text(section_value).upper()
    if not text:
        return ''
    # Common registrar forms: GO11Am, GE21Af -> GO11, GE21
    match = re.match(r'^([A-Z]{2}\d{2})', text)
    if match:
        return match.group(1)
    return text


def _collect_missing_fields(row, has_manual_checker_headers: bool) -> list[str]:
    missing_fields: list[str] = []

    if has_manual_checker_headers:
        field_map = [
            ('SUBJ_CODE', 'Subject code'),
            ('SECTION', 'Section'),
            ('DAY', 'Day'),
            ('TIMEFROM', 'Time from'),
            ('TIMETO', 'Time to'),
            ('ROOM', 'Room'),
            ('TEACHER', 'Teacher'),
        ]
        for column_name, display_name in field_map:
            if _is_blank_cell(row.get(column_name)):
                missing_fields.append(display_name)

        has_pay_units = not _is_blank_cell(row.get('PAY_UNITS'))
        has_lec = not _is_blank_cell(row.get('LEC'))
        has_lab = not _is_blank_cell(row.get('LAB'))
        if not (has_pay_units or has_lec or has_lab):
            missing_fields.append('Pay units / LEC / LAB')
    else:
        field_map = [
            ('course_code', 'Course code'),
            ('professor_id', 'Professor'),
            ('room_code', 'Room'),
            ('day_of_week', 'Day'),
            ('start_time', 'Start time'),
            ('end_time', 'End time'),
            ('meeting_type', 'Meeting type'),
        ]
        for column_name, display_name in field_map:
            if _is_blank_cell(row.get(column_name)):
                missing_fields.append(display_name)

    return missing_fields

# ============================================================================
# MANUAL SCHEDULE UPLOAD
# ============================================================================

@router.post("/upload", response_model=schemas.ManualUploadResponse, status_code=status.HTTP_201_CREATED)
async def upload_manual_schedule(
    file: UploadFile = File(...),
    academic_year: Optional[int] = Form(None),
    semester: Optional[int] = Form(None),
    acceptable_data_diff_percent: float = Query(20.0, ge=0.0, le=100.0),
    uploaded_by: Optional[str] = Form(None),
    db: Session = Depends(get_db)
):
    """Upload and validate a manual schedule from CSV/Excel.

    Supported formats:
    1) Manual-checker CSV (preferred):
        Program, Year Level, SUBJ_CODE, SECTION, SUBJECT_TITLE, PAY_UNITS, LEC, LAB,
        DAY, TIMEFROM, TIMETO, ROOM, TEACHER, NO_OF_ENLISTED
    2) Legacy normalized format:
        course_code, professor_id, room_code, day_of_week, start_time, end_time, meeting_type
    """
    
    # Validate file type
    if not file.filename.lower().endswith(('.csv', '.xlsx', '.xls')):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="File must be CSV or Excel format"
        )
    
    # Read file early so we can use its course codes for smart AY/semester detection.
    try:
        file.file.seek(0)
        file_bytes = file.file.read()
        lower_filename = file.filename.lower()
        if lower_filename.endswith('.csv'):
            last_decode_error = None
            for encoding in ('utf-8', 'utf-8-sig', 'cp1252', 'latin1'):
                try:
                    df = pd.read_csv(io.BytesIO(file_bytes), encoding=encoding)
                    break
                except UnicodeDecodeError as exc:
                    last_decode_error = exc
            else:
                raise last_decode_error or ValueError('Unsupported CSV encoding')
        else:
            excel_engine = 'xlrd' if lower_filename.endswith('.xls') else 'openpyxl'
            df = pd.read_excel(io.BytesIO(file_bytes), engine=excel_engine)
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Cannot read file: {exc}")

    original_headers = list(df.columns)
    df = _canonicalize_manual_checker_headers(df)

    has_manual_checker_headers = all(col in df.columns for col in MANUAL_CHECKER_REQUIRED_HEADERS)
    has_legacy_headers = all(col in df.columns for col in LEGACY_REQUIRED_COLUMNS)

    if not has_manual_checker_headers and not has_legacy_headers:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=_build_invalid_header_detail(original_headers, list(df.columns)),
        )

    # Auto-detect academic year and semester by finding which (AY, sem) has the
    # most matching (course_code, section_id) pairs from the uploaded file.
    if academic_year is None or semester is None:
        code_col = 'SUBJ_CODE' if has_manual_checker_headers else 'course_code'
        sec_col = 'SECTION' if has_manual_checker_headers else 'section_id'
        csv_pairs: list[tuple[str, str]] = []
        for _, _r in df[[code_col, sec_col]].dropna(subset=[code_col]).iterrows():
            cc = _cell_text(_r[code_col])
            sid = _normalize_section_value(_r[sec_col]) or 'A'
            if cc:
                csv_pairs.append((cc, sid))
        csv_codes = set(p[0] for p in csv_pairs)

        if csv_pairs:
            from sqlalchemy import func as sa_func, tuple_ as sa_tuple
            # Count how many of the uploaded (course_code, section) pairs exist
            # in each (AY, semester) combination.
            combos = (
                db.query(
                    models.CourseOffering.academic_year,
                    models.CourseOffering.semester,
                    sa_func.count(),
                )
                .join(models.Course, models.CourseOffering.course_id == models.Course.course_id)
                .filter(
                    sa_tuple(models.Course.course_code, models.CourseOffering.section_id)
                    .in_(list(set(csv_pairs)))
                )
                .group_by(models.CourseOffering.academic_year, models.CourseOffering.semester)
                .all()
            )
            if combos:
                best = max(combos, key=lambda c: (c[2], c[0], c[1]))
                if academic_year is None:
                    academic_year = int(best[0])
                if semester is None:
                    semester = int(best[1])

        # Fallback: latest offering if still unresolved
        if academic_year is None or semester is None:
            latest = (
                db.query(models.CourseOffering.academic_year, models.CourseOffering.semester)
                .order_by(models.CourseOffering.academic_year.desc(), models.CourseOffering.semester.desc())
                .first()
            )
            if latest:
                if academic_year is None:
                    academic_year = int(latest[0])
                if semester is None:
                    semester = int(latest[1])
            else:
                from datetime import date
                if academic_year is None:
                    academic_year = date.today().year
                if semester is None:
                    semester = 1

    prepared_rows: list[dict[str, object]] = []
    missing_data_rows: set[int] = set()
    missing_data_details: list[str] = []

    for idx, row in df.iterrows():
        row_index = int(idx + 1)
        raw_payload = {
            'program': _cell_text(row.get('Program', '') or row.get('program', '')) or None,
            'year_level': _cell_text(row.get('Year Level', '') or row.get('year_level', '')) or None,
            'subject_code': _cell_text(row.get('SUBJ_CODE', '') or row.get('course_code', '')) or None,
            'section': _cell_text(row.get('SECTION', '') or row.get('section_id', '')) or None,
            'subject_title': _cell_text(row.get('SUBJECT_TITLE', '') or row.get('subject_title', '')) or None,
            'room': _cell_text(row.get('ROOM', '') or row.get('room_code', '')) or None,
            'teacher': _normalize_teacher_name(row.get('TEACHER', '') or row.get('teacher', '')) or None,
            'day': _cell_text(row.get('DAY', '') or row.get('day_of_week', '')) or None,
            'time_from': _cell_text(row.get('TIMEFROM', '') or row.get('start_time', '')) or None,
            'time_to': _cell_text(row.get('TIMETO', '') or row.get('end_time', '')) or None,
            'lec_units': _cell_text(row.get('LEC', '') or row.get('lec_units', '')) or None,
            'lab_units': _cell_text(row.get('LAB', '') or row.get('lab_units', '')) or None,
            'pay_units': _cell_text(row.get('PAY_UNITS', '') or row.get('pay_units', '')) or None,
            'no_of_enlisted': _cell_text(row.get('NO_OF_ENLISTED', '') or row.get('no_of_enlisted', '')) or None,
        }
        missing_fields = _collect_missing_fields(row, has_manual_checker_headers)
        if missing_fields:
            missing_data_rows.add(row_index)
            missing_data_details.append(f"Row {row_index}: Missing fields: {', '.join(missing_fields)}")
        prepared_rows.append({
            'row_index': row_index,
            'row': row,
            'raw_payload': raw_payload,
            'missing_fields': missing_fields,
        })

    # Create upload record
    upload = models.ManualScheduleUpload(
        filename=file.filename,
        uploaded_by=uploaded_by,
        academic_year=academic_year,
        semester=semester,
        validation_status="pending"
    )
    db.add(upload)
    db.commit()
    db.refresh(upload)
    _invalidate_upload_local_report_cache(upload.upload_id)

    if missing_data_rows:
        total_rows = int(len(prepared_rows) or 0)
        missing_count = int(len(missing_data_rows))
        missing_percent = (float(missing_count) / float(total_rows) * 100.0) if total_rows > 0 else 0.0

        for prepared in prepared_rows:
            row_index = int(prepared['row_index'])
            missing_fields = list(prepared['missing_fields'])
            if missing_fields:
                status_message = f"Missing fields: {', '.join(missing_fields)}"
            else:
                status_message = 'Violation evaluation skipped because the upload contains missing file data.'

            db.add(models.ManualScheduleRawRow(
                upload_id=upload.upload_id,
                row_index=row_index,
                is_valid=False,
                validation_status='not_checkable',
                status_message=status_message,
                **prepared['raw_payload'],
            ))

        upload.total_entries = total_rows
        upload.total_raw_rows = total_rows
        upload.completeness_score = max(0.0, (float(total_rows - missing_count) / float(total_rows)) * 100.0) if total_rows > 0 else 0.0
        upload.evaluation_mode = 'full' if total_rows > 0 and missing_count == 0 else 'partial'
        upload.total_violations = 0
        upload.total_penalty_points = 0
        upload.validation_status = 'validated'
        upload.error_summary = '\n'.join([
            f"Missing data rows: {missing_count}/{total_rows} ({missing_percent:.2f}%).",
            'Violation evaluation: skipped until all missing file data is fixed.',
            '',
            'Details:',
            *missing_data_details,
        ])
        db.commit()
        db.refresh(upload)
        return upload
    
    try:
        
        # Process each row
        validator = ScheduleValidator(db)
        total_violations = 0
        total_penalty = 0
        error_details = []
        blocking_difference_rows: set[int] = set()
        informational_difference_rows: set[int] = set()
        informational_difference_details: list[str] = []
        ignored_timeslot_rows: set[int] = set()
        ignored_timeslot_details: list[str] = []
        pay_units_by_offering: dict[int, int] = {}
        department_rows = db.query(models.Department).all()
        professor_rows = db.query(models.Professor).all()
        room_rows = db.query(models.Room).all()
        room_code_lookup = {
            str(getattr(room, 'room_code', '') or '').strip(): room
            for room in room_rows
            if str(getattr(room, 'room_code', '') or '').strip()
        }
        room_name_lookup = {
            str(getattr(room, 'room_name', '') or '').strip(): room
            for room in room_rows
            if str(getattr(room, 'room_name', '') or '').strip()
        }
        # Build professor override map for NULL-professor offerings.
        # Prefer the professor_id_snapshot from the latest completed solver run
        # (deterministic, matches the run that produced the CSV being uploaded).
        # Fall back to build_professor_override_map for offerings with no prior run.
        _prof_overrides: dict[int, int] = {}
        try:
            _latest_run_id = (
                db.query(func.max(models.SolverRun.solver_run_id))
                .filter(
                    models.SolverRun.academic_year == int(academic_year),
                    models.SolverRun.semester == int(semester),
                    models.SolverRun.status == "completed",
                )
                .scalar()
            )
            if _latest_run_id:
                _snapshot_rows = (
                    db.query(
                        models.GeneratedSchedule.offering_id,
                        models.GeneratedSchedule.professor_id_snapshot,
                    )
                    .join(models.CourseOffering, models.CourseOffering.offering_id == models.GeneratedSchedule.offering_id)
                    .filter(
                        models.GeneratedSchedule.solver_run_id == int(_latest_run_id),
                        models.CourseOffering.professor_id.is_(None),
                        models.GeneratedSchedule.professor_id_snapshot.is_not(None),
                    )
                    .group_by(
                        models.GeneratedSchedule.offering_id,
                        models.GeneratedSchedule.professor_id_snapshot,
                    )
                    .all()
                )
                for _off_id, _pid in _snapshot_rows:
                    if _off_id is not None and _pid is not None:
                        _prof_overrides[int(_off_id)] = int(_pid)
        except Exception:
            pass
        # Fill in any remaining NULL-prof offerings not covered by snapshots.
        if not _prof_overrides:
            try:
                _all_term_offerings = (
                    db.query(models.CourseOffering)
                    .filter(
                        models.CourseOffering.academic_year == int(academic_year),
                        models.CourseOffering.semester == int(semester),
                    )
                    .all()
                )
                _prof_overrides, _ = build_professor_override_map(_all_term_offerings, professor_rows, db)
            except Exception:
                pass
        professor_cache: dict[tuple[str, tuple[str, ...]], Optional[models.Professor]] = {}
        offering_cache: dict[tuple[str, str, int, int, str], tuple[list[models.CourseOffering], bool, Optional[models.Department], Optional[str]]] = {}
        timeslot_cache: dict[tuple[str, time, time], Optional[models.Timeslot]] = {}
        rule_rows = db.query(models.ViolationRule).all()
        rule_by_code = {
            str(getattr(rule, 'rule_code', '') or '').strip(): rule
            for rule in rule_rows
            if str(getattr(rule, 'rule_code', '') or '').strip()
        }
        default_hard_rule = next((rule for rule in rule_rows if str(getattr(rule, 'constraint_type', '') or '').strip().lower() == 'hard'), None)
        default_soft_rule = next((rule for rule in rule_rows if str(getattr(rule, 'constraint_type', '') or '').strip().lower() == 'soft'), None)

        def resolve_professor_cached(
            teacher_value: str,
            *,
            preferred_department_ids: Optional[set[str]] = None,
            offering_candidates: Optional[list[models.CourseOffering]] = None,
        ) -> Optional[models.Professor]:
            teacher_key = _normalize_teacher_name(teacher_value)
            if not teacher_key:
                return None
            department_key = tuple(sorted({str(value or '').strip() for value in (preferred_department_ids or set()) if str(value or '').strip()}))
            offering_professor_key = tuple(sorted({
                int(getattr(offering, 'professor_id', 0) or 0)
                for offering in (offering_candidates or [])
                if int(getattr(offering, 'professor_id', 0) or 0) > 0
            }))
            cache_key = (teacher_key, department_key, offering_professor_key)
            if cache_key not in professor_cache:
                professor_cache[cache_key] = _resolve_professor_with_offering_context(
                    db,
                    teacher_key,
                    offering_candidates=offering_candidates,
                    candidates=professor_rows,
                    preferred_department_ids=set(department_key),
                )
            return professor_cache[cache_key]

        def query_offerings_cached(course_value: str, section_value: str, program_value: str) -> tuple[list[models.CourseOffering], bool, Optional[models.Department], Optional[str]]:
            cache_key = (
                str(course_value or '').strip(),
                str(section_value or '').strip(),
                int(academic_year),
                int(semester),
                _cell_text(program_value),
            )
            cached = offering_cache.get(cache_key)
            if cached is None:
                cached = _query_upload_row_offerings(
                    db,
                    course_value,
                    section_value,
                    academic_year,
                    semester,
                    program_value,
                    allow_fallback=False,
                    departments=department_rows,
                )
                offering_cache[cache_key] = cached
            return cached

        def resolve_timeslot_cached(day_value: str, start_value: time, end_value: time) -> Optional[models.Timeslot]:
            cache_key = (str(day_value), start_value, end_value)
            cached = timeslot_cache.get(cache_key)
            if cache_key not in timeslot_cache:
                cached = db.query(models.Timeslot).filter(
                    models.Timeslot.day_of_week == day_value,
                    models.Timeslot.start_time == start_value,
                    models.Timeslot.end_time == end_value,
                ).first()
                timeslot_cache[cache_key] = cached
            return cached

        def record_difference(row_index: int, message: str) -> None:
            blocking_difference_rows.add(int(row_index))
            error_details.append(message)

        def record_info_difference(row_index: int, message: str, *, count_in_summary: bool = True) -> None:
            if count_in_summary:
                informational_difference_rows.add(int(row_index))
            informational_difference_details.append(message)

        def record_ignored_timeslot(row_index: int, message: str) -> None:
            ignored_timeslot_rows.add(int(row_index))
            ignored_timeslot_details.append(message)
        
        for prepared in prepared_rows:
            idx = int(prepared['row_index']) - 1
            row = prepared['row']
            raw_row = models.ManualScheduleRawRow(
                upload_id=upload.upload_id,
                **prepared['raw_payload'],
                row_index=int(idx + 1),
                is_valid=False,
                validation_status='not_checkable',
                status_message=None,
            )
            db.add(raw_row)
            db.flush()

            row_messages: list[str] = []
            row_notes: list[str] = []
            generated_schedule_id: Optional[int] = None

            def record_row_difference(message: str, *, count_as_data_difference: bool = False) -> None:
                row_messages.append(message)
                if count_as_data_difference:
                    record_difference(idx + 1, message)

            try:
                if has_manual_checker_headers:
                    program_value = _cell_text(row.get('PROGRAM') or row.get('Program'))
                    course_code = _cell_text(row.get('SUBJ_CODE'))
                    section_id = _normalize_section_value(row.get('SECTION')) or 'A'
                    room_code = _cell_text(row.get('ROOM'))
                    teacher_name = _normalize_teacher_name(row.get('TEACHER'))
                    row_pay_units = _parse_pay_units_value(row.get('PAY_UNITS'))
                    if row_pay_units is None:
                        row_pay_units = _derive_pay_units_from_lec_lab(row.get('LEC'), row.get('LAB'))
                    days = _expand_day_value(row.get('DAY'))
                    start_time = _parse_time_value(row.get('TIMEFROM'))
                    end_time = _parse_time_value(row.get('TIMETO'))
                    mtype = _infer_meeting_type(row.get('LEC'), row.get('LAB'), start_time, end_time)

                else:
                    program_value = _cell_text(row.get('program'))
                    course_code = _cell_text(row.get('course_code'))
                    section_id = _normalize_section_value(row.get('section_id', 'A')) or 'A'
                    room_code = _cell_text(row.get('room_code'))
                    teacher_name = ''
                    row_pay_units = None
                    days = _expand_day_value(row.get('day_of_week'))
                    start_time = _parse_time_value(row.get('start_time'))
                    end_time = _parse_time_value(row.get('end_time'))
                    mtype = _cell_text(row.get('meeting_type')).lower()

                if mtype not in {'lecture', 'lab'}:
                    record_row_difference(f"Row {idx + 1}: Invalid meeting type '{mtype}'. Must be 'lecture' or 'lab'.")
                    continue

                if not days:
                    record_row_difference(f"Row {idx + 1}: Invalid DAY/day_of_week value '{row.get('DAY') or row.get('day_of_week')}'.")
                    continue

                room = _resolve_room(
                    db,
                    room_code,
                    room_code_lookup=room_code_lookup,
                    room_name_lookup=room_name_lookup,
                )
                if not room:
                    record_row_difference(f"Row {idx + 1}: Room '{room_code}' not found", count_as_data_difference=True)
                    row_notes.append(
                        'CSV-first local validation was used for room-independent rules. '
                        'Room-dependent rules were skipped for this row.'
                    )
                    continue

                offerings, used_fallback_offering, resolved_department, program_error = query_offerings_cached(
                    course_code,
                    section_id,
                    program_value,
                )
                if not offerings:
                    if program_error:
                        record_info_difference(idx + 1, f"Row {idx + 1}: {program_error}", count_in_summary=False)
                        row_notes.append(
                            f"{program_error}. CSV-first local validation was used; offering-dependent rules were skipped for this row."
                        )
                        continue
                    program_detail = f", program {program_value}" if program_value else ''
                    record_info_difference(
                        idx + 1,
                        f"Row {idx + 1}: No offering found for course {course_code}, section {section_id}{program_detail}, AY {academic_year}, semester {semester}"
                    )
                    row_notes.append(
                        'No exact course offering match was found in the current DB snapshot. '
                        'CSV-first local validation was used; offering-dependent rules were skipped for this row.'
                    )
                    continue

                uploaded_teacher_professor: Optional[models.Professor] = None
                teacher_is_unresolved = False
                preferred_department_ids = {
                    str(getattr(offering_item, 'department_id', '') or '').strip()
                    for offering_item in offerings
                    if str(getattr(offering_item, 'department_id', '') or '').strip()
                }
                resolved_department_id = str(getattr(resolved_department, 'department_id', '') or '').strip() if resolved_department is not None else ''
                if resolved_department_id:
                    preferred_department_ids.add(resolved_department_id)
                if teacher_name:
                    uploaded_teacher_professor = resolve_professor_cached(
                        teacher_name,
                        preferred_department_ids=preferred_department_ids,
                        offering_candidates=offerings,
                    )
                    if uploaded_teacher_professor:
                        teacher_matches = [
                            o for o in offerings
                            if int(getattr(o, 'professor_id', 0) or 0) == int(uploaded_teacher_professor.professor_id)
                        ]
                        if teacher_matches:
                            offerings = teacher_matches
                    else:
                        teacher_is_unresolved = True

                offering = offerings[0]

                if uploaded_teacher_professor is not None and int(getattr(offering, 'professor_id', 0) or 0) != int(uploaded_teacher_professor.professor_id):
                    record_info_difference(
                        idx + 1,
                        f"Row {idx + 1}: Uploaded teacher '{teacher_name}' differs from the offering-assigned professor in the current DB snapshot",
                    )
                    row_notes.append(
                        f"Uploaded teacher '{teacher_name}' was resolved and used for validation instead of the offering-assigned professor."
                    )
                elif teacher_is_unresolved:
                    record_info_difference(
                        idx + 1,
                        f"Row {idx + 1}: Teacher '{teacher_name}' was not found in the current DB snapshot",
                    )
                    row_notes.append(
                        f"CSV teacher '{teacher_name}' not found in the current DB. "
                        f"HC2 overlap (covered by name-based check) was skipped. "
                        f"HC10 mastery and HC14 professor-lock checks are skipped for manual upload. "
                        f"HC13 availability and SC1 preference were skipped because the uploaded teacher could not be resolved."
                    )

                if used_fallback_offering:
                    fallback_program = program_value or getattr(resolved_department, 'department_code', None)
                    fallback_program_detail = f", program {fallback_program}" if fallback_program else ''
                    record_info_difference(
                        idx + 1,
                        (
                            f"Row {idx + 1}: Using offering {course_code} {section_id}{fallback_program_detail} from AY {int(getattr(offering, 'academic_year', 0) or 0)}, "
                            f"semester {int(getattr(offering, 'semester', 0) or 0)} because no exact match exists for AY {academic_year}, semester {semester}"
                        ),
                        count_in_summary=False,
                    )
                    row_notes.append('Matched against a different academic year/semester snapshot for validation.')

                if row_pay_units is not None:
                    existing = pay_units_by_offering.get(int(offering.offering_id))
                    if existing is None:
                        pay_units_by_offering[int(offering.offering_id)] = int(row_pay_units)
                    else:
                        pay_units_by_offering[int(offering.offering_id)] = max(int(existing), int(row_pay_units))

                for day_value in days:
                    timeslot = resolve_timeslot_cached(day_value, start_time, end_time)

                    timeslot_id = int(timeslot.timeslot_id) if timeslot is not None else None
                    if timeslot is None:
                        record_ignored_timeslot(
                            idx + 1,
                            f"Row {idx + 1}: Timeslot catalog entry not found for {day_value} {start_time.strftime('%H:%M')}-{end_time.strftime('%H:%M')}"
                        )
                        row_notes.append('Exact timeslot not found in the catalog; the manual interval-based checker was used for time-based rules.')

                    # Determine professor override: prefer resolved CSV teacher,
                    # fall back to solver-style override map for NULL-prof offerings.
                    _upload_override_prof_id: Optional[int] = None
                    if uploaded_teacher_professor is not None:
                        _upload_override_prof_id = int(uploaded_teacher_professor.professor_id)
                    elif _prof_overrides.get(int(offering.offering_id)):
                        _upload_override_prof_id = _prof_overrides[int(offering.offering_id)]

                    validation_result = validator.validate_schedule_entry(
                        offering.offering_id,
                        room.room_id,
                        day_value,
                        start_time,
                        end_time,
                        timeslot_id,
                        mtype,
                        upload_id=upload.upload_id,
                        override_professor_id=_upload_override_prof_id,
                        validation_mode='manual_upload',
                        skip_professor_db_checks=teacher_is_unresolved,
                    )

                    snapshot = get_offering_snapshot(offering)
                    if uploaded_teacher_professor is not None:
                        up_first = str(getattr(uploaded_teacher_professor, 'first_name', '') or '').strip()
                        up_last = str(getattr(uploaded_teacher_professor, 'last_name', '') or '').strip()
                        snapshot['professor_id_snapshot'] = int(uploaded_teacher_professor.professor_id)
                        snapshot['professor_name_snapshot'] = f"{up_last}, {up_first}".strip(', ').strip() or teacher_name
                    elif teacher_is_unresolved:
                        # Preserve the unresolved CSV teacher name without
                        # pairing it to an unrelated professor snapshot ID.
                        snapshot['professor_id_snapshot'] = None
                        snapshot['professor_name_snapshot'] = teacher_name

                    schedule = models.GeneratedSchedule(
                        offering_id=offering.offering_id,
                        professor_id_snapshot=snapshot.get('professor_id_snapshot'),
                        professor_name_snapshot=snapshot.get('professor_name_snapshot'),
                        course_code_snapshot=snapshot.get('course_code_snapshot'),
                        course_name_snapshot=snapshot.get('course_name_snapshot'),
                        section_id_snapshot=snapshot.get('section_id_snapshot'),
                        room_id=room.room_id,
                        day_of_week=day_value,
                        start_time=start_time,
                        end_time=end_time,
                        timeslot_id=timeslot_id,
                        meeting_type=mtype,
                        schedule_source='manual',
                        upload_id=upload.upload_id,
                    )
                    db.add(schedule)
                    db.flush()
                    if generated_schedule_id is None:
                        generated_schedule_id = int(schedule.schedule_id)

                    violation_count = 0
                    row_penalty = 0

                    for violation_entry in validation_result['violations']:
                        rule_code = violation_entry.get('rule_code') if isinstance(violation_entry, dict) else None
                        message = violation_entry.get('message') if isinstance(violation_entry, dict) else str(violation_entry)

                        rule = None
                        if rule_code:
                            rule = rule_by_code.get(str(rule_code).strip())
                        if not rule:
                            rule = default_hard_rule

                        if rule:
                            db.add(models.ScheduleViolation(
                                schedule_id=schedule.schedule_id,
                                rule_id=rule.rule_id,
                                violation_details=message or '',
                            ))
                            violation_count += 1
                            row_penalty += int(rule.penalty_points or 0)

                    for warning_entry in validation_result['warnings']:
                        rule_code = warning_entry.get('rule_code') if isinstance(warning_entry, dict) else None
                        message = warning_entry.get('message') if isinstance(warning_entry, dict) else str(warning_entry)

                        rule = None
                        if rule_code:
                            rule = rule_by_code.get(str(rule_code).strip())
                        if not rule:
                            rule = default_soft_rule

                        if rule:
                            db.add(models.ScheduleViolation(
                                schedule_id=schedule.schedule_id,
                                rule_id=rule.rule_id,
                                violation_details=message or '',
                            ))
                            violation_count += 1
                            row_penalty += int(rule.penalty_points or 0)

                    total_violations += violation_count
                    total_penalty += row_penalty
                    schedule.soft_violation_count = violation_count
                    db.flush()
                
            except Exception as e:
                record_row_difference(f"Row {idx + 1}: {str(e)}")
                continue
            finally:
                raw_row.generated_schedule_id = generated_schedule_id
                room_only_partial = (
                    bool(row_messages)
                    and all("Room '" in str(message) and "not found" in str(message) for message in row_messages)
                    and any('room-independent rules' in str(note) for note in row_notes)
                )
                if row_messages:
                    raw_row.is_valid = bool(room_only_partial)
                    raw_row.validation_status = 'reconstructed' if room_only_partial else 'fail'
                    raw_row.status_message = '\n'.join(dict.fromkeys(row_messages + row_notes))
                elif row_notes:
                    raw_row.is_valid = True
                    raw_row.validation_status = 'reconstructed'
                    raw_row.status_message = '\n'.join(dict.fromkeys(row_notes))
                else:
                    raw_row.is_valid = True
                    raw_row.validation_status = 'pass'
                    raw_row.status_message = 'Validated successfully'
                db.flush()

            db.flush()
        
        # Run-level validations (whole uploaded schedule), comparable to solver run validation.
        run_level = validator.validate_upload_constraints(
            upload.upload_id,
            include_sc2=True,
        )

        # Name-based overlap for unresolved CSV teachers (HC2 equivalent).
        name_overlaps = _check_name_based_professor_overlaps(db, upload.upload_id)
        run_level.extend(name_overlaps)

        # Name-based HC7/SC6 for unresolved CSV teachers.
        name_run_level = _check_name_based_professor_run_level(db, upload.upload_id)
        run_level.extend(name_run_level)

        if run_level:
            for rec in run_level:
                try:
                    sid = int(rec.get('schedule_id'))
                except Exception:
                    continue
                rule_code = str(rec.get('rule_code') or '').strip() or None
                message = str(rec.get('message') or '').strip()

                rule = None
                if rule_code:
                    rule = rule_by_code.get(rule_code)
                if not rule:
                    # Conservative default: treat missing codes as hard.
                    rule = default_hard_rule

                if not rule:
                    continue

                sv = models.ScheduleViolation(
                    schedule_id=sid,
                    rule_id=rule.rule_id,
                    violation_details=message,
                )
                db.add(sv)
                total_violations += 1
                total_penalty += int(rule.penalty_points or 0)

                # Keep per-row count in sync (this column is used as a generic "violation count" in UI).
                try:
                    sched_row = db.query(models.GeneratedSchedule).filter(models.GeneratedSchedule.schedule_id == sid).first()
                    if sched_row is not None:
                        sched_row.soft_violation_count = int(getattr(sched_row, 'soft_violation_count', 0) or 0) + 1
                except Exception:
                    pass

            db.flush()

        upload_raw_rows = db.query(models.ManualScheduleRawRow).filter(
            models.ManualScheduleRawRow.upload_id == upload.upload_id
        ).order_by(models.ManualScheduleRawRow.row_index.asc(), models.ManualScheduleRawRow.raw_row_id.asc()).all()
        local_report = _compute_upload_local_report(upload, upload_raw_rows, db)
        authoritative_report = _get_sufficient_persisted_upload_report(upload, db) or local_report
        if authoritative_report is not local_report:
            _invalidate_upload_local_report_cache(upload.upload_id)
        else:
            _store_upload_local_report(upload.upload_id, local_report)

        hard_count = int(authoritative_report.get('hard_count', 0) or 0)
        soft_count = int(authoritative_report.get('soft_count', 0) or 0)
        total_violations = hard_count + soft_count
        total_penalty = int(authoritative_report.get('total_penalty_points', 0) or 0)
        entries_evaluated = int(authoritative_report.get('entries_evaluated', 0) or 0)

        # Update upload record
        total_rows = int(len(df) or 0)
        diff_rows = int(len(blocking_difference_rows.union(informational_difference_rows)))
        diff_percent = (float(diff_rows) / float(total_rows) * 100.0) if total_rows > 0 else 0.0
        ignored_timeslot_count = int(len(ignored_timeslot_rows))
        ignored_timeslot_percent = (float(ignored_timeslot_count) / float(total_rows) * 100.0) if total_rows > 0 else 0.0

        upload.total_entries = len(df)
        upload.total_raw_rows = total_rows
        upload.completeness_score = 100.0 if total_rows > 0 else 0.0
        upload.evaluation_mode = 'full' if total_rows > 0 else 'partial'
        upload.total_violations = total_violations
        upload.total_penalty_points = total_penalty

        summary_header = [
            f"Missing data rows: 0/{total_rows} (0.00%).",
            f"Data difference rows: {diff_rows}/{total_rows} ({diff_percent:.2f}%).",
            f"Manual interval-check rows: {ignored_timeslot_count}/{total_rows} ({ignored_timeslot_percent:.2f}%).",
            f"Upload-local entries evaluated: {entries_evaluated}.",
            f"Hard violations: {hard_count}.",
            f"Soft violations: {soft_count}.",
            f"Total violations: {total_violations}.",
        ]

        upload.validation_status = 'validated'
        summary_details: list[str] = []
        if error_details:
            summary_details.extend(["Blocking data differences:"] + error_details)
        if informational_difference_details:
            if summary_details:
                summary_details.append("")
            summary_details.extend(["Informational data differences:"] + informational_difference_details)
        if ignored_timeslot_details:
            if summary_details:
                summary_details.append("")
            summary_details.extend(["Manual interval-check rows:"] + ignored_timeslot_details)

        if summary_details:
            upload.error_summary = '\n'.join(summary_header + ["", "Details:"] + summary_details)
        else:
            upload.error_summary = '\n'.join(summary_header)
        db.commit()
        db.refresh(upload)
        
        return upload
        
    except Exception as e:
        upload.validation_status = 'invalid'
        upload.error_summary = str(e)
        db.commit()
        
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"File processing failed: {str(e)}"
        )

@router.get("/uploads", response_model=List[schemas.ManualUploadResponse])
def list_uploads(
    academic_year: Optional[int] = Query(None),
    semester: Optional[int] = Query(None),
    validation_status: Optional[str] = Query(None),
    skip: int = 0,
    limit: int = 100,
    db: Session = Depends(get_db)
):
    """Get all manual schedule uploads with optional filters"""
    query = db.query(models.ManualScheduleUpload)
    
    if academic_year is not None:
        query = query.filter(models.ManualScheduleUpload.academic_year == academic_year)
    
    if semester is not None:
        query = query.filter(models.ManualScheduleUpload.semester == semester)
    
    if validation_status:
        query = query.filter(models.ManualScheduleUpload.validation_status == validation_status)
    
    uploads = query.order_by(models.ManualScheduleUpload.upload_timestamp.desc()).offset(skip).limit(limit).all()

    payload = []
    for u in uploads:
        hard_count, soft_count, local_report = _get_upload_counts_with_local_fallback(u, db, force_local_report=False)
        raw_rows = None
        serialization_report = local_report
        if int(hard_count or 0) > 0:
            raw_rows = db.query(models.ManualScheduleRawRow).filter(
                models.ManualScheduleRawRow.upload_id == u.upload_id
            ).order_by(models.ManualScheduleRawRow.row_index.asc(), models.ManualScheduleRawRow.raw_row_id.asc()).all()
            if serialization_report is None:
                serialization_report = _get_or_build_upload_local_report(u, db, raw_rows=raw_rows)
        effective_report = serialization_report if serialization_report is not None else local_report
        effective_hard_count = int((effective_report or {}).get('hard_count', hard_count) or 0)
        effective_soft_count = int((effective_report or {}).get('soft_count', soft_count) or 0)
        payload.append(_serialize_upload_with_metrics(
            u,
            effective_hard_count,
            effective_soft_count,
            raw_rows=raw_rows,
            local_report=effective_report,
            total_violations_override=(
                effective_hard_count + effective_soft_count
                if effective_report is not None else None
            ),
            total_penalty_points_override=(
                int(effective_report.get('total_penalty_points', 0) or 0)
                if effective_report is not None else None
            ),
        ))

    return payload

@router.get("/uploads/{upload_id}", response_model=schemas.ManualUploadResponse)
def get_upload(upload_id: int, db: Session = Depends(get_db)):
    """Get details of a specific upload"""
    upload = db.query(models.ManualScheduleUpload).filter(
        models.ManualScheduleUpload.upload_id == upload_id
    ).first()
    
    if not upload:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Upload with id {upload_id} not found"
        )
    
    hard_count, soft_count, local_report = _get_upload_counts_with_local_fallback(upload, db, force_local_report=False)
    raw_rows = None
    serialization_report = local_report
    if int(hard_count or 0) > 0:
        raw_rows = db.query(models.ManualScheduleRawRow).filter(
            models.ManualScheduleRawRow.upload_id == upload.upload_id
        ).order_by(models.ManualScheduleRawRow.row_index.asc(), models.ManualScheduleRawRow.raw_row_id.asc()).all()
        if serialization_report is None:
            serialization_report = _get_or_build_upload_local_report(upload, db, raw_rows=raw_rows)

    effective_report = serialization_report if serialization_report is not None else local_report
    effective_hard_count = int((effective_report or {}).get('hard_count', hard_count) or 0)
    effective_soft_count = int((effective_report or {}).get('soft_count', soft_count) or 0)

    return _serialize_upload_with_metrics(
        upload,
        effective_hard_count,
        effective_soft_count,
        raw_rows=raw_rows,
        local_report=effective_report,
        total_violations_override=(
            effective_hard_count + effective_soft_count
            if effective_report is not None else None
        ),
        total_penalty_points_override=(
            int(effective_report.get('total_penalty_points', 0) or 0)
            if effective_report is not None else None
        ),
    )


@router.get("/uploads/{upload_id}/completeness", response_model=schemas.ManualScheduleUploadCompletenessResponse)
def get_upload_completeness(upload_id: int, db: Session = Depends(get_db)):
    """Get completeness details and raw-row validation for a specific upload."""
    upload = db.query(models.ManualScheduleUpload).filter(
        models.ManualScheduleUpload.upload_id == upload_id
    ).first()

    if not upload:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Upload with id {upload_id} not found"
        )

    raw_rows = db.query(models.ManualScheduleRawRow).filter(
        models.ManualScheduleRawRow.upload_id == upload_id
    ).order_by(models.ManualScheduleRawRow.row_index.asc(), models.ManualScheduleRawRow.raw_row_id.asc()).all()

    hard_count, soft_count, local_report = _get_upload_counts_with_local_fallback(upload, db, force_local_report=False)

    payload = _serialize_upload_with_metrics(
        upload,
        hard_count,
        soft_count,
        raw_rows=raw_rows,
        local_report=local_report,
        total_violations_override=(
            int(local_report.get('hard_count', 0) or 0) + int(local_report.get('soft_count', 0) or 0)
            if local_report is not None else None
        ),
        total_penalty_points_override=(
            int(local_report.get('total_penalty_points', 0) or 0)
            if local_report is not None else None
        ),
    )
    payload['raw_rows'] = raw_rows
    return payload

@router.get("/uploads/{upload_id}/schedules", response_model=List[schemas.GeneratedScheduleResponse])
def get_upload_schedules(upload_id: int, db: Session = Depends(get_db)):
    """Get all schedules from a manual upload"""
    schedules = db.query(models.GeneratedSchedule).filter(
        models.GeneratedSchedule.upload_id == upload_id
    ).all()
    
    if not schedules:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No schedules found for upload {upload_id}"
        )
    
    return schedules

@router.get("/uploads/{upload_id}/violations")
def get_upload_violations(upload_id: int, db: Session = Depends(get_db)):
    """Get all violations from a manual upload"""
    upload = db.query(models.ManualScheduleUpload).filter(
        models.ManualScheduleUpload.upload_id == upload_id
    ).first()

    if not upload:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Upload with id {upload_id} not found"
        )

    raw_rows = db.query(models.ManualScheduleRawRow).filter(
        models.ManualScheduleRawRow.upload_id == upload_id
    ).order_by(models.ManualScheduleRawRow.row_index.asc(), models.ManualScheduleRawRow.raw_row_id.asc()).all()

    row_by_index = {
        int(getattr(row, 'row_index', 0) or 0): row
        for row in raw_rows
        if int(getattr(row, 'row_index', 0) or 0) > 0
    }
    row_by_schedule_id = {
        int(getattr(row, 'generated_schedule_id', 0) or 0): row
        for row in raw_rows
        if int(getattr(row, 'generated_schedule_id', 0) or 0) > 0
    }
    schedules = (
        db.query(models.GeneratedSchedule)
        .options(joinedload(models.GeneratedSchedule.room))
        .filter(models.GeneratedSchedule.upload_id == upload_id)
        .all()
    )
    schedule_by_id = {
        int(getattr(schedule, 'schedule_id', 0) or 0): schedule
        for schedule in schedules
        if int(getattr(schedule, 'schedule_id', 0) or 0) > 0
    }

    def _first_nonempty(*values: object) -> str | None:
        for value in values:
            text = str(value or '').strip()
            if text:
                return text
        return None

    def _first_time_label(*values: object) -> str | None:
        for value in values:
            label = _normalized_time_label(value)
            if label:
                return label
        return None

    cached_local_report = _get_cached_upload_local_report(upload.upload_id)
    if cached_local_report is not None:
        report = cached_local_report
    else:
        persisted_report = _get_sufficient_persisted_upload_report(upload, db)
        if persisted_report is not None:
            report = persisted_report
        else:
            report = _get_or_build_upload_local_report(upload, db, raw_rows=raw_rows)

    metrics = _build_manual_upload_metrics(upload, report, db, raw_rows=raw_rows)

    summary_by_rule: dict[str, dict] = {}
    all_violations: list[dict] = []
    default_rule_cache: dict[str, dict[str, object]] = {}

    for index, violation in enumerate(report.get('violations', []), start=1):
        rule_code = str(violation.get('rule_code') or '').strip() or None
        resolved_rule = _resolve_violation_rule_meta(
            db,
            rule_code,
            constraint_type_hint=str(violation.get('constraint_type') or '') or None,
            default_cache=default_rule_cache,
        )
        rule_name = str(resolved_rule.get('rule_name') or rule_code or '').strip() or rule_code
        constraint_type = str(
            violation.get('constraint_type')
            or resolved_rule.get('constraint_type')
            or 'hard'
        ).strip().lower() or 'hard'
        penalty_override = violation.get('penalty_points_override', None)
        if penalty_override is not None:
            penalty = int(penalty_override or 0)
        else:
            penalty = int(resolved_rule.get('penalty_points', 0) or 0)
            penalty *= max(1, int(violation.get('penalty_multiplier', 1) or 1))
        row_index = int(violation.get('row_index', 0) or 0)
        schedule_id = int(violation.get('schedule_id', 0) or 0)
        raw_row = row_by_index.get(row_index) or row_by_schedule_id.get(schedule_id)
        schedule = schedule_by_id.get(schedule_id)
        room = getattr(schedule, 'room', None) if schedule is not None else None

        course_code = _first_nonempty(
            violation.get('course_code'),
            getattr(schedule, 'course_code_snapshot', None),
            getattr(raw_row, 'subject_code', None),
        )
        course_name = _first_nonempty(
            getattr(schedule, 'course_name_snapshot', None),
            getattr(raw_row, 'subject_title', None),
        )
        section_id = _first_nonempty(
            violation.get('section_id'),
            getattr(schedule, 'section_id_snapshot', None),
            getattr(raw_row, 'section', None),
        )
        teacher_name = _first_nonempty(
            violation.get('teacher_name'),
            getattr(schedule, 'professor_name_snapshot', None),
            getattr(raw_row, 'teacher', None),
        )
        room_code = _first_nonempty(
            violation.get('room_code'),
            getattr(room, 'room_code', None),
            getattr(raw_row, 'room', None),
        )
        room_name = _first_nonempty(
            getattr(room, 'room_name', None),
            getattr(raw_row, 'room', None),
        )
        day_of_week = _first_nonempty(
            violation.get('day_of_week'),
            getattr(schedule, 'day_of_week', None),
            getattr(raw_row, 'day', None),
        )
        start_time = _first_time_label(
            violation.get('start_time'),
            getattr(schedule, 'start_time', None),
            getattr(raw_row, 'time_from', None),
        )
        end_time = _first_time_label(
            violation.get('end_time'),
            getattr(schedule, 'end_time', None),
            getattr(raw_row, 'time_to', None),
        )
        resolved_row_index = row_index or int(getattr(raw_row, 'row_index', 0) or 0)
        course_offering = None
        if course_code and section_id:
            course_offering = f"{course_code} {section_id}"
        elif course_code:
            course_offering = course_code

        if rule_code:
            cur = summary_by_rule.get(rule_code)
            if cur is None:
                summary_by_rule[rule_code] = {
                    'rule_code': rule_code,
                    'rule_name': rule_name,
                    'constraint_type': constraint_type,
                    'count': 1,
                }
            else:
                cur['count'] = int(cur.get('count', 0)) + 1

        all_violations.append({
            'violation_id': index,
            'schedule_id': schedule_id or int(getattr(schedule, 'schedule_id', 0) or 0) or None,
            'offering_id': int(getattr(schedule, 'offering_id', 0) or 0) or None,
            'rule_code': rule_code,
            'rule_name': rule_name,
            'constraint_type': constraint_type,
            'violation_details': str(violation.get('violation_details') or ''),
            'violation_details_human': str(violation.get('violation_details') or ''),
            'penalty_points': penalty,
            'course_code': course_code,
            'course_name': course_name,
            'section_id': section_id,
            'course_offering': course_offering,
            'teacher_name': teacher_name,
            'room_id': int(getattr(schedule, 'room_id', 0) or 0) or None,
            'room_code': room_code,
            'room_name': room_name,
            'day_of_week': day_of_week,
            'start_time': start_time,
            'end_time': end_time,
            'violation_start_time': start_time,
            'violation_end_time': end_time,
            'row_index': resolved_row_index or None,
        })

    summary = sorted(list(summary_by_rule.values()), key=lambda x: (-int(x.get('count', 0)), str(x.get('rule_code', ''))))

    return {
        'upload_id': upload_id,
        'total_violations': len(all_violations),
        'total_penalty_points': int(report.get('total_penalty_points', 0) or 0),
        'similarity_score': metrics.get('similarity_score'),
        'hard_violation_count': int(report.get('hard_count', 0) or 0),
        'hard_affected_entry_count': int(metrics.get('hard_affected_entry_count', 0) or 0),
        'soft_violation_count': int(report.get('soft_count', 0) or 0),
        'metrics': metrics,
        'skipped_constraints': _get_manual_upload_skipped_constraints(),
        'summary': summary,
        'violations': all_violations,
    }

@router.delete("/uploads/{upload_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_upload(upload_id: int, db: Session = Depends(get_db)):
    """Delete a manual upload and all its schedules"""
    upload = db.query(models.ManualScheduleUpload).filter(
        models.ManualScheduleUpload.upload_id == upload_id
    ).first()
    
    if not upload:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Upload with id {upload_id} not found"
        )
    
    # Delete will cascade to schedules and violations
    db.delete(upload)
    db.commit()
    _invalidate_upload_local_report_cache(upload_id)
    
    return None
