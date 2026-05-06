"""Helper utilities for constraint validation and conflict detection."""

from __future__ import annotations

from datetime import time
import os
from typing import Dict, List, Tuple
from sqlalchemy import func
from sqlalchemy.orm import Session
from app.models import (
    GeneratedSchedule,
    Room,
    Professor,
    ProfessorTimeslot,
    Timeslot,
    Course,
    CourseOffering,
    CourseOfferingProfessor,
    CourseTimeslot,
    CourseRoom,
    CourseDepartment,
    ViolationRule,
    ScheduleViolation,
)

class ScheduleValidator:
    """Validates schedules against constraints"""
    
    def __init__(self, db: Session):
        self.db = db
        self.violations = []
        self._course_room_cache: Dict[Tuple[int, str], Tuple[set[int] | None, set[int]]] = {}
        self._rule_cache: dict[str, ViolationRule | None] = {}

    def _get_rule(self, rule_code: str) -> ViolationRule | None:
        code = str(rule_code or "").strip()
        if not code:
            return None
        cached = self._rule_cache.get(code)
        if cached is not None or code in self._rule_cache:
            return cached
        rule = self.db.query(ViolationRule).filter(ViolationRule.rule_code == code).first()
        self._rule_cache[code] = rule
        return rule

    @staticmethod
    def _env_truthy(name: str) -> bool:
        return (os.getenv(name, "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"}

    def recount_run_totals(self, solver_run_id: int) -> Dict[str, int]:
        """Recount violations/penalty from persisted ScheduleViolation rows.

        Returns ``{'total_violations': int, 'total_penalty_points': int}``
        consistent with ``get_solver_run_violations``\'s
        ``overall_total_penalty_points`` so the stored ``solver_runs``
        totals always match the read-back in the violations modal.
        """
        schedules = (
            self.db.query(GeneratedSchedule)
            .filter(GeneratedSchedule.solver_run_id == int(solver_run_id))
            .all()
        )
        if not schedules:
            return {"total_violations": 0, "total_penalty_points": 0}

        schedule_ids = [int(s.schedule_id) for s in schedules]

        rows = (
            self.db.query(ScheduleViolation, ViolationRule)
            .join(ViolationRule, ScheduleViolation.rule_id == ViolationRule.rule_id)
            .filter(ScheduleViolation.schedule_id.in_(schedule_ids))
            .all()
        )
        if not rows:
            return {"total_violations": 0, "total_penalty_points": 0}

        total_violations = 0
        total_penalty = 0
        for sv, rule in rows:
            total_violations += 1
            total_penalty += int(getattr(rule, "penalty_points", 0) or 0)

        return {"total_violations": total_violations, "total_penalty_points": total_penalty}

    def _treat_hc10_as_preference(self) -> bool:
        # User-requested behavior: allow cross-department teaching; treat mastery mismatch as preference.
        if self._env_truthy("ALLOW_CROSS_DEPARTMENT_TEACHING") or self._env_truthy("HC10_AS_PREFERENCE"):
            return True

        rule = self._get_rule("HC10")
        if rule is None:
            return False
        if hasattr(rule, "enabled") and bool(getattr(rule, "enabled")) is False:
            return True
        try:
            return str(getattr(rule, "constraint_type", "") or "").strip().lower() == "soft"
        except Exception:
            return False

    @staticmethod
    def _normalize_section_id(section_id: object | None) -> str:
        return str(section_id or "").strip().upper()

    def _lab_room_exception_course_codes(self) -> set[str]:
        """Course codes allowed to place lab meetings in non-lab rooms."""
        raw = (os.getenv("ASP_ALLOW_LAB_IN_LECTURE_ROOM_COURSES", "QCPP620,QECC040,CENG324") or "").strip()
        out: set[str] = set()
        for token in raw.split(","):
            code = str(token or "").strip().upper()
            if code:
                out.add(code)
        return out

    def _get_course_room_policy(self, course_id: int, meeting_type: str) -> Tuple[set[int] | None, set[int]]:
        """Return (allowed_rooms, preferred_rooms) for a course.

        - If no CourseRoom rows exist for the course+meeting_type (including 'any'), allowed_rooms is None.
        - If rows exist, allowed_rooms is the set of all configured rooms.
        - preferred_rooms is the subset where is_preferred is true.
        """
        key = (int(course_id), str(meeting_type))
        cached = self._course_room_cache.get(key)
        if cached is not None:
            return cached

        rows = (
            self.db.query(CourseRoom)
            .filter(
                CourseRoom.course_id == int(course_id),
                CourseRoom.meeting_type.in_([str(meeting_type), "any"]),
            )
            .all()
        )

        if not rows:
            policy: Tuple[set[int] | None, set[int]] = (None, set())
        else:
            allowed = {int(r.room_id) for r in rows}
            preferred = {int(r.room_id) for r in rows if bool(getattr(r, "is_preferred", False))}
            policy = (allowed, preferred)

        self._course_room_cache[key] = policy
        return policy
    
    def check_room_capacity(self, offering_id: int, room_id: int, override_enlisted_count: int | None = None) -> Tuple[bool, str, str | None]:
        """Check if room capacity is sufficient for course"""
        offering = self.db.query(CourseOffering).filter(
            CourseOffering.offering_id == offering_id
        ).first()
        room = self.db.query(Room).filter(Room.room_id == room_id).first()
        
        if not offering or not room:
            return False, "Invalid offering or room", "HC1"
        
        expected_count = override_enlisted_count if override_enlisted_count is not None else offering.expected_student_count

        if expected_count and expected_count > room.capacity:
            course_code = offering.course.course_code if offering.course else "Unknown"
            return False, f"Expected {expected_count} students for course {course_code}, room {room.room_name} capacity is {room.capacity}", "HC4"
        
        return True, "OK", None
    
    def check_room_conflicts(
        self,
        room_id: int,
        day_of_week: str,
        start_time: time,
        end_time: time,
        exclude_schedule_id: int | None = None,
        solver_run_id: int | None = None,
        upload_id: int | None = None,
    ) -> Tuple[bool, str, str | None]:
        """Check if room is double-booked"""
        query = self.db.query(GeneratedSchedule).filter(
            GeneratedSchedule.room_id == room_id,
            GeneratedSchedule.day_of_week == day_of_week
        )

        if solver_run_id is not None:
            query = query.filter(GeneratedSchedule.solver_run_id == solver_run_id)

        if upload_id is not None:
            query = query.filter(GeneratedSchedule.upload_id == upload_id)
        
        if exclude_schedule_id:
            query = query.filter(GeneratedSchedule.schedule_id != exclude_schedule_id)
        
        for schedule in query.all():
            if self._times_overlap(start_time, end_time, schedule.start_time, schedule.end_time):
                room = self.db.query(Room).filter(Room.room_id == room_id).first()
                r_name = room.room_name if room else "Unknown"
                return False, f"Room {r_name} conflict at {day_of_week} {start_time}-{end_time}", "HC3"
        
        return True, "OK", None
    
    def check_professor_conflicts(
        self,
        professor_id: int,
        day_of_week: str,
        start_time: time,
        end_time: time,
        exclude_schedule_id: int | None = None,
        solver_run_id: int | None = None,
        upload_id: int | None = None,
    ) -> Tuple[bool, str, str | None]:
        """Check if professor is double-booked"""
        from sqlalchemy import and_, or_

        conflicting = self.db.query(GeneratedSchedule).join(
            CourseOffering, GeneratedSchedule.offering_id == CourseOffering.offering_id
        ).filter(
            GeneratedSchedule.day_of_week == day_of_week,
            or_(
                GeneratedSchedule.professor_id_snapshot == professor_id,
                and_(
                    GeneratedSchedule.professor_id_snapshot.is_(None),
                    CourseOffering.professor_id == professor_id,
                ),
            )
        )

        if solver_run_id is not None:
            conflicting = conflicting.filter(GeneratedSchedule.solver_run_id == solver_run_id)

        if upload_id is not None:
            conflicting = conflicting.filter(GeneratedSchedule.upload_id == upload_id)
        
        if exclude_schedule_id:
            conflicting = conflicting.filter(GeneratedSchedule.schedule_id != exclude_schedule_id)
        
        for schedule in conflicting.all():
            if self._times_overlap(start_time, end_time, schedule.start_time, schedule.end_time):
                prof = self.db.query(Professor).filter(Professor.professor_id == professor_id).first()
                p_name = f"{prof.first_name} {prof.last_name}" if prof else "Unknown"
                return False, f"Professor {p_name} conflict at {day_of_week} {start_time}-{end_time}", "HC2"
        
        return True, "OK", None

    def check_section_conflicts(
        self,
        section_id: str,
        day_of_week: str,
        start_time: time,
        end_time: time,
        exclude_schedule_id: int | None = None,
        solver_run_id: int | None = None,
        upload_id: int | None = None,
    ) -> Tuple[bool, str, str | None]:
        """HC18 removed: section overlap is no longer enforced."""
        return True, "OK", None

    def _covered_timeslot_ids(
        self,
        timeslot_id: int,
        day_of_week: str,
        start_time: time,
        end_time: time,
    ) -> List[int]:
        """Return the list of timeslot_ids covered by a schedule entry.

        Supports multi-timeslot blocks where the schedule spans multiple consecutive timeslots
        on the same day (e.g., 3-hour lab occupying two 1.5-hour timeslots).
        """
        if not timeslot_id:
            return []

        ts0 = self.db.query(Timeslot).filter(Timeslot.timeslot_id == timeslot_id).first()
        if not ts0:
            return [timeslot_id]

        # Fast path: exact match to the referenced slot.
        if ts0.day_of_week == day_of_week and ts0.start_time == start_time and ts0.end_time == end_time:
            return [int(timeslot_id)]

        # Build a day grid and search for a consecutive chain from start_time -> end_time.
        #
        # Important: in this dataset, multiple timeslots can share the same start_time but have
        # different durations (e.g., 07:30-08:30 and 07:30-09:00). A naive ÃƒÂ¢Ã¢â€šÂ¬Ã…â€œall contained slotsÃƒÂ¢Ã¢â€šÂ¬Ã‚Â
        # selection will often fail to find a consecutive block even when one exists.
        day_slots = (
            self.db.query(Timeslot)
            .filter(Timeslot.day_of_week == day_of_week)
            .order_by(Timeslot.start_time.asc(), Timeslot.end_time.asc(), Timeslot.timeslot_id.asc())
            .all()
        )
        if not day_slots:
            return [int(timeslot_id)]

        by_start: dict[time, list[Timeslot]] = {}
        for s in day_slots:
            by_start.setdefault(s.start_time, []).append(s)

        # Prefer starting from the referenced timeslot when it aligns with the schedule start.
        start_candidates: list[Timeslot] = []
        if ts0.day_of_week == day_of_week and ts0.start_time == start_time and ts0.end_time <= end_time:
            start_candidates.append(ts0)
        for s in by_start.get(start_time, []):
            if s.timeslot_id == ts0.timeslot_id:
                continue
            if s.end_time <= end_time:
                start_candidates.append(s)

        # De-dup while preserving preference order.
        seen_ids: set[int] = set()
        start_candidates = [s for s in start_candidates if not (int(s.timeslot_id) in seen_ids or seen_ids.add(int(s.timeslot_id)))]
        if not start_candidates:
            return [int(timeslot_id)]

        memo: dict[time, list[int] | None] = {}

        def _search(cur: time) -> list[int] | None:
            if cur in memo:
                return memo[cur]
            if cur == end_time:
                memo[cur] = []
                return []

            options = by_start.get(cur, [])
            for opt in options:
                # Must move forward and stay within end_time.
                if opt.end_time <= opt.start_time or opt.end_time > end_time:
                    continue
                tail = _search(opt.end_time)
                if tail is not None:
                    memo[cur] = [int(opt.timeslot_id)] + tail
                    return memo[cur]

            memo[cur] = None
            return None

        for first in start_candidates:
            tail = _search(first.end_time)
            if tail is not None:
                return [int(first.timeslot_id)] + tail

        return [int(timeslot_id)]

    def _find_covering_timeslot_ids_for_interval(
        self,
        day_of_week: str,
        start_time: time,
        end_time: time,
        *,
        include_blocked: bool = True,
    ) -> List[int]:
        day_slots_query = self.db.query(Timeslot).filter(Timeslot.day_of_week == day_of_week)
        if not include_blocked:
            day_slots_query = day_slots_query.filter(Timeslot.is_blocked == False)  # noqa: E712

        day_slots = (
            day_slots_query
            .order_by(Timeslot.start_time.asc(), Timeslot.end_time.asc(), Timeslot.timeslot_id.asc())
            .all()
        )
        if not day_slots:
            return []

        by_start: dict[time, list[Timeslot]] = {}
        for slot in day_slots:
            by_start.setdefault(slot.start_time, []).append(slot)

        memo: dict[time, list[int] | None] = {}

        def _search(cur: time) -> list[int] | None:
            if cur == end_time:
                memo[cur] = []
                return []
            if cur in memo:
                return memo[cur]

            options = by_start.get(cur, [])
            for opt in options:
                if opt.end_time <= opt.start_time or opt.end_time > end_time:
                    continue
                tail = _search(opt.end_time)
                if tail is not None:
                    memo[cur] = [int(opt.timeslot_id)] + tail
                    return memo[cur]

            memo[cur] = None
            return None

        path = _search(start_time)
        return path or []

    def _exact_timeslot_ids_for_interval(
        self,
        day_of_week: str,
        start_time: time,
        end_time: time,
        *,
        include_blocked: bool = True,
    ) -> List[int]:
        query = self.db.query(Timeslot).filter(
            Timeslot.day_of_week == day_of_week,
            Timeslot.start_time == start_time,
            Timeslot.end_time == end_time,
        )
        if not include_blocked:
            query = query.filter(Timeslot.is_blocked == False)  # noqa: E712
        return [int(slot.timeslot_id) for slot in query.order_by(Timeslot.timeslot_id.asc()).all()]

    def _overlapping_timeslots_for_interval(
        self,
        day_of_week: str,
        start_time: time,
        end_time: time,
        *,
        include_blocked: bool = True,
    ) -> List[Timeslot]:
        query = self.db.query(Timeslot).filter(Timeslot.day_of_week == day_of_week)
        if not include_blocked:
            query = query.filter(Timeslot.is_blocked == False)  # noqa: E712
        slots = query.order_by(Timeslot.start_time.asc(), Timeslot.end_time.asc(), Timeslot.timeslot_id.asc()).all()
        return [slot for slot in slots if self._times_overlap(start_time, end_time, slot.start_time, slot.end_time)]

    def check_timeslot_duration_manual(self, day_of_week: str, start_time: time, end_time: time) -> Tuple[bool, str, str | None, List[int]]:
        covered_ids = self._find_covering_timeslot_ids_for_interval(day_of_week, start_time, end_time, include_blocked=True)
        if not covered_ids:
            sched_minutes = (end_time.hour * 60 + end_time.minute) - (start_time.hour * 60 + start_time.minute)
            return False, f"Scheduled duration {sched_minutes}min does not align with the configured timeslot grid", "HC6", []
        return True, "OK", None, covered_ids

    def check_activity_period_manual(self, day_of_week: str, start_time: time, end_time: time) -> Tuple[bool, str, str | None]:
        blocked = [
            slot for slot in self._overlapping_timeslots_for_interval(day_of_week, start_time, end_time, include_blocked=True)
            if bool(getattr(slot, "is_blocked", False))
        ]
        if blocked:
            return False, "Timeslot overlaps a blocked/activity period", "HC12"
        return True, "OK", None

    def check_professor_timeslot_constraints_manual(
        self,
        professor_id: int,
        day_of_week: str,
        start_time: time,
        end_time: time,
        covered_ids: List[int] | None = None,
    ) -> Tuple[bool, str, str | None]:
        rows = (
            self.db.query(ProfessorTimeslot)
            .join(Timeslot, Timeslot.timeslot_id == ProfessorTimeslot.timeslot_id)
            .filter(ProfessorTimeslot.professor_id == professor_id)
            .all()
        )
        if not rows:
            return True, "OK", None

        covered_set = {int(x) for x in (covered_ids or [])}
        exact_ids = set(self._exact_timeslot_ids_for_interval(day_of_week, start_time, end_time, include_blocked=True))
        matched_ids = covered_set.union(exact_ids)
        forbidden_ids = {int(r.timeslot_id) for r in rows if r.constraint_type == "forbidden"}
        fixed_ids = {int(r.timeslot_id) for r in rows if r.constraint_type == "fixed"}

        if matched_ids.intersection(forbidden_ids):
            prof = self.db.query(Professor).filter(Professor.professor_id == professor_id).first()
            p_name = f"{prof.first_name} {prof.last_name}" if prof else "Unknown"
            return False, f"Professor {p_name} has forbidden timeslot", "HC13"

        if fixed_ids:
            inside_fixed = bool(matched_ids.intersection(fixed_ids)) or (bool(covered_set) and covered_set.issubset(fixed_ids))
            if not inside_fixed:
                prof = self.db.query(Professor).filter(Professor.professor_id == professor_id).first()
                p_name = f"{prof.first_name} {prof.last_name}" if prof else "Unknown"
                return False, f"Professor {p_name} scheduled outside fixed timeslot availability", "HC13"

        return True, "OK", None

    def check_professor_preference_manual(
        self,
        professor_id: int,
        day_of_week: str,
        start_time: time,
        end_time: time,
        covered_ids: List[int] | None = None,
    ) -> Tuple[bool, str, str | None]:
        preferred = (
            self.db.query(ProfessorTimeslot)
            .join(Timeslot, Timeslot.timeslot_id == ProfessorTimeslot.timeslot_id)
            .filter(
                ProfessorTimeslot.professor_id == professor_id,
                ProfessorTimeslot.constraint_type == 'preferred',
            )
            .all()
        )
        if not preferred:
            return True, "OK", None

        preferred_ids = {int(p.timeslot_id) for p in preferred}
        covered_set = {int(x) for x in (covered_ids or [])}
        exact_ids = set(self._exact_timeslot_ids_for_interval(day_of_week, start_time, end_time, include_blocked=True))
        matched_ids = covered_set.union(exact_ids)
        if matched_ids.intersection(preferred_ids):
            return True, "OK", None

        prof = self.db.query(Professor).filter(Professor.professor_id == professor_id).first()
        p_name = f"{prof.first_name} {prof.last_name}" if prof else "Unknown"
        return False, f"Professor {p_name} scheduled outside preferred timeslot", "SC1"

    def check_course_timeslot_requirement_manual(
        self,
        course_id: int,
        day_of_week: str,
        start_time: time,
        end_time: time,
        meeting_type: str,
        covered_ids: List[int] | None = None,
    ) -> Tuple[bool, str, str | None]:
        rows = (
            self.db.query(CourseTimeslot)
            .join(Timeslot, Timeslot.timeslot_id == CourseTimeslot.timeslot_id)
            .filter(
                CourseTimeslot.course_id == course_id,
                CourseTimeslot.meeting_type == meeting_type,
            )
            .all()
        )
        if not rows:
            return True, "OK", None

        required_ids = {int(r.timeslot_id) for r in rows if bool(r.is_required)}
        if not required_ids:
            return True, "OK", None

        allowed_ids = {int(r.timeslot_id) for r in rows}
        covered_set = {int(x) for x in (covered_ids or [])}
        course = self.db.query(Course).filter(Course.course_id == course_id).first()
        c_code = course.course_code if course else str(course_id)

        if covered_set:
            if any(int(tid) not in allowed_ids for tid in covered_set):
                return False, f"Course {c_code} not allowed at one or more timeslots for {meeting_type}", "HC16"
            if not any(int(tid) in required_ids for tid in covered_set):
                return False, f"Course {c_code} must be scheduled in a required timeslot for {meeting_type}", "HC16"
            return True, "OK", None

        overlaps_required = any(
            getattr(r, "timeslot", None) is not None
            and str(getattr(r.timeslot, "day_of_week", "")) == str(day_of_week)
            and self._times_overlap(start_time, end_time, r.timeslot.start_time, r.timeslot.end_time)
            and int(r.timeslot_id) in required_ids
            for r in rows
        )
        if overlaps_required:
            return True, "OK", None
        return False, f"Course {c_code} must be scheduled in a required timeslot for {meeting_type}", "HC16"

    def check_offering_room_timeslot_locks_manual(
        self,
        offering_id: int,
        *,
        meeting_type: str | None,
        room_id: int,
        day_of_week: str,
        start_time: time,
        end_time: time,
    ) -> List[Tuple[bool, str, str | None]]:
        checks = self.check_offering_room_timeslot_locks(
            offering_id,
            meeting_type=meeting_type,
            room_id=room_id,
            timeslot_id=None,
        )
        filtered = [check for check in checks if not (len(check) >= 3 and check[2] == "HC15" and "timeslot_id=" in str(check[1]))]

        offering = self.db.query(CourseOffering).filter(CourseOffering.offering_id == offering_id).first()
        if not offering or not meeting_type:
            return filtered or [(True, "OK", None)]

        if meeting_type == "lecture":
            locked_ts_id = getattr(offering, "locked_lecture_timeslot_id", None)
        elif meeting_type == "lab":
            locked_ts_id = getattr(offering, "locked_lab_timeslot_id", None)
        else:
            locked_ts_id = None

        if locked_ts_id is not None:
            locked_ts = self.db.query(Timeslot).filter(Timeslot.timeslot_id == int(locked_ts_id)).first()
            c_code = offering.course.course_code if offering.course else "Unknown"
            if locked_ts is None:
                filtered.append((False, f"Offering {c_code} is locked to an unknown timeslot_id={locked_ts_id} for {meeting_type}", "HC15"))
            else:
                same_day = str(getattr(locked_ts, "day_of_week", "")) == str(day_of_week)
                overlaps = same_day and self._times_overlap(start_time, end_time, locked_ts.start_time, locked_ts.end_time)
                if not overlaps:
                    filtered.append((False, f"Offering {c_code} is locked to {locked_ts.day_of_week} {locked_ts.start_time}-{locked_ts.end_time} for {meeting_type}", "HC15"))

        if not filtered:
            return [(True, "OK", None)]
        return filtered
    
    def check_professor_timeslot_constraints(self, professor_id: int, timeslot_id: int) -> Tuple[bool, str, str | None]:
        """Hard constraint: professor forbidden/fixed timeslots.

        - forbidden: cannot teach here (HC13)
        - fixed: if any fixed rows exist for a professor, they may only teach in those fixed timeslots (also reported as HC13)
        """
        rows = (
            self.db.query(ProfessorTimeslot)
            .join(Timeslot, Timeslot.timeslot_id == ProfessorTimeslot.timeslot_id)
            .filter(ProfessorTimeslot.professor_id == professor_id)
            .all()
        )

        if not rows:
            return True, "OK", None

        forbidden_ids = {r.timeslot_id for r in rows if r.constraint_type == "forbidden"}
        fixed_ids = {r.timeslot_id for r in rows if r.constraint_type == "fixed"}

        if timeslot_id in forbidden_ids:
            prof = self.db.query(Professor).filter(Professor.professor_id == professor_id).first()
            p_name = f"{prof.first_name} {prof.last_name}" if prof else "Unknown"
            return False, f"Professor {p_name} has forbidden timeslot", "HC13"

        if fixed_ids and timeslot_id not in fixed_ids:
            prof = self.db.query(Professor).filter(Professor.professor_id == professor_id).first()
            p_name = f"{prof.first_name} {prof.last_name}" if prof else "Unknown"
            return False, f"Professor {p_name} scheduled outside fixed timeslot availability", "HC13"

        return True, "OK", None

    def check_professor_preference(self, professor_id: int, timeslot_id: int) -> Tuple[bool, str, str | None]:
        """Soft constraint (SC1): prefer professor's preferred timeslots when specified."""
        preferred = self.db.query(ProfessorTimeslot).filter(
            ProfessorTimeslot.professor_id == professor_id,
            ProfessorTimeslot.constraint_type == 'preferred',
        ).all()

        if not preferred:
            return True, "OK", None

        preferred_ids = {p.timeslot_id for p in preferred}
        if timeslot_id not in preferred_ids:
            prof = self.db.query(Professor).filter(Professor.professor_id == professor_id).first()
            p_name = f"{prof.first_name} {prof.last_name}" if prof else "Unknown"
            return False, f"Professor {p_name} scheduled outside preferred timeslot", "SC1"

        return True, "OK", None

    def has_professor_preference_profile(self, professor_id: int) -> bool:
        return bool(
            self.db.query(ProfessorTimeslot)
            .filter(
                ProfessorTimeslot.professor_id == professor_id,
                ProfessorTimeslot.constraint_type == 'preferred',
            )
            .first()
        )

    def build_manual_upload_sc1_fallback_warning(self, professor_id: int) -> Tuple[bool, str, str | None]:
        prof = self.db.query(Professor).filter(Professor.professor_id == professor_id).first()
        p_name = f"{prof.first_name} {prof.last_name}" if prof else "Unknown"
        return False, (
            f"Professor {p_name} has no preferred timeslot data; "
            f"manual-upload SC1 fallback penalty applied for a hard-violating entry"
        ), "SC1"

    def check_course_timeslot_requirement(self, course_id: int, timeslot_id: int, meeting_type: str) -> Tuple[bool, str, str | None]:
        """Hard constraint (HC16): enforce required course-timeslot restrictions."""
        if not timeslot_id or not meeting_type:
            return True, "OK", None

        rows = self.db.query(CourseTimeslot).filter(
            CourseTimeslot.course_id == course_id,
            CourseTimeslot.meeting_type == meeting_type,
        ).all()

        if not rows:
            return True, "OK", None

        required_ids = {r.timeslot_id for r in rows if bool(r.is_required)}
        if not required_ids:
            # Preferences only; not a hard constraint.
            return True, "OK", None

        if timeslot_id in required_ids:
            return True, "Required slot", None

        course = self.db.query(Course).filter(Course.course_id == course_id).first()
        c_code = course.course_code if course else str(course_id)
        return False, f"Course {c_code} must be scheduled in a required timeslot for {meeting_type}", "HC16"

    def check_room_type(
        self,
        room_id: int,
        meeting_type: str,
        offering_id: int | None = None,
    ) -> Tuple[bool, str, str | None]:
        """Hard constraint (HC5): lab meetings must use lab rooms.

                Exceptions:
                - if the offering explicitly locks its lab room to a specific room,
                    allow that room even if it is not marked as lab-capable in the DB.
                - QECC040 and QCPP620 may place lab meetings in non-lab rooms.
        """
        if meeting_type != "lab":
            return True, "OK", None

        room = self.db.query(Room).filter(Room.room_id == room_id).first()
        if not room:
            return False, "Invalid room", "HC1"

        if not bool(getattr(room, "is_lab", False)):
            if offering_id is not None:
                offering = (
                    self.db.query(CourseOffering)
                    .filter(CourseOffering.offering_id == int(offering_id))
                    .first()
                )
                if offering:
                    try:
                        c_code = str(getattr(getattr(offering, "course", None), "course_code", "") or "").strip().upper()
                    except Exception:
                        c_code = ""
                    if c_code in self._lab_room_exception_course_codes():
                        return True, "OK", None
                if offering and int(getattr(offering, "locked_lab_room_id", 0) or 0) == int(room_id):
                    return True, "OK", None

            _rc = str(getattr(room, 'room_code', '') or '').strip() or str(getattr(room, 'room_name', room_id))
            return False, f"Lab meeting scheduled in non-lab room {_rc}", "HC5"

        return True, "OK", None

    def check_timeslot_duration(self, timeslot_id: int, start_time: time, end_time: time) -> Tuple[bool, str, str | None]:
        """Hard constraint (HC6): scheduled duration must match the timeslot grid.

        Accepts either:
        - a single timeslot exact match, OR
        - a consecutive multi-timeslot block whose summed duration equals the scheduled duration.
        """
        ts = self.db.query(Timeslot).filter(Timeslot.timeslot_id == timeslot_id).first()
        if not ts:
            return False, "Invalid timeslot", "HC1"

        sched_minutes = (end_time.hour * 60 + end_time.minute) - (start_time.hour * 60 + start_time.minute)
        ts_minutes = int(round(float(getattr(ts, "duration_hours", 0) or 0) * 60))

        if ts_minutes <= 0:
            return True, "OK", None

        if sched_minutes != ts_minutes:
            # Try multi-slot block validation.
            ids = self._covered_timeslot_ids(int(timeslot_id), str(ts.day_of_week), start_time, end_time)
            if len(ids) <= 1:
                return False, f"Scheduled duration {sched_minutes}min does not match timeslot duration {ts_minutes}min", "HC6"

            slots = self.db.query(Timeslot).filter(Timeslot.timeslot_id.in_(ids)).all()
            slot_minutes = 0
            for s in slots:
                slot_minutes += int(round(float(getattr(s, "duration_hours", 0) or 0) * 60))

            if slot_minutes != sched_minutes:
                return False, f"Scheduled duration {sched_minutes}min does not match timeslot block duration {slot_minutes}min", "HC6"

        return True, "OK", None

    def check_activity_period(self, timeslot_id: int) -> Tuple[bool, str, str | None]:
        """Hard constraint (HC12): no classes during blocked/activity periods."""
        ts = self.db.query(Timeslot).filter(Timeslot.timeslot_id == timeslot_id).first()
        if not ts:
            return False, "Invalid timeslot", "HC1"

        if bool(getattr(ts, "is_blocked", False)):
            return False, "Timeslot is blocked (activity period)", "HC12"

        return True, "OK", None

    def check_professor_mastery(self, offering_id: int, override_professor_id: int | None = None) -> Tuple[bool, str, str | None]:
        """Hard constraint (HC10): professor must be eligible for the offering.

        Interpretation (HC10 Subject Mastery):
        - The eligible professors for a course offering are explicitly listed in course_offering_professors.
        - Professor department is NOT considered for mastery.
        - If an offering has a professor assigned, that professor must be included in the eligible list.
        """
        offering = self.db.query(CourseOffering).filter(CourseOffering.offering_id == offering_id).first()
        if not offering:
            return False, "Invalid offering", "HC1"

        # Thesis-aligned schema: offerings may be unlocked from a fixed professor.
        # If there's no assigned professor, mastery is not checkable here.
        active_prof_id = override_professor_id if override_professor_id is not None else offering.professor_id

        if active_prof_id is None:
            if bool(getattr(offering, "is_professor_locked", True)):
                return False, "Offering is locked to a professor but professor_id is NULL", "HC14"
            return True, "OK", None

        prof = self.db.query(Professor).filter(Professor.professor_id == active_prof_id).first()
        if not prof:
            return False, "Invalid professor", "HC1"

        eligible_ids = list(getattr(offering, "eligible_professor_ids", []) or [])
        if not eligible_ids:
            # If nobody is listed as eligible, mastery is uncheckable ÃƒÂ¢Ã¢â€šÂ¬Ã¢â‚¬Â not a violation.
            # This commonly happens on older DB volumes before course_offering_professors is backfilled,
            # or for offerings with no assigned eligible professors in the seed data.
            return True, "OK", None

        if int(prof.professor_id) not in set(int(x) for x in eligible_ids):
            c_code = offering.course.course_code if offering.course else "Unknown"
            return (
                False,
                f"Assigned Professor {prof.first_name} {prof.last_name} is not listed as eligible for offering {c_code}",
                "HC10",
            )

        return True, "OK", None

    def check_offering_room_timeslot_locks(
        self,
        offering_id: int,
        *,
        meeting_type: str | None,
        room_id: int,
        timeslot_id: int | None,
    ) -> List[Tuple[bool, str, str | None]]:
        """Hard constraint (HC15): enforce offering-level locked room/timeslot when specified."""
        offering = self.db.query(CourseOffering).filter(CourseOffering.offering_id == offering_id).first()
        if not offering or not meeting_type:
            return [(True, "OK", None)]

        checks: List[Tuple[bool, str, str | None]] = []

        if meeting_type == "lecture":
            locked_room_id = getattr(offering, "locked_lecture_room_id", None)
            locked_ts_id = getattr(offering, "locked_lecture_timeslot_id", None)
        elif meeting_type == "lab":
            locked_room_id = getattr(offering, "locked_lab_room_id", None)
            locked_ts_id = getattr(offering, "locked_lab_timeslot_id", None)
        else:
            locked_room_id = None
            locked_ts_id = None

        if locked_room_id is not None and int(room_id) != int(locked_room_id):
            c_code = offering.course.course_code if offering.course else "Unknown"
            room = self.db.query(Room).filter(Room.room_id == locked_room_id).first()
            r_name = room.room_name if room else str(locked_room_id)
            checks.append((False, f"Offering {c_code} is locked to room {r_name} for {meeting_type}", "HC15"))

        if locked_ts_id is not None:
            c_code = offering.course.course_code if offering.course else "Unknown"
            if timeslot_id is None:
                checks.append((False, f"Offering {c_code} is locked to timeslot_id={locked_ts_id} for {meeting_type} but no timeslot_id was provided", "HC15"))
            elif int(timeslot_id) != int(locked_ts_id):
                checks.append((False, f"Offering {c_code} is locked to timeslot_id={locked_ts_id} for {meeting_type}", "HC15"))

        if not checks:
            return [(True, "OK", None)]
        return checks

    @staticmethod
    def _pattern_allowed_days(pattern: str) -> set[str] | None:
        """Parse meeting pattern to allowed day names.

        Supported tokens: M, T, W, Th, F, Sa, Su (case-insensitive).
        Examples: "MW", "TTh", "MWF", "FSa".
        """
        if not pattern:
            return None

        p = pattern.strip()
        if not p:
            return None

        # normalize common variants
        p = p.replace(" ", "")

        # Accept common institutional labels (paired days)
        p_norm = p.lower()
        if p_norm in {"mw", "m-w"}:
            return {"Monday", "Wednesday"}
        if p_norm in {"tth", "t-th", "tthu", "tueth", "tuethu"}:
            return {"Tuesday", "Thursday"}
        if p_norm in {"frisat", "fri-sat", "fris", "frisat."}:
            return {"Friday", "Saturday"}
        # Also accept legacy mixed-case labels
        if p in {"MW", "M-W"}:
            return {"Monday", "Wednesday"}
        if p in {"TTh", "TTH"}:
            return {"Tuesday", "Thursday"}
        if p in {"FriSat", "FRISAT", "FRI/SAT"}:
            return {"Friday", "Saturday"}

        # Accept "TTH" as "TTh" for token parsing
        p = p.replace("TTH", "TTh").replace("tth", "TTh")

        tokens: List[str] = []
        i = 0
        while i < len(p):
            two = p[i:i+2]
            if two.lower() in {"th", "sa", "su"}:
                tokens.append(two.lower())
                i += 2
                continue

            ch = p[i].lower()
            if ch in {"m", "t", "w", "f"}:
                tokens.append(ch)
                i += 1
                continue

            # Unknown token
            return None

        mapping = {
            "m": "Monday",
            "t": "Tuesday",
            "w": "Wednesday",
            "th": "Thursday",
            "f": "Friday",
            "sa": "Saturday",
            "su": "Sunday",
        }
        return {mapping[t] for t in tokens if t in mapping}

    def check_meeting_pattern(
        self,
        offering_id: int,
        *,
        meeting_type: str | None,
        day_of_week: str,
        meeting_pattern: str | None = None,
    ) -> Tuple[bool, str, str | None]:
        """Hard constraint (HC17): scheduled day must be compatible with offering's meeting pattern when specified."""
        if not meeting_type:
            return True, "OK", None

        mt_raw = str(meeting_type)
        mt = mt_raw.strip().lower()
        # Accept solver/internal labels like 'lecture_1' by normalizing to base type.
        if mt.startswith("lecture"):
            meeting_type = "lecture"
        elif mt.startswith("lab"):
            meeting_type = "lab"

        if not meeting_pattern:
            offering = self.db.query(CourseOffering).filter(CourseOffering.offering_id == offering_id).first()
            if not offering:
                return False, "Invalid offering", "HC1"
            if meeting_type == "lecture":
                meeting_pattern = getattr(offering, "lecture_pattern", None)
            elif meeting_type == "lab":
                meeting_pattern = getattr(offering, "lab_pattern", None)

        if not meeting_pattern:
            return True, "OK", None

        allowed = self._pattern_allowed_days(str(meeting_pattern))
        if not allowed:
            return False, f"Unknown or unsupported meeting_pattern='{meeting_pattern}'", "HC17"

        if str(day_of_week) not in allowed:
            return False, f"Day {day_of_week} not allowed by meeting_pattern='{meeting_pattern}'", "HC17"

        return True, "OK", None

    def check_custodian_availability(self, room_id: int, start_time: time, end_time: time) -> Tuple[bool, str, str | None]:
        """Soft constraint (SC3): respect custodian working hours when room has a custodian."""
        room = self.db.query(Room).filter(Room.room_id == room_id).first()
        if not room or not room.custodian_id:
            return True, "OK", None

        cust = room.custodian
        if not cust:
            return True, "OK", None

        if start_time < cust.work_start_time or end_time > cust.work_end_time:
            return False, f"Scheduled time outside custodian work hours for room {room.room_name}", "SC3"

        return True, "OK", None
    
    @staticmethod
    def _times_overlap(start1: time, end1: time, start2: time, end2: time) -> bool:
        """Check if two time ranges overlap"""
        return not (end1 <= start2 or end2 <= start1)

    def check_first_year_late_rule(self, offering_id: int, start_time: time, end_time: time) -> Tuple[bool, str, str | None]:
        """SC4: First-year courses should not start at/after 18:00 OR end after 18:00 (default cutoff).
        
        This rule is configurable via ViolationRule SC4.
        """
        rule = self._get_rule("SC4")
        if rule and hasattr(rule, "enabled") and not rule.enabled:
            return True, "OK", None
        
        # Determine cutoff
        cutoff_str = (os.getenv("LP_FIRST_YEAR_LATE_CUTOFF", "18:00") or "18:00").strip()
        try:
            hh, mm = map(int, cutoff_str.split(":"))
            cutoff = time(hh, mm)
        except Exception:
            cutoff = time(18, 0)
        
        # If the meeting starts before the cutoff AND ends at/before the cutoff, it's allowed.
        # If it starts at/after the cutoff OR spills past the cutoff, it's considered late.
        if start_time < cutoff and end_time <= cutoff:
            return True, "OK", None

        # Check year level
        offering = self.db.query(CourseOffering).filter(CourseOffering.offering_id == offering_id).first()
        if not offering or not offering.course:
            return True, "OK", None
        
        try:
            yl = int(offering.course.year_level or 0)
        except Exception:
            return True, "OK", None
        
        if yl in (1, 2):
            year_label = "First-year" if yl == 1 else "Second-year"
            msg = (
                f"{year_label} course {offering.course.course_code} is scheduled {start_time}ÃƒÂ¢Ã¢â€šÂ¬Ã¢â‚¬Å“{end_time} "
                f"(cutoff {cutoff})"
            )
            return False, msg, "SC4"
            
        return True, "OK", None

    def check_sc7_avoid_saturday(self, offering_id: int, day_of_week: str) -> Tuple[bool, str, str | None]:
        """SC7: Discourage classes on Saturday (all year levels)."""
        rule = self._get_rule("SC7") or self._get_rule("S7")
        if rule and hasattr(rule, "enabled") and not rule.enabled:
            return True, "OK", None

        # Soft rule with no penalty has no effect.
        try:
            if rule is not None and int(getattr(rule, "penalty_points", None) or 0) <= 0:
                return True, "OK", None
        except Exception:
            pass

        if str(day_of_week or "").strip() != "Saturday":
            return True, "OK", None

        offering = self.db.query(CourseOffering).filter(CourseOffering.offering_id == offering_id).first()
        if not offering or not offering.course:
            return True, "OK", None

        # If the assigned professor explicitly prefers any Saturday timeslot,
        # SC7 should not trigger.
        try:
            prof_id = int(getattr(offering, "professor_id", 0) or 0)
        except Exception:
            prof_id = 0
        if prof_id > 0:
            try:
                has_sat_pref = (
                    self.db.query(ProfessorTimeslot)
                    .join(Timeslot, Timeslot.timeslot_id == ProfessorTimeslot.timeslot_id)
                    .filter(
                        ProfessorTimeslot.professor_id == int(prof_id),
                        ProfessorTimeslot.constraint_type == "preferred",
                        Timeslot.day_of_week == "Saturday",
                    )
                    .first()
                    is not None
                )
            except Exception:
                has_sat_pref = False
            if has_sat_pref:
                return True, "OK", None

        msg = f"Course {offering.course.course_code} is scheduled on Saturday"
        return False, msg, "SC7"
    
    def validate_schedule_entry(
        self,
        offering_id: int,
        room_id: int,
        day_of_week: str,
        start_time: time,
        end_time: time,
        timeslot_id: int = None,
        meeting_type: str = None,
        solver_run_id: int = None,
        upload_id: int = None,
        exclude_schedule_id: int | None = None,
        override_professor_id: int | None = None,
        override_enlisted_count: int | None = None,
        validation_mode: str = "default",
        skip_professor_db_checks: bool = False,
    ) -> Dict:
        """Run all validation checks and return results"""
        results = {
            "is_valid": True,
            "violations": [],
            "warnings": []
        }
        manual_covered_ids: List[int] = []
        
        # Room capacity check (HC4)
        valid, msg, code = self.check_room_capacity(offering_id, room_id, override_enlisted_count=override_enlisted_count)
        if not valid:
            results["violations"].append({"rule_code": code, "message": msg})
            results["is_valid"] = False
        
        # Room conflict check (HC3)
        valid, msg, code = self.check_room_conflicts(
            room_id,
            day_of_week,
            start_time,
            end_time,
            exclude_schedule_id=exclude_schedule_id,
            solver_run_id=solver_run_id,
            upload_id=upload_id,
        )
        if not valid:
            results["violations"].append({"rule_code": code, "message": msg})
            results["is_valid"] = False
        
        # Room type check (HC5)
        if meeting_type:
            valid, msg, code = self.check_room_type(room_id, meeting_type, offering_id=offering_id)
            if not valid:
                results["violations"].append({"rule_code": code, "message": msg})
                results["is_valid"] = False

        # Activity period check (HC12)
        if timeslot_id:
            covered_ids = self._covered_timeslot_ids(int(timeslot_id), str(day_of_week), start_time, end_time)
            for tid in covered_ids:
                valid, msg, code = self.check_activity_period(tid)
                if not valid:
                    results["violations"].append({"rule_code": code, "message": msg})
                    results["is_valid"] = False
        else:
            if str(validation_mode or "default").strip().lower() == "manual_upload":
                manual_covered_ids = self._find_covering_timeslot_ids_for_interval(
                    str(day_of_week),
                    start_time,
                    end_time,
                    include_blocked=True,
                )
            else:
                valid, msg, code, manual_covered_ids = self.check_timeslot_duration_manual(str(day_of_week), start_time, end_time)
                if not valid:
                    results["violations"].append({"rule_code": code, "message": msg})
                    results["is_valid"] = False
            valid, msg, code = self.check_activity_period_manual(str(day_of_week), start_time, end_time)
            if not valid:
                results["violations"].append({"rule_code": code, "message": msg})
                results["is_valid"] = False

        # Duration check (HC6)
        if timeslot_id:
            valid, msg, code = self.check_timeslot_duration(timeslot_id, start_time, end_time)
            if not valid:
                results["violations"].append({"rule_code": code, "message": msg})
                results["is_valid"] = False

        # Manual-upload evaluation is intentionally CSV-first: skip HC10/HC14
        # so historical uploads are not penalized by current offering metadata.
        skip_mastery_and_lock_checks = str(validation_mode or "").strip().lower() == "manual_upload"

        # Mastery check (HC10) + professor-lock check (HC14)
        if not skip_professor_db_checks and not skip_mastery_and_lock_checks:
            valid, msg, code = self.check_professor_mastery(offering_id, override_professor_id=override_professor_id)
            if not valid:
                # HC10 is optionally treated as a preference (soft) to allow cross-department teaching.
                if str(code) == "HC10" and self._treat_hc10_as_preference():
                    results["warnings"].append({"rule_code": code, "message": msg})
                else:
                    results["violations"].append({"rule_code": code, "message": msg})
                    results["is_valid"] = False

        # Custodian availability (SC3)
        valid, msg, code = self.check_custodian_availability(room_id, start_time, end_time)
        if not valid:
            results["warnings"].append({"rule_code": code, "message": msg})

        # SC4: First-year late timeslot
        valid, msg, code = self.check_first_year_late_rule(offering_id, start_time, end_time)
        if not valid:
            rule = self._get_rule("SC4")
            if rule:
                is_hard = (str(rule.constraint_type or "").strip().lower() == "hard")
            else:
                # Match LP solver default: HARD unless disabled via env
                is_hard = (os.getenv("LP_FIRST_YEAR_LATE_HARD", "1") or "1").strip().lower() not in {"0", "false", "no"}

            if is_hard:
                results["violations"].append({"rule_code": code, "message": msg})
                results["is_valid"] = False
            else:
                results["warnings"].append({"rule_code": code, "message": msg})

        # SC7: avoid Saturday classes for all year levels
        valid, msg, code = self.check_sc7_avoid_saturday(offering_id, day_of_week)
        if not valid:
            results["warnings"].append({"rule_code": code, "message": msg})

        # Get offering to get professor
        offering = self.db.query(CourseOffering).filter(
            CourseOffering.offering_id == offering_id
        ).first()
        
        if offering:
            # HC18 removed: do not validate section overlap

            # Offering-level locked room/timeslot (HC15)
            if timeslot_id is not None:
                lock_checks = self.check_offering_room_timeslot_locks(
                    offering_id,
                    meeting_type=meeting_type,
                    room_id=room_id,
                    timeslot_id=timeslot_id,
                )
            else:
                lock_checks = self.check_offering_room_timeslot_locks_manual(
                    offering_id,
                    meeting_type=meeting_type,
                    room_id=room_id,
                    day_of_week=str(day_of_week),
                    start_time=start_time,
                    end_time=end_time,
                )
            for valid, msg, code in lock_checks:
                if not valid:
                    results["violations"].append({"rule_code": code, "message": msg})
                    results["is_valid"] = False

            # Course-room assignments (CR1 hard / CR2 soft)
            if meeting_type:
                allowed_rooms, preferred_rooms = self._get_course_room_policy(offering.course_id, meeting_type)
                _course_code = str(getattr(offering.course, 'course_code', '') or '') if offering.course else str(offering.course_id)
                _room_obj = self.db.query(Room).filter(Room.room_id == room_id).first() if room_id else None
                _room_label = str(getattr(_room_obj, 'room_code', '') or '') if _room_obj else str(room_id)
                if allowed_rooms is not None and int(room_id) not in allowed_rooms:
                    # Keep CR1 aligned with HC5 exception: selected lab courses may use non-lab rooms.
                    _course_code_up = str(_course_code or "").strip().upper()
                    _lab_nonlab_exception = (
                        meeting_type == 'lab'
                        and _room_obj is not None
                        and not bool(getattr(_room_obj, 'is_lab', False))
                        and _course_code_up in self._lab_room_exception_course_codes()
                    )
                    if _lab_nonlab_exception:
                        pass
                    # Check room-type compatibility: lab rooms for lab meetings, any room for lectures.
                    _type_compatible = True
                    if (not _lab_nonlab_exception) and meeting_type == 'lab' and _room_obj and not bool(getattr(_room_obj, 'is_lab', False)):
                        _type_compatible = False
                    if _type_compatible:
                        # Room is type-compatible but not the designated room ÃƒÂ¢Ã¢â‚¬Â Ã¢â‚¬â„¢ soft warning (CR2)
                        if not _lab_nonlab_exception:
                            results["warnings"].append({
                                "rule_code": "CR2",
                                "message": f"Course {_course_code} has preferred rooms configured; room {_room_label} is not in the preferred list for {meeting_type}.",
                            })
                    else:
                        # Room type is incompatible with the meeting type ÃƒÂ¢Ã¢â‚¬Â Ã¢â‚¬â„¢ hard (CR1)
                        results["violations"].append({
                            "rule_code": "CR1",
                            "message": f"Course {_course_code} has allowed rooms configured; room {_room_label} is not allowed for {meeting_type} (room type incompatible).",
                        })
                        results["is_valid"] = False
                elif preferred_rooms and int(room_id) not in preferred_rooms:
                    results["warnings"].append({
                        "rule_code": "CR2",
                        "message": f"Course {_course_code} has preferred rooms configured; room {_room_label} is not preferred for {meeting_type}.",
                    })

            # Meeting pattern compatibility (HC17)
            if meeting_type:
                valid, msg, code = self.check_meeting_pattern(
                    offering_id,
                    meeting_type=meeting_type,
                    day_of_week=day_of_week,
                )
                if not valid:
                    results["violations"].append({"rule_code": code, "message": msg})
                    results["is_valid"] = False

            # Professor-related checks.
            # When skip_professor_db_checks is True (CSV teacher not in DB):
            #   - HC2 overlap is skipped (handled by name-based post-processing)
            #   - HC10 mastery is already skipped above
            #   - HC13 and SC1 still run using the offering's assigned professor
            #     as the best available proxy for availability/preference data.
            active_prof_id = override_professor_id if override_professor_id is not None else offering.professor_id
            if active_prof_id is not None:
                # Professor conflict check (HC2) ÃƒÂ¢Ã¢â€šÂ¬Ã¢â‚¬Â skip when teacher is unresolved
                # because name-based overlap is used instead.
                if not skip_professor_db_checks:
                    valid, msg, code = self.check_professor_conflicts(
                        active_prof_id,
                        day_of_week,
                        start_time,
                        end_time,
                        exclude_schedule_id=exclude_schedule_id,
                        solver_run_id=solver_run_id,
                        upload_id=upload_id,
                    )
                    if not valid:
                        results["violations"].append({"rule_code": code, "message": msg})
                        results["is_valid"] = False

                # HC13 and SC1 always run ÃƒÂ¢Ã¢â€šÂ¬Ã¢â‚¬Â they use DB availability/preference
                # data which exists regardless of whether the CSV teacher resolved.
                if timeslot_id:
                    covered_ids = self._covered_timeslot_ids(int(timeslot_id), str(day_of_week), start_time, end_time)
                    for tid in covered_ids:
                        valid, msg, code = self.check_professor_timeslot_constraints(active_prof_id, tid)
                        if not valid:
                            results["violations"].append({"rule_code": code, "message": msg})
                            results["is_valid"] = False

                    # Soft: professor preferred timeslot (SC1)
                    # Warn if any covered slot is not preferred.
                    for tid in covered_ids:
                        valid, msg, code = self.check_professor_preference(active_prof_id, tid)
                        if not valid:
                            results["warnings"].append({"rule_code": code, "message": msg})
                else:
                    valid, msg, code = self.check_professor_timeslot_constraints_manual(
                        active_prof_id,
                        str(day_of_week),
                        start_time,
                        end_time,
                        covered_ids=manual_covered_ids,
                    )
                    if not valid:
                        results["violations"].append({"rule_code": code, "message": msg})
                        results["is_valid"] = False

                    if manual_covered_ids:
                        for tid in manual_covered_ids:
                            valid, msg, code = self.check_professor_preference(active_prof_id, int(tid))
                            if not valid:
                                results["warnings"].append({"rule_code": code, "message": msg})
                    else:
                        valid, msg, code = self.check_professor_preference_manual(
                            active_prof_id,
                            str(day_of_week),
                            start_time,
                            end_time,
                            covered_ids=manual_covered_ids,
                        )
                        if not valid:
                            results["warnings"].append({"rule_code": code, "message": msg})

            # Course timeslot requirement check
            if meeting_type:
                if timeslot_id:
                    covered_ids = self._covered_timeslot_ids(int(timeslot_id), str(day_of_week), start_time, end_time)
                    # All covered timeslots must be allowed; if required slots exist, at least one covered slot must be required.
                    rows = self.db.query(CourseTimeslot).filter(
                        CourseTimeslot.course_id == offering.course_id,
                        CourseTimeslot.meeting_type == meeting_type,
                    ).all()
                    if rows:
                        required_ids = {int(r.timeslot_id) for r in rows if bool(r.is_required)}
                        # If there are no required rows, treat course_timeslots as preferences.
                        if required_ids:
                            allowed_ids = {int(r.timeslot_id) for r in rows}
                            if any(int(tid) not in allowed_ids for tid in covered_ids):
                                results["violations"].append({"rule_code": "HC16", "message": f"Course {offering.course_id} not allowed at one or more timeslots for {meeting_type}"})
                                results["is_valid"] = False
                            elif not any(int(tid) in required_ids for tid in covered_ids):
                                results["violations"].append({"rule_code": "HC16", "message": f"Course {offering.course_id} must be scheduled in a required timeslot for {meeting_type}"})
                                results["is_valid"] = False
                else:
                    valid, msg, code = self.check_course_timeslot_requirement_manual(
                        offering.course_id,
                        str(day_of_week),
                        start_time,
                        end_time,
                        meeting_type,
                        covered_ids=manual_covered_ids,
                    )
                    if not valid:
                        results["violations"].append({"rule_code": code, "message": msg})
                        results["is_valid"] = False

            if (
                str(validation_mode or "").strip().lower() == "manual_upload"
                and active_prof_id is not None
                and bool(results["violations"])
                and not any(str(item.get("rule_code") or "").strip().upper() == "SC1" for item in results["warnings"])
                and not self.has_professor_preference_profile(int(active_prof_id))
            ):
                valid, msg, code = self.build_manual_upload_sc1_fallback_warning(int(active_prof_id))
                if not valid and code:
                    results["warnings"].append({"rule_code": code, "message": msg})
        
        return results

    def validate_upload_constraints(
        self,
        upload_id: int,
        pay_units_by_offering: Dict[int, int] | None = None,
        include_sc2: bool = True,
    ) -> List[Dict[str, object]]:
        """Run-level constraints that require seeing the whole uploaded schedule.

        Returns a list of records: {schedule_id, rule_code, message}
        """
        schedules = (
            self.db.query(GeneratedSchedule)
            .filter(GeneratedSchedule.upload_id == upload_id)
            .all()
        )
        if not schedules:
            return []

        offerings = {s.offering_id for s in schedules}
        offering_rows = self.db.query(CourseOffering).filter(CourseOffering.offering_id.in_(offerings)).all()
        offering_by_id = {o.offering_id: o for o in offering_rows}

        results: List[Dict[str, object]] = []

        # HC1: offering should not be assigned to multiple rooms on the SAME DAY
        # within the same upload.  Different rooms on different days is normal
        # registrar practice and should not be flagged.
        by_offering_day: Dict[Tuple[int, str, int, str], Dict[str, object]] = {}
        for s in schedules:
            inst = int(getattr(s, "meeting_instance", 1) or 1)
            day = str(s.day_of_week)
            k = (int(s.offering_id), str(s.meeting_type), inst, day)
            b = by_offering_day.setdefault(k, {"room_ids": set(), "schedule_ids": set()})
            b["room_ids"].add(int(s.room_id))
            b["schedule_ids"].add(int(s.schedule_id))

        # Build lookup for human-readable offering labels.
        _room_code_map: Dict[int, str] = {}
        try:
            _all_rooms = self.db.query(Room).all()
            _room_code_map = {int(r.room_id): str(r.room_code) for r in _all_rooms if r and getattr(r, 'room_id', None) is not None}
        except Exception:
            pass

        for (off_id, mtype, inst, day), b in by_offering_day.items():
            room_ids = b["room_ids"]
            if len(room_ids) > 1:
                off = offering_by_id.get(off_id)
                off_label = str(off_id)
                if off and getattr(off, 'course', None):
                    cc = str(getattr(off.course, 'course_code', '') or '').strip()
                    sec = str(getattr(off, 'section_id', '') or '').strip()
                    off_label = f"{cc} {sec}".strip() or str(off_id)
                room_labels = sorted(_room_code_map.get(rid, str(rid)) for rid in room_ids)
                sched_ids = b["schedule_ids"]
                for sid in sched_ids:
                    results.append({
                        "schedule_id": sid,
                        "rule_code": "HC1",
                        "message": f"Offering {off_label} ({mtype} #{inst}) is scheduled in multiple rooms on {day}: {room_labels}",
                    })

        # HC14: locked professor must be present
        for s in schedules:
            off = offering_by_id.get(s.offering_id)
            if not off:
                continue
            if bool(getattr(off, "is_professor_locked", True)) and off.professor_id is None:
                results.append({
                    "schedule_id": s.schedule_id,
                    "rule_code": "HC14",
                    "message": "Offering is locked to a professor but professor_id is NULL",
                })

        # HC15: offering-level locked room/timeslot must match
        for s in schedules:
            for valid, msg, code in self.check_offering_room_timeslot_locks(
                s.offering_id,
                meeting_type=str(s.meeting_type),
                room_id=s.room_id,
                timeslot_id=s.timeslot_id,
            ):
                if not valid:
                    results.append({
                        "schedule_id": s.schedule_id,
                        "rule_code": code,
                        "message": msg,
                    })

        # HC17: meeting pattern day compatibility
        for s in schedules:
            valid, msg, code = self.check_meeting_pattern(
                s.offering_id,
                meeting_type=str(s.meeting_type),
                day_of_week=str(s.day_of_week),
                meeting_pattern=str(getattr(s, "meeting_pattern", "") or "") or None,
            )
            if not valid:
                results.append({
                    "schedule_id": s.schedule_id,
                    "rule_code": code,
                    "message": msg,
                })

        # HC7/HC8/HC20/HC9: meeting-based consecutive checks (not timeslot-occupancy).
        # - HC7/HC8: ANY three consecutive meetings are disallowed (e.g., L-L-L, L-L-Lab, L-Lab-L, etc.)
        # - HC20: Two consecutive 3-hour meetings are disallowed (section)
        # - HC9: lab + lab consecutive (section only for manual uploads)

        def _append_for_scheds(rule_code: str, message: str, scheds: list[GeneratedSchedule]) -> None:
            for s in scheds:
                results.append({
                    "schedule_id": int(s.schedule_id),
                    "rule_code": rule_code,
                    "message": message,
                })

        def _kind(s: GeneratedSchedule) -> str:
            mt = str(getattr(s, "meeting_type", "") or "").strip().lower()
            if mt.startswith("lecture"):
                return "lecture"
            if mt == "lab":
                return "lab"
            return mt or "unknown"

        def _minutes_of(t: object) -> int:
            """Best-effort minutes-from-midnight for time-like objects."""
            try:
                # datetime.time
                return int(getattr(t, "hour")) * 60 + int(getattr(t, "minute"))
            except Exception:
                pass

            s = str(t or "").strip()
            if not s:
                return 0
            parts = s.split(":")
            try:
                hh = int(parts[0])
                mm = int(parts[1]) if len(parts) > 1 else 0
                return hh * 60 + mm
            except Exception:
                return 0

        def _duration_minutes(s: GeneratedSchedule) -> int:
            try:
                return _minutes_of(s.end_time) - _minutes_of(s.start_time)
            except Exception:
                return 0

        by_prof_day: dict[tuple[int, str], list[GeneratedSchedule]] = {}
        by_section_day: dict[tuple[str, str], list[GeneratedSchedule]] = {}
        for s in schedules:
            off = offering_by_id.get(s.offering_id)
            if not off:
                continue
            day = str(s.day_of_week)
            prof_id = s.professor_id_snapshot
            if prof_id is None and not s.professor_name_snapshot:
                # Only fall back to offering professor when no CSV teacher name was set.
                # When professor_name_snapshot is populated but professor_id_snapshot is None,
                # the CSV teacher did not resolve in the DB ÃƒÂ¢Ã¢â€šÂ¬Ã¢â‚¬Â do not borrow the offering professor.
                prof_id = off.professor_id if off else None
            if prof_id is not None:
                by_prof_day.setdefault((int(prof_id), day), []).append(s)

            sec_id = s.section_id_snapshot if s.section_id_snapshot else getattr(off, "section_id", None)
            by_section_day.setdefault((self._normalize_section_id(sec_id), day), []).append(s)

        # SC6: Teaching Days Gap
        sc6_rule = self._get_rule("SC6")
        sc6_enabled = True
        try:
            if sc6_rule is not None and hasattr(sc6_rule, "enabled") and bool(getattr(sc6_rule, "enabled")) is False:
                sc6_enabled = False
        except Exception:
            sc6_enabled = True

        if sc6_enabled:
            day_idx = {
                "Monday": 1,
                "Tuesday": 2,
                "Wednesday": 3,
                "Thursday": 4,
                "Friday": 5,
                "Saturday": 6,
                "Sunday": 7,
            }
            idx_day = {v: k for k, v in day_idx.items()}

            prof_days: Dict[int, set[str]] = {}
            prof_day_sched: Dict[Tuple[int, str], int] = {}

            for (prof_id, day), items in by_prof_day.items():
                d = str(day)
                prof_days.setdefault(int(prof_id), set()).add(d)
                if items:
                    try:
                        first_sched = sorted(items, key=lambda x: (x.start_time, x.end_time, x.schedule_id))[0]
                        prof_day_sched[(int(prof_id), d)] = int(first_sched.schedule_id)
                    except Exception:
                        pass

            prof_cache_sc6: Dict[int, Professor] = {}
            try:
                prof_ids = sorted({int(pid) for pid in prof_days.keys()})
                if prof_ids:
                    profs = self.db.query(Professor).filter(Professor.professor_id.in_(prof_ids)).all()
                    prof_cache_sc6 = {int(p.professor_id): p for p in profs if p is not None and getattr(p, "professor_id", None) is not None}
            except Exception:
                prof_cache_sc6 = {}

            for prof_id, days in prof_days.items():
                day_indices = sorted({int(day_idx[d]) for d in days if d in day_idx})
                if not day_indices:
                    continue

                distinct_days = len(day_indices)
                min_i = day_indices[0]
                max_i = day_indices[-1]
                span = int(max_i - min_i + 1)
                gaps = int(max(0, span - distinct_days))

                prof = prof_cache_sc6.get(int(prof_id))
                p_name = f"{prof.first_name} {prof.last_name}" if prof else str(prof_id)

                if distinct_days > 4:
                    excess = int(distinct_days - 4)
                    for i in range(excess):
                        dname = idx_day.get(day_indices[-1 - i])
                        sched_id = None
                        if dname is not None:
                            sched_id = prof_day_sched.get((int(prof_id), str(dname)))
                        if sched_id is None:
                            sched_id = next((sid for (pid, _d), sid in prof_day_sched.items() if int(pid) == int(prof_id)), None)
                        if sched_id is None:
                            continue
                        results.append(
                            {
                                "schedule_id": int(sched_id),
                                "rule_code": "SC6",
                                "message": (
                                    f"Professor {p_name} teaches on {distinct_days} distinct days ({', '.join(idx_day.get(i, str(i)) for i in day_indices)}); "
                                    f"prefer no more than 4 teaching days (excess: {excess})."
                                ),
                            }
                        )

                if gaps > 0:
                    present = set(day_indices)
                    missing = [i for i in range(min_i, max_i + 1) if i not in present]
                    for miss_i in missing:
                        miss_day = idx_day.get(int(miss_i), str(miss_i))
                        sched_id = next((sid for (pid, _d), sid in prof_day_sched.items() if int(pid) == int(prof_id)), None)
                        if sched_id is None:
                            continue
                        results.append(
                            {
                                "schedule_id": int(sched_id),
                                "rule_code": "SC6",
                                "message": (
                                    f"Professor {p_name} teaching days are non-consecutive ({', '.join(idx_day.get(i, str(i)) for i in day_indices)}); "
                                    f"missing day inside span: {miss_day}."
                                ),
                            }
                        )

        # SC5: Professor gap preference (triple-based, duration-aware)
        sc5_rule = self._get_rule("SC5")
        sc5_enabled = True
        try:
            if sc5_rule is not None and hasattr(sc5_rule, "enabled") and bool(getattr(sc5_rule, "enabled")) is False:
                sc5_enabled = False
        except Exception:
            sc5_enabled = True

        try:
            sc5_max_gap_min = int((os.getenv("SC5_MAX_GAP_MINUTES", "90") or "90").strip())
            sc5_max_gap_min = max(0, sc5_max_gap_min)
        except Exception:
            sc5_max_gap_min = 90

        if sc5_enabled:
            try:
                from app.solvers.shared import _build_consecutive_triplets
            except Exception:
                _build_consecutive_triplets = None

            prof_cache: Dict[int, Professor] = {}
            try:
                prof_ids = {int(pid) for (pid, _day) in by_prof_day.keys()}
                if prof_ids:
                    profs = self.db.query(Professor).filter(Professor.professor_id.in_(prof_ids)).all()
                    prof_cache = {int(p.professor_id): p for p in profs if p is not None and getattr(p, "professor_id", None) is not None}
            except Exception:
                prof_cache = {}

            def _fmt(t: time | None) -> str:
                if t is None:
                    return "?"
                try:
                    return t.strftime("%H:%M")
                except Exception:
                    return str(t)

            timeslots = self.db.query(Timeslot).filter(Timeslot.is_blocked == False).all()  # noqa: E712
            ts_by_id: Dict[int, Timeslot] = {int(t.timeslot_id): t for t in timeslots if t is not None and getattr(t, "timeslot_id", None) is not None}

            triplets_by_day: Dict[str, List[Tuple[int, int, int]]] = {}
            if _build_consecutive_triplets is not None and timeslots:
                for t1, t2, t3 in _build_consecutive_triplets(timeslots):
                    ts1 = ts_by_id.get(int(t1))
                    if not ts1:
                        continue
                    triplets_by_day.setdefault(str(ts1.day_of_week), []).append((int(t1), int(t2), int(t3)))

            start_map: Dict[Tuple[str, time], List[Timeslot]] = {}
            for t in timeslots:
                start_map.setdefault((str(t.day_of_week), t.start_time), []).append(t)
            for k in list(start_map.keys()):
                start_map[k] = sorted(start_map[k], key=lambda x: (x.end_time, x.timeslot_id))

            occ: set[Tuple[int, str, int]] = set()
            occ_to_sched: Dict[Tuple[int, str, int], int] = {}

            for (prof_id, day), items in by_prof_day.items():
                for s in items:
                    ts1_id = getattr(s, "timeslot_id", None)
                    if ts1_id is None:
                        inferred_ids = self._find_covering_timeslot_ids_for_interval(str(day), s.start_time, s.end_time, include_blocked=False)
                        for inferred_id in inferred_ids:
                            occ.add((int(prof_id), str(day), int(inferred_id)))
                            occ_to_sched.setdefault((int(prof_id), str(day), int(inferred_id)), int(s.schedule_id))
                        continue
                    try:
                        ts1_id_i = int(ts1_id)
                    except Exception:
                        continue

                    occ.add((int(prof_id), str(day), ts1_id_i))
                    occ_to_sched.setdefault((int(prof_id), str(day), ts1_id_i), int(s.schedule_id))

                    ts1 = ts_by_id.get(ts1_id_i)
                    if not ts1:
                        continue

                    if ts1.start_time == s.start_time and ts1.end_time == s.end_time:
                        continue

                    cur_end = ts1.end_time
                    steps = 0
                    while cur_end < s.end_time and steps < 10:
                        steps += 1
                        cands = start_map.get((str(day), cur_end)) or []
                        if not cands:
                            break

                        next_ts = next((c for c in cands if c.end_time == s.end_time), None)
                        if next_ts is None:
                            within = [c for c in cands if c.end_time <= s.end_time and c.end_time > cur_end]
                            if within:
                                next_ts = sorted(within, key=lambda x: (x.end_time, x.timeslot_id))[0]
                            else:
                                after = [c for c in cands if c.end_time > cur_end]
                                if after:
                                    next_ts = sorted(after, key=lambda x: (x.end_time, x.timeslot_id))[0]

                        if next_ts is None:
                            break

                        next_id = int(next_ts.timeslot_id)
                        occ.add((int(prof_id), str(day), next_id))
                        occ_to_sched.setdefault((int(prof_id), str(day), next_id), int(s.schedule_id))
                        cur_end = next_ts.end_time

            def _ts_minutes(ts: Timeslot) -> int:
                try:
                    return int(ts.start_time.hour) * 60 + int(ts.start_time.minute), int(ts.end_time.hour) * 60 + int(ts.end_time.minute)
                except Exception:
                    return (0, 0)

            for (prof_id, day) in by_prof_day.keys():
                for t1, t2, t3 in triplets_by_day.get(str(day), []):
                    if (int(prof_id), str(day), int(t1)) not in occ:
                        continue
                    if (int(prof_id), str(day), int(t3)) not in occ:
                        continue
                    if (int(prof_id), str(day), int(t2)) in occ:
                        continue

                    sched_id = occ_to_sched.get((int(prof_id), str(day), int(t1))) or occ_to_sched.get((int(prof_id), str(day), int(t3)))
                    if sched_id is None:
                        continue

                    prof = prof_cache.get(int(prof_id))
                    p_name = f"{prof.first_name} {prof.last_name}" if prof else str(prof_id)
                    ts1 = ts_by_id.get(int(t1))
                    ts2 = ts_by_id.get(int(t2))
                    ts3 = ts_by_id.get(int(t3))
                    if not ts1 or not ts2 or not ts3:
                        continue

                    st2, et2 = _ts_minutes(ts2)
                    gap2 = int(max(0, et2 - st2))
                    if gap2 <= int(sc5_max_gap_min):
                        continue
                    excess = int(gap2) - int(sc5_max_gap_min)

                    results.append(
                        {
                            "schedule_id": int(sched_id),
                            "rule_code": "SC5",
                            "message": (
                                f"Professor {p_name} has a long gap on {day} between consecutive classes: "
                                f"occupied {_fmt(ts1.start_time)}-{_fmt(ts1.end_time)}, "
                                f"idle {_fmt(ts2.start_time)}-{_fmt(ts2.end_time)} ({int(gap2)} min; max {int(sc5_max_gap_min)} min, excess {int(excess)} min), "
                                f"occupied {_fmt(ts3.start_time)}-{_fmt(ts3.end_time)}"
                            ),
                        }
                    )

        # HC7 patterns for professors
        for (prof_id, day), items in by_prof_day.items():
            items_sorted = sorted(items, key=lambda x: (x.start_time, x.end_time, x.schedule_id))
            for i in range(len(items_sorted) - 2):
                a = items_sorted[i]
                b = items_sorted[i + 1]
                c = items_sorted[i + 2]
                if not (a.end_time == b.start_time and b.end_time == c.start_time):
                    continue
                prof = self.db.query(Professor).filter(Professor.professor_id == prof_id).first()
                p_name = f"{prof.first_name} {prof.last_name}" if prof else "Unknown"
                _append_for_scheds("HC7", f"Professor {p_name} has 3 consecutive classes on {day}", [a, b, c])

        # HC8 patterns for sections
        for (section, day), items in by_section_day.items():
            items_sorted = sorted(items, key=lambda x: (x.start_time, x.end_time, x.schedule_id))
            for i in range(len(items_sorted) - 2):
                a = items_sorted[i]
                b = items_sorted[i + 1]
                c = items_sorted[i + 2]
                if not (a.end_time == b.start_time and b.end_time == c.start_time):
                    continue
                _append_for_scheds("HC8", f"Section {section} has 3 consecutive classes on {day}", [a, b, c])

        # HC20: two consecutive 3-hour classes (sections)
        for (section, day), items in by_section_day.items():
            items_sorted = sorted(items, key=lambda x: (x.start_time, x.end_time, x.schedule_id))
            for i in range(len(items_sorted) - 1):
                a = items_sorted[i]
                b = items_sorted[i + 1]
                if not (a.end_time == b.start_time):
                    continue
                if _duration_minutes(a) == 180 and _duration_minutes(b) == 180:
                    _append_for_scheds("HC20", f"Section {section} has two consecutive 3-hour classes on {day}", [a, b])


        for (section, day), items in by_section_day.items():
            items_sorted = sorted(items, key=lambda x: (x.start_time, x.end_time, x.schedule_id))
            for i in range(len(items_sorted) - 1):
                a = items_sorted[i]
                b = items_sorted[i + 1]
                if a.end_time == b.start_time and _kind(a) == "lab" and _kind(b) == "lab":
                    _append_for_scheds("HC9", f"Two consecutive lab classes for Section {section} on {day}", [a, b])

        # SC2: professor should not exceed max teaching pay units (within this upload)
        # Count each offering once per professor (not per schedule row), otherwise
        # split meetings (e.g., MW lecture) get double-counted.
        if include_sc2:
            by_prof_off_ids: Dict[int, set[int]] = {}
            rep_schedule_by_prof: Dict[int, int] = {}
            for s in schedules:
                off = offering_by_id.get(s.offering_id)
                prof_id = s.professor_id_snapshot if s.professor_id_snapshot is not None else (off.professor_id if off else None)
                if not off or prof_id is None:
                    continue
                pid = int(prof_id)
                by_prof_off_ids.setdefault(pid, set()).add(int(off.offering_id))
                rep_schedule_by_prof.setdefault(pid, int(s.schedule_id))

            prof_totals: Dict[int, int] = {}
            pay_units_by_offering = {
                int(k): int(v)
                for k, v in (pay_units_by_offering or {}).items()
                if v is not None
            }

            # Precompute per-offering units (override -> course.pay_units -> course.units)
            units_by_off_id: Dict[int, int] = {}
            for off_id, off in offering_by_id.items():
                try:
                    oid = int(off_id)
                except Exception:
                    continue
                override_units = pay_units_by_offering.get(int(oid))
                if override_units is not None:
                    units_by_off_id[int(oid)] = int(override_units)
                    continue
                course = getattr(off, "course", None) if off else None
                if course is None:
                    units_by_off_id[int(oid)] = 0
                    continue
                pay_units = getattr(course, "pay_units", None)
                if pay_units is None:
                    pay_units = getattr(course, "units", 0)
                units_by_off_id[int(oid)] = int(pay_units or 0)

            for prof_id, off_ids in by_prof_off_ids.items():
                total_units = 0
                for off_id in off_ids:
                    off = offering_by_id.get(off_id)
                    course = getattr(off, "course", None) if off else None
                    override_units = pay_units_by_offering.get(int(off_id))
                    if override_units is not None:
                        pay_units = int(override_units)
                    elif course is not None:
                        pay_units = int(getattr(course, "pay_units", None) or getattr(course, "units", 0) or 0)
                    else:
                        pay_units = 0
                    total_units += pay_units
                prof_totals[int(prof_id)] = int(total_units)

            for prof_id, total_units in prof_totals.items():
                prof = self.db.query(Professor).filter(Professor.professor_id == prof_id).first()
                if not prof:
                    continue
                max_units = int(getattr(prof, "max_teaching_units", 27) or 27)
                if total_units > max_units:
                    # How many distinct offerings overflow the cap (deterministic ordering by offering_id)
                    overflow_count = 0
                    running_units = 0
                    try:
                        for off_id in sorted(by_prof_off_ids.get(int(prof_id), set())):
                            running_units += int(units_by_off_id.get(int(off_id), 0) or 0)
                            if running_units > int(max_units):
                                overflow_count += 1
                    except Exception:
                        overflow_count = 1
                    if overflow_count <= 0:
                        overflow_count = 1

                    p_name = (getattr(prof, "last_name", None) or "").strip() or (getattr(prof, "first_name", None) or "").strip() or "Unknown"
                    rep_schedule_id = rep_schedule_by_prof.get(int(prof_id))
                    if rep_schedule_id is not None:
                        results.append({
                            "schedule_id": int(rep_schedule_id),
                            "rule_code": "SC2",
                            "message": f"{p_name} total teaching pay units {total_units} exceeds {max_units}",
                            "professor_id": int(prof_id),
                            "sc2_overflow_count": int(overflow_count),
                            "sc2_total_units": int(total_units),
                            "sc2_cap_units": int(max_units),
                        })

        return results

    def validate_run_constraints(self, solver_run_id: int) -> List[Dict[str, object]]:
        """Run-level constraints that require seeing the whole schedule.

        Returns a list of records: {schedule_id, rule_code, message}
        """
        schedules = (
            self.db.query(GeneratedSchedule)
            .filter(GeneratedSchedule.solver_run_id == solver_run_id)
            .all()
        )
        if not schedules:
            return []

        offerings = {s.offering_id for s in schedules}
        offering_rows = self.db.query(CourseOffering).filter(CourseOffering.offering_id.in_(offerings)).all()
        offering_by_id = {o.offering_id: o for o in offering_rows}

        results: List[Dict[str, object]] = []

        # HC1: offering should not be assigned to multiple rooms on the SAME DAY
        # within the same solver run.  Different rooms on different days is
        # acceptable registrar practice.
        # When the solver emits multiple meeting instances (e.g., lecture split
        # into lecture #1/#2/#3), they are stored as the same meeting_type with
        # `meeting_instance`.  Validate per instance+day so we don't falsely
        # flag multi-meeting offerings.
        _room_code_map_run: Dict[int, str] = {}
        try:
            _all_rooms_run = self.db.query(Room).all()
            _room_code_map_run = {int(r.room_id): str(r.room_code) for r in _all_rooms_run if r and getattr(r, 'room_id', None) is not None}
        except Exception:
            pass

        by_offering_day_run: Dict[Tuple[int, str, int, str], Dict[str, object]] = {}
        for s in schedules:
            inst = int(getattr(s, "meeting_instance", 1) or 1)
            day = str(s.day_of_week)
            k = (int(s.offering_id), str(s.meeting_type), inst, day)
            b = by_offering_day_run.setdefault(k, {"room_ids": set(), "schedule_ids": set()})
            b["room_ids"].add(int(s.room_id))
            b["schedule_ids"].add(int(s.schedule_id))

        for (off_id, mtype, inst, day), b in by_offering_day_run.items():
            room_ids = b["room_ids"]
            if len(room_ids) > 1:
                off = offering_by_id.get(off_id)
                off_label = str(off_id)
                if off and getattr(off, 'course', None):
                    cc = str(getattr(off.course, 'course_code', '') or '').strip()
                    sec = str(getattr(off, 'section_id', '') or '').strip()
                    off_label = f"{cc} {sec}".strip() or str(off_id)
                room_labels = sorted(_room_code_map_run.get(rid, str(rid)) for rid in room_ids)
                sched_ids = b["schedule_ids"]
                for sid in sched_ids:
                    results.append({
                        "schedule_id": sid,
                        "rule_code": "HC1",
                        "message": f"Offering {off_label} ({mtype} #{inst}) is scheduled in multiple rooms on {day}: {room_labels}",
                    })

        # HC14: locked professor must be present
        for s in schedules:
            off = offering_by_id.get(s.offering_id)
            if not off:
                continue
            if bool(getattr(off, "is_professor_locked", True)) and off.professor_id is None:
                results.append({
                    "schedule_id": s.schedule_id,
                    "rule_code": "HC14",
                    "message": "Offering is locked to a professor but professor_id is NULL",
                })

        # HC15: offering-level locked room/timeslot must match
        for s in schedules:
            for valid, msg, code in self.check_offering_room_timeslot_locks(
                s.offering_id,
                meeting_type=str(s.meeting_type),
                room_id=s.room_id,
                timeslot_id=s.timeslot_id,
            ):
                if not valid:
                    results.append({
                        "schedule_id": s.schedule_id,
                        "rule_code": code,
                        "message": msg,
                    })

        # HC17: meeting pattern day compatibility
        for s in schedules:
            valid, msg, code = self.check_meeting_pattern(
                s.offering_id,
                meeting_type=str(s.meeting_type),
                day_of_week=str(s.day_of_week),
                meeting_pattern=str(getattr(s, "meeting_pattern", "") or "") or None,
            )
            if not valid:
                results.append({
                    "schedule_id": s.schedule_id,
                    "rule_code": code,
                    "message": msg,
                })

        # HC7/HC8: meeting-based consecutive pattern checks (not timeslot-occupancy).
        # Back-to-back meetings are allowed, but any 3 consecutive meetings are not.
        # This catches mixed patterns too (e.g., Lec-Lab-Lec, Lab-Lec-Lab).
        # HC9 still separately tracks lab-lab consecutive pairs.
        #
        # Important: GeneratedSchedule rows can span multiple timeslots (e.g., 3-hour labs).
        # Using start_time/end_time avoids false positives from multi-slot coverage.

        def _append_for_scheds(rule_code: str, message: str, scheds: list[GeneratedSchedule]) -> None:
            for s in scheds:
                results.append({
                    "schedule_id": int(s.schedule_id),
                    "rule_code": rule_code,
                    "message": message,
                })

        # Build schedule lists by professor/day and section/day.
        by_prof_day = {}
        by_section_day = {}
        for s in schedules:
            off = offering_by_id.get(s.offering_id)
            if not off:
                continue
            day = str(s.day_of_week)
            prof_id = s.professor_id_snapshot if s.professor_id_snapshot is not None else getattr(off, "professor_id", None)
            if prof_id is not None:
                by_prof_day.setdefault((int(prof_id), day), []).append(s)
            sec_id = s.section_id_snapshot if s.section_id_snapshot else getattr(off, "section_id", None)
            by_section_day.setdefault((self._normalize_section_id(sec_id), day), []).append(s)

        # SC6: Teaching Days Gap
        # Semantics aligned with ASP:
        # - Prefer <= 4 distinct teaching days per professor.
        # - Prefer teaching days to be consecutive (no gaps inside min..max teaching-day span).
        sc6_rule = self._get_rule("SC6")
        sc6_enabled = True
        try:
            if sc6_rule is not None and hasattr(sc6_rule, "enabled") and bool(getattr(sc6_rule, "enabled")) is False:
                sc6_enabled = False
        except Exception:
            sc6_enabled = True

        if sc6_enabled:
            day_idx = {
                "Monday": 1,
                "Tuesday": 2,
                "Wednesday": 3,
                "Thursday": 4,
                "Friday": 5,
                "Saturday": 6,
                "Sunday": 7,
            }
            idx_day = {v: k for k, v in day_idx.items()}

            prof_days: Dict[int, set[str]] = {}
            prof_day_sched: Dict[Tuple[int, str], int] = {}

            for (prof_id, day), items in by_prof_day.items():
                d = str(day)
                prof_days.setdefault(int(prof_id), set()).add(d)
                if items:
                    try:
                        first_sched = sorted(items, key=lambda x: (x.start_time, x.end_time, x.schedule_id))[0]
                        prof_day_sched[(int(prof_id), d)] = int(first_sched.schedule_id)
                    except Exception:
                        pass

            prof_cache_sc6: Dict[int, Professor] = {}
            try:
                prof_ids = sorted({int(pid) for pid in prof_days.keys()})
                if prof_ids:
                    profs = self.db.query(Professor).filter(Professor.professor_id.in_(prof_ids)).all()
                    prof_cache_sc6 = {int(p.professor_id): p for p in profs if p is not None and getattr(p, "professor_id", None) is not None}
            except Exception:
                prof_cache_sc6 = {}

            for prof_id, days in prof_days.items():
                # Normalize to known weekday indices for gap detection.
                day_indices = sorted({int(day_idx[d]) for d in days if d in day_idx})
                if not day_indices:
                    continue

                distinct_days = len(day_indices)
                min_i = day_indices[0]
                max_i = day_indices[-1]
                span = int(max_i - min_i + 1)
                gaps = int(max(0, span - distinct_days))

                prof = prof_cache_sc6.get(int(prof_id))
                p_name = f"{prof.first_name} {prof.last_name}" if prof else str(prof_id)

                # (a) Days beyond 4.
                if distinct_days > 4:
                    # Emit one SC6 violation per extra day beyond 4.
                    # Attach each to a schedule on one of the later days (best-effort).
                    excess = int(distinct_days - 4)
                    for i in range(excess):
                        dname = idx_day.get(day_indices[-1 - i])
                        sched_id = None
                        if dname is not None:
                            sched_id = prof_day_sched.get((int(prof_id), str(dname)))
                        if sched_id is None:
                            # Fallback: attach to any known schedule for this professor.
                            sched_id = next((sid for (pid, _d), sid in prof_day_sched.items() if int(pid) == int(prof_id)), None)
                        if sched_id is None:
                            continue
                        results.append(
                            {
                                "schedule_id": int(sched_id),
                                "rule_code": "SC6",
                                "message": (
                                    f"Professor {p_name} teaches on {distinct_days} distinct days ({', '.join(idx_day.get(i, str(i)) for i in day_indices)}); "
                                    f"prefer no more than 4 teaching days (excess: {excess})."
                                ),
                            }
                        )

                # (b) Non-consecutive day gaps in the teaching-day span.
                if gaps > 0:
                    present = set(day_indices)
                    missing = [i for i in range(min_i, max_i + 1) if i not in present]
                    for miss_i in missing:
                        miss_day = idx_day.get(int(miss_i), str(miss_i))
                        sched_id = next((sid for (pid, _d), sid in prof_day_sched.items() if int(pid) == int(prof_id)), None)
                        if sched_id is None:
                            continue
                        results.append(
                            {
                                "schedule_id": int(sched_id),
                                "rule_code": "SC6",
                                "message": (
                                    f"Professor {p_name} teaching days are non-consecutive ({', '.join(idx_day.get(i, str(i)) for i in day_indices)}); "
                                    f"missing day inside span: {miss_day}."
                                ),
                            }
                        )

        # SC5: Professor gap preference (triple-based, duration-aware)
        # Desired behavior: allow a break slot (classÃƒÂ¢Ã¢â€šÂ¬Ã¢â‚¬Å“freeÃƒÂ¢Ã¢â€šÂ¬Ã¢â‚¬Å“class), but avoid long idle gaps.
        # We emit a violation only when the middle (idle) timeslot in a consecutive triplet
        # exceeds SC5_MAX_GAP_MINUTES (default 90).
        sc5_rule = self._get_rule("SC5")
        sc5_enabled = True
        try:
            if sc5_rule is not None and hasattr(sc5_rule, "enabled") and bool(getattr(sc5_rule, "enabled")) is False:
                sc5_enabled = False
        except Exception:
            sc5_enabled = True

        try:
            sc5_max_gap_min = int((os.getenv("SC5_MAX_GAP_MINUTES", "90") or "90").strip())
            sc5_max_gap_min = max(0, sc5_max_gap_min)
        except Exception:
            sc5_max_gap_min = 90

        if sc5_enabled:
            # Keep SC5 semantics aligned with the solvers (same consecutive-triplet logic).
            try:
                from app.solvers.shared import _build_consecutive_triplets
            except Exception:
                _build_consecutive_triplets = None

            prof_cache: Dict[int, Professor] = {}
            try:
                prof_ids = {int(pid) for (pid, _day) in by_prof_day.keys()}
                if prof_ids:
                    profs = self.db.query(Professor).filter(Professor.professor_id.in_(prof_ids)).all()
                    prof_cache = {int(p.professor_id): p for p in profs if p is not None and getattr(p, "professor_id", None) is not None}
            except Exception:
                prof_cache = {}

            def _fmt(t: time | None) -> str:
                if t is None:
                    return "?"
                try:
                    return t.strftime("%H:%M")
                except Exception:
                    return str(t)

            # Load available (non-blocked) timeslots to detect consecutive triplets.
            timeslots = self.db.query(Timeslot).filter(Timeslot.is_blocked == False).all()  # noqa: E712
            ts_by_id: Dict[int, Timeslot] = {int(t.timeslot_id): t for t in timeslots if t is not None and getattr(t, "timeslot_id", None) is not None}

            triplets_by_day: Dict[str, List[Tuple[int, int, int]]] = {}
            if _build_consecutive_triplets is not None and timeslots:
                for t1, t2, t3 in _build_consecutive_triplets(timeslots):
                    ts1 = ts_by_id.get(int(t1))
                    if not ts1:
                        continue
                    triplets_by_day.setdefault(str(ts1.day_of_week), []).append((int(t1), int(t2), int(t3)))

            # Build occupancy by (prof, day, timeslot_id). For schedules spanning multiple
            # consecutive timeslots (e.g., 2-slot labs/lectures persisted as one row), we
            # mark occupancy on each covered timeslot id.
            start_map: Dict[Tuple[str, time], List[Timeslot]] = {}
            for t in timeslots:
                start_map.setdefault((str(t.day_of_week), t.start_time), []).append(t)
            for k in list(start_map.keys()):
                start_map[k] = sorted(start_map[k], key=lambda x: (x.end_time, x.timeslot_id))

            occ: set[Tuple[int, str, int]] = set()
            occ_to_sched: Dict[Tuple[int, str, int], int] = {}

            for (prof_id, day), items in by_prof_day.items():
                for s in items:
                    ts1_id = getattr(s, "timeslot_id", None)
                    if ts1_id is None:
                        inferred_ids = self._find_covering_timeslot_ids_for_interval(str(day), s.start_time, s.end_time, include_blocked=False)
                        for inferred_id in inferred_ids:
                            occ.add((int(prof_id), str(day), int(inferred_id)))
                            occ_to_sched.setdefault((int(prof_id), str(day), int(inferred_id)), int(s.schedule_id))
                        continue
                    try:
                        ts1_id_i = int(ts1_id)
                    except Exception:
                        continue

                    occ.add((int(prof_id), str(day), ts1_id_i))
                    occ_to_sched.setdefault((int(prof_id), str(day), ts1_id_i), int(s.schedule_id))

                    ts1 = ts_by_id.get(ts1_id_i)
                    if not ts1:
                        continue

                    # If the persisted schedule spans beyond the base timeslot, try to
                    # walk forward across consecutive timeslots until reaching end_time.
                    if ts1.start_time == s.start_time and ts1.end_time == s.end_time:
                        continue

                    cur_end = ts1.end_time
                    steps = 0
                    while cur_end < s.end_time and steps < 10:
                        steps += 1
                        cands = start_map.get((str(day), cur_end)) or []
                        if not cands:
                            break

                        next_ts = next((c for c in cands if c.end_time == s.end_time), None)
                        if next_ts is None:
                            # Prefer a candidate that stays within the schedule window.
                            within = [c for c in cands if c.end_time <= s.end_time and c.end_time > cur_end]
                            if within:
                                next_ts = sorted(within, key=lambda x: (x.end_time, x.timeslot_id))[0]
                            else:
                                after = [c for c in cands if c.end_time > cur_end]
                                if after:
                                    next_ts = sorted(after, key=lambda x: (x.end_time, x.timeslot_id))[0]

                        if next_ts is None:
                            break

                        next_id = int(next_ts.timeslot_id)
                        occ.add((int(prof_id), str(day), next_id))
                        occ_to_sched.setdefault((int(prof_id), str(day), next_id), int(s.schedule_id))
                        cur_end = next_ts.end_time

            def _ts_minutes(ts: Timeslot) -> int:
                try:
                    return int(ts.start_time.hour) * 60 + int(ts.start_time.minute), int(ts.end_time.hour) * 60 + int(ts.end_time.minute)
                except Exception:
                    return (0, 0)

            # Emit SC5 violations (classÃƒÂ¢Ã¢â€šÂ¬Ã¢â‚¬Å“freeÃƒÂ¢Ã¢â€šÂ¬Ã¢â‚¬Å“class with an overly long middle slot).
            for (prof_id, day) in by_prof_day.keys():
                for t1, t2, t3 in triplets_by_day.get(str(day), []):
                    if (int(prof_id), str(day), int(t1)) not in occ:
                        continue
                    if (int(prof_id), str(day), int(t3)) not in occ:
                        continue

                    # Middle slot must be FREE.
                    if (int(prof_id), str(day), int(t2)) in occ:
                        continue

                    sched_id = occ_to_sched.get((int(prof_id), str(day), int(t1))) or occ_to_sched.get((int(prof_id), str(day), int(t3)))
                    if sched_id is None:
                        continue

                    prof = prof_cache.get(int(prof_id))
                    p_name = f"{prof.first_name} {prof.last_name}" if prof else str(prof_id)
                    ts1 = ts_by_id.get(int(t1))
                    ts2 = ts_by_id.get(int(t2))
                    ts3 = ts_by_id.get(int(t3))
                    if not ts1 or not ts2 or not ts3:
                        continue

                    st2, et2 = _ts_minutes(ts2)
                    gap2 = int(max(0, et2 - st2))
                    if gap2 <= int(sc5_max_gap_min):
                        continue
                    excess = int(gap2) - int(sc5_max_gap_min)

                    results.append(
                        {
                            "schedule_id": int(sched_id),
                            "rule_code": "SC5",
                            "message": (
                                f"Professor {p_name} has a long gap on {day} between consecutive classes: "
                                f"occupied {_fmt(ts1.start_time)}-{_fmt(ts1.end_time)}, "
                                f"idle {_fmt(ts2.start_time)}-{_fmt(ts2.end_time)} ({int(gap2)} min; max {int(sc5_max_gap_min)} min, excess {int(excess)} min), "
                                f"occupied {_fmt(ts3.start_time)}-{_fmt(ts3.end_time)}"
                            ),
                        }
                    )

        # Professor consecutive patterns (HC7): any three consecutive classes.
        for (prof_id, day), items in by_prof_day.items():
            items_sorted = sorted(items, key=lambda x: (x.start_time, x.end_time, x.schedule_id))
            for i in range(len(items_sorted) - 2):
                a = items_sorted[i]
                b = items_sorted[i + 1]
                c = items_sorted[i + 2]
                if not (a.end_time == b.start_time and b.end_time == c.start_time):
                    continue
                prof = self.db.query(Professor).filter(Professor.professor_id == prof_id).first()
                p_name = f"{prof.first_name} {prof.last_name}" if prof else "Unknown"
                _append_for_scheds("HC7", f"Professor {p_name} has 3 consecutive classes on {day}", [a, b, c])

        # Section consecutive patterns (HC8): any three consecutive classes.
        for (section, day), items in by_section_day.items():
            items_sorted = sorted(items, key=lambda x: (x.start_time, x.end_time, x.schedule_id))
            for i in range(len(items_sorted) - 2):
                a = items_sorted[i]
                b = items_sorted[i + 1]
                c = items_sorted[i + 2]
                if not (a.end_time == b.start_time and b.end_time == c.start_time):
                    continue
                _append_for_scheds("HC8", f"Section {section} has 3 consecutive classes on {day}", [a, b, c])

        # HC9: two consecutive laboratory classes not allowed (professor + section)
        def _add_consecutive_lab_violations(group_key: str, group_val: str, day: str, a: GeneratedSchedule, b: GeneratedSchedule) -> None:
            results.append({
                "schedule_id": a.schedule_id,
                "rule_code": "HC9",
                "message": f"Two consecutive lab classes for {group_key}={group_val} on {day}",
            })
            results.append({
                "schedule_id": b.schedule_id,
                "rule_code": "HC9",
                "message": f"Two consecutive lab classes for {group_key}={group_val} on {day}",
            })

        for (prof_id, day), items in by_prof_day.items():
            items_sorted = sorted(items, key=lambda x: (x.start_time, x.end_time, x.schedule_id))
            for i in range(len(items_sorted) - 1):
                a = items_sorted[i]
                b = items_sorted[i + 1]
                if a.end_time == b.start_time and a.meeting_type == "lab" and b.meeting_type == "lab":
                    _add_consecutive_lab_violations("professor_id", str(prof_id), day, a, b)

        for (section, day), items in by_section_day.items():
            items_sorted = sorted(items, key=lambda x: (x.start_time, x.end_time, x.schedule_id))
            for i in range(len(items_sorted) - 1):
                a = items_sorted[i]
                b = items_sorted[i + 1]
                if a.end_time == b.start_time and a.meeting_type == "lab" and b.meeting_type == "lab":
                    _add_consecutive_lab_violations("section_id", str(section), day, a, b)

        # SC2: professor should not exceed their max_teaching_units per semester.
        # Respect ViolationRule.enabled so disabling SC2 fully suppresses this check.
        sc2_rule = self._get_rule("SC2")
        sc2_enabled = True
        try:
            if sc2_rule is not None and hasattr(sc2_rule, "enabled") and bool(getattr(sc2_rule, "enabled")) is False:
                sc2_enabled = False
        except Exception:
            sc2_enabled = True
        if not sc2_enabled:
            return results

        # Teaching load is computed from course.pay_units (fallback to course.units).
        # Gather professor max_teaching_units from database
        prof_ids_in_run = set()
        for s in schedules:
            off = offering_by_id.get(s.offering_id)
            if not off:
                continue
            prof_id = s.professor_id_snapshot if s.professor_id_snapshot is not None else getattr(off, "professor_id", None)
            if prof_id is not None:
                prof_ids_in_run.add(int(prof_id))
        professors_by_id: Dict[int, Professor] = {}
        if prof_ids_in_run:
            profs = self.db.query(Professor).filter(Professor.professor_id.in_(prof_ids_in_run)).all()
            professors_by_id = {p.professor_id: p for p in profs}

        # total units per professor based on distinct offerings
        by_prof_offs: Dict[int, set[int]] = {}
        for s in schedules:
            off = offering_by_id.get(s.offering_id)
            if not off:
                continue
            prof_id = s.professor_id_snapshot if s.professor_id_snapshot is not None else getattr(off, "professor_id", None)
            if prof_id is None:
                continue
            by_prof_offs.setdefault(int(prof_id), set()).add(off.offering_id)

        for prof_id, off_ids in by_prof_offs.items():
            total_units = 0
            for off_id in off_ids:
                off = offering_by_id.get(off_id)
                if not off or not off.course:
                    continue
                pay_units = getattr(off.course, "pay_units", None)
                if pay_units is None:
                    pay_units = getattr(off.course, "units", 0)
                total_units += int(pay_units or 0)

            # Use professor's max_teaching_units (default 27 if not set)
            prof = professors_by_id.get(prof_id)
            max_units = int(getattr(prof, "max_teaching_units", 27) or 27) if prof else 27

            if total_units <= max_units:
                continue

            p_name = None
            try:
                if prof:
                    p_name = (getattr(prof, "last_name", None) or "").strip() or (getattr(prof, "first_name", None) or "").strip()
            except Exception:
                p_name = None
            if not p_name:
                p_name = "Unknown"

            # Attach SC2 once per professor (within this run)
            rep_schedule_id = None
            for s in schedules:
                off = offering_by_id.get(s.offering_id)
                sched_prof_id = s.professor_id_snapshot if s.professor_id_snapshot is not None else (getattr(off, "professor_id", None) if off else None)
                if sched_prof_id == prof_id:
                    rep_schedule_id = int(s.schedule_id)
                    break
            if rep_schedule_id is not None:
                # Overflow offering count: number of distinct offerings beyond cap (deterministic by offering_id)
                overflow_count = 0
                running_units = 0
                try:
                    for off_id in sorted({int(x) for x in (off_ids or set())}):
                        off = offering_by_id.get(int(off_id))
                        course = getattr(off, "course", None) if off else None
                        pay_units = getattr(course, "pay_units", None) if course is not None else None
                        if pay_units is None:
                            pay_units = getattr(course, "units", 0) if course is not None else 0
                        running_units += int(pay_units or 0)
                        if running_units > int(max_units):
                            overflow_count += 1
                except Exception:
                    overflow_count = 1
                if overflow_count <= 0:
                    overflow_count = 1

                results.append({
                    "schedule_id": int(rep_schedule_id),
                    "rule_code": "SC2",
                    "message": f"{p_name} total teaching pay units {total_units} exceeds {max_units}",
                    "professor_id": int(prof_id),
                    "sc2_overflow_count": int(overflow_count),
                    "sc2_total_units": int(total_units),
                    "sc2_cap_units": int(max_units),
                })

        return results


class ViolationScorer:
    """Scores and categorizes violations"""
    
    def __init__(self, db: Session):
        self.db = db
    
    def get_violation_rule(self, rule_code: str) -> ViolationRule:
        """Get rule by code"""
        return self.db.query(ViolationRule).filter(
            ViolationRule.rule_code == rule_code
        ).first()
    
    def get_penalty_points(self, rule_id: int) -> int:
        """Get penalty points for a rule"""
        rule = self.db.query(ViolationRule).filter(
            ViolationRule.rule_id == rule_id
        ).first()
        return rule.penalty_points if rule else 0
    
    def calculate_total_penalty(self, violation_ids: List[int]) -> int:
        """Calculate total penalty for multiple violations"""
        total = 0
        for violation_id in violation_ids:
            total += self.get_penalty_points(violation_id)
        return total
    
    def get_violations_by_schedule(self, schedule_id: int) -> Dict:
        """Get all violations for a schedule"""
        violations = self.db.query(ScheduleViolation).filter(
            ScheduleViolation.schedule_id == schedule_id
        ).all()
        
        hard_violations = []
        soft_violations = []
        total_penalty = 0
        
        for violation in violations:
            rule = violation.rule
            penalty = rule.penalty_points if rule else 0
            total_penalty += penalty
            
            violation_data = {
                "violation_id": violation.violation_id,
                "rule_code": rule.rule_code if rule else None,
                "rule_name": rule.rule_name if rule else None,
                "details": violation.violation_details,
                "penalty": penalty
            }
            
            if rule and rule.constraint_type == 'hard':
                hard_violations.append(violation_data)
            else:
                soft_violations.append(violation_data)
        
        return {
            "hard_violations": hard_violations,
            "soft_violations": soft_violations,
            "total_penalty": total_penalty
        }


class ConflictDetector:
    """Detects various types of conflicts"""
    
    def __init__(self, db: Session):
        self.db = db
    
    def find_professor_schedule(self, professor_id: int, academic_year: int, 
                               semester: int) -> List[GeneratedSchedule]:
        """Get all schedule entries for a professor"""
        return self.db.query(GeneratedSchedule).join(
            CourseOffering, GeneratedSchedule.offering_id == CourseOffering.offering_id
        ).filter(
            CourseOffering.professor_id == professor_id,
            CourseOffering.academic_year == academic_year,
            CourseOffering.semester == semester
        ).all()
    
    def find_room_schedule(self, room_id: int, academic_year: int, 
                          semester: int) -> List[GeneratedSchedule]:
        """Get all schedule entries for a room"""
        return self.db.query(GeneratedSchedule).join(
            CourseOffering, GeneratedSchedule.offering_id == CourseOffering.offering_id
        ).filter(
            GeneratedSchedule.room_id == room_id,
            CourseOffering.academic_year == academic_year,
            CourseOffering.semester == semester
        ).all()
    
    def detect_professor_conflicts(self, professor_schedule: List[GeneratedSchedule]) -> List[Dict]:
        """Detect if professor has conflicting schedules"""
        conflicts = []
        for i, schedule1 in enumerate(professor_schedule):
            for schedule2 in professor_schedule[i+1:]:
                if (schedule1.day_of_week == schedule2.day_of_week and
                    self._times_overlap(schedule1.start_time, schedule1.end_time,
                                      schedule2.start_time, schedule2.end_time)):
                    conflicts.append({
                        "schedule1_id": schedule1.schedule_id,
                        "schedule2_id": schedule2.schedule_id,
                        "conflict_type": "professor_double_booked",
                        "day": schedule1.day_of_week,
                        "time": f"{schedule1.start_time}-{schedule1.end_time}"
                    })
        return conflicts
    
    def detect_room_conflicts(self, room_schedule: List[GeneratedSchedule]) -> List[Dict]:
        """Detect if room is double-booked"""
        conflicts = []
        for i, schedule1 in enumerate(room_schedule):
            for schedule2 in room_schedule[i+1:]:
                if (schedule1.day_of_week == schedule2.day_of_week and
                    self._times_overlap(schedule1.start_time, schedule1.end_time,
                                      schedule2.start_time, schedule2.end_time)):
                    conflicts.append({
                        "schedule1_id": schedule1.schedule_id,
                        "schedule2_id": schedule2.schedule_id,
                        "conflict_type": "room_double_booked",
                        "day": schedule1.day_of_week,
                        "time": f"{schedule1.start_time}-{schedule1.end_time}"
                    })
        return conflicts
    
    @staticmethod
    def _times_overlap(start1: time, end1: time, start2: time, end2: time) -> bool:
        """Check if two time ranges overlap"""
        return not (end1 <= start2 or end2 <= start1)
