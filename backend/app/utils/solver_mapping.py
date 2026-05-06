"""
Helper utilities for mapping solver output entries to DB keys and parsing time strings.
These functions are kept pure or accept lookup callables so they can be unit-tested.
"""
from typing import Any, Callable, Optional, Tuple


def get_course_code_from_item(item: dict) -> Optional[str]:
    """Return the preferred course code from a solver output item.

    Preference order: 'course_code', 'course', 'course_id', 'course_name'
    Rationale: if both an id and a name are present, the id field is typically
    the more stable identifier to map back to DB entities.
    """
    if not item:
        return None
    return item.get('course_code') or item.get('course') or item.get('course_id') or item.get('course_name')


def get_room_code_from_item(item: dict) -> Optional[str]:
    """Return the preferred room code from a solver output item.

    Preference order: 'room_code', 'room', 'room_id', 'room_name'
    Rationale: prefer explicit IDs when provided, falling back to names.
    """
    if not item:
        return None
    return item.get('room_code') or item.get('room') or item.get('room_id') or item.get('room_name')


def parse_time_range(time_str: str) -> Tuple[Optional[str], Optional[str]]:
    """Parse a time range string like '09:00 - 11:00' or '09:00-11:00'.

    Returns (start, end) or (None, None) if not parseable.
    """
    if not time_str or not isinstance(time_str, str):
        return None, None
    if '-' not in time_str:
        return None, None
    parts = time_str.split('-', 1)
    start = parts[0].strip()
    end = parts[1].strip()
    return start or None, end or None


def map_via_lookup(code_val: Optional[str], lookup_fn: Callable[[str], Any]) -> Any:
    """Attempt to map a code value using the provided lookup function.

    The lookup_fn should accept a single code string and return a mapped object or None.
    """
    if not code_val:
        return None
    return lookup_fn(code_val)
