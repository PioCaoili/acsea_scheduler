from __future__ import annotations

import re
from typing import Any


HC_REASON_MAP: dict[str, str] = {
    "HC2": "Professor overlap: a professor is assigned to overlapping classes.",
    "HC3": "Room overlap: the same room is being used by multiple classes at the same time.",
    "HC4": "Room capacity is too small for the class size.",
    "HC5": "A required laboratory room is missing or incompatible.",
    "HC7": "The schedule would force a professor or class into too many consecutive meetings.",
    "HC8": "The schedule would create too many consecutive classes in one stretch.",
    "HC9": "Laboratory meetings are being forced into consecutive slots that violate the rules.",
    "HC10": "The assigned professor is not eligible to teach one or more offerings.",
    "HC14": "An offering is locked to a professor or setting that no longer matches the data.",
    "HC15": "A locked room or locked timeslot is conflicting with the rest of the schedule.",
    "HC16": "Required course timeslot rules are too restrictive for the available schedule grid.",
}


def _unique(items: list[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for item in items:
        value = str(item or "").strip()
        if not value or value in seen:
            continue
        seen.add(value)
        ordered.append(value)
    return ordered


def _hc_causes(message: str) -> list[str]:
    codes = _unique(re.findall(r"\bHC\d+\b", message.upper()))
    mapped = [HC_REASON_MAP[code] for code in codes if code in HC_REASON_MAP]
    return mapped


def classify_solver_error(raw_message: str | None) -> dict[str, Any]:
    if not raw_message:
        return {
            "error_category": None,
            "error_title": None,
            "simplified_error_message": None,
            "suggested_causes": [],
        }

    message = str(raw_message)
    lower = message.lower()

    if "timeout" in lower or "time limit" in lower or "stale threshold" in lower or "hard timeout" in lower:
        return {
            "error_category": "TIME_LIMIT",
            "error_title": "Lack of time",
            "simplified_error_message": "The solver ran out of time before it could finish finding a valid schedule.",
            "suggested_causes": [
                "There are too many constraints to evaluate within the current time limit.",
                "Professor blocked timeslots, locked schedules, or room restrictions may be shrinking the search space too much.",
            ],
        }

    if "missing rooms or available timeslots" in lower:
        return {
            "error_category": "RESOURCE_SHORTAGE",
            "error_title": "Missing rooms or timeslots",
            "simplified_error_message": "The solver cannot start because there are not enough rooms or available timeslots to build a schedule.",
            "suggested_causes": [
                "No usable rooms are available for the current term.",
                "Most or all timeslots are blocked or unavailable.",
            ],
        }

    if "no compatible rooms" in lower or "room incompatible" in lower or "lacking rooms" in lower:
        return {
            "error_category": "ROOM_COMPATIBILITY",
            "error_title": "Room incompatibility",
            "simplified_error_message": "One or more classes do not have a compatible room.",
            "suggested_causes": [
                "A laboratory class may require a lab room that does not exist or is already restricted.",
                "Available rooms may not meet capacity or room-type requirements.",
            ],
        }

    if "no feasible" in lower and "room" in lower and "timeslot" in lower:
        return {
            "error_category": "ROOM_TIMESLOT_CONFLICT",
            "error_title": "No workable room-timeslot combination",
            "simplified_error_message": "The solver could not find a room and timeslot combination that satisfies the current constraints.",
            "suggested_causes": [
                "Room compatibility rules and available timeslots may be too restrictive together.",
                "Locked schedules or blocked periods may be removing the few combinations that would work.",
            ],
        }

    if "no eligible professors" in lower or "professor mastery" in lower or "violate hc10/hc14" in lower:
        return {
            "error_category": "PROFESSOR_ELIGIBILITY",
            "error_title": "Professor assignment problem",
            "simplified_error_message": "The solver could not assign a valid professor to one or more offerings.",
            "suggested_causes": [
                "Eligible professor lists may be empty or incorrect.",
                "Some offerings may be locked to professors who are not valid for the course.",
            ],
        }

    if "blocked timeslot" in lower or "forbidden" in lower or "professor unavailable" in lower:
        return {
            "error_category": "PROFESSOR_AVAILABILITY",
            "error_title": "Too many blocked professor timeslots",
            "simplified_error_message": "Professor availability is too limited for the solver to place all classes.",
            "suggested_causes": [
                "Too many professor timeslots are marked as forbidden or unavailable.",
                "The remaining open timeslots do not line up with room and course requirements.",
            ],
        }

    if "required time" in lower or "required hours" in lower or "lecture_hours" in lower or "lab_hours" in lower:
        return {
            "error_category": "REQUIRED_TIME",
            "error_title": "Too much required time",
            "simplified_error_message": "One or more classes require more meeting time than the current schedule grid can provide.",
            "suggested_causes": [
                "Required lecture or laboratory hours may be too high for the available slot lengths.",
                "The available timeslot pattern may not support the needed meeting durations.",
            ],
        }

    if "no course offerings found" in lower:
        return {
            "error_category": "NO_OFFERINGS",
            "error_title": "No offerings found",
            "simplified_error_message": "There are no course offerings available for the selected academic year, semester, and scope.",
            "suggested_causes": [
                "The selected term may not have been seeded yet.",
                "The selected department scope may not have any offerings in this term.",
            ],
        }

    if "no professors found" in lower:
        return {
            "error_category": "NO_PROFESSORS",
            "error_title": "No professors available",
            "simplified_error_message": "The solver cannot continue because there are no professors available to assign.",
            "suggested_causes": [
                "Professor records may be missing for the selected scope.",
                "Unlocked offerings may require professor assignment, but no candidate data is available.",
            ],
        }

    if "auto-cancelled" in lower or "superseded by new run" in lower:
        return {
            "error_category": "CANCELLED",
            "error_title": "Run was cancelled",
            "simplified_error_message": "This solver run was cancelled because a newer run replaced it.",
            "suggested_causes": [],
        }

    if "solver execution crashed" in lower or "worker failed" in lower or "exited without finalizing" in lower:
        return {
            "error_category": "SYSTEM_ERROR",
            "error_title": "Solver execution error",
            "simplified_error_message": "The solver process stopped unexpectedly before it could finish.",
            "suggested_causes": [
                "The backend worker may have crashed or restarted during the run.",
            ],
        }

    if "not solved" in lower or "infeasible" in lower or "unsatisfiable" in lower or "global conflicts" in lower:
        causes = _hc_causes(message)
        if "fewest options" in lower or "most constrained meetings" in lower:
            causes.append("Some classes have very few valid room-timeslot options left, so one conflict can make the whole schedule fail.")
        causes = _unique(causes)
        if not causes:
            causes = [
                "The current combination of professor, room, timeslot, and locking rules conflicts globally.",
            ]
        return {
            "error_category": "GLOBAL_CONFLICT",
            "error_title": "Conflicting schedule constraints",
            "simplified_error_message": "The solver found that the current scheduling rules conflict with each other, so no valid schedule could be built.",
            "suggested_causes": causes,
        }

    return {
        "error_category": "UNKNOWN",
        "error_title": "Unknown solver issue",
        "simplified_error_message": "The solver did not succeed, but the exact cause could not be classified automatically.",
        "suggested_causes": [],
    }